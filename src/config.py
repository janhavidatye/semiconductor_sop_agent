"""
config.py

Shared settings for every data script, so all tables use the same
dates, random seed and paths.

All numbers here are PLACEHOLDERS until researched.
"""

from datetime import date
from pathlib import Path

# ---------- Paths ----------
PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_DIR / "data"
DB_PATH = DATA_DIR / "fab.db"

# ---------- Random seed ----------
# Same seed = same "random" data every run, so results can be repeated.
SEED = 42

# ---------- Timeline ----------
# The 12-month simulation starts on this Monday.
SIM_START = date(2027, 1, 4)
HISTORY_WEEKS = 78   # weeks of history before SIM_START (used to measure variability)
FUTURE_WEEKS = 52    # weeks simulated (12 months)

# ---------- Wafer starts (placeholders) ----------
BASE_WAFER_STARTS = 6000      # planned wafer starts per week before any ramp
PLAN_NOISE_PCT = 0.02         # small week-to-week change in the plan
ACTUAL_NOISE_PCT = 0.03       # actual vs plan difference in a normal week
DOWNTIME_WEEK_CHANCE = 0.05   # chance a week has a tool-downtime shortfall
DOWNTIME_SHORTFALL_PCT = 0.08 # how far actual falls below plan in a downtime week

# Production ramp: planned wafer starts go up from this week onward.
# The matching RAMP row will be added to the fab events table.
RAMP_START = date(2027, 6, 7)
RAMP_PCT = 0.15
