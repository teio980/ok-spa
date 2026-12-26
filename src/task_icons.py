"""Artwork registry for the built-in ok-spa tasks.

The SVG files are monochrome line art.  The task page applies each task's
color treatment at paint time, so the same artwork works in light and dark
themes without a second copy.
"""

from __future__ import annotations

from pathlib import Path

TASK_ICON_DIR = Path(__file__).resolve().parents[1] / "icons" / "tasks"

# Logical artwork key -> task class name.  Keeping the map here makes it easy
# for tests to prove that every built-in task has a real, renderable file.
TASK_ICON_KEYS = {
    "AutoDailyTask": "daily",
    "AutoEstateTask": "estate",
    "AutoCardGameTask": "cardgame",
    "AutoCoffeeTask": "coffee",
    "AutoHotelTask": "hotel",
    "AutoLoginTask": "login",
    "AutoSkipStoryTask": "story",
    "AutoCollectCluesTask": "clues",
    "AutoBattleTask": "battle",
    "AutoRedeemCodeTask": "redeem",
    "AutoTrainingTask": "training",
    "DailyAssistanceTask": "assist",
    "TaskProfileTask": "profile",
    "AutoBountyTask": "bounty",
    "AutoMapTravelTask": "travel",
    "AutoQteAssistTask": "qte",
}


def task_icon(key: str) -> str:
    """Return the absolute SVG path for an artwork key."""

    if key not in TASK_ICON_KEYS.values():
        raise KeyError(f"unknown task icon: {key}")
    return str(TASK_ICON_DIR / f"{key}.svg")
