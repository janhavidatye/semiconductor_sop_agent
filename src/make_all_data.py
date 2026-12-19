"""
make_all_data.py

Rebuilds ALL 10 tables (plus the 2027 scenario) from scratch, in the right order, with one command:
  python src/make_all_data.py

Use it whenever you change a placeholder number (for example in config.py
or in the materials list), so every table stays consistent.

It deletes data/fab.db first, then runs each table script in turn.
If any script fails, it stops and shows which one.
"""

import subprocess
import sys
from pathlib import Path

from config import DB_PATH

SRC_DIR = Path(__file__).resolve().parent

# Order matters: each script needs the tables made before it.
SCRIPTS = [
    ("make_master_data.py",            "Tables 1-2: materials, suppliers"),
    ("make_supplier_tier_history.py",  "Table 3: supplier tier history"),
    ("make_wafer_starts.py",           "Table 4: wafer starts"),
    ("make_fab_events.py",             "Table 7: fab events"),
    ("make_demand_history.py",         "Table 5: demand history"),
    ("make_demand_forecast.py",        "Table 6: demand forecast"),
    ("make_inventory_lots.py",         "Table 8: inventory lots"),
    ("make_purchase_orders.py",        "Table 9: purchase orders"),
    ("make_recommendations_log.py",    "Table 10: recommendations log"),
    ("make_scenario.py",               "Scenario: what actually happens in 2027"),
]


def main():
    if DB_PATH.exists():
        DB_PATH.unlink()  # start from a clean database
        print(f"Deleted old database: {DB_PATH.name}")

    for i, (script, label) in enumerate(SCRIPTS, start=1):
        print(f"\n[{i}/{len(SCRIPTS)}] {label}  ({script})")
        result = subprocess.run([sys.executable, str(SRC_DIR / script)],
                                capture_output=True, text=True)
        if result.returncode != 0:
            print(result.stdout)
            print(result.stderr)
            print(f"STOPPED: {script} failed. Fix it, then run this again.")
            sys.exit(1)
        # Show only the first line of each script's output, to keep it short
        first_line = result.stdout.strip().splitlines()[0] if result.stdout.strip() else "(no output)"
        print(f"    OK - {first_line}")

    print("\nAll 10 tables and the 2027 scenario rebuilt successfully.")


if __name__ == "__main__":
    main()
