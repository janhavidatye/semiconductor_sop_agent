"""
Tests for Rule 5: shortage projection (src/rules.py).

Run from the project folder:
  python -m pytest tests -v
"""

import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from rules import project_stock  # noqa: E402

START = date(2027, 1, 4)                       # a Monday
WEEKS = [START + timedelta(weeks=i) for i in range(8)]


def lot(qty, usable_week=None, expiry_week=None):
    """A lot usable from the start (or from week N), expiring at the end of week M (or never)."""
    usable = date.min if usable_week is None else START + timedelta(weeks=usable_week)
    expiry = None if expiry_week is None else START + timedelta(weeks=expiry_week, days=6)
    return {"qty": qty, "usable_from": usable, "expiry": expiry}


def flat(qty):
    return {w: qty for w in WEEKS}


def test_below_safety_stock_comes_before_stockout():
    # 100 on hand, 30 a week, safety stock 20: ends 70, 40, 10 -> below SS in week 3; week 4 short
    p = project_stock([lot(100)], flat(30), WEEKS, safety_stock=20)
    assert p["first_below_ss"] == WEEKS[2]
    assert p["first_stockout"] == WEEKS[3]


def test_using_exactly_all_stock_is_not_a_stockout():
    p = project_stock([lot(60)], flat(30), WEEKS[:2], safety_stock=0)
    assert p["first_stockout"] is None
    assert p["weekly"][-1]["end"] == 0


def test_lot_that_expires_soonest_is_used_first():
    # Lot A expires end of week 2, lot B never: A must be used first, so nothing is scrapped
    p = project_stock([lot(50), lot(50, expiry_week=1)], flat(25), WEEKS[:4], safety_stock=0)
    assert p["total_scrap"] == 0


def test_leftover_stock_is_scrapped_on_expiry():
    # 100 expires at the end of week 2; only 2 x 30 = 60 is used -> 40 scrapped
    p = project_stock([lot(100, expiry_week=1)], flat(30), WEEKS[:4], safety_stock=0)
    assert p["total_scrap"] == 40
    assert p["first_stockout"] == WEEKS[2]


def test_on_hold_lot_is_not_usable_until_released():
    # 50 on the shelf but released only in week 2: week 1 is short
    p = project_stock([lot(50, usable_week=1)], flat(30), WEEKS[:2], safety_stock=0)
    assert p["first_stockout"] == WEEKS[0]
    assert p["weekly"][1]["arrivals"] == 50


def test_open_order_counts_from_when_it_becomes_usable():
    # 40 on hand, 30 a week, an order of 60 usable in week 2 -> no stockout
    p = project_stock([lot(40), lot(60, usable_week=1)], flat(30), WEEKS[:3], safety_stock=0)
    assert p["first_stockout"] is None


def test_four_week_buckets_add_up():
    p = project_stock([lot(1000)], flat(10), WEEKS, safety_stock=0)
    assert len(p["buckets"]) == 2
    assert p["buckets"][0]["demand"] == 40
    assert p["buckets"][1]["end"] == 1000 - 80


def test_caller_lots_are_not_changed():
    lots = [lot(100)]
    project_stock(lots, flat(30), WEEKS, safety_stock=0)
    assert lots[0]["qty"] == 100


# ---------- The project's own data ----------
DB = Path(__file__).resolve().parent.parent / "data" / "fab.db"


@pytest.mark.skipif(not DB.exists(), reason="run python src/make_all_data.py first")
def test_project_data_only_the_two_test_cases_run_out_inside_lead_time():
    from config import SIM_START
    from rules import (classify_materials, load_material_info, load_normal_weekly_use,
                       load_projection_inputs, load_unit_cost, load_weekly_use,
                       safety_stock_target)

    conn = sqlite3.connect(DB)
    classes = classify_materials(load_weekly_use(conn, SIM_START), load_unit_cost(conn))
    info = load_material_info(conn)
    use = load_normal_weekly_use(conn, SIM_START)

    inside, scrap = set(), {}
    for mat, i in info.items():
        ss = safety_stock_target(classes[mat]["class"], i["critical"], i["risk_tier"],
                                 use[mat], i["lead_time_days"], i["unit"])["target"]
        lots, demand, weeks = load_projection_inputs(conn, mat, i, SIM_START)
        p = project_stock(lots, demand, weeks, ss)
        out = p["first_stockout"]
        if out is not None and out <= SIM_START + timedelta(days=i["lead_time_days"]):
            inside.add(mat)
        scrap[mat] = p["total_scrap"]
    conn.close()

    assert inside == {"FC-005", "FC-010"}      # ArF photoresist, tantalum target
    assert scrap["FC-014"] > 0                 # ceria slurry partly expires
