"""
make_wafer_starts.py

Creates Table 4: wafer_starts
One row per week: planned wafer starts, and actual wafer starts for past weeks.

  - 78 weeks of history (plan + actual)
  - 52 future weeks (plan only; actual stays blank until the simulation reveals it)
  - a production ramp: plan goes up 15% from RAMP_START

Run:
  python src/make_wafer_starts.py
"""

import sqlite3
from datetime import timedelta

import numpy as np
import pandas as pd

from config import (
    ACTUAL_NOISE_PCT, BASE_WAFER_STARTS, DATA_DIR, DB_PATH, DOWNTIME_SHORTFALL_PCT,
    DOWNTIME_WEEK_CHANCE, FUTURE_WEEKS, HISTORY_WEEKS, PLAN_NOISE_PCT, RAMP_PCT,
    RAMP_START, SEED, SIM_START,
)

CREATE_TABLE = """
CREATE TABLE wafer_starts (
    week_start_date      TEXT PRIMARY KEY,  -- Monday, YYYY-MM-DD
    planned_wafer_starts INTEGER NOT NULL,
    actual_wafer_starts  INTEGER            -- NULL for future weeks
);
"""


def build_weeks():
    first_week = SIM_START - timedelta(weeks=HISTORY_WEEKS)
    total = HISTORY_WEEKS + FUTURE_WEEKS
    return [first_week + timedelta(weeks=i) for i in range(total)]


def main():
    rng = np.random.default_rng(SEED)
    weeks = build_weeks()

    rows = []
    for week in weeks:
        # Planned starts: base level, small weekly change, plus the ramp.
        plan = BASE_WAFER_STARTS * (1 + rng.normal(0, PLAN_NOISE_PCT))
        if week >= RAMP_START:
            plan *= 1 + RAMP_PCT
        plan = int(round(plan))

        # Actual starts: only for past weeks.
        if week < SIM_START:
            actual = plan * (1 + rng.normal(0, ACTUAL_NOISE_PCT))
            if rng.random() < DOWNTIME_WEEK_CHANCE:
                actual *= 1 - DOWNTIME_SHORTFALL_PCT   # tool downtime week
            actual = int(round(actual))
        else:
            actual = None

        rows.append((week.isoformat(), plan, actual))

    conn = sqlite3.connect(DB_PATH)
    conn.execute("DROP TABLE IF EXISTS wafer_starts;")
    conn.execute(CREATE_TABLE)
    conn.executemany("INSERT INTO wafer_starts VALUES (?, ?, ?);", rows)
    conn.commit()
    conn.close()

    df = pd.DataFrame(rows, columns=["week_start_date", "planned_wafer_starts", "actual_wafer_starts"])
    df["actual_wafer_starts"] = df["actual_wafer_starts"].astype("Int64")  # whole numbers, blanks allowed
    df.to_csv(DATA_DIR / "wafer_starts.csv", index=False)

    hist = df[df["actual_wafer_starts"].notna()]
    gap = (hist["actual_wafer_starts"] / hist["planned_wafer_starts"] - 1) * 100
    print(f"Weeks created: {len(df)} ({len(hist)} history, {len(df) - len(hist)} future)")
    print(f"First week: {df['week_start_date'].iloc[0]}   Last week: {df['week_start_date'].iloc[-1]}")
    print(f"History: actual vs plan, average {gap.mean():+.1f}%, worst week {gap.min():+.1f}%")
    print(f"Plan before ramp ~{int(df[df['week_start_date'] < RAMP_START.isoformat()]['planned_wafer_starts'].mean())}, "
          f"after ramp ~{int(df[df['week_start_date'] >= RAMP_START.isoformat()]['planned_wafer_starts'].mean())} per week")
    print("Saved: data/wafer_starts.csv")


if __name__ == "__main__":
    main()
