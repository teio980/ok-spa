"""Trigger task: assist with fast travel while the player browses the map."""
from __future__ import annotations

from src.click_timing import click_task_relative
from src.combat_input import combat_input
from src.map_travel import (
    REFERENCE_HEIGHT,
    REFERENCE_WIDTH,
    MapTravelTracker,
)
from src.runtime_clock import active_monotonic
from src.task_icons import task_icon
from src.tasks.GameTriggerTask import GameTriggerTask
from src.tasks.foreground import ForegroundGuard
from src.tasks.fresh_frame import FreshFrameMixin

class AutoMapTravelTask(FreshFrameMixin, ForegroundGuard, GameTriggerTask):
    """Click the opened place's travel button and its teleport confirmation.

    The task never opens the map or chooses a place by itself.  It only reacts
    while the player has a place-details panel on screen.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("travel")
        self.name = "Auto Map Fast Travel"
        self.description = (
            "When you open a place on the map, clicks 'Fast Travel', or follows "
            "'Go' with the confirmation for travelling to the nearest quest pin. "
            "It never opens the map, never handles other dialogs, and handles a "
            "place only once; a cancelled prompt is not retried."
        )
        self.trigger_interval = 0.05
        self.decision_frame_timeout = 0.15
        self.default_config.update({"_enabled": False})
        self._tracker = MapTravelTracker()

    def _now(self):
        return active_monotonic(self)

    def _read_frame(self):
        return self.frame

    def run(self):
        if not combat_input.can_drive(self):
            return False
        frame = self._read_frame()
        if frame is None:
            return False
        target = self._tracker.look(frame, self._now())
        if target is None:
            return False
        return self._click_target(target[0], target[1])

    def _click_target(self, name, point):
        guard = self._input_guard_check()
        if not guard.ok:
            self.log_debug(f"Map travel click skipped: {guard.code}")
            return False
        fresh = self._read_frame()
        if fresh is None or not self._tracker.still(fresh, name):
            return False
        try:
            sent = click_task_relative(
                self,
                point[0] / REFERENCE_WIDTH,
                point[1] / REFERENCE_HEIGHT,
                recheck=self._confirm_map_click,
            )
        except Exception as error:
            # The click was not confirmed as sent, so it does not count as an
            # attempt; the tracker retries on a later cycle if still due.
            self._last_click_error = f"{type(error).__name__}: {error}"
            self.log_warning(
                f"Map travel click failed ({type(error).__name__}); "
                "will retry only if the same target is still shown."
            )
            return False
        if not sent:
            return False
        self._tracker.clicked(self._now(), name)
        self.info_set("Map Travel", name)
        self.log_info(f"Map travel: clicked '{name}'.", notify=False)
        return True

    def _confirm_map_click(self):
        guard = self._input_guard_check()
        if not guard.ok:
            self.log_debug(f"Map travel click skipped: {guard.code}")
            return False
        return True
