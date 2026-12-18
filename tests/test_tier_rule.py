"""
Tests for Rule 4: supplier tier 30-day rule (src/rules.py).

Run from the project folder:
  python -m pytest tests -v
"""

import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from rules import effective_tier  # noqa: E402

D = date.fromisoformat


def test_no_changes_keeps_the_start_tier():
    assert effective_tier("MEDIUM", [], D("2027-06-01")) == "MEDIUM"


def test_move_up_applies_straight_away():
    changes = [(D("2027-02-15"), "LOW", "HIGH")]
    assert effective_tier("LOW", changes, D("2027-02-14")) == "LOW"
    assert effective_tier("LOW", changes, D("2027-02-15")) == "HIGH"


def test_move_up_to_medium_also_applies_straight_away():
    changes = [(D("2027-05-10"), "LOW", "MEDIUM")]
    assert effective_tier("LOW", changes, D("2027-05-10")) == "MEDIUM"


def test_move_down_waits_30_days_day_29_and_day_30():
    changes = [(D("2027-02-15"), "MEDIUM", "HIGH"), (D("2027-04-05"), "HIGH", "MEDIUM")]
    assert effective_tier("MEDIUM", changes, D("2027-04-05")) == "HIGH"   # day 0
    assert effective_tier("MEDIUM", changes, D("2027-05-04")) == "HIGH"   # day 29
    assert effective_tier("MEDIUM", changes, D("2027-05-05")) == "MEDIUM" # day 30


def test_up_again_during_the_30_days_stays_high():
    changes = [(D("2027-03-01"), "LOW", "HIGH"), (D("2027-03-10"), "HIGH", "LOW"),
               (D("2027-03-20"), "LOW", "HIGH")]
    assert effective_tier("LOW", changes, D("2027-04-30")) == "HIGH"


def test_two_steps_down_uses_the_highest_in_the_window():
    # HIGH -> MEDIUM on Mar 1, MEDIUM -> LOW on Mar 10
    changes = [(D("2027-03-01"), "HIGH", "MEDIUM"), (D("2027-03-10"), "MEDIUM", "LOW")]
    assert effective_tier("HIGH", changes, D("2027-03-20")) == "HIGH"    # HIGH ended 19 days ago
    assert effective_tier("HIGH", changes, D("2027-03-31")) == "MEDIUM"  # HIGH 30 days ago, MEDIUM 21
    assert effective_tier("HIGH", changes, D("2027-04-09")) == "LOW"     # MEDIUM ended 30 days ago


def test_changes_in_the_future_are_ignored():
    changes = [(D("2027-09-13"), "MEDIUM", "HIGH")]
    assert effective_tier("MEDIUM", changes, D("2027-09-12")) == "MEDIUM"


# ---------- The project's own data ----------
DB = Path(__file__).resolve().parent.parent / "data" / "fab.db"


@pytest.mark.skipif(not DB.exists(), reason="run python src/make_all_data.py first")
def test_project_data_tier_timeline():
    from rules import load_start_tiers, load_tier_changes

    conn = sqlite3.connect(DB)
    changes, start = load_tier_changes(conn), load_start_tiers(conn)
    conn.close()

    def tier(sup, d):
        return effective_tier(start[sup], changes.get(sup, []), D(d))

    assert tier("SUP-05", "2027-01-04") == "MEDIUM"
    assert tier("SUP-05", "2027-02-15") == "HIGH"    # earthquake alert
    assert tier("SUP-05", "2027-05-04") == "HIGH"    # still held after the Apr 5 all-clear
    assert tier("SUP-05", "2027-05-05") == "MEDIUM"  # day 30
    assert tier("SUP-02", "2027-09-21") == "HIGH"
    assert tier("SUP-02", "2027-09-22") == "LOW"
    assert tier("SUP-10", "2027-12-07") == "HIGH"
    assert tier("SUP-10", "2027-12-08") == "MEDIUM"
