"""
Tests for Rule 6: order recommendations (src/rules.py).

Run from the project folder:
  python -m pytest tests -v
"""

import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from rules import project_stock, recommend_order  # noqa: E402

START = date(2027, 1, 4)
WEEKS = [START + timedelta(weeks=i) for i in range(26)]


def stock(qty, usable_week=None):
    usable = date.min if usable_week is None else START + timedelta(weeks=usable_week)
    return {"qty": qty, "usable_from": usable, "expiry": None}


def flat(qty):
    return {w: qty for w in WEEKS}


def recommend(lots, demand, ss, lead_days, lot_size=1, shelf=None, **flags):
    p = project_stock(lots, demand, WEEKS, ss)
    return p, recommend_order(p, ss, START, lead_days, 0, lot_size, "L", 10.0, shelf, **flags)


def test_never_below_safety_stock_means_no_order():
    _, r = recommend([stock(10_000)], flat(10), ss=50, lead_days=28)
    assert r["action"] == "NO_ORDER" and r["qty"] == 0


def test_order_by_before_next_cycle_means_order_now():
    # 200 on hand, 10 a week, SS 50: below SS in week 16; 14-week lead -> order-by in week 2
    _, r = recommend([stock(200)], flat(10), ss=50, lead_days=98)
    assert r["action"] == "ORDER_NOW"


def test_order_by_after_next_cycle_means_not_yet():
    # Same stock, 4-week lead -> order-by in week 12, well after the next cycle
    _, r = recommend([stock(200)], flat(10), ss=50, lead_days=28)
    assert r["action"] == "NOT_YET"


def test_order_by_already_passed_still_means_order_now():
    _, r = recommend([stock(30)], flat(10), ss=50, lead_days=98)
    assert r["action"] == "ORDER_NOW"
    assert r["order_by"] < START


def test_below_safety_stock_alone_is_not_urgent():
    # Below SS from the start, but stock lasts 20 weeks; a 4-week order arrives in time
    _, r = recommend([stock(200)], flat(10), ss=500, lead_days=28)
    assert r["action"] == "ORDER_NOW" and not r["urgent"]


def test_stockout_before_a_normal_order_can_arrive_is_urgent():
    # Runs out in week 3, lead time 8 weeks
    _, r = recommend([stock(25)], flat(10), ss=20, lead_days=56)
    assert r["urgent"]


def test_quantity_is_rounded_up_to_full_lots():
    _, r = recommend([stock(200)], flat(10), ss=50, lead_days=98, lot_size=40)
    assert r["qty"] % 40 == 0


def test_quantity_keeps_stock_above_safety_stock_from_arrival_to_next_cycle():
    # Order-up-to: the order arrives after the lead time (14 weeks) and must keep
    # stock at or above safety stock for the 4 weeks after it arrives.
    p, r = recommend([stock(200)], flat(10), ss=50, lead_days=98)
    arrival = START + timedelta(days=98)
    lots = [stock(200), {"qty": r["qty"], "usable_from": arrival, "expiry": None}]
    p2 = project_stock(lots, flat(10), WEEKS, 50)
    window = [w for w in p2["weekly"] if arrival <= w["week"] < arrival + timedelta(weeks=4)]
    assert window and all(w["end"] >= 50 for w in window)


def test_stock_running_out_before_arrival_is_still_made_up_after():
    # 30 on hand, 10 a week, 8-week lead: weeks 4-8 are short (lost), but after
    # arrival the order must still restore safety stock for 4 weeks
    p, r = recommend([stock(30)], flat(10), ss=50, lead_days=56)
    assert r["qty"] >= 50 + 4 * 10 - 10


def test_no_gap_after_arrival_means_not_yet():
    # Below SS only after the next cycle's order could arrive -> wait
    _, r = recommend([stock(300)], flat(10), ss=50, lead_days=28)
    assert r["action"] == "NOT_YET" and r["qty"] == 0


def test_shelf_life_caps_the_order_size():
    # 70-day shelf life: 10 weeks x 80% = 8 weeks - SS 5 weeks = 3 weeks x 10 = 30 L max
    _, r = recommend([stock(0)], flat(10), ss=50, lead_days=28, shelf=70)
    assert r["shelf_capped"] and r["qty"] == 30


def test_spike_label_from_event_or_tier_increase():
    _, regular = recommend([stock(200)], flat(10), ss=50, lead_days=98)
    _, event = recommend([stock(200)], flat(10), ss=50, lead_days=98, event_in_window=True)
    _, tier = recommend([stock(200)], flat(10), ss=50, lead_days=98, tier_went_up=True)
    assert (regular["order_type"], event["order_type"], tier["order_type"]) == ("REGULAR", "SPIKE", "SPIKE")


# ---------- The project's own data ----------
DB = Path(__file__).resolve().parent.parent / "data" / "fab.db"


@pytest.mark.skipif(not DB.exists(), reason="run python src/make_all_data.py first")
def test_project_data_recommendations_on_sim_start():
    from config import SIM_START
    from rules import (classify_materials, load_material_info, load_normal_weekly_use,
                       load_projection_inputs, load_spike_flags, load_start_tiers,
                       load_tier_changes, load_unit_cost, load_weekly_use, safety_stock_target)

    conn = sqlite3.connect(DB)
    classes = classify_materials(load_weekly_use(conn, SIM_START), load_unit_cost(conn))
    info = load_material_info(conn)
    use = load_normal_weekly_use(conn, SIM_START)
    tier_changes, start_tiers = load_tier_changes(conn), load_start_tiers(conn)

    actions, urgent = {}, set()
    for mat, i in info.items():
        ss = safety_stock_target(classes[mat]["class"], i["critical"], i["risk_tier"],
                                 use[mat], i["lead_time_days"], i["unit"])["target"]
        lots, demand, weeks = load_projection_inputs(conn, mat, i, SIM_START)
        p = project_stock(lots, demand, weeks, ss)
        ev, up = load_spike_flags(conn, mat, i["supplier_id"], i["demand_type"],
                                  p["first_below_ss"], SIM_START, start_tiers, tier_changes)
        r = recommend_order(p, ss, SIM_START, i["lead_time_days"], i["qc_hold_days"], i["lot_size"],
                            i["unit"], use[mat], i["shelf_life_days"], ev, up)
        actions[mat] = r["action"]
        if r["urgent"]:
            urgent.add(mat)
    conn.close()

    assert urgent == {"FC-005", "FC-010"}                     # ArF photoresist, tantalum target
    assert actions["FC-004"] == "NO_ORDER" and actions["FC-008"] == "NO_ORDER"
    assert actions["FC-001"] == "ORDER_NOW"                   # below the new, higher safety stock
    assert actions["FC-015"] == "NOT_YET"                     # CMP pads can wait
