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

Rule 6: order recommendations (REGULAR and SPIKE orders)
  Uses the Rule 5 projection:
    need date     = first week projected stock drops below safety stock
    order-by date = need date - (lead time + QC hold days)
  Timing:
    ORDER_NOW  the order-by date is before the next monthly cycle (or already passed)
    NOT_YET    a later cycle can still order in time
    NO_ORDER   stock never drops below safety stock in the projection
  URGENT = a real STOCKOUT before a normal order placed today could arrive
           (being below safety stock alone is NOT urgent). Urgent items go to
           the Exception agent, which can consider expediting.
  Quantity (order-up-to, the standard periodic-review method):
           the order arrives after lead time + QC days. It must keep projected stock at
           or above safety stock from its arrival until the NEXT cycle's order can
           arrive (4 weeks later), counting any stock that runs out before then.
           Rounded UP to full lots, then capped by shelf life
           (usable shelf weeks x 80% - safety stock weeks).
           ORDER_NOW if that quantity is above zero, otherwise NOT_YET.
           (Changed Dec 2026: the first version sized orders from the need date,
           which left the weeks when the order actually arrives uncovered.)
  Type:     SPIKE if a fab event (incl. the ramp) falls in that window, or the
           supplier's effective tier went up in the last 30 days; else REGULAR.

Rule 7: custom-item buying (photomasks, SOI wafers; no safety stock)
  Buy only for CONFIRMED demand (forecast lines at 70%+ confidence):
    need date = first week a confirmed need is not covered by stock or open orders
    quantity  = uncovered confirmed demand in the next 26 weeks that a normal order
                placed today can still reach (arriving after lead time + QC),
                rounded UP to lots
    timing    = ORDER_NOW if that order must be placed before the next cycle, else NOT_YET
    LATE      = confirmed demand needed BEFORE an order placed today could arrive.
                It is not bought normally (it would arrive after the need and sit unused);
                it is flagged URGENT with its quantity (late_qty) for the Exception agent.
  Lines below 70% are NOT bought: they go on a WATCH list with a "decide by"
  date (the last day an order could still arrive in time).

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

CYCLE_WEEKS = 4               # monthly cycle: the next chance to order is 4 weeks away
ORDER_COVER_WEEKS = 4         # an order keeps stock above safety stock for 4 weeks after need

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


# ---------- Rule 6: order recommendations ----------
def recommend_order(projection, safety_stock, as_of, lead_time_days, qc_hold_days,
                    lot_size, unit, normal_weekly_use, shelf_life_days=None,
                    event_in_window=False, tier_went_up=False):
    """
    projection: the result of project_stock() for this material
    Returns {"action", "urgent", "order_type", "need_date", "order_by", "qty",
             "shelf_capped", "shelf_warning"}.
    """
    need = projection["first_below_ss"]
    if need is None:
        return {"action": "NO_ORDER", "urgent": False, "order_type": None, "need_date": None,
                "order_by": None, "qty": 0, "shelf_capped": False, "shelf_warning": False}

    total_lead = timedelta(days=lead_time_days + (qc_hold_days or 0))
    order_by = need - total_lead
    stockout = projection["first_stockout"]
    urgent = stockout is not None and stockout < as_of + total_lead

    # Quantity (order-up-to): cover from arrival until the next cycle's order can arrive
    arrival = as_of + total_lead
    window_end = arrival + timedelta(weeks=ORDER_COVER_WEEKS)
    cum_short, gap = 0.0, 0.0
    for w in projection["weekly"]:
        week_end = w["week"] + timedelta(days=6)
        if week_end < arrival:
            continue                         # weeks before arrival: this order cannot help
        if w["week"] >= window_end:
            break
        cum_short += w["short"]
        gap = max(gap, safety_stock - w["end"] + cum_short)
    if gap <= 1e-9:
        return {"action": "NOT_YET", "urgent": urgent, "order_type": None, "need_date": need,
                "order_by": order_by, "qty": 0, "shelf_capped": False, "shelf_warning": False}
    action = "ORDER_NOW"
    qty = math.ceil(gap / lot_size - 1e-9) * lot_size

    # Shelf-life cap on the order size
    shelf_capped = shelf_warning = False
    if shelf_life_days and normal_weekly_use:
        usable_weeks = (shelf_life_days - (qc_hold_days or 0)) / 7
        max_weeks = usable_weeks * SHELF_LIFE_MARGIN - safety_stock / normal_weekly_use
        max_qty = math.floor(max(0.0, max_weeks) * normal_weekly_use / lot_size + 1e-9) * lot_size
        if qty > max_qty:
            shelf_capped = True
            if max_qty < lot_size:
                qty, shelf_warning = lot_size, True     # at least one lot, but warn a planner
            else:
                qty = max_qty
    qty = round(qty, DECIMALS[unit])

    order_type = "SPIKE" if (event_in_window or tier_went_up) else "REGULAR"
    return {"action": action, "urgent": urgent, "order_type": order_type, "need_date": need,
            "order_by": order_by, "qty": qty, "shelf_capped": shelf_capped,
            "shelf_warning": shelf_warning}


# ---------- Rule 7: custom-item buying ----------
def recommend_custom(lots, confirmed_demand, tentative_demand, weeks, as_of,
                     lead_time_days, qc_hold_days, lot_size, unit):
    """
    confirmed_demand: {week: qty} at 70%+ confidence; tentative_demand: {week: qty} below 70%
    Returns {"action", "urgent", "need_date", "order_by", "qty", "late_qty", "watch"}.
    action: ORDER_NOW, NOT_YET, LATE (only unreachable demand) or NO_ORDER.
    watch = None, or {"first_week", "qty", "decide_by"} for tentative demand.
    """
    total_lead = timedelta(days=lead_time_days + (qc_hold_days or 0))
    p = project_stock(lots, confirmed_demand, weeks, safety_stock=0)
    need = p["first_stockout"]

    watch = None
    tentative = {w: q for w, q in tentative_demand.items() if q > 0 and w in set(weeks)}
    if tentative:
        first = min(tentative)
        watch = {"first_week": first, "qty": sum(tentative.values()), "decide_by": first - total_lead}

    if need is None:
        return {"action": "NO_ORDER", "urgent": False, "need_date": None, "order_by": None,
                "qty": 0, "late_qty": 0, "watch": watch}

    arrival = as_of + total_lead
    reachable = [w for w in p["weekly"] if w["short"] > 0 and w["week"] + timedelta(days=6) >= arrival]
    late_qty = sum(w["short"] for w in p["weekly"] if w["short"] > 0 and w["week"] + timedelta(days=6) < arrival)
    late_qty = round(late_qty, DECIMALS[unit])
    urgent = late_qty > 0

    if not reachable:
        return {"action": "LATE", "urgent": urgent, "need_date": need, "order_by": need - total_lead,
                "qty": 0, "late_qty": late_qty, "watch": watch}

    first_reachable = reachable[0]["week"]
    qty = math.ceil(sum(w["short"] for w in reachable) / lot_size - 1e-9) * lot_size
    qty = round(qty, DECIMALS[unit])
    order_by = first_reachable - total_lead
    action = "ORDER_NOW" if order_by < as_of + timedelta(weeks=CYCLE_WEEKS) else "NOT_YET"
    return {"action": action, "urgent": urgent, "need_date": need, "order_by": order_by,
            "qty": qty, "late_qty": late_qty, "watch": watch}


def load_tentative_demand(conn, mat, as_of):
    """Forecast lines below CUSTOM_MIN_CONFIDENCE from the latest run on or before `as_of`."""
    run = conn.execute("SELECT MAX(forecast_date) FROM demand_forecast WHERE forecast_date <= ?;",
                       (as_of.isoformat(),)).fetchone()[0]
    return {date.fromisoformat(w): q for w, q in conn.execute(
        "SELECT week_start_date, consensus_forecast FROM demand_forecast "
        "WHERE forecast_date = ? AND material_id = ? AND confidence_pct < ?;",
        (run, mat, CUSTOM_MIN_CONFIDENCE))}


def load_spike_flags(conn, mat, supplier_id, demand_type, need_date, as_of, start_tiers, tier_changes):
    """(event_in_window, tier_went_up) for one material, as seen on `as_of`."""
    if need_date is None:
        return False, False
    window_end = need_date + timedelta(weeks=ORDER_COVER_WEEKS)
    event = False
    for etype, m, start, end in conn.execute(
        "SELECT event_type, material_id, start_week, end_week FROM fab_events WHERE announced_date <= ?;",
        (as_of.isoformat(),),
    ):
        applies = (m == mat) or (etype == "RAMP" and m is None and demand_type != "Custom")
        if applies and date.fromisoformat(start) < window_end and date.fromisoformat(end) >= need_date:
            event = True
    changes = tier_changes.get(supplier_id, [])
    now = effective_tier(start_tiers[supplier_id], changes, as_of)
    before = effective_tier(start_tiers[supplier_id], changes, as_of - timedelta(days=TIER_HOLD_DAYS))
    return event, TIER_RANK[now] > TIER_RANK[before]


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
        "m.current_safety_stock, s.risk_tier, m.shelf_life_days, m.qc_hold_days, "
        "m.lot_size, m.demand_type "
        "FROM materials m JOIN suppliers s USING (supplier_id);"
    ).fetchall()
    return {r[0]: {"critical": r[1], "lead_time_days": r[2], "unit": r[3], "supplier_id": r[4],
                   "current_safety_stock": r[5], "risk_tier": r[6],
                   "shelf_life_days": r[7], "qc_hold_days": r[8],
                   "lot_size": r[9], "demand_type": r[10]} for r in rows}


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

    # Rule 6
    conn = sqlite3.connect(DB_PATH)
    tier_changes, start_tiers = load_tier_changes(conn), load_start_tiers(conn)
    print(f"\nOrder recommendations on {SIM_START} (Rule 6):\n")
    print(f"  {'Material':<36} {'Action':<10} {'Urgent':<7} {'Type':<8} {'Qty':>9}    {'Need date':<11} {'Order by':<11}")
    summary = {}
    for mat in sorted(result):
        i = info[mat]
        ss = safety_stock_target(result[mat]["class"], i["critical"], i["risk_tier"],
                                 use[mat], i["lead_time_days"], i["unit"])["target"]
        lots, demand, weeks = load_projection_inputs(conn, mat, i, SIM_START)
        p = project_stock(lots, demand, weeks, ss)
        event, tier_up = load_spike_flags(conn, mat, i["supplier_id"], i["demand_type"],
                                          p["first_below_ss"], SIM_START, start_tiers, tier_changes)
        r = recommend_order(p, ss, SIM_START, i["lead_time_days"], i["qc_hold_days"], i["lot_size"],
                            i["unit"], use[mat], i["shelf_life_days"], event, tier_up)
        summary[r["action"]] = summary.get(r["action"], 0) + 1
        if r["action"] == "NO_ORDER":
            print(f"  {mat}  {names[mat]:<28} NO_ORDER")
            continue
        note = " (shelf-life capped)" if r["shelf_capped"] else ""
        print(f"  {mat}  {names[mat]:<28} {r['action']:<10} {'YES' if r['urgent'] else '':<7} "
              f"{r['order_type'] or '-':<8} {r['qty']:>9} {i['unit']:<2} {str(r['need_date']):<11} "
              f"{str(r['order_by']):<11}{note}")
    conn.close()
    print("  " + ", ".join(f"{k} {v}" for k, v in sorted(summary.items())))
    print("  (Custom items are handled by Rule 7)")

    # Rule 7
    conn = sqlite3.connect(DB_PATH)
    print("\nCustom-item buying (Rule 7):")
    print("  Note: every date below uses the January stock and orders; the simulation")
    print("  will update them month by month.\n")
    checks = [("FC-008", SIM_START), ("FC-004", SIM_START), ("FC-004", date(2027, 6, 7)),
              ("FC-004", date(2027, 7, 5))]
    for mat, as_of in checks:
        i = info[mat]
        lots, confirmed, weeks = load_projection_inputs(conn, mat, i, as_of)
        tentative = load_tentative_demand(conn, mat, as_of)
        r = recommend_custom(lots, confirmed, tentative, weeks, as_of, i["lead_time_days"],
                             i["qc_hold_days"], i["lot_size"], i["unit"])
        line = f"  {as_of}  {mat}  {names[mat]:<24} {r['action']:<9}"
        if r["action"] in ("ORDER_NOW", "NOT_YET"):
            line += f" qty {r['qty']} {i['unit']}, needed {r['need_date']}, order by {r['order_by']}"
        if r["urgent"]:
            line += f"  URGENT: {r['late_qty']:g} {i['unit']} needed {r['need_date']}, too late for a normal order"
        print(line)
        if r["watch"]:
            w = r["watch"]
            passed = " (already passed)" if w["decide_by"] < as_of else ""
            print(f"  {'':<10}  WATCH: {w['qty']:g} {i['unit']} tentative from {w['first_week']}, "
                  f"decide by {w['decide_by']}{passed}")
    conn.close()
