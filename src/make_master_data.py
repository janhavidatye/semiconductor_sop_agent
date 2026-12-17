"""
make_master_data.py

Creates the two master data tables for the S&OP project:
  1. suppliers  (11 fictional suppliers)
  2. materials  (16 semiconductor fab consumables)

Output:
  data/fab.db         SQLite database (tables: suppliers, materials)
  data/suppliers.csv  readable copy for GitHub
  data/materials.csv  readable copy for GitHub

IMPORTANT: every number in this file is a PLACEHOLDER, not researched.
Lead times, costs, lot sizes, shelf lives, usage per wafer and QC hold days
must be replaced with researched values before any results are reported.

Run from the project folder:
  python src/make_master_data.py
"""

import csv
import sqlite3
from pathlib import Path

# Paths are built from this file's location, so the script works
# no matter which folder you run it from.
PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_DIR / "data"
DB_PATH = DATA_DIR / "fab.db"


# ---------------------------------------------------------------------------
# 1. SUPPLIERS  (all names are fictional)
# Columns: supplier_id, supplier_name, country, risk_tier, risk_reason,
#          on_time_delivery_pct
# ---------------------------------------------------------------------------
SUPPLIERS = [
    ("SUP-01", "Hoshino Silicon KK",        "Japan",   "LOW",    "No active risk",                      96),
    ("SUP-02", "Taoyuan Epi Wafer Co.",     "Taiwan",  "LOW",    "No active risk",                      94),
    ("SUP-03", "Hanbit Materials Co.",      "Korea",   "LOW",    "No active risk",                      95),
    ("SUP-04", "Alpes Substrates SA",       "France",  "MEDIUM", "Single source for SOI wafers",        90),
    ("SUP-05", "Minato Resist Co.",         "Japan",   "MEDIUM", "Single source for photoresists",      93),
    ("SUP-06", "Bluebonnet Chemical Co.",   "USA",     "LOW",    "No active risk",                      97),
    ("SUP-07", "Hsinchu Mask Works",        "Taiwan",  "LOW",    "No active risk",                      92),
    ("SUP-08", "Mesa Target Metals Inc.",   "USA",     "LOW",    "No active risk",                      95),
    ("SUP-09", "Osaka Advanced Materials",  "Japan",   "LOW",    "No active risk",                      94),
    ("SUP-10", "Rhein Precursor GmbH",      "Germany", "MEDIUM", "Single source for hafnium precursor", 89),
    ("SUP-11", "Pinnacle Polishing Inc.",   "USA",     "LOW",    "No active risk",                      96),
]


# ---------------------------------------------------------------------------
# 2. MATERIALS  (placeholder numbers)
# Columns, in order:
#   material_id, description, material_group, demand_type, unit_of_measure,
#   supplier_id, lead_time_days, unit_cost_usd, lot_size, shelf_life_days,
#   critical, usage_per_wafer, current_safety_stock, qc_hold_days
#
# Notes:
#   - shelf_life_days = None means the material does not expire
#   - usage_per_wafer = None for custom items (demand comes from fab events)
#   - wear items: usage_per_wafer = 1 / wafers the item lasts
#     (e.g. a pad lasting 1,000 wafers = 0.001)
# ---------------------------------------------------------------------------
MATERIALS = [
    # --- Wafers ---
    ("FC-001", "300mm prime wafer",          "Wafers",      "Steady", "EA", "SUP-01",  84,     120.0,  25, None, "Y", 0.70,    3000, 2),
    ("FC-002", "300mm epitaxial wafer",      "Wafers",      "Steady", "EA", "SUP-02",  98,     250.0,  25, None, "Y", 0.30,    1000, 2),
    ("FC-003", "Test / monitor wafer",       "Wafers",      "Steady", "EA", "SUP-03",  42,      30.0,  25, None, "N", 0.05,     150, 0),
    ("FC-004", "SOI wafer (specialty)",      "Wafers",      "Custom", "EA", "SUP-04", 112,     500.0,  25, None, "N", None,       0, 2),
    # --- Lithography ---
    ("FC-005", "ArF photoresist",            "Lithography", "Steady", "L",  "SUP-05",  84,    1800.0,   4,  180, "Y", 0.002,     20, 5),
    ("FC-006", "KrF photoresist",            "Lithography", "Steady", "L",  "SUP-05",  56,     600.0,   4,  270, "Y", 0.003,     30, 5),
    ("FC-007", "Developer (TMAH)",           "Lithography", "Steady", "L",  "SUP-06",  14,       8.0, 200, None, "N", 0.15,    1500, 3),
    ("FC-008", "Photomask",                  "Lithography", "Custom", "EA", "SUP-07",  42,   80000.0,   1, None, "Y", None,       0, 3),
    # --- Deposition ---
    ("FC-009", "Copper sputtering target",   "Deposition",  "Wear",   "EA", "SUP-08",  49,   15000.0,   1, None, "Y", 0.0002,     4, 0),
    ("FC-010", "Tantalum sputtering target", "Deposition",  "Wear",   "EA", "SUP-09",  98,   25000.0,   1, None, "Y", 0.00015,    3, 0),
    ("FC-011", "Titanium sputtering target", "Deposition",  "Wear",   "EA", "SUP-08",  42,    8000.0,   1, None, "N", 0.0002,     2, 0),
    ("FC-012", "ALD precursor (hafnium)",    "Deposition",  "Steady", "KG", "SUP-10",  84,    3000.0,   1,  365, "Y", 0.0001,     5, 5),
    # --- CMP ---
    ("FC-013", "Copper CMP slurry",          "CMP",         "Steady", "L",  "SUP-06",  35,      25.0, 200,  180, "Y", 0.40,    4000, 3),
    ("FC-014", "Oxide (ceria) CMP slurry",   "CMP",         "Steady", "L",  "SUP-09",  49,      40.0, 200,  120, "N", 0.30,    3000, 3),
    ("FC-015", "CMP polishing pad",          "CMP",         "Wear",   "EA", "SUP-11",  42,     600.0,  10, None, "Y", 0.001,     30, 0),
    ("FC-016", "Pad conditioner disc",       "CMP",         "Wear",   "EA", "SUP-03",  21,     300.0,  10, None, "N", 0.0005,    10, 0),
]


# ---------------------------------------------------------------------------
# Table definitions (SQL)
# ---------------------------------------------------------------------------
CREATE_SUPPLIERS = """
CREATE TABLE suppliers (
    supplier_id          TEXT PRIMARY KEY,   -- SAP: LIFNR
    supplier_name        TEXT NOT NULL,      -- SAP: NAME1
    country              TEXT NOT NULL,      -- SAP: LAND1
    risk_tier            TEXT NOT NULL CHECK (risk_tier IN ('LOW', 'MEDIUM', 'HIGH')),
    risk_reason          TEXT,
    on_time_delivery_pct REAL
);
"""

CREATE_MATERIALS = """
CREATE TABLE materials (
    material_id          TEXT PRIMARY KEY,   -- SAP: MATNR
    description          TEXT NOT NULL,      -- SAP: MAKTX
    material_group       TEXT NOT NULL,      -- SAP: MATKL
    demand_type          TEXT NOT NULL CHECK (demand_type IN ('Steady', 'Wear', 'Custom')),
    unit_of_measure      TEXT NOT NULL,      -- SAP: MEINS
    supplier_id          TEXT NOT NULL REFERENCES suppliers (supplier_id),  -- SAP: LIFNR
    lead_time_days       INTEGER,            -- SAP: PLIFZ
    unit_cost_usd        REAL,               -- SAP: STPRS
    lot_size             INTEGER,            -- SAP: BSTRF
    shelf_life_days      INTEGER,            -- SAP: MHDHB (NULL = does not expire)
    critical             TEXT CHECK (critical IN ('Y', 'N')),
    usage_per_wafer      REAL,               -- NULL for custom items
    current_safety_stock REAL,               -- SAP: EISBE
    qc_hold_days         INTEGER
);
"""

SUPPLIER_COLUMNS = [
    "supplier_id", "supplier_name", "country", "risk_tier",
    "risk_reason", "on_time_delivery_pct",
]

MATERIAL_COLUMNS = [
    "material_id", "description", "material_group", "demand_type",
    "unit_of_measure", "supplier_id", "lead_time_days", "unit_cost_usd",
    "lot_size", "shelf_life_days", "critical", "usage_per_wafer",
    "current_safety_stock", "qc_hold_days",
]


def write_csv(path, columns, rows):
    """Save a table as a CSV file so it is readable on GitHub."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        for row in rows:
            writer.writerow(["" if value is None else value for value in row])


def main():
    DATA_DIR.mkdir(exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    # Links are switched off while the tables are rebuilt. Otherwise a rerun
    # fails, because other tables (e.g. supplier_tier_history) point at suppliers.
    conn.execute("PRAGMA foreign_keys = OFF;")
    cur = conn.cursor()

    # Start fresh each run, so rerunning the script never creates duplicates.
    cur.execute("DROP TABLE IF EXISTS materials;")
    cur.execute("DROP TABLE IF EXISTS suppliers;")

    cur.execute(CREATE_SUPPLIERS)
    cur.execute(CREATE_MATERIALS)
    conn.execute("PRAGMA foreign_keys = ON;")  # links checked again for the new rows

    cur.executemany("INSERT INTO suppliers VALUES (?, ?, ?, ?, ?, ?);", SUPPLIERS)
    cur.executemany(
        "INSERT INTO materials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
        MATERIALS,
    )
    conn.commit()

    # Quick checks, printed so you can see the result.
    n_sup = cur.execute("SELECT COUNT(*) FROM suppliers;").fetchone()[0]
    n_mat = cur.execute("SELECT COUNT(*) FROM materials;").fetchone()[0]
    print(f"Suppliers created: {n_sup}")
    print(f"Materials created: {n_mat}")

    print("\nMaterials per group:")
    for group, count in cur.execute(
        "SELECT material_group, COUNT(*) FROM materials GROUP BY material_group ORDER BY material_group;"
    ):
        print(f"  {group:<12} {count}")

    print("\nMaterials per demand type:")
    for dtype, count in cur.execute(
        "SELECT demand_type, COUNT(*) FROM materials GROUP BY demand_type ORDER BY demand_type;"
    ):
        print(f"  {dtype:<12} {count}")

    conn.close()

    write_csv(DATA_DIR / "suppliers.csv", SUPPLIER_COLUMNS, SUPPLIERS)
    write_csv(DATA_DIR / "materials.csv", MATERIAL_COLUMNS, MATERIALS)

    print(f"\nDatabase saved to: {DB_PATH}")
    print("CSV copies saved to: data/suppliers.csv, data/materials.csv")
    print("Reminder: all numbers are PLACEHOLDERS until researched.")


if __name__ == "__main__":
    main()
