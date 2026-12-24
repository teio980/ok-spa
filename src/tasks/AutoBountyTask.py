"""Standalone manual bounty investigation for the Simplified Chinese UI."""
from __future__ import annotations

from ok import Logger

from src.bounty.navigation import BountyNavigator, BountySession
from src.bounty.runner import BountyRunner
from src.bounty.vision import BountyVision
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask

logger = Logger.get_logger(__name__)


class AutoBountyTask(ForegroundGuard, MyBaseTask):
    """Manually start a foreground-only loop over the in-game bounty case file."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("battle")
        self.name = "Auto Bounty"
        self.description = (
            "Manual, foreground-only bounty assistant for the Simplified Chinese "
            "game UI. From a bounty case file with no held target, it tracks and "
            "clears accepted targets by teleporting, walking to the objective, "
            "fighting simplified combat or finding observation clues and finishing "
            "the dialogue, then picks another bounty from the board. It does not "
            "consume the daily training allowance or touch training settings. "
            "Keep the game visible and unobstructed; pause or stop the task to "
            "interrupt it safely."
        )
        self.default_config.update({
            "Max Bounties": 0,
            "Wait for Board Refresh": True,
            "Skip Bounties": "",
            "Combat Timeout (seconds)": 600,
        })
        self.config_description.update({
            "Max Bounties": (
                "How many bounties to complete in this run. 0 means keep going "
                "until the bounty board has no acceptable poster."
            ),
            "Wait for Board Refresh": (
                "When the bounty case file has no held target and the board is "
                "empty or only has skipped posters, wait for the board to refresh "
                "(up to 360 seconds) instead of ending the run."
            ),
            "Skip Bounties": (
                "Comma-, semicolon- or space-separated words in bounty names to "
                "skip when choosing a poster. Leave empty to accept any bounty."
            ),
            "Combat Timeout (seconds)": (
                "Maximum time for one simplified combat, from 10 to 900 seconds. "
                "When it expires the task stops fighting and releases attack keys."
            ),
        })
        self.last_result = None
        self.last_error = None

    def run(self):
        self.last_result = None
        self.last_error = None
        try:
            session = BountySession(self)
            navigator = BountyNavigator(session, BountyVision(self))
            runner = BountyRunner(navigator)
            result = runner.run()
            self.last_result = result
            self.log_info(
                f"Auto Bounty: {result.reason}; completed {len(result.completed)}."
            )
            for title in result.completed:
                self.log_info(f"Completed bounty: {title}")
        except Exception as error:
            self.last_error = str(error)
            if "停止" in str(error):
                self.log_info(f"Auto Bounty stopped: {error}")
            else:
                logger.warning("Auto Bounty failed: %s", error)
                self.log_error(f"Auto Bounty failed: {error}")


__all__ = ["AutoBountyTask"]
