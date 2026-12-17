"""
make_fab_events.py

Creates Table 7: fab_events
One row per event per material affected. These events make demand jump.

Event types:
  RAMP         the fab raises output. Shown as ONE row with a blank material
               (= whole fab) and a blank extra_qty, because the extra demand
               already comes through higher wafer starts (Table 4).
  NEW_PRODUCT  a new chip design needs photomasks, SOI wafers or extra resist.
  MAINTENANCE  a big tool service uses up pads, targets or slurry in a burst.

extra_qty = TOTAL extra quantity for the event, spread evenly over its weeks
            (start_week to end_week, both included), in the material's own unit.

known_in_advance = Y  planned, already in the forecast
                   N  a surprise, not in the forecast

14 events: 5 in history (2025-2026) and 9 in the simulated year (2027).
All quantities are PLACEHOLDERS. All events are fictional.

Run after make_master_data.py and make_wafer_starts.py:
  python src/make_fab_events.py
"""

import sqlite3
from datetime import date

import pandas as pd

from config import DATA_DIR, DB_PATH, RAMP_START

# event_id, event_type, material_id, start_week, end_week, extra_qty, known_in_advance, announced_date
EVENTS = [
    # ---------------- History (2025-2026) ----------------
    ("EV-001", "NEW_PRODUCT", "FC-008", "2025-09-15", "2025-09-29",    5, "Y", "2025-05-05"),
    ("EV-001", "NEW_PRODUCT", "FC-004", "2025-09-15", "2025-09-29",  300, "Y", "2025-05-05"),
    ("EV-001", "NEW_PRODUCT", "FC-005", "2025-09-15", "2025-09-29",   15, "Y", "2025-05-05"),
    ("EV-002", "MAINTENANCE", "FC-015", "2025-11-10", "2025-11-17",   30, "N", "2025-11-03"),
    ("EV-002", "MAINTENANCE", "FC-016", "2025-11-10", "2025-11-17",   15, "N", "2025-11-03"),
    ("EV-003", "NEW_PRODUCT", "FC-008", "2026-03-09", "2026-03-23",    4, "Y", "2025-11-17"),
    ("EV-003", "NEW_PRODUCT", "FC-006", "2026-03-09", "2026-03-23",   20, "Y", "2025-11-17"),
    ("EV-004", "MAINTENANCE", "FC-009", "2026-06-15", "2026-06-22",    3, "N", "2026-06-08"),
    ("EV-004", "MAINTENANCE", "FC-010", "2026-06-15", "2026-06-22",    2, "N", "2026-06-08"),
    ("EV-005", "NEW_PRODUCT", "FC-004", "2026-10-05", "2026-10-19",  350, "Y", "2026-05-11"),
    ("EV-005", "NEW_PRODUCT", "FC-008", "2026-10-05", "2026-10-19",    5, "Y", "2026-05-11"),
    # ---------------- Simulated year (2027) ----------------
    ("EV-101", "MAINTENANCE", "FC-015", "2027-02-08", "2027-02-15",   30, "N", "2027-02-01"),
    ("EV-101", "MAINTENANCE", "FC-016", "2027-02-08", "2027-02-15",   15, "N", "2027-02-01"),
    ("EV-102", "NEW_PRODUCT", "FC-008", "2027-03-15", "2027-03-29",    6, "Y", "2026-12-14"),
    ("EV-102", "NEW_PRODUCT", "FC-005", "2027-03-15", "2027-03-29",   20, "Y", "2026-12-14"),
    ("EV-103", "MAINTENANCE", "FC-009", "2027-04-19", "2027-04-26",    4, "Y", "2027-01-18"),
    ("EV-103", "MAINTENANCE", "FC-010", "2027-04-19", "2027-04-26",    3, "Y", "2027-01-18"),
    ("EV-104", "RAMP",        None,     "2027-06-07", "2027-12-27", None, "Y", "2027-02-01"),
    ("EV-105", "NEW_PRODUCT", "FC-004", "2027-07-26", "2027-08-09",  400, "N", "2027-07-05"),
    ("EV-105", "NEW_PRODUCT", "FC-008", "2027-07-26", "2027-08-09",    4, "N", "2027-07-05"),
    ("EV-106", "MAINTENANCE", "FC-011", "2027-08-16", "2027-08-16",    3, "N", "2027-08-09"),
    ("EV-107", "NEW_PRODUCT", "FC-008", "2027-10-11", "2027-10-25",    5, "Y", "2027-06-14"),
    ("EV-107", "NEW_PRODUCT", "FC-006", "2027-10-11", "2027-10-25",   25, "Y", "2027-06-14"),
    ("EV-108", "MAINTENANCE", "FC-015", "2027-11-15", "2027-11-22",   35, "N", "2027-11-08"),
    ("EV-108", "MAINTENANCE", "FC-013", "2027-11-15", "2027-11-22", 3000, "N", "2027-11-08"),
    ("EV-109", "NEW_PRODUCT", "FC-004", "2027-12-06", "2027-12-20",  300, "Y", "2027-07-12"),
]

COLUMNS = ["event_id", "event_type", "material_id", "start_week", "end_week",
           "extra_qty", "known_in_advance", "announced_date"]

CREATE_TABLE = """
CREATE TABLE fab_events (
    event_id         TEXT NOT NULL,
    event_type       TEXT NOT NULL CHECK (event_type IN ('RAMP', 'NEW_PRODUCT', 'MAINTENANCE')),
    material_id      TEXT REFERENCES materials (material_id),  -- blank = whole fab (RAMP)
    start_week       TEXT NOT NULL,   -- Monday, YYYY-MM-DD
    end_week         TEXT NOT NULL,   -- Monday, YYYY-MM-DD (included)
    extra_qty        REAL,            -- total extra for the event; blank for RAMP
    known_in_advance TEXT NOT NULL CHECK (known_in_advance IN ('Y', 'N')),
    announced_date   TEXT NOT NULL,
    UNIQUE (event_id, material_id)
);
"""


def check_events(conn):
    """Stop with a clear message if any row breaks the table's rules."""
    materials = {m for (m,) in conn.execute("SELECT material_id FROM materials;")}
    for ev, etype, mat, start, end, qty, known, announced in EVENTS:
        s, e, a = date.fromisoformat(start), date.fromisoformat(end), date.fromisoformat(announced)
        if s.weekday() != 0 or e.weekday() != 0:
            raise ValueError(f"{ev}: start_week and end_week must be Mondays")
        if e < s:
            raise ValueError(f"{ev}: end_week is before start_week")
        if a > s:
            raise ValueError(f"{ev}: announced after the event starts")
        if etype == "RAMP":
            if mat is not None or qty is not None:
                raise ValueError(f"{ev}: RAMP rows must have a blank material and blank extra_qty")
            if s != RAMP_START:
                raise ValueError(f"{ev}: RAMP start must match RAMP_START in config.py")
        else:
            if mat not in materials:
                raise ValueError(f"{ev}: unknown material {mat}")
            if qty is None or qty <= 0:
                raise ValueError(f"{ev}: extra_qty must be a positive number")


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")
    check_events(conn)

    conn.execute("DROP TABLE IF EXISTS fab_events;")
    conn.execute(CREATE_TABLE)
    conn.executemany("INSERT INTO fab_events VALUES (?, ?, ?, ?, ?, ?, ?, ?);", EVENTS)
    conn.commit()
    conn.close()

    df = pd.DataFrame(EVENTS, columns=COLUMNS)
    df["extra_qty"] = df["extra_qty"].astype("Int64")  # whole numbers, blanks allowed
    df.to_csv(DATA_DIR / "fab_events.csv", index=False)

    events = df.drop_duplicates("event_id")
    history = events[events["start_week"] < "2027-01-04"]
    print(f"Events created: {len(events)} ({len(history)} history, {len(events) - len(history)} simulated year)")
    print(f"Rows created: {len(df)} (one per event per material)")
    print("By type:   " + ", ".join(f"{t} {n}" for t, n in events["event_type"].value_counts().sort_index().items()))
    print(f"Surprises: {int((events['known_in_advance'] == 'N').sum())} of {len(events)} events not known in advance")
    print("Saved: data/fab_events.csv")


if __name__ == "__main__":
    main()
