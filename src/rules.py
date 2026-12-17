"""
rules.py

The rules engine: every planning decision is made here, by code.
Rules are added one at a time. Each rule has tests in tests/.

Rule 1: material classification
  Looks at the last 26 weeks of demand and sorts each material into:
    CUSTOM      used in fewer than 13 of the 26 weeks (ordered only for specific needs)
    TOP_VOLUME  continuous, and part of the first 80% of spend
    TAIL        continuous, the rest
  Spend = quantity used x unit cost (units like litres and wafers cannot be added,
  dollars can). A material is TOP_VOLUME if the running total of spend BEFORE it
  is still under 80%, so the material that crosses 80% is included.

Run to see the current classification:
  python src/rules.py
"""

import sqlite3
from datetime import date, timedelta

# ---------- Rule settings (placeholders; change here) ----------
LOOKBACK_WEEKS = 26           # weeks of demand history the rules look at
MIN_WEEKS_USED = 13           # used in fewer weeks than this -> CUSTOM
TOP_VOLUME_SPEND_SHARE = 0.80 # first 80% of spend -> TOP_VOLUME

CUSTOM, TOP_VOLUME, TAIL = "CUSTOM", "TOP_VOLUME", "TAIL"


# ---------- Rule 1: material classification ----------
def classify_materials(weekly_use, unit_cost):
    """
    weekly_use: {material_id: [qty week 1, ..., qty week 26]}
    unit_cost:  {material_id: cost per unit}
    Returns {material_id: {"class", "weeks_used", "spend", "spend_share", "cum_share_before"}}
    """
    results = {}
    continuous = []
    for mat, qtys in weekly_use.items():
        weeks_used = sum(1 for q in qtys if q > 0)
        spend = sum(qtys) * unit_cost[mat]
        results[mat] = {"weeks_used": weeks_used, "spend": spend}
        if weeks_used < MIN_WEEKS_USED:
            results[mat]["class"] = CUSTOM
        else:
            continuous.append(mat)

    total = sum(results[m]["spend"] for m in continuous)
    cum = 0.0
    for mat in sorted(continuous, key=lambda m: results[m]["spend"], reverse=True):
        share = results[mat]["spend"] / total if total else 0.0
        results[mat]["cum_share_before"] = cum
        results[mat]["spend_share"] = share
        results[mat]["class"] = TOP_VOLUME if cum < TOP_VOLUME_SPEND_SHARE else TAIL
        cum += share
    return results


def load_weekly_use(conn, as_of):
    """Demand for the LOOKBACK_WEEKS weeks before `as_of` (a date), from demand_history."""
    start = (as_of - timedelta(weeks=LOOKBACK_WEEKS)).isoformat()
    rows = conn.execute(
        "SELECT material_id, week_start_date, qty_used FROM demand_history "
        "WHERE week_start_date >= ? AND week_start_date < ? ORDER BY week_start_date;",
        (start, as_of.isoformat()),
    ).fetchall()
    weekly = {}
    for mat, _, qty in rows:
        weekly.setdefault(mat, []).append(qty)
    return weekly


def load_unit_cost(conn):
    return dict(conn.execute("SELECT material_id, unit_cost_usd FROM materials;").fetchall())


if __name__ == "__main__":
    from config import DB_PATH, SIM_START

    conn = sqlite3.connect(DB_PATH)
    names = dict(conn.execute("SELECT material_id, description FROM materials;").fetchall())
    result = classify_materials(load_weekly_use(conn, SIM_START), load_unit_cost(conn))
    conn.close()

    print(f"Material classification as of {SIM_START} (last {LOOKBACK_WEEKS} weeks):\n")
    order = {TOP_VOLUME: 0, TAIL: 1, CUSTOM: 2}
    for mat in sorted(result, key=lambda m: (order[result[m]["class"]], -result[m]["spend"])):
        r = result[mat]
        share = f"{r['spend_share'] * 100:5.1f}% of spend" if "spend_share" in r else "    (custom)    "
        print(f"  {mat}  {names[mat]:<28} {r['class']:<10}  used {r['weeks_used']:>2}/{LOOKBACK_WEEKS}  {share}")
    counts = {c: sum(1 for r in result.values() if r["class"] == c) for c in order}
    print(f"\nTOP_VOLUME {counts[TOP_VOLUME]}, TAIL {counts[TAIL]}, CUSTOM {counts[CUSTOM]}")
