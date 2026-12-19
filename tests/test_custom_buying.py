"""
Tests for Rule 7: custom-item buying (src/rules.py).

Run from the project folder:
  python -m pytest tests -v
"""

import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from rules import recommend_custom  # noqa: E402

START = date(2027, 1, 4)
WEEKS = [START + timedelta(weeks=i) for i in range(26)]


def wk(n):
    return START + timedelta(weeks=n)


def open_order(qty, week):
    return {"qty": qty, "usable_from": wk(week), "expiry": None}


def custom(lots, confirmed, tentative=None, lead_days=42, lot_size=1):
    return recommend_custom(lots, confirmed, tentative or {}, WEEKS, START, lead_days, 0, lot_size, "EA")


def test_no_confirmed_demand_means_no_order():
    r = custom([], {})
    assert r["action"] == "NO_ORDER" and r["qty"] == 0


def test_confirmed_demand_covered_by_an_open_order_means_no_order():
    r = custom([open_order(6, 4)], {wk(10): 6})
    assert r["action"] == "NO_ORDER"


def test_uncovered_demand_is_bought_exactly_rounded_to_lots():
    # Need 110 SOI wafers in week 10; lots of 25 -> 125
    r = custom([], {wk(10): 110}, lead_days=63, lot_size=25)
    assert r["qty"] == 125
    assert r["need_date"] == wk(10)


def test_order_by_after_next_cycle_means_not_yet():
    # Needed in week 20, 6-week lead -> order-by in week 14
    r = custom([], {wk(20): 5})
    assert r["action"] == "NOT_YET" and not r["urgent"]


def test_needed_before_an_order_can_arrive_is_late_and_urgent():
    # Needed in week 3, 16-week lead time: a normal order cannot help
    r = custom([], {wk(3): 400}, lead_days=112, lot_size=25)
    assert r["action"] == "LATE" and r["urgent"]
    assert r["qty"] == 0 and r["late_qty"] == 400


def test_only_reachable_demand_is_bought():
    # 100 needed in week 3 (too late) and 50 in week 20 (reachable), 16-week lead
    r = custom([], {wk(3): 100, wk(20): 50}, lead_days=112, lot_size=25)
    assert r["late_qty"] == 100 and r["qty"] == 50 and r["urgent"]


def test_tentative_demand_is_watched_not_bought():
    r = custom([], {}, tentative={wk(12): 3})
    assert r["action"] == "NO_ORDER" and r["qty"] == 0
    assert r["watch"]["qty"] == 3
    assert r["watch"]["decide_by"] == wk(12) - timedelta(days=42)


def test_partly_covered_demand_buys_only_the_gap():
    r = custom([open_order(4, 2)], {wk(8): 6})
    assert r["qty"] == 2


# ---------- The project's own data ----------
DB = Path(__file__).resolve().parent.parent / "data" / "fab.db"


@pytest.mark.skipif(not DB.exists(), reason="run python src/make_all_data.py first")
def test_project_data_soi_surprise():
    from rules import load_material_info, load_projection_inputs, load_tentative_demand

    conn = sqlite3.connect(DB)
    info = load_material_info(conn)["FC-004"]

    def run(as_of):
        lots, confirmed, weeks = load_projection_inputs(conn, "FC-004", info, as_of)
        tentative = load_tentative_demand(conn, "FC-004", as_of)
        return recommend_custom(lots, confirmed, tentative, weeks, as_of, info["lead_time_days"],
                                info["qc_hold_days"], info["lot_size"], info["unit"])

    june = run(date(2027, 6, 7))      # only the 60% hint: watch, do not buy
    july = run(date(2027, 7, 5))      # confirmed at 90%, needed July 26: too late
    conn.close()

    assert june["action"] == "NO_ORDER" and june["watch"]["qty"] == 400
    assert july["action"] == "LATE" and july["urgent"] and july["late_qty"] == 400
