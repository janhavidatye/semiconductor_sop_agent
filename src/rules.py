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

Rule 2: safety stock targets
  Safety stock = a % of demand during the lead time (lead-time demand),
  so long-lead, risky items automatically get more buffer.
    lead-time demand = normal weekly use x lead time in weeks
    normal weekly use = average of the last 13 weeks of demand
  The % depends on the material's class and its supplier's risk tier
  (SAFETY_STOCK_PCT below). Critical TAIL items use the TOP_VOLUME row.
  CUSTOM items get no safety stock. Every other item gets at least 1 week of use.
  Pieces (EA) are rounded UP to whole numbers; litres to 1 decimal; kg to 3.

Rule 3: shelf-life cap (expiring materials only)
  Everything on the shelf after a delivery (safety stock + one typical order)
  must be usable before the newest batch expires.
    usable shelf life = shelf life - QC hold days (stock on hold cannot be used)
    cap (weeks of use) = usable shelf life in weeks x 80% - one typical order (3 weeks)
  If the Rule 2 target is above the cap, the cap wins. If that leaves less than
  the 1-week minimum, the cap still wins and a WARNING is raised for a planner.
  (Shelf life will also limit order sizes in Rule 5.)

Rule 4: supplier tier 30-day rule
  Effective tier = the HIGHEST tier the supplier has had in the last 30 days.
    - any move UP applies straight away
    - any move DOWN waits 30 days (the lower tier applies from day 30)
  Rule 2 uses the effective tier, not the latest tier.

Rule 5: shortage projection
  Projects USABLE stock week by week for 26 weeks, assuming NO new orders:
    - stock is tracked lot by lot; the lot that expires soonest is used first (FEFO)
    - ON_HOLD lots become usable when QC finishes
    - open orders become usable at due date + QC hold days (assumed on time)
    - lots are removed on their expiry date; what is left is expected SCRAP
    - expected use = the planner-adjusted (consensus) forecast from the latest
      forecast run; custom items count only lines at 70%+ confidence
  Within a week, use comes first, then lots that expired that week are removed.
  Two warnings, each with the FIRST week it happens:
    BELOW SAFETY STOCK  usable stock at week end < safety stock target
    STOCKOUT            not enough usable stock to cover that week's use
  Also reported: whether the stockout falls INSIDE the lead time (too late for a
  normal order), and a 4-week bucket summary for the pre-read.

Run to see the current results:
  python src/rules.py
"""

import math
import sqlite3
from datetime import date, timedelta

# ---------- Rule settings (placeholders; change here) ----------
LOOKBACK_WEEKS = 26           # weeks of demand history the rules look at
MIN_WEEKS_USED = 13           # used in fewer weeks than this -> CUSTOM
TOP_VOLUME_SPEND_SHARE = 0.80 # first 80% of spend -> TOP_VOLUME

NORMAL_USE_WEEKS = 13         # "normal weekly use" = average of the last 13 weeks
MIN_COVER_WEEKS = 1.0         # every non-custom item gets at least 1 week of use
SAFETY_STOCK_PCT = {          # % of lead-time demand, by class row and supplier risk tier
    ("TOP_VOLUME", "LOW"): 0.25, ("TOP_VOLUME", "MEDIUM"): 0.40, ("TOP_VOLUME", "HIGH"): 0.60,
    ("TAIL", "LOW"):       0.20, ("TAIL", "MEDIUM"):       0.35, ("TAIL", "HIGH"):       0.50,
}

TIER_HOLD_DAYS = 30           # a move down waits this many days
TIER_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}

PROJECTION_WEEKS = 26         # how far the shortage projection looks ahead
BUCKET_WEEKS = 4              # report the projection in 4-week buckets
CUSTOM_MIN_CONFIDENCE = 70    # custom forecast lines below this % are ignored

SHELF_LIFE_MARGIN = 0.80      # plan to use stock by 80% of its usable shelf life
TYPICAL_ORDER_WEEKS = 3.0     # one typical order = 3 weeks of use

CUSTOM, TOP_VOLUME, TAIL = "CUSTOM", "TOP_VOLUME", "TAIL"
DECIMALS = {"EA": 0, "L": 1, "KG": 3}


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


# ---------- Rule 2: safety stock targets ----------
def safety_stock_target(mat_class, critical, risk_tier, normal_weekly_use, lead_time_days, unit):
    """
    Returns {"target", "row", "pct", "lead_time_demand", "weeks_of_cover"} for one material.
    """
    if mat_class == CUSTOM:
        return {"target": 0, "row": CUSTOM, "pct": 0.0, "lead_time_demand": 0.0, "weeks_of_cover": 0.0}

    row = TOP_VOLUME if (mat_class == TOP_VOLUME or critical == "Y") else TAIL
    pct = SAFETY_STOCK_PCT[(row, risk_tier)]
    lead_time_demand = normal_weekly_use * lead_time_days / 7
    target = max(pct * lead_time_demand, MIN_COVER_WEEKS * normal_weekly_use)

    if unit == "EA":
        target = math.ceil(target - 1e-9)       # whole pieces, rounded up
    else:
        target = round(target, DECIMALS[unit])
    cover = target / normal_weekly_use if normal_weekly_use else 0.0
    return {"target": target, "row": row, "pct": pct,
            "lead_time_demand": lead_time_demand, "weeks_of_cover": cover}


# ---------- Rule 3: shelf-life cap ----------
def apply_shelf_life_cap(target, unit, normal_weekly_use, shelf_life_days, qc_hold_days):
    """
    Returns {"final", "cap", "cap_weeks", "capped", "warning"} for one material.
    Materials that do not expire (shelf_life_days is None) are never capped.
    """
    if not shelf_life_days:
        return {"final": target, "cap": None, "cap_weeks": None, "capped": False, "warning": False}

    usable_weeks = (shelf_life_days - (qc_hold_days or 0)) / 7
    cap_weeks = max(0.0, usable_weeks * SHELF_LIFE_MARGIN - TYPICAL_ORDER_WEEKS)
    cap = cap_weeks * normal_weekly_use
    if unit == "EA":
        cap = math.floor(cap + 1e-9)            # a maximum: round DOWN for whole pieces
    else:
        cap = math.floor(cap * 10 ** DECIMALS[unit] + 1e-9) / 10 ** DECIMALS[unit]

    if target <= cap:
        return {"final": target, "cap": cap, "cap_weeks": cap_weeks, "capped": False, "warning": False}
    warning = cap < MIN_COVER_WEEKS * normal_weekly_use
    return {"final": cap, "cap": cap, "cap_weeks": cap_weeks, "capped": True, "warning": warning}


# ---------- Rule 4: supplier tier 30-day rule ----------
def effective_tier(start_tier, changes, as_of):
    """
    start_tier: the supplier's tier before its first change
    changes:    [(change_date, old_tier, new_tier), ...] as date objects, any order
    as_of:      the date to evaluate (changes after it are ignored)
    Returns the highest tier the supplier held at any time in the last
    TIER_HOLD_DAYS days, up to and including as_of.
    """
    window_start = as_of - timedelta(days=TIER_HOLD_DAYS)
    past = sorted((c for c in changes if c[0] <= as_of), key=lambda c: c[0])

    # Build periods: (tier, start, end); end = None means "still current"
    periods, tier, start = [], start_tier, date.min
    for change_date, old, new in past:
        periods.append((tier, start, change_date))
        tier, start = new, change_date
    periods.append((tier, start, None))

    # A tier counts if its period was still running after window_start
    held = [t for t, _, end in periods if end is None or end > window_start]
    return max(held, key=lambda t: TIER_RANK[t])


def load_tier_changes(conn):
    """{supplier_id: [(change_date, old_tier, new_tier), ...]} from supplier_tier_history."""
    changes = {}
    for sup, d, old, new in conn.execute(
        "SELECT supplier_id, change_date, old_tier, new_tier FROM supplier_tier_history;"
    ):
        changes.setdefault(sup, []).append((date.fromisoformat(d), old, new))
    return changes


def load_start_tiers(conn):
    """Each supplier's tier on SIM_START (the suppliers table)."""
    return dict(conn.execute("SELECT supplier_id, risk_tier FROM suppliers;").fetchall())


# ---------- Rule 5: shortage projection ----------
def project_stock(lots, weekly_demand, weeks, safety_stock):
    """
    lots:          [{"qty", "usable_from": date, "expiry": date or None}, ...]
                   on-hand lots AND open orders (an open order is a future lot)
    weekly_demand: {week_start date: expected use}
    weeks:         [week_start date, ...] (Mondays), in order
    safety_stock:  the target from Rules 2-4
    Returns {"weekly", "first_below_ss", "first_stockout", "total_scrap", "buckets"}.
    """
    lots = [dict(l) for l in lots]                  # never change the caller's lots
    weekly, first_below, first_out, total_scrap = [], None, None, 0.0

    for week in weeks:
        week_end = week + timedelta(days=6)
        usable = [l for l in lots if l["usable_from"] <= week_end and l["qty"] > 0]
        start = sum(l["qty"] for l in usable)
        arrivals = sum(l["qty"] for l in usable if l["usable_from"] >= week)

        # Use stock, soonest expiry first (FEFO)
        need = weekly_demand.get(week, 0.0)
        for lot in sorted(usable, key=lambda l: l["expiry"] or date.max):
            take = min(lot["qty"], need)
            lot["qty"] -= take
            need -= take
        short = need if need > 1e-9 else 0.0

        # Remove what expired this week
        expired = 0.0
        for lot in lots:
            if lot["expiry"] and lot["expiry"] <= week_end and lot["qty"] > 0 and lot["usable_from"] <= week_end:
                expired += lot["qty"]
                lot["qty"] = 0.0
        total_scrap += expired

        end = sum(l["qty"] for l in lots if l["usable_from"] <= week_end)
        if short > 0 and first_out is None:
            first_out = week
        if end < safety_stock - 1e-9 and first_below is None:
            first_below = week
        weekly.append({"week": week, "start": start, "arrivals": arrivals,
                       "demand": weekly_demand.get(week, 0.0), "expired": expired,
                       "end": end, "short": short})

    buckets = []
    for b in range(0, len(weekly), BUCKET_WEEKS):
        chunk = weekly[b:b + BUCKET_WEEKS]
        buckets.append({"from": chunk[0]["week"], "to": chunk[-1]["week"],
                        "demand": sum(w["demand"] for w in chunk),
                        "arrivals": sum(w["arrivals"] for w in chunk),
                        "expired": sum(w["expired"] for w in chunk),
                        "end": chunk[-1]["end"],
                        "short": sum(w["short"] for w in chunk)})
    return {"weekly": weekly, "first_below_ss": first_below, "first_stockout": first_out,
            "total_scrap": total_scrap, "buckets": buckets}


def load_projection_inputs(conn, mat, info, as_of):
    """Lots (on hand + open orders) and expected weekly use for one material."""
    qc = timedelta(days=info["qc_hold_days"] or 0)
    shelf = info["shelf_life_days"]
    lots = []
    for qty, received, expiry, status in conn.execute(
        "SELECT qty_on_hand, received_date, expiry_date, status FROM inventory_lots "
        "WHERE material_id = ? AND status != 'EXPIRED';", (mat,)
    ):
        usable_from = date.fromisoformat(received) + qc if status == "ON_HOLD" else date.min
        lots.append({"qty": qty, "usable_from": usable_from,
                     "expiry": date.fromisoformat(expiry) if expiry else None})
    for qty, due in conn.execute(
        "SELECT order_qty, due_date FROM purchase_orders WHERE material_id = ? AND status = 'OPEN';", (mat,)
    ):
        due = date.fromisoformat(due)
        lots.append({"qty": qty, "usable_from": due + qc,
                     "expiry": due + timedelta(days=shelf) if shelf else None})

    run = conn.execute("SELECT MAX(forecast_date) FROM demand_forecast WHERE forecast_date <= ?;",
                       (as_of.isoformat(),)).fetchone()[0]
    demand = {}
    for week, consensus, confidence in conn.execute(
        "SELECT week_start_date, consensus_forecast, confidence_pct FROM demand_forecast "
        "WHERE forecast_date = ? AND material_id = ?;", (run, mat)
    ):
        if confidence is not None and confidence < CUSTOM_MIN_CONFIDENCE:
            continue
        demand[date.fromisoformat(week)] = consensus
    weeks = [as_of + timedelta(weeks=i) for i in range(PROJECTION_WEEKS)]
    return lots, demand, weeks


def load_normal_weekly_use(conn, as_of):
    """Average weekly use over the NORMAL_USE_WEEKS weeks before `as_of`."""
    start = (as_of - timedelta(weeks=NORMAL_USE_WEEKS)).isoformat()
    return dict(conn.execute(
        "SELECT material_id, AVG(qty_used) FROM demand_history "
        "WHERE week_start_date >= ? AND week_start_date < ? GROUP BY material_id;",
        (start, as_of.isoformat()),
    ).fetchall())


def load_material_info(conn):
    """Critical flag, lead time, unit, current safety stock and supplier risk tier per material."""
    rows = conn.execute(
        "SELECT m.material_id, m.critical, m.lead_time_days, m.unit_of_measure, m.supplier_id, "
        "m.current_safety_stock, s.risk_tier, m.shelf_life_days, m.qc_hold_days "
        "FROM materials m JOIN suppliers s USING (supplier_id);"
    ).fetchall()
    return {r[0]: {"critical": r[1], "lead_time_days": r[2], "unit": r[3], "supplier_id": r[4],
                   "current_safety_stock": r[5], "risk_tier": r[6],
                   "shelf_life_days": r[7], "qc_hold_days": r[8]} for r in rows}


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

    # Rule 2
    conn = sqlite3.connect(DB_PATH)
    info = load_material_info(conn)
    use = load_normal_weekly_use(conn, SIM_START)
    conn.close()
    print(f"\nSafety stock targets as of {SIM_START}:\n")
    print(f"  {'Material':<36} {'Risk':<7} {'Row':<10} {'%LTD':>5} {'New target':>12} {'Cover':>7} {'Current':>10}  Change")
    for mat in sorted(result):
        i = info[mat]
        ss = safety_stock_target(result[mat]["class"], i["critical"], i["risk_tier"],
                                 use[mat], i["lead_time_days"], i["unit"])
        cur = i["current_safety_stock"]
        change = "same" if abs(ss["target"] - cur) < 1e-9 else ("up" if ss["target"] > cur else "down")
        print(f"  {mat}  {names[mat]:<28} {i['risk_tier']:<7} {ss['row']:<10} "
              f"{ss['pct'] * 100:>4.0f}% {ss['target']:>9} {i['unit']:<2} {ss['weeks_of_cover']:>4.1f} wk "
              f"{cur:>10g}  {change}")

    # Rule 3
    print(f"\nShelf-life cap (expiring materials only):\n")
    print(f"  {'Material':<36} {'Shelf':>6} {'Rule 2 target':>14} {'Cap':>14}  Result")
    for mat in sorted(result):
        i = info[mat]
        if not i["shelf_life_days"]:
            continue
        ss = safety_stock_target(result[mat]["class"], i["critical"], i["risk_tier"],
                                 use[mat], i["lead_time_days"], i["unit"])
        cap = apply_shelf_life_cap(ss["target"], i["unit"], use[mat], i["shelf_life_days"], i["qc_hold_days"])
        outcome = "CAPPED" + (" + WARNING" if cap["warning"] else "") if cap["capped"] else "under cap"
        print(f"  {mat}  {names[mat]:<28} {i['shelf_life_days']:>4} d "
              f"{ss['weeks_of_cover']:>8.1f} weeks {cap['cap_weeks']:>8.1f} weeks  {outcome}")

    # Rule 4
    conn = sqlite3.connect(DB_PATH)
    changes = load_tier_changes(conn)
    start_tiers = load_start_tiers(conn)
    conn.close()
    months = [date(2027, m, 1) for m in range(1, 13)]
    print("\nEffective supplier tier on the 1st of each month in 2027 (Rule 4):\n")
    print("  Supplier  " + " ".join(d.strftime("%b") for d in months))
    for sup in sorted(changes):
        cells = [effective_tier(start_tiers[sup], changes[sup], d)[0] for d in months]
        print(f"  {sup}    " + "   ".join(cells))
    print("  (L = LOW, M = MEDIUM, H = HIGH; suppliers with no changes are not shown)")

    # Rule 5
    conn = sqlite3.connect(DB_PATH)
    print(f"\nShortage projection from {SIM_START}, next {PROJECTION_WEEKS} weeks, no new orders (Rule 5):\n")
    print(f"  {'Material':<36} {'Safety stock':>13} {'Below SS':>11} {'Stockout':>11}  {'Inside lead?':<12} {'Scrap':>8}")
    for mat in sorted(result):
        i = info[mat]
        ss = safety_stock_target(result[mat]["class"], i["critical"], i["risk_tier"],
                                 use[mat], i["lead_time_days"], i["unit"])["target"]
        lots, demand, weeks = load_projection_inputs(conn, mat, i, SIM_START)
        p = project_stock(lots, demand, weeks, ss)
        out = p["first_stockout"]
        inside = out is not None and out <= SIM_START + timedelta(days=i["lead_time_days"])
        d = DECIMALS[i["unit"]]
        print(f"  {mat}  {names[mat]:<28} {ss:>10} {i['unit']:<2} "
              f"{str(p['first_below_ss'] or '-'):>11} {str(out or '-'):>11}  "
              f"{'YES' if inside else '':<12} {p['total_scrap']:>8.{d}f}")
    conn.close()
    print("  (Inside lead = runs out before a normal order placed today could arrive)")
