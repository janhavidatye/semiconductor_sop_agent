"""
make_demand_history.py

Creates Table 5: demand_history
One row per material per week, for the 78 history weeks only
(16 materials x 78 weeks = 1,248 rows). The simulation creates 2027's
actual demand week by week later.

How each week's quantity is built:
  Steady  actual wafer starts x usage per wafer, + about 5% random noise
  Wear    same base, drawn as a whole-number count (Poisson), so weeks of
          0, 1, 2 or 3 targets happen naturally, the way wear-out behaves
  Custom  zero, except in weeks with a fab event
  + any fab event extra that week (total extra spread evenly over its weeks)

Rounding by unit:
  EA (pieces)  whole numbers
  L  (litres)  1 decimal
  KG           3 decimals

Expired material is NOT counted here: that is scrap, not demand.
All numbers are PLACEHOLDERS.

Run after make_master_data.py, make_wafer_starts.py and make_fab_events.py:
  python src/make_demand_history.py
"""

import csv
import sqlite3
from datetime import date, timedelta

import numpy as np

from config import DATA_DIR, DB_PATH, SEED

STEADY_NOISE_PCT = 0.05   # random week-to-week noise for steady items (placeholder)
DECIMALS = {"EA": 0, "L": 1, "KG": 3}

CREATE_TABLE = """
CREATE TABLE demand_history (
    week_start_date TEXT NOT NULL,   -- Monday, YYYY-MM-DD
    material_id     TEXT NOT NULL REFERENCES materials (material_id),
    qty_used        REAL NOT NULL,   -- in the material's own unit
    PRIMARY KEY (week_start_date, material_id)
);
"""


def event_extra_by_week(conn, units):
    """Spread each event's total extra evenly over its weeks.
    Returns {(week, material_id): extra}. Pieces (EA) are split into whole
    numbers that still add up to the exact total."""
    extra = {}
    rows = conn.execute(
        "SELECT material_id, start_week, end_week, extra_qty FROM fab_events "
        "WHERE event_type != 'RAMP';"
    ).fetchall()
    for mat, start, end, total in rows:
        s, e = date.fromisoformat(start), date.fromisoformat(end)
        weeks = [(s + timedelta(weeks=i)).isoformat() for i in range((e - s).days // 7 + 1)]
        n = len(weeks)
        if units[mat] == "EA":
            base, rest = divmod(int(total), n)
            parts = [base + (1 if i < rest else 0) for i in range(n)]
        else:
            parts = [total / n] * n
        for week, part in zip(weeks, parts):
            extra[(week, mat)] = extra.get((week, mat), 0) + part
    return extra


def main():
    rng = np.random.default_rng(SEED + 5)  # own random stream, still repeatable

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")

    materials = conn.execute(
        "SELECT material_id, demand_type, unit_of_measure, usage_per_wafer "
        "FROM materials ORDER BY material_id;"
    ).fetchall()
    units = {m: u for m, _, u, _ in materials}
    weeks = conn.execute(
        "SELECT week_start_date, actual_wafer_starts FROM wafer_starts "
        "WHERE actual_wafer_starts IS NOT NULL ORDER BY week_start_date;"
    ).fetchall()
    extra = event_extra_by_week(conn, units)

    rows = []
    for week, actual in weeks:
        for mat, dtype, unit, usage in materials:
            if dtype == "Custom":
                qty = 0.0
            else:
                base = actual * usage
                if dtype == "Wear":
                    qty = float(rng.poisson(base))
                else:  # Steady
                    qty = max(0.0, base * (1 + rng.normal(0, STEADY_NOISE_PCT)))
            qty += extra.get((week, mat), 0)
            qty = round(qty, DECIMALS[unit])
            rows.append((week, mat, qty))

    conn.execute("DROP TABLE IF EXISTS demand_history;")
    conn.execute(CREATE_TABLE)
    conn.executemany("INSERT INTO demand_history VALUES (?, ?, ?);", rows)
    conn.commit()

    # CSV copy, with each quantity written in its unit's number format
    with open(DATA_DIR / "demand_history.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["week_start_date", "material_id", "qty_used"])
        for week, mat, qty in rows:
            writer.writerow([week, mat, f"{qty:.{DECIMALS[units[mat]]}f}"])

    print(f"Rows created: {len(rows)} ({len(materials)} materials x {len(weeks)} weeks)")
    print(f"Weeks: {weeks[0][0]} to {weeks[-1][0]}")
    print("\nAverage weekly use per material:")
    summary = conn.execute(
        "SELECT d.material_id, m.description, m.unit_of_measure, AVG(d.qty_used), "
        "SUM(CASE WHEN d.qty_used > 0 THEN 1 ELSE 0 END) "
        "FROM demand_history d JOIN materials m USING (material_id) "
        "GROUP BY d.material_id ORDER BY d.material_id;"
    ).fetchall()
    for mat, desc, unit, avg, used_weeks in summary:
        print(f"  {mat}  {desc:<28} {avg:>9.2f} {unit:<2}  (used in {used_weeks} of {len(weeks)} weeks)")
    conn.close()
    print("\nSaved: data/demand_history.csv")


if __name__ == "__main__":
    main()
