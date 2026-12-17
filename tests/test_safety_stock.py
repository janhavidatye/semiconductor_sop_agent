"""
Tests for Rule 2: safety stock targets (src/rules.py).

Run from the project folder:
  python -m pytest tests -v
"""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from rules import CUSTOM, TAIL, TOP_VOLUME, safety_stock_target  # noqa: E402


def test_custom_items_get_no_safety_stock():
    ss = safety_stock_target(CUSTOM, "Y", "HIGH", 10.0, 70, "EA")
    assert ss["target"] == 0


def test_top_volume_low_risk_is_25_percent_of_lead_time_demand():
    # 100 L a week, 70-day (10-week) lead time -> lead-time demand 1,000 L -> 25% = 250 L
    ss = safety_stock_target(TOP_VOLUME, "N", "LOW", 100.0, 70, "L")
    assert ss["target"] == 250.0


def test_higher_risk_gives_more_safety_stock():
    low = safety_stock_target(TAIL, "N", "LOW", 100.0, 70, "L")["target"]
    med = safety_stock_target(TAIL, "N", "MEDIUM", 100.0, 70, "L")["target"]
    high = safety_stock_target(TAIL, "N", "HIGH", 100.0, 70, "L")["target"]
    assert (low, med, high) == (200.0, 350.0, 500.0)


def test_critical_tail_item_uses_top_volume_row():
    ss = safety_stock_target(TAIL, "Y", "LOW", 100.0, 70, "L")
    assert ss["row"] == TOP_VOLUME
    assert ss["target"] == 250.0


def test_short_lead_time_gets_at_least_one_week():
    # 2-week lead time, TAIL LOW: 20% x 200 = 40 L, but the floor is 1 week = 100 L
    ss = safety_stock_target(TAIL, "N", "LOW", 100.0, 14, "L")
    assert ss["target"] == 100.0


def test_pieces_are_rounded_up():
    # 2.6 targets must become 3, never 2
    ss = safety_stock_target(TAIL, "N", "LOW", 1.3, 70, "EA")   # 20% x 13 = 2.6
    assert ss["target"] == 3


def test_longer_lead_time_gives_more_safety_stock():
    short = safety_stock_target(TAIL, "N", "LOW", 100.0, 42, "L")["target"]
    long = safety_stock_target(TAIL, "N", "LOW", 100.0, 98, "L")["target"]
    assert long > short


# ---------- The project's own data ----------
DB = Path(__file__).resolve().parent.parent / "data" / "fab.db"


@pytest.mark.skipif(not DB.exists(), reason="run python src/make_all_data.py first")
def test_project_data_as_of_sim_start():
    from config import SIM_START
    from rules import (classify_materials, load_material_info, load_normal_weekly_use,
                       load_unit_cost, load_weekly_use)

    conn = sqlite3.connect(DB)
    classes = classify_materials(load_weekly_use(conn, SIM_START), load_unit_cost(conn))
    info = load_material_info(conn)
    use = load_normal_weekly_use(conn, SIM_START)
    conn.close()

    def target(mat):
        i = info[mat]
        return safety_stock_target(classes[mat]["class"], i["critical"], i["risk_tier"],
                                   use[mat], i["lead_time_days"], i["unit"])["target"]

    assert target("FC-005") > info["FC-005"]["current_safety_stock"]   # ArF raised
    assert target("FC-015") < info["FC-015"]["current_safety_stock"]   # CMP pads cut
    assert target("FC-004") == 0 and target("FC-008") == 0             # custom items
