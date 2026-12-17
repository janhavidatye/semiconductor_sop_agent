"""
make_recommendations_log.py

Creates Table 10: recommendations_log
This table starts EMPTY. It only gets its columns now; the simulation adds
one row per recommendation each month, and the look-back step fills in the
outcome later.

Outcomes (decided by code, not AI):
  WORKED      the shortage it targeted did not happen
  FAILED      the shortage happened anyway (the order was late or too small)
  NOT_NEEDED  stock never came close to safety stock, or the ordered material
              expired unused
  PENDING     too early to judge

Run (any time after make_master_data.py):
  python src/make_recommendations_log.py
"""

import csv
import sqlite3

from config import DATA_DIR, DB_PATH

COLUMNS = ["rec_id", "cycle_date", "material_id", "rec_type", "rec_qty",
           "rule_applied", "problem_targeted", "outcome", "outcome_notes"]

CREATE_TABLE = """
CREATE TABLE recommendations_log (
    rec_id           TEXT PRIMARY KEY,
    cycle_date       TEXT NOT NULL,   -- which monthly cycle made it
    material_id      TEXT NOT NULL REFERENCES materials (material_id),
    rec_type         TEXT NOT NULL CHECK (rec_type IN (
                         'SAFETY_STOCK_CHANGE', 'SPIKE_PO', 'EXPEDITE',
                         'ALTERNATE_SUPPLIER', 'CUSTOM_BUY', 'NO_ACTION')),
    rec_qty          REAL,            -- quantity or new target
    rule_applied     TEXT,            -- which rule triggered it
    problem_targeted TEXT,            -- what it was meant to prevent
    outcome          TEXT NOT NULL DEFAULT 'PENDING' CHECK (outcome IN (
                         'WORKED', 'FAILED', 'NOT_NEEDED', 'PENDING')),
    outcome_notes    TEXT             -- short reason, written by code
);
"""


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("DROP TABLE IF EXISTS recommendations_log;")
    conn.execute(CREATE_TABLE)
    conn.commit()
    n = conn.execute("SELECT COUNT(*) FROM recommendations_log;").fetchone()[0]
    cols = [row[1] for row in conn.execute("PRAGMA table_info(recommendations_log);")]
    conn.close()

    with open(DATA_DIR / "recommendations_log.csv", "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(COLUMNS)

    print(f"Table created: recommendations_log ({len(cols)} columns, {n} rows)")
    print("It stays empty until the simulation runs.")
    print("Saved: data/recommendations_log.csv (header only)")


if __name__ == "__main__":
    main()
