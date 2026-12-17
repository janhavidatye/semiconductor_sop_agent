"""
Tests for Rule 1: material classification (src/rules.py).

Run from the project folder:
  python -m pytest tests -v
"""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from rules import CUSTOM, TAIL, TOP_VOLUME, classify_materials  # noqa: E402


def weeks_used(n, qty=10.0, total=26):
    """A 26-week demand list with demand in n weeks and zero in the rest."""
    return [qty] * n + [0.0] * (total - n)


# ---------- Custom vs continuous (the 13-of-26 edge) ----------
def test_used_12_weeks_is_custom():
    result = classify_materials({"A": weeks_used(12)}, {"A": 1.0})
    assert result["A"]["class"] == CUSTOM


def test_used_exactly_13_weeks_is_continuous():
    result = classify_materials({"A": weeks_used(13)}, {"A": 1.0})
    assert result["A"]["class"] != CUSTOM


def test_lumpy_wear_item_is_not_custom():
    # Like the tantalum target: used in 16 of 26 weeks
    result = classify_materials({"TA": weeks_used(16, qty=1)}, {"TA": 25000.0})
    assert result["TA"]["class"] != CUSTOM


# ---------- Top-volume vs tail (the 80% edge) ----------
def test_item_that_crosses_80_percent_is_top_volume():
    # Spend shares 50%, 25%, 15%, 10%: running total before C is 75% (< 80%)
    use = {m: weeks_used(26) for m in "ABCD"}
    cost = {"A": 50.0, "B": 25.0, "C": 15.0, "D": 10.0}
    result = classify_materials(use, cost)
    assert result["A"]["class"] == TOP_VOLUME
    assert result["B"]["class"] == TOP_VOLUME
    assert result["C"]["class"] == TOP_VOLUME   # crosses 80%
    assert result["D"]["class"] == TAIL         # running total already 90%


def test_exactly_80_percent_before_means_tail():
    # Shares 80% and 20%: running total before B is exactly 80% -> TAIL
    use = {"A": weeks_used(26), "B": weeks_used(26)}
    result = classify_materials(use, {"A": 80.0, "B": 20.0})
    assert result["A"]["class"] == TOP_VOLUME
    assert result["B"]["class"] == TAIL


def test_custom_items_do_not_count_toward_spend():
    # A huge custom spend must not change the continuous items' shares.
    # Without the custom item: A 85%, B 15% -> A TOP_VOLUME, B TAIL.
    # If the custom spend were wrongly counted, A would drop far below 80%
    # and B would wrongly become TOP_VOLUME.
    use = {"MASK": weeks_used(2, qty=100), "A": weeks_used(26), "B": weeks_used(26)}
    cost = {"MASK": 1_000_000.0, "A": 85.0, "B": 15.0}
    result = classify_materials(use, cost)
    assert result["MASK"]["class"] == CUSTOM
    assert result["A"]["class"] == TOP_VOLUME
    assert result["B"]["class"] == TAIL


# ---------- The project's own data ----------
DB = Path(__file__).resolve().parent.parent / "data" / "fab.db"


@pytest.mark.skipif(not DB.exists(), reason="run python src/make_all_data.py first")
def test_project_data_as_of_sim_start():
    from config import SIM_START
    from rules import load_unit_cost, load_weekly_use

    conn = sqlite3.connect(DB)
    result = classify_materials(load_weekly_use(conn, SIM_START), load_unit_cost(conn))
    conn.close()

    top = {m for m, r in result.items() if r["class"] == TOP_VOLUME}
    custom = {m for m, r in result.items() if r["class"] == CUSTOM}
    assert top == {"FC-001", "FC-002", "FC-014"}      # prime, epi wafers, ceria slurry
    assert custom == {"FC-004", "FC-008"}             # SOI wafers, photomasks
    assert result["FC-010"]["class"] == TAIL          # tantalum target is not custom
