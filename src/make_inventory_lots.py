"""
make_inventory_lots.py

Creates Table 8: inventory_lots
The stock on the shelf on SIM_START (January 4, 2027), batch by batch.

Starting stock (a deliberate mix):
  Most materials   current safety stock + 3 weeks of normal use
  Low on purpose   ArF photoresist (its supplier goes HIGH risk in February)
                   Tantalum target (long lead time)
  Overstocked      Ceria slurry: it expires after 120 days, so some WILL expire
  Custom items     zero stock (photomasks and SOI wafers are made to order)

How stock is split into lots:
  Expiring items       3 lots; the oldest expires within the first month (tests FEFO)
  Non-expiring items   2 lots
  The newest lot arrived recently; if the material has QC hold days and the
  check is not finished yet, that lot is ON_HOLD (on the shelf, not usable).
  One small EXPIRED lot of KrF photoresist is still on the shelf, waiting to be
  thrown away. It must NOT count as usable stock.

"Normal use" = average weekly use over the last 13 weeks of demand history.
All numbers are PLACEHOLDERS.

Run after make_master_data.py and make_demand_history.py:
  python src/make_inventory_lots.py
"""

import csv
import sqlite3
from datetime import timedelta

from config import DATA_DIR, DB_PATH, SIM_START

COVER_WEEKS = 3                 # healthy start: safety stock + 3 weeks of use
DECIMALS = {"EA": 0, "L": 1, "KG": 3}

# Deliberate exceptions: total starting stock, in the material's own unit
START_STOCK_OVERRIDE = {
    "FC-005": 16,      # ArF photoresist: low, about 1.3 weeks of use
    "FC-010": 2,       # Tantalum target: low
    "FC-014": 21000,   # Ceria slurry: overstocked, some will expire
}

EXPIRING_SHARES = [0.38, 0.38, 0.24]   # oldest, middle, newest
NON_EXPIRING_SHARES = [0.6, 0.4]       # older, newest

CREATE_TABLE = """
CREATE TABLE inventory_lots (
    lot_id        TEXT PRIMARY KEY,   -- SAP: CHARG
    material_id   TEXT NOT NULL REFERENCES materials (material_id),
    qty_on_hand   REAL NOT NULL,
    received_date TEXT NOT NULL,
    expiry_date   TEXT,               -- blank = does not expire
    status        TEXT NOT NULL CHECK (status IN ('AVAILABLE', 'ON_HOLD', 'EXPIRED'))
);
"""


def status_for(received, expiry, qc_days):
    if expiry is not None and expiry < SIM_START:
        return "EXPIRED"
    if received + timedelta(days=qc_days) > SIM_START:
        return "ON_HOLD"
    return "AVAILABLE"


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")

    materials = conn.execute(
        "SELECT material_id, description, demand_type, unit_of_measure, lot_size, "
        "shelf_life_days, current_safety_stock, qc_hold_days FROM materials ORDER BY material_id;"
    ).fetchall()
    weekly_use = dict(conn.execute(
        "SELECT material_id, AVG(qty_used) FROM demand_history "
        "WHERE week_start_date >= (SELECT DATE(MAX(week_start_date), '-84 days') FROM demand_history) "
        "GROUP BY material_id;"
    ).fetchall())

    lots = []
    n = 0
    for mat, desc, dtype, unit, lot_size, shelf, ss, qc in materials:
        if dtype == "Custom":
            continue  # made to order: no stock
        d = DECIMALS[unit]
        total = START_STOCK_OVERRIDE.get(mat, ss + COVER_WEEKS * weekly_use[mat])

        if shelf:  # expiring: 3 lots, the oldest expires about 3 weeks after SIM_START
            received = [
                SIM_START - timedelta(days=shelf - 21),
                SIM_START - timedelta(days=shelf // 2),
                SIM_START - timedelta(days=1),
            ]
            shares = EXPIRING_SHARES
        else:      # non-expiring: 2 lots
            received = [SIM_START - timedelta(days=35), SIM_START - timedelta(days=1)]
            shares = NON_EXPIRING_SHARES

        qtys = [round(total * s, d) for s in shares]
        if unit == "EA":
            qtys = [max(1, int(q)) for q in qtys]
            if total < len(shares):          # very small stock: keep only what exists
                qtys = [int(total)] + [0] * (len(shares) - 1)

        for q, r in zip(qtys, received):
            if q <= 0:
                continue
            expiry = r + timedelta(days=shelf) if shelf else None
            n += 1
            lots.append((f"LOT-{n:04d}", mat, q, r.isoformat(),
                         expiry.isoformat() if expiry else None, status_for(r, expiry, qc)))

    # One small expired KrF photoresist lot, waiting to be thrown away
    krf_received = SIM_START - timedelta(days=280)
    n += 1
    lots.append((f"LOT-{n:04d}", "FC-006", 4.0, krf_received.isoformat(),
                 (krf_received + timedelta(days=270)).isoformat(), "EXPIRED"))

    conn.execute("DROP TABLE IF EXISTS inventory_lots;")
    conn.execute(CREATE_TABLE)
    conn.executemany("INSERT INTO inventory_lots VALUES (?, ?, ?, ?, ?, ?);", lots)
    conn.commit()

    units = {m[0]: m[3] for m in materials}
    with open(DATA_DIR / "inventory_lots.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["lot_id", "material_id", "qty_on_hand", "received_date", "expiry_date", "status"])
        for lot_id, mat, q, r, e, s in lots:
            writer.writerow([lot_id, mat, f"{q:.{DECIMALS[units[mat]]}f}", r, e or "", s])

    by_status = {}
    for lot in lots:
        by_status[lot[5]] = by_status.get(lot[5], 0) + 1
    print(f"Lots created: {len(lots)} (" + ", ".join(f"{k} {v}" for k, v in sorted(by_status.items())) + ")")
    print(f"Stock date: {SIM_START.isoformat()}")
    print("\nUsable stock (AVAILABLE only) and weeks of cover:")
    for mat, desc, dtype, unit, *_ in materials:
        usable = sum(l[2] for l in lots if l[1] == mat and l[5] == "AVAILABLE")
        held = sum(l[2] for l in lots if l[1] == mat and l[5] == "ON_HOLD")
        if dtype == "Custom":
            print(f"  {mat}  {desc:<28}  no stock (made to order)")
            continue
        cover = usable / weekly_use[mat] if weekly_use[mat] else 0
        note = {"FC-005": "  <- low on purpose", "FC-010": "  <- low on purpose",
                "FC-014": "  <- overstocked on purpose"}.get(mat, "")
        print(f"  {mat}  {desc:<28} {usable:>10.{DECIMALS[unit]}f} {unit:<2} "
              f"(+{held:.{DECIMALS[unit]}f} on hold)  {cover:4.1f} weeks{note}")
    conn.close()
    print("\nSaved: data/inventory_lots.csv")


if __name__ == "__main__":
    main()
