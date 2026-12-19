"""
make_scenario.py

Creates the "real 2027": what ACTUALLY happens during the simulated year.
It is generated once, up front, so all three policies (your policy and the
two baselines) face exactly the same year.

Three tables:
  scenario_wafer_starts   actual wafer starts for each 2027 week
                          (plan +/- about 3%, with occasional downtime weeks)
  scenario_demand         actual use of each material, each 2027 week
                          (same method as demand history, incl. all 2027 fab events)
  scenario_supplier_delay how late each supplier is in each 2027 week
                          (0 = on time; otherwise 3-14 days late). The chance of
                          being late = 100% - on-time %, DOUBLED while the
                          supplier's effective tier is HIGH. Any order due that
                          week from that supplier is late by this many days.

The rules never see these tables in advance; the simulation reveals them
week by week. All numbers are PLACEHOLDERS.

Run after all the table scripts (make_all_data.py runs it last):
  python src/make_scenario.py
"""

import sqlite3
from datetime import date, timedelta

import numpy as np

from config import (ACTUAL_NOISE_PCT, DB_PATH, DOWNTIME_SHORTFALL_PCT, DOWNTIME_WEEK_CHANCE,
                    FUTURE_WEEKS, SEED, SIM_START)
from rules import effective_tier, load_start_tiers, load_tier_changes

STEADY_NOISE_PCT = 0.05        # same as demand history
LATE_DAYS = (3, 14)            # a late delivery is 3 to 14 days late
HIGH_TIER_LATE_FACTOR = 2.0    # chance of being late doubles while a supplier is HIGH
MAX_LATE_CHANCE = 0.90
DECIMALS = {"EA": 0, "L": 1, "KG": 3}

CREATE = [
    """CREATE TABLE scenario_wafer_starts (
        week_start_date     TEXT PRIMARY KEY,
        actual_wafer_starts INTEGER NOT NULL);""",
    """CREATE TABLE scenario_demand (
        week_start_date TEXT NOT NULL,
        material_id     TEXT NOT NULL REFERENCES materials (material_id),
        qty_used        REAL NOT NULL,
        PRIMARY KEY (week_start_date, material_id));""",
    """CREATE TABLE scenario_supplier_delay (
        supplier_id     TEXT NOT NULL REFERENCES suppliers (supplier_id),
        week_start_date TEXT NOT NULL,
        late_days       INTEGER NOT NULL,
        PRIMARY KEY (supplier_id, week_start_date));""",
]


def spread(start, end, total, unit):
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    weeks = [(s + timedelta(weeks=i)).isoformat() for i in range((e - s).days // 7 + 1)]
    n = len(weeks)
    if unit == "EA":
        base, rest = divmod(int(total), n)
        parts = [base + (1 if i < rest else 0) for i in range(n)]
    else:
        parts = [total / n] * n
    return dict(zip(weeks, parts))


def main():
    rng = np.random.default_rng(SEED + 20)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")
    for t in ("scenario_wafer_starts", "scenario_demand", "scenario_supplier_delay"):
        conn.execute(f"DROP TABLE IF EXISTS {t};")
    for sql in CREATE:
        conn.execute(sql)

    weeks = [SIM_START + timedelta(weeks=i) for i in range(FUTURE_WEEKS)]
    plan = dict(conn.execute("SELECT week_start_date, planned_wafer_starts FROM wafer_starts;").fetchall())

    # 1. Actual wafer starts
    actual = {}
    for w in weeks:
        a = plan[w.isoformat()] * (1 + rng.normal(0, ACTUAL_NOISE_PCT))
        if rng.random() < DOWNTIME_WEEK_CHANCE:
            a *= 1 - DOWNTIME_SHORTFALL_PCT
        actual[w.isoformat()] = int(round(a))
    conn.executemany("INSERT INTO scenario_wafer_starts VALUES (?, ?);", actual.items())

    # 2. Actual demand (same method as demand history)
    materials = conn.execute(
        "SELECT material_id, demand_type, unit_of_measure, usage_per_wafer FROM materials ORDER BY material_id;"
    ).fetchall()
    units = {m[0]: m[2] for m in materials}
    extra = {}
    for mat, start, end, qty in conn.execute(
        "SELECT material_id, start_week, end_week, extra_qty FROM fab_events "
        "WHERE event_type != 'RAMP' AND start_week >= ?;", (SIM_START.isoformat(),)
    ):
        for w, part in spread(start, end, qty, units[mat]).items():
            extra[(w, mat)] = extra.get((w, mat), 0) + part

    demand_rows = []
    for w in weeks:
        wi = w.isoformat()
        for mat, dtype, unit, usage in materials:
            if dtype == "Custom":
                q = 0.0
            else:
                base = actual[wi] * usage
                q = float(rng.poisson(base)) if dtype == "Wear" else max(0.0, base * (1 + rng.normal(0, STEADY_NOISE_PCT)))
            q = round(q + extra.get((wi, mat), 0), DECIMALS[unit])
            demand_rows.append((wi, mat, q))
    conn.executemany("INSERT INTO scenario_demand VALUES (?, ?, ?);", demand_rows)

    # 3. Supplier delays, decided in advance
    on_time = dict(conn.execute("SELECT supplier_id, on_time_delivery_pct FROM suppliers;").fetchall())
    start_tiers, changes = load_start_tiers(conn), load_tier_changes(conn)
    delay_rows = []
    for sup in sorted(on_time):
        for w in weeks:
            chance = 1 - on_time[sup] / 100
            if effective_tier(start_tiers[sup], changes.get(sup, []), w) == "HIGH":
                chance = min(MAX_LATE_CHANCE, chance * HIGH_TIER_LATE_FACTOR)
            late = int(rng.integers(LATE_DAYS[0], LATE_DAYS[1] + 1)) if rng.random() < chance else 0
            delay_rows.append((sup, w.isoformat(), late))
    conn.executemany("INSERT INTO scenario_supplier_delay VALUES (?, ?, ?);", delay_rows)
    conn.commit()

    late_weeks = sum(1 for r in delay_rows if r[2] > 0)
    print(f"Scenario weeks: {len(weeks)} ({weeks[0]} to {weeks[-1]})")
    print(f"Actual wafer starts: average {sum(actual.values()) / len(actual):,.0f} per week")
    print(f"Actual demand rows: {len(demand_rows)} ({len(materials)} materials x {len(weeks)} weeks)")
    print(f"Supplier-weeks with late deliveries: {late_weeks} of {len(delay_rows)} "
          f"({late_weeks / len(delay_rows) * 100:.0f}%)")
    high = [d for s, w, d in delay_rows
            if effective_tier(start_tiers[s], changes.get(s, []), date.fromisoformat(w)) == "HIGH"]
    high_late = sum(1 for d in high if d > 0)
    print(f"  while a supplier was HIGH risk: {high_late} of {len(high)} supplier-weeks late "
          f"({high_late / len(high) * 100:.0f}%)")
    conn.close()
    print("Saved to fab.db: scenario_wafer_starts, scenario_demand, scenario_supplier_delay")


if __name__ == "__main__":
    main()
