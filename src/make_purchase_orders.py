"""
make_purchase_orders.py

Creates Table 9: purchase_orders
Orders placed with suppliers, up to SIM_START (January 4, 2027).

Two kinds of rows:
  RECEIVED  history: one order behind every lot in inventory_lots (each lot
            came from an order), plus one earlier order per material that has
            been fully used up. Some arrived late, matching each supplier's
            on-time % from the suppliers table.
  OPEN      placed but not yet arrived on SIM_START. received_date stays blank;
            whether they arrive late is decided during the simulation.
            Each material has a PIPELINE of open orders covering its lead time
            (one about every 3 weeks), as a real fab would.

Deliberate test cases in the open orders:
  ArF photoresist  FIRST open order due 2027-01-25, but usable stock lasts about
                   1 week -> a 2-week gap the first monthly cycle should catch
  Tantalum target  FIRST open order due 2027-02-01, also a short gap
  Photomask        order for the March new product launch (EV-102), placed after
                   it was announced in December -> a known custom event ordered on time
  Ceria slurry     no open order (it is overstocked)
  SOI wafers       no open order (the December SOI event is only announced in July)

All numbers are PLACEHOLDERS.

Run after make_master_data.py, make_demand_history.py and make_inventory_lots.py:
  python src/make_purchase_orders.py
"""

import csv
import math
import sqlite3
from datetime import date, timedelta

import numpy as np

from config import DATA_DIR, DB_PATH, SEED, SIM_START

DECIMALS = {"EA": 0, "L": 1, "KG": 3}
ORDER_COVER_WEEKS = 3          # a regular order covers about 3 weeks of use
LATE_DAYS = (3, 14)            # a late delivery arrives 3 to 14 days after its due date

PIPELINE_SPACING_WEEKS = 3     # open orders arrive about every 3 weeks

# Test cases: material -> (FIRST due date, first qty, po_type); later pipeline orders follow

OPEN_OVERRIDES = {
    "FC-005": ("2027-01-25", 24, "REGULAR"),   # ArF photoresist: 2-week gap
    "FC-010": ("2027-02-01", 4, "REGULAR"),    # Tantalum target: short gap
}
NO_OPEN_ORDER = {"FC-014"}                      # ceria slurry is overstocked

# Custom-item orders (history events in the last 6 months + the known March 2027 launch)
# material, qty, order_date, po_type, status
CUSTOM_ORDERS = [
    ("FC-004", 350, "2026-06-08", "SPIKE", "RECEIVED"),  # SOI for EV-005 (Oct 2026)
    ("FC-008", 5,   "2026-08-03", "SPIKE", "RECEIVED"),  # photomasks for EV-005
    ("FC-008", 6,   "2026-12-21", "SPIKE", "OPEN"),      # photomasks for EV-102 (Mar 2027)
]

CREATE_TABLE = """
CREATE TABLE purchase_orders (
    po_id         TEXT PRIMARY KEY,   -- SAP: EBELN
    material_id   TEXT NOT NULL REFERENCES materials (material_id),
    supplier_id   TEXT NOT NULL REFERENCES suppliers (supplier_id),  -- SAP: LIFNR
    order_qty     REAL NOT NULL,
    order_date    TEXT NOT NULL,      -- SAP: BEDAT
    due_date      TEXT NOT NULL,      -- SAP: EINDT (supplier's promise)
    received_date TEXT,               -- blank = still open
    po_type       TEXT NOT NULL CHECK (po_type IN ('REGULAR', 'SPIKE', 'EXPEDITE')),
    status        TEXT NOT NULL CHECK (status IN ('OPEN', 'RECEIVED', 'CANCELLED'))
);
"""


def round_up_to_lot(qty, lot_size, unit):
    lots = max(1, math.ceil(qty / lot_size - 1e-9))
    return round(lots * lot_size, DECIMALS[unit])


def main():
    rng = np.random.default_rng(SEED + 9)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")

    materials = {m[0]: m for m in conn.execute(
        "SELECT material_id, demand_type, unit_of_measure, supplier_id, lead_time_days, lot_size "
        "FROM materials ORDER BY material_id;")}
    on_time = dict(conn.execute("SELECT supplier_id, on_time_delivery_pct FROM suppliers;").fetchall())
    weekly_use = dict(conn.execute(
        "SELECT material_id, AVG(qty_used) FROM demand_history "
        "WHERE week_start_date >= (SELECT DATE(MAX(week_start_date), '-84 days') FROM demand_history) "
        "GROUP BY material_id;").fetchall())
    lots = conn.execute(
        "SELECT material_id, qty_on_hand, received_date FROM inventory_lots ORDER BY lot_id;").fetchall()

    def received_row(mat, qty, received, po_type="REGULAR"):
        """A past order: work back from when it arrived."""
        _, _, unit, sup, lead, lot_size = materials[mat]
        received = date.fromisoformat(received)
        late = rng.random() > on_time[sup] / 100
        due = received - timedelta(days=int(rng.integers(*LATE_DAYS)) if late else 0)
        lead_used = lead // 2 if po_type == "EXPEDITE" else lead
        order = due - timedelta(days=lead_used)
        return [mat, sup, qty, order.isoformat(), due.isoformat(), received.isoformat(), po_type, "RECEIVED"]

    rows = []

    # 1. One received order behind every lot on the shelf
    for mat, lot_qty, received in lots:
        _, _, unit, _, _, lot_size = materials[mat]
        qty = round_up_to_lot(max(lot_qty, ORDER_COVER_WEEKS * weekly_use[mat]), lot_size, unit)
        rows.append(received_row(mat, qty, received))

    # 2. One earlier order per steady/wear material, fully used up by now
    for i, (mat, m) in enumerate(materials.items()):
        if m[1] == "Custom":
            continue
        _, _, unit, _, _, lot_size = m
        qty = round_up_to_lot(ORDER_COVER_WEEKS * weekly_use[mat], lot_size, unit)
        received = (date(2026, 8, 17) + timedelta(weeks=i % 4)).isoformat()
        po_type = "EXPEDITE" if mat == "FC-010" else "REGULAR"   # one rushed order in history
        rows.append(received_row(mat, qty, received, po_type))

    # 3. Open orders on SIM_START: a pipeline covering each material's lead time.
    #    One order every 3 weeks, from the first due date up to SIM_START + lead time,
    #    as a real fab would have on the way. Test cases keep their late first due date.
    for i, (mat, m) in enumerate(materials.items()):
        if m[1] == "Custom" or mat in NO_OPEN_ORDER:
            continue
        _, _, unit, sup, lead, lot_size = m
        regular_qty = round_up_to_lot(ORDER_COVER_WEEKS * weekly_use[mat], lot_size, unit)
        last_due = SIM_START + timedelta(days=lead)
        if mat in OPEN_OVERRIDES:
            due_s, first_qty, _ = OPEN_OVERRIDES[mat]
            due = date.fromisoformat(due_s)
        else:
            due = SIM_START + timedelta(weeks=1 + i % 3)
            first_qty = regular_qty
        due = min(due, last_due)
        qty = first_qty
        while due <= last_due:
            order = due - timedelta(days=lead)
            rows.append([mat, sup, qty, order.isoformat(), due.isoformat(), None, "REGULAR", "OPEN"])
            due += timedelta(weeks=PIPELINE_SPACING_WEEKS)
            qty = regular_qty

    # 4. Custom-item orders
    for mat, qty, order_s, po_type, status in CUSTOM_ORDERS:
        _, _, _, sup, lead, _ = materials[mat]
        order = date.fromisoformat(order_s)
        due = order + timedelta(days=lead)
        received = due.isoformat() if status == "RECEIVED" else None
        rows.append([mat, sup, qty, order.isoformat(), due.isoformat(), received, po_type, status])

    # Number the orders in the order they were placed
    rows.sort(key=lambda r: (r[3], r[0]))
    rows = [[f"PO-{45001 + i}"] + r for i, r in enumerate(rows)]

    # Check: every open order was placed before SIM_START
    for r in rows:
        if r[8] == "OPEN" and r[4] > SIM_START.isoformat():
            raise ValueError(f"{r[0]}: open order placed after SIM_START")

    conn.execute("DROP TABLE IF EXISTS purchase_orders;")
    conn.execute(CREATE_TABLE)
    conn.executemany("INSERT INTO purchase_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);", rows)
    conn.commit()

    with open(DATA_DIR / "purchase_orders.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["po_id", "material_id", "supplier_id", "order_qty", "order_date",
                         "due_date", "received_date", "po_type", "status"])
        for r in rows:
            d = DECIMALS[materials[r[1]][2]]
            writer.writerow([r[0], r[1], r[2], f"{r[3]:.{d}f}", r[4], r[5], r[6] or "", r[7], r[8]])

    received = [r for r in rows if r[8] == "RECEIVED"]
    late = [r for r in received if r[6] > r[5]]
    print(f"Orders created: {len(rows)} ({len(received)} received, {len(rows) - len(received)} open)")
    print(f"Late deliveries in history: {len(late)} of {len(received)} ({len(late) / len(received) * 100:.0f}%)")
    types = {}
    for r in rows:
        types[r[7]] = types.get(r[7], 0) + 1
    print("By type: " + ", ".join(f"{k} {v}" for k, v in sorted(types.items())))
    print("\nOpen orders on 2027-01-04, per material (test cases marked):")
    marks = {"FC-005": "<- 2-week gap test", "FC-010": "<- short gap test", "FC-008": "<- known March launch"}
    open_rows = [r for r in rows if r[8] == "OPEN"]
    for mat in sorted({r[1] for r in open_rows}):
        mine = [r for r in open_rows if r[1] == mat]
        print(f"  {mat}  {len(mine)} order{'s' if len(mine) > 1 else ''}, first due {min(r[5] for r in mine)}, "
              f"last due {max(r[5] for r in mine)}  {marks.get(mat, '')}")
    conn.close()
    print("\nSaved: data/purchase_orders.csv")


if __name__ == "__main__":
    main()
