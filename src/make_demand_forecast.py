"""
make_demand_forecast.py

Creates Table 6: demand_forecast
One row per forecast run, per material, per future week.

Forecast runs: the first Monday of every month, Jan 2026 to Dec 2027
(12 history runs + 12 simulated-year runs = 24). Each run looks 26 weeks ahead,
or to the last week in the wafer starts table, whichever comes first.

stat_forecast (the formula)
  Steady / Wear  planned wafer starts x usage per wafer
  Custom         zero
  + fab events already announced on the forecast date
    (an event is invisible to the forecast until it is announced)
  The production ramp is only in the plan from its announcement date onward.

consensus_forecast (after planners adjust)
  Critical items   +10% padding ("just to be safe"), which usually HURTS accuracy
  Other items      a small random adjustment of about +/-5%
  Custom items     same as the stat forecast, plus 2 tentative lines (see below)

confidence_pct (custom items only, blank otherwise)
  90  for announced events
  60  for 2 tentative lines planners expect but are not sure about:
        - a possible photomask order that never happens
        - an early hint of the July 2027 SOI order (event EV-105)
  Both are below the 70% buying rule, so neither should be bought.

All numbers are PLACEHOLDERS.

Run after make_master_data.py, make_wafer_starts.py and make_fab_events.py:
  python src/make_demand_forecast.py
"""

import csv
import sqlite3
from datetime import date, timedelta

import numpy as np

from config import DATA_DIR, DB_PATH, RAMP_PCT, RAMP_START, SEED

HORIZON_WEEKS = 26
CRITICAL_PADDING = 0.10       # planners pad critical items by +10% (placeholder)
OTHER_ADJUST_PCT = 0.05       # small random planner change on other items
CONFIDENCE_ANNOUNCED = 90
CONFIDENCE_TENTATIVE = 60
DECIMALS = {"EA": 0, "L": 1, "KG": 3}

# Tentative custom-item lines planners add to the consensus forecast only.
# (material_id, first_week, last_week, total_qty, run dates that include it)
TENTATIVE = [
    ("FC-008", "2027-06-21", "2027-06-21", 3,
     ["2027-03-01", "2027-04-05", "2027-05-03"]),          # never happens
    ("FC-004", "2027-07-26", "2027-08-09", 400,
     ["2027-04-05", "2027-05-03", "2027-06-07"]),          # early hint of EV-105
]

CREATE_TABLE = """
CREATE TABLE demand_forecast (
    forecast_date      TEXT NOT NULL,   -- when the forecast was made (first Monday of the month)
    week_start_date    TEXT NOT NULL,   -- the future week being forecast
    material_id        TEXT NOT NULL REFERENCES materials (material_id),
    stat_forecast      REAL NOT NULL,
    consensus_forecast REAL NOT NULL,
    confidence_pct     REAL,            -- custom items only
    PRIMARY KEY (forecast_date, week_start_date, material_id)
);
"""


def first_mondays(first_year, last_year):
    days = []
    for year in range(first_year, last_year + 1):
        for month in range(1, 13):
            d = date(year, month, 1)
            days.append(d + timedelta(days=(7 - d.weekday()) % 7))
    return days


def spread(start, end, total, unit):
    """Spread a total evenly over Monday weeks; pieces stay whole numbers."""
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
    rng = np.random.default_rng(SEED + 6)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")

    materials = conn.execute(
        "SELECT material_id, demand_type, unit_of_measure, usage_per_wafer, critical "
        "FROM materials ORDER BY material_id;"
    ).fetchall()
    units = {m[0]: m[2] for m in materials}
    plan = dict(conn.execute("SELECT week_start_date, planned_wafer_starts FROM wafer_starts;").fetchall())
    all_weeks = sorted(plan)
    events = conn.execute(
        "SELECT material_id, start_week, end_week, extra_qty, announced_date "
        "FROM fab_events WHERE event_type != 'RAMP';"
    ).fetchall()
    ramp_announced = conn.execute(
        "SELECT announced_date FROM fab_events WHERE event_type = 'RAMP';"
    ).fetchone()[0]

    rows = []
    for run in first_mondays(2026, 2027):
        run_iso = run.isoformat()
        horizon = [w for w in all_weeks if w >= run_iso][:HORIZON_WEEKS]

        # Events this run can see (announced on or before the run date)
        known = {}
        for mat, start, end, qty, announced in events:
            if announced <= run_iso:
                for w, part in spread(start, end, qty, units[mat]).items():
                    known[(w, mat)] = known.get((w, mat), 0) + part

        # Tentative custom lines in this run
        tentative = {}
        for mat, start, end, qty, runs in TENTATIVE:
            if run_iso in runs:
                for w, part in spread(start, end, qty, units[mat]).items():
                    tentative[(w, mat)] = part

        # One planner adjustment per material per run
        adjust = {m[0]: (CRITICAL_PADDING if m[4] == "Y" else rng.uniform(-OTHER_ADJUST_PCT, OTHER_ADJUST_PCT))
                  for m in materials}

        for week in horizon:
            starts = plan[week]
            if week >= RAMP_START.isoformat() and run_iso < ramp_announced:
                starts = starts / (1 + RAMP_PCT)  # ramp not yet known to planners
            for mat, dtype, unit, usage, critical in materials:
                event_qty = known.get((week, mat), 0)
                if dtype == "Custom":
                    stat = event_qty
                    tent = tentative.get((week, mat), 0)
                    consensus = stat + tent
                    if stat > 0:
                        confidence = CONFIDENCE_ANNOUNCED
                    elif tent > 0:
                        confidence = CONFIDENCE_TENTATIVE
                    else:
                        confidence = None
                else:
                    stat = starts * usage + event_qty
                    consensus = stat * (1 + adjust[mat])
                    confidence = None
                d = DECIMALS[unit]
                rows.append((run_iso, week, mat, round(stat, d), round(consensus, d), confidence))

    conn.execute("DROP TABLE IF EXISTS demand_forecast;")
    conn.execute(CREATE_TABLE)
    conn.executemany("INSERT INTO demand_forecast VALUES (?, ?, ?, ?, ?, ?);", rows)
    conn.commit()

    with open(DATA_DIR / "demand_forecast.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["forecast_date", "week_start_date", "material_id",
                         "stat_forecast", "consensus_forecast", "confidence_pct"])
        for run_iso, week, mat, stat, cons, conf in rows:
            d = DECIMALS[units[mat]]
            writer.writerow([run_iso, week, mat, f"{stat:.{d}f}", f"{cons:.{d}f}",
                             "" if conf is None else int(conf)])

    runs = sorted({r[0] for r in rows})
    print(f"Forecast runs: {len(runs)} (first {runs[0]}, last {runs[-1]})")
    print(f"Rows created: {len(rows)}")
    n90 = conn.execute("SELECT COUNT(*) FROM demand_forecast WHERE confidence_pct = 90;").fetchone()[0]
    n60 = conn.execute("SELECT COUNT(*) FROM demand_forecast WHERE confidence_pct = 60;").fetchone()[0]
    print(f"Custom-item lines: {n90} at 90% (announced events), {n60} at 60% (tentative)")
    pad = conn.execute(
        "SELECT AVG(f.consensus_forecast / f.stat_forecast - 1) FROM demand_forecast f "
        "JOIN materials m USING (material_id) WHERE m.critical = 'Y' AND m.demand_type != 'Custom' "
        "AND f.stat_forecast > 0;"
    ).fetchone()[0]
    print(f"Average planner padding on critical items: {pad * 100:+.1f}%")
    conn.close()
    print("Saved: data/demand_forecast.csv")


if __name__ == "__main__":
    main()
