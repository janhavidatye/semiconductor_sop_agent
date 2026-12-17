"""
make_supplier_tier_history.py

Creates Table 3: supplier_tier_history
One row each time a supplier's risk tier changes.

Run after make_master_data.py (it needs the suppliers table):
  python src/make_supplier_tier_history.py

The 9 changes below are written by hand on purpose, so each one tests a rule:
  - moves UP to HIGH  -> safety stock goes up straight away
  - moves DOWN        -> safety stock stays high for 30 days (the 30-day rule)
  - a MEDIUM step     -> tests the middle tier
All dates fall inside the simulated year (2027). All events are fictional.
"""

import csv
import sqlite3

from config import DATA_DIR, DB_PATH

# change_id, supplier_id, change_date, old_tier, new_tier, reason
TIER_CHANGES = [
    ("TC-001", "SUP-05", "2027-02-15", "MEDIUM", "HIGH",   "Earthquake alert near photoresist plant"),
    ("TC-002", "SUP-05", "2027-04-05", "HIGH",   "MEDIUM", "Plant inspection completed, output restored"),
    ("TC-003", "SUP-03", "2027-05-10", "LOW",    "MEDIUM", "Port strike in Busan"),
    ("TC-004", "SUP-03", "2027-06-14", "MEDIUM", "LOW",    "Port strike resolved"),
    ("TC-005", "SUP-02", "2027-07-19", "LOW",    "HIGH",   "Typhoon disrupts port operations in Taiwan"),
    ("TC-006", "SUP-02", "2027-08-23", "HIGH",   "LOW",    "Port operations back to normal"),
    ("TC-007", "SUP-10", "2027-09-13", "MEDIUM", "HIGH",   "Raw material shortage at precursor plant"),
    ("TC-008", "SUP-09", "2027-10-04", "LOW",    "MEDIUM", "On-time delivery fell below 85%"),
    ("TC-009", "SUP-10", "2027-11-08", "HIGH",   "MEDIUM", "Second production line qualified"),
]

COLUMNS = ["change_id", "supplier_id", "change_date", "old_tier", "new_tier", "reason"]

CREATE_TABLE = """
CREATE TABLE supplier_tier_history (
    change_id   TEXT PRIMARY KEY,
    supplier_id TEXT NOT NULL REFERENCES suppliers (supplier_id),
    change_date TEXT NOT NULL,   -- ISO date, YYYY-MM-DD
    old_tier    TEXT NOT NULL CHECK (old_tier IN ('LOW', 'MEDIUM', 'HIGH')),
    new_tier    TEXT NOT NULL CHECK (new_tier IN ('LOW', 'MEDIUM', 'HIGH')),
    reason      TEXT
);
"""


def check_chain(conn):
    """Each change must start from the supplier's tier at that moment.
    Starting tiers come from the suppliers table."""
    tiers = dict(conn.execute("SELECT supplier_id, risk_tier FROM suppliers;").fetchall())
    for change_id, sup, _, old, new, _ in sorted(TIER_CHANGES, key=lambda r: r[2]):
        if tiers[sup] != old:
            raise ValueError(f"{change_id}: {sup} is {tiers[sup]}, not {old}, on that date")
        tiers[sup] = new


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")
    check_chain(conn)

    conn.execute("DROP TABLE IF EXISTS supplier_tier_history;")
    conn.execute(CREATE_TABLE)
    conn.executemany("INSERT INTO supplier_tier_history VALUES (?, ?, ?, ?, ?, ?);", TIER_CHANGES)
    conn.commit()

    ups = sum(1 for r in TIER_CHANGES if (r[3], r[4]) in {("LOW", "MEDIUM"), ("LOW", "HIGH"), ("MEDIUM", "HIGH")})
    print(f"Tier changes created: {len(TIER_CHANGES)} ({ups} up, {len(TIER_CHANGES) - ups} down)")
    conn.close()

    with open(DATA_DIR / "supplier_tier_history.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(COLUMNS)
        writer.writerows(TIER_CHANGES)
    print("Saved: data/supplier_tier_history.csv")


if __name__ == "__main__":
    main()
