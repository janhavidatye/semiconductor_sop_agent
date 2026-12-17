"""
Tests for Rule 3: shelf-life cap (src/rules.py).

Run from the project folder:
  python -m pytest tests -v
"""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from rules import apply_shelf_life_cap  # noqa: E402


def test_material_that_does_not_expire_is_never_capped():
    r = apply_shelf_life_cap(5000.0, "L", 100.0, None, 3)
    assert r["final"] == 5000.0 and not r["capped"]


def test_target_under_the_cap_is_unchanged():
    # 175 usable days = 25 weeks x 80% = 20 - 3 = 17 weeks -> cap 1,700 L
    r = apply_shelf_life_cap(500.0, "L", 100.0, 180, 5)
    assert r["final"] == 500.0 and not r["capped"]
    assert r["cap"] == 1700.0


def test_target_over_the_cap_is_capped():
    # 70-day shelf life, no QC: 10 weeks x 80% = 8 - 3 = 5 weeks -> cap 500 L
    r = apply_shelf_life_cap(800.0, "L", 100.0, 70, 0)
    assert r["capped"] and r["final"] == 500.0
    assert not r["warning"]                     # 5 weeks is above the 1-week minimum


def test_cap_below_one_week_raises_a_warning():
    # 35-day shelf life, 7 QC days: 4 usable weeks x 80% = 3.2 - 3 = 0.2 weeks -> cap 20 L
    r = apply_shelf_life_cap(300.0, "L", 100.0, 35, 7)
    assert r["capped"] and r["warning"]
    assert r["final"] == 20.0


def test_qc_hold_days_shorten_the_usable_life():
    no_qc = apply_shelf_life_cap(10_000.0, "L", 100.0, 120, 0)["cap"]
    with_qc = apply_shelf_life_cap(10_000.0, "L", 100.0, 120, 14)["cap"]
    assert with_qc < no_qc


def test_pieces_cap_is_rounded_down():
    # cap = 5 weeks x 1.3 pieces = 6.5 -> 6 (a maximum is never rounded up)
    r = apply_shelf_life_cap(10, "EA", 1.3, 70, 0)
    assert r["final"] == 6


def test_cap_never_goes_negative():
    # Shelf life too short for even one typical order
    r = apply_shelf_life_cap(100.0, "L", 100.0, 14, 0)
    assert r["final"] == 0.0 and r["warning"]


# ---------- The project's own data ----------
DB = Path(__file__).resolve().parent.parent / "data" / "fab.db"


@pytest.mark.skipif(not DB.exists(), reason="run python src/make_all_data.py first")
def test_project_data_no_target_is_capped_today():
    from config import SIM_START
    from rules import (classify_materials, load_material_info, load_normal_weekly_use,
                       load_unit_cost, load_weekly_use, safety_stock_target)

    conn = sqlite3.connect(DB)
    classes = classify_materials(load_weekly_use(conn, SIM_START), load_unit_cost(conn))
    info = load_material_info(conn)
    use = load_normal_weekly_use(conn, SIM_START)
    conn.close()

    expiring = [m for m, i in info.items() if i["shelf_life_days"]]
    assert len(expiring) == 5
    for mat in expiring:
        i = info[mat]
        ss = safety_stock_target(classes[mat]["class"], i["critical"], i["risk_tier"],
                                 use[mat], i["lead_time_days"], i["unit"])
        r = apply_shelf_life_cap(ss["target"], i["unit"], use[mat], i["shelf_life_days"], i["qc_hold_days"])
        assert not r["capped"], f"{mat} unexpectedly capped"
