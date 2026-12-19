"""
simulate.py

Part 2 of the simulation: plays out 2027 week by week, three times, once per policy.
Every run faces exactly the same year (the scenario tables): same demand,
same fab events, same late deliveries. Only the safety stock policy changes.

  POLICY       your policy: Rules 1-7 (risk tiers, shelf-life cap, ...)
  FLAT_2W      Baseline A: 2 weeks of normal use for every material
  STATISTICAL  Baseline B: 1.65 x weekly demand variability x sqrt(lead time in weeks)

All three use the same ordering logic (Rules 5-7) and the same shelf-life cap.
Baselines ignore supplier risk. URGENT items are ordered normally (no expedite).

Each week:
  1. On the first Monday of a month: the monthly supply review runs the rules
     with what is known that day, and places the recommended orders
  2. Orders arrive (late if the supplier is late that week); QC holds start
  3. Actual demand is used, oldest-expiry stock first (FEFO); unmet demand is lost
  4. Lots that expired are thrown away (scrap)
  5. Everything is recorded

Output (in fab.db and as CSV in the output folder):
  sim_weekly   one row per policy, week and material
  sim_orders   every order placed during the simulation
  sim_reviews  every monthly decision per material (action, urgent, quantities)

Run after make_all_data.py:
  python src/simulate.py
"""

import csv
import math
import sqlite3
from datetime import date, timedelta
from statistics import pstdev

from config import DB_PATH, FUTURE_WEEKS, PROJECT_DIR, SIM_START
from rules import (CUSTOM, CUSTOM_MIN_CONFIDENCE, DECIMALS, LOOKBACK_WEEKS, NORMAL_USE_WEEKS,
                   PROJECTION_WEEKS, TIER_HOLD_DAYS, TIER_RANK, apply_shelf_life_cap,
                   classify_materials, effective_tier, load_material_info, load_spike_flags,
                   load_start_tiers, load_tier_changes, load_unit_cost, project_stock,
                   recommend_custom, recommend_order, safety_stock_target)

POLICIES = ["POLICY", "FLAT_2W", "STATISTICAL"]
FLAT_WEEKS = 2.0          # Baseline A
SERVICE_Z = 1.65          # Baseline B: about 95% service
OUTPUT_DIR = PROJECT_DIR / "output"


# ---------- Safety stock per policy ----------
def policy_safety_stock(policy, mat, cls, info, use, history, tier):
    i = info[mat]
    if cls == CUSTOM:
        return 0
    if policy == "POLICY":
        target = safety_stock_target(cls, i["critical"], tier, use, i["lead_time_days"], i["unit"])["target"]
    elif policy == "FLAT_2W":
        target = FLAT_WEEKS * use
    else:  # STATISTICAL
        recent = history[-NORMAL_USE_WEEKS:]
        target = SERVICE_Z * pstdev(recent) * math.sqrt(i["lead_time_days"] / 7)
    if i["unit"] == "EA":
        target = math.ceil(target - 1e-9)
    else:
        target = round(target, DECIMALS[i["unit"]])
    return apply_shelf_life_cap(target, i["unit"], use, i["shelf_life_days"], i["qc_hold_days"])["final"]


def forecast_for(conn, mat, as_of):
    """Consensus forecast from the latest run on or before as_of: (confirmed, tentative)."""
    run = conn.execute("SELECT MAX(forecast_date) FROM demand_forecast WHERE forecast_date <= ?;",
                       (as_of.isoformat(),)).fetchone()[0]
    confirmed, tentative = {}, {}
    for w, q, conf in conn.execute(
        "SELECT week_start_date, consensus_forecast, confidence_pct FROM demand_forecast "
        "WHERE forecast_date = ? AND material_id = ?;", (run, mat)
    ):
        (tentative if conf is not None and conf < CUSTOM_MIN_CONFIDENCE else confirmed)[date.fromisoformat(w)] = q
    return confirmed, tentative


# ---------- One full run ----------
def run_policy(conn, policy):
    info = load_material_info(conn)
    cost = load_unit_cost(conn)
    mats = sorted(info)
    start_tiers, tier_changes = load_start_tiers(conn), load_tier_changes(conn)
    delay = {(s, w): d for s, w, d in conn.execute(
        "SELECT supplier_id, week_start_date, late_days FROM scenario_supplier_delay;")}
    actual = {(w, m): q for w, m, q in conn.execute(
        "SELECT week_start_date, material_id, qty_used FROM scenario_demand;")}

    # Demand history each rule can see (grows week by week)
    history = {m: [] for m in mats}
    for w, m, q in conn.execute("SELECT week_start_date, material_id, qty_used FROM demand_history "
                                "ORDER BY week_start_date;"):
        history[m].append(q)

    # Starting stock (lots) and open orders
    lots = {m: [] for m in mats}
    for m, q, rec, exp, status in conn.execute(
        "SELECT material_id, qty_on_hand, received_date, expiry_date, status FROM inventory_lots;"
    ):
        if status == "EXPIRED":
            continue
        qc = timedelta(days=info[m]["qc_hold_days"] or 0)
        usable = date.fromisoformat(rec) + qc if status == "ON_HOLD" else date.min
        lots[m].append({"qty": q, "usable_from": usable, "expiry": date.fromisoformat(exp) if exp else None})
    orders = []
    for m, sup, q, due in conn.execute(
        "SELECT material_id, supplier_id, order_qty, due_date FROM purchase_orders WHERE status = 'OPEN';"
    ):
        orders.append({"mat": m, "supplier": sup, "qty": q, "due": date.fromisoformat(due), "arrived": False})

    weekly_rows, order_rows, review_rows = [], [], []
    ss_now = {m: 0 for m in mats}
    urgent_now = {m: False for m in mats}

    for k in range(FUTURE_WEEKS):
        week = SIM_START + timedelta(weeks=k)
        week_end = week + timedelta(days=6)
        ordered = {m: 0.0 for m in mats}

        # 1. Monthly supply review (first Monday of the month)
        if week.day <= 7:
            weekly_use = {m: history[m][-LOOKBACK_WEEKS:] for m in mats}
            classes = classify_materials(weekly_use, cost)
            for m in mats:
                i = info[m]
                use = sum(history[m][-NORMAL_USE_WEEKS:]) / NORMAL_USE_WEEKS
                tier = effective_tier(start_tiers[i["supplier_id"]], tier_changes.get(i["supplier_id"], []), week)
                cls = classes[m]["class"]
                ss = policy_safety_stock(policy, m, cls, info, use, history[m], tier)
                ss_now[m] = ss

                # What the planner sees: current lots + open orders (expected on time)
                qc = timedelta(days=i["qc_hold_days"] or 0)
                view = [dict(l) for l in lots[m] if l["qty"] > 0]
                for o in orders:
                    if o["mat"] == m and not o["arrived"]:
                        view.append({"qty": o["qty"], "usable_from": o["due"] + qc,
                                     "expiry": o["due"] + timedelta(days=i["shelf_life_days"])
                                     if i["shelf_life_days"] else None})
                confirmed, tentative = forecast_for(conn, m, week)
                weeks = [week + timedelta(weeks=n) for n in range(PROJECTION_WEEKS)]

                if cls == CUSTOM:
                    r = recommend_custom(view, confirmed, tentative, weeks, week, i["lead_time_days"],
                                         i["qc_hold_days"], i["lot_size"], i["unit"])
                    order_type = "CUSTOM"
                    late_qty = r["late_qty"]
                else:
                    p = project_stock(view, confirmed, weeks, ss)
                    ev, up = load_spike_flags(conn, m, i["supplier_id"], i["demand_type"],
                                              p["first_below_ss"], week, start_tiers, tier_changes)
                    r = recommend_order(p, ss, week, i["lead_time_days"], i["qc_hold_days"], i["lot_size"],
                                        i["unit"], use, i["shelf_life_days"], ev, up)
                    order_type = r["order_type"]
                    late_qty = 0
                urgent_now[m] = r["urgent"]
                review_rows.append((policy, week.isoformat(), m, cls, r["action"],
                                    "Y" if r["urgent"] else "N", order_type, r["qty"], late_qty, ss,
                                    str(r["need_date"]) if r["need_date"] else None))

                if r["action"] == "ORDER_NOW" and r["qty"] > 0:
                    due = week + timedelta(days=i["lead_time_days"])
                    orders.append({"mat": m, "supplier": i["supplier_id"], "qty": r["qty"], "due": due,
                                   "arrived": False})
                    ordered[m] = r["qty"]
                    order_rows.append((policy, week.isoformat(), m, r["qty"], due.isoformat(),
                                       order_type, "Y" if r["urgent"] else "N",
                                       str(r["need_date"]) if r["need_date"] else None))

        # 2. Arrivals (late if the supplier is late in the order's due week)
        arrivals = {m: 0.0 for m in mats}
        for o in orders:
            if o["arrived"]:
                continue
            due_monday = o["due"] - timedelta(days=o["due"].weekday())
            arrive = o["due"] + timedelta(days=delay.get((o["supplier"], due_monday.isoformat()), 0))
            if arrive <= week_end:
                i = info[o["mat"]]
                lots[o["mat"]].append({
                    "qty": o["qty"],
                    "usable_from": arrive + timedelta(days=i["qc_hold_days"] or 0),
                    "expiry": arrive + timedelta(days=i["shelf_life_days"]) if i["shelf_life_days"] else None,
                })
                o["arrived"] = True
                arrivals[o["mat"]] += o["qty"]

        # 3-5. Use stock (FEFO), throw away expired lots, record the week
        for m in mats:
            i = info[m]
            need = actual[(week.isoformat(), m)]
            demand = need
            usable = sorted([l for l in lots[m] if l["usable_from"] <= week_end and l["qty"] > 0],
                            key=lambda l: l["expiry"] or date.max)
            for lot in usable:
                take = min(lot["qty"], need)
                lot["qty"] -= take
                need -= take
            short = need if need > 1e-9 else 0.0
            scrap = 0.0
            for lot in lots[m]:
                if lot["expiry"] and lot["expiry"] <= week_end and lot["qty"] > 0:
                    scrap += lot["qty"]
                    lot["qty"] = 0.0
            lots[m] = [l for l in lots[m] if l["qty"] > 1e-9]
            end_usable = sum(l["qty"] for l in lots[m] if l["usable_from"] <= week_end)
            end_on_hand = sum(l["qty"] for l in lots[m])
            d = DECIMALS[i["unit"]] if i["unit"] != "EA" else 2
            weekly_rows.append((
                policy, week.isoformat(), m, round(demand, d), round(demand - short, d), round(short, d),
                round(end_usable, d), round(end_on_hand, d), round(scrap, d),
                round(end_on_hand * cost[m], 2), round(scrap * cost[m], 2),
                round(arrivals[m], d), round(ordered[m], d), ss_now[m], "Y" if urgent_now[m] else "N",
            ))
            history[m].append(demand)          # the rules can see this week from now on
    return weekly_rows, order_rows, review_rows


WEEKLY_COLUMNS = ["policy", "week_start_date", "material_id", "demand", "met", "short",
                  "end_usable", "end_on_hand", "scrap_qty", "inventory_value_usd", "scrap_value_usd",
                  "arrivals", "ordered", "safety_stock_target", "urgent"]
ORDER_COLUMNS = ["policy", "order_date", "material_id", "order_qty", "due_date", "order_type",
                 "urgent", "need_date"]
REVIEW_COLUMNS = ["policy", "cycle_date", "material_id", "material_class", "action", "urgent",
                  "order_type", "order_qty", "late_qty", "safety_stock_target", "need_date"]


def main():
    conn = sqlite3.connect(DB_PATH)
    all_weekly, all_orders, all_reviews = [], [], []
    for policy in POLICIES:
        w, o, r = run_policy(conn, policy)
        all_weekly += w
        all_orders += o
        all_reviews += r
        print(f"Ran {policy:<12} {len(w)} weekly rows, {len(o)} orders placed, {len(r)} monthly decisions")

    conn.execute("DROP TABLE IF EXISTS sim_weekly;")
    conn.execute(f"CREATE TABLE sim_weekly ({', '.join(WEEKLY_COLUMNS)});")
    conn.executemany(f"INSERT INTO sim_weekly VALUES ({', '.join('?' * len(WEEKLY_COLUMNS))});", all_weekly)
    conn.execute("DROP TABLE IF EXISTS sim_orders;")
    conn.execute(f"CREATE TABLE sim_orders ({', '.join(ORDER_COLUMNS)});")
    conn.executemany(f"INSERT INTO sim_orders VALUES ({', '.join('?' * len(ORDER_COLUMNS))});", all_orders)
    conn.execute("DROP TABLE IF EXISTS sim_reviews;")
    conn.execute(f"CREATE TABLE sim_reviews ({', '.join(REVIEW_COLUMNS)});")
    conn.executemany(f"INSERT INTO sim_reviews VALUES ({', '.join('?' * len(REVIEW_COLUMNS))});", all_reviews)
    conn.commit()

    OUTPUT_DIR.mkdir(exist_ok=True)
    for name, cols, rows in [("sim_weekly", WEEKLY_COLUMNS, all_weekly), ("sim_orders", ORDER_COLUMNS, all_orders),
                             ("sim_reviews", REVIEW_COLUMNS, all_reviews)]:
        with open(OUTPUT_DIR / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(cols)
            writer.writerows(rows)

    # Quick summary (Part 3 builds the full comparison)
    print(f"\n{'Policy':<12} {'Fill rate ($)':>13} {'Stockout weeks':>15} {'Avg inventory $':>16} "
          f"{'Scrap $':>10} {'Urgent':>7}")
    for policy in POLICIES:
        fill, out, inv, scrap = conn.execute(
            "SELECT SUM(w.met * m.unit_cost_usd) / SUM(w.demand * m.unit_cost_usd), "
            "SUM(CASE WHEN w.short > 0 THEN 1 ELSE 0 END), "
            "SUM(w.inventory_value_usd) / ?, SUM(w.scrap_value_usd) "
            "FROM sim_weekly w JOIN materials m USING (material_id) WHERE w.policy = ?;",
            (FUTURE_WEEKS, policy)).fetchone()
        urgent = conn.execute("SELECT COUNT(*) FROM sim_reviews WHERE policy = ? AND urgent = 'Y';",
                              (policy,)).fetchone()[0]
        print(f"{policy:<12} {fill * 100:>12.2f}% {out:>15} {inv:>16,.0f} {scrap:>10,.0f} {urgent:>7}")
    conn.close()
    print("(Urgent = monthly reviews that found a stockout coming before a normal order could arrive)")
    print("\nSaved: sim_weekly, sim_orders, sim_reviews (fab.db, and output/*.csv)")
    print("Reminder: all numbers are PLACEHOLDERS; these are not real results yet.")


if __name__ == "__main__":
    main()
