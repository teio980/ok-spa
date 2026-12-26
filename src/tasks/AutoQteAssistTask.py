"""Trigger task: answer a central disc QTE with a bounded F-key response."""
from __future__ import annotations

import logging

from src.combat_input import combat_input
from src.compat.ok_script.forced_release import force_release_input
from src.held_inputs import held_controls, mark_held, mark_released
from src.qte import (
    STATUS_FINISHED,
    STATUS_INTERRUPTED,
    STATUS_UNFINISHED,
    QteTracker,
    inspect,
    play_qte,
    pressed_user_keys,
)
from src.runtime_clock import active_monotonic
from src.task_icons import task_icon
from src.tasks.GameTriggerTask import GameTriggerTask
from src.tasks.foreground import ForegroundGuard
from src.tasks.fresh_frame import FreshFrameMixin

logger = logging.getLogger(__name__)

QTE_KEY = "f"


class AutoQteAssistTask(FreshFrameMixin, ForegroundGuard, GameTriggerTask):
    """Hold F for a central disc prompt and tap quickly when it flashes.

    The prompt is only engaged while the task owns combat input, the game is
    in the foreground, the user is not holding keyboard keys, and no other
    task context (training, hotel, a single-run task or an MCP job) is active.
    A prompt that stays unfinished for 12 seconds is abandoned until its disc
    has been gone for longer than 0.4 seconds.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("qte")
        self.name = "Auto Disc QTE"
        self.description = (
            "Only reacts to a central disc prompt showing an F keycap. Holds F "
            "for up to about 2.2 seconds, then taps quickly while the disc ring "
            "flashes yellow. Stops 0.4 seconds after the disc disappears, yields "
            "to player key presses and other tasks, and warns instead of "
            "retrying after 12 seconds without completing."
        )
        self.trigger_interval = 0.05
        self.decision_frame_timeout = 0.12
        self.default_config.update({"_enabled": False})
        self._tracker = QteTracker()
        self._qte_holding = False

    def _now(self):
        return active_monotonic(self)

    def _read_frame(self):
        return self.frame

    def _pressed_keys(self):
        return pressed_user_keys()

    def _context_blocked(self):
        """Whether another task context owns the executor right now."""
        executor = self.executor
        if executor is None:
            return False
        current = getattr(executor, "current_task", None)
        if current is not None and current is not self and getattr(current, "running", False):
            return True
        owner = getattr(executor, "exclusive_owner", None)
        if owner is not None and owner not in (self, current):
            return True
        if self._in_single_run_context():
            return True
        return False

    def _in_single_run_context(self):
        """Single-run training/hotel/bounty fights hold exclusive combat input."""
        return not combat_input.can_drive(self)

    def _still_allowed(self):
        """Guard callback used between frames while F may be held."""
        try:
            held = self._pressed_keys()
        except Exception:
            return "keyboard activity probe failed"
        if held:
            return "user keys held: " + ", ".join(held[:3])
        if not self._is_foreground():
            return "game not in foreground or task paused"
        executor = self.executor
        if executor is not None and getattr(executor, "paused", False):
            return "task paused"
        if self._context_blocked():
            return "another task is active"
        if self._qte_holding and ("key", QTE_KEY) not in held_controls(self):
            return "F hold was released by a pause or cleanup"
        return None

    def run(self):
        if self._context_blocked():
            return False
        if not self._is_foreground():
            return False
        frame = self._read_frame()
        if frame is None:
            # A failed capture is not evidence that the disc disappeared.
            return False
        now = self._now()
        hit = inspect(frame)
        if self._tracker.hold(hit, now):
            return False
        if hit is None:
            return False
        try:
            held = self._pressed_keys()
        except Exception as error:
            self.log_warning(
                f"QTE skipped: keyboard activity unavailable ({type(error).__name__}).",
                notify=False,
            )
            return False
        if held:
            self.log_debug("QTE skipped: player is pressing keys.")
            return False
        try:
            outcome = self._engage()
        except BaseException:
            try:
                self._release_f()
            except Exception:
                logger.exception("Could not release F after QTE failure")
            raise
        if outcome.status == STATUS_UNFINISHED:
            self._tracker.abandon(self._now())
            self.info_set("Disc QTE", "Unfinished")
            self.log_warning(
                "QTE prompt unfinished after 12 seconds; not pressing F again "
                "until the disc disappears.",
                notify=False,
            )
        elif outcome.status == STATUS_FINISHED:
            self.info_set("Disc QTE", "Done")
            self.log_info("QTE prompt finished.", notify=False)
        else:
            self.log_debug(f"QTE interrupted: {outcome.reason}")
        return outcome.status != STATUS_INTERRUPTED

    def _engage(self):
        with combat_input.prompt_response():
            return play_qte(
                self._read_frame,
                self._now,
                press=self._press_f,
                release=self._release_f,
                tap=self._tap_f,
                guard=self._still_allowed,
            )

    def _press_f(self):
        # Mark before pressing: a pause between the physical hold and the
        # ledger update would otherwise lose the release obligation.
        mark_held(self, "key", QTE_KEY)
        self._qte_holding = True
        self.send_key_down(QTE_KEY)

    def _tap_f(self, seconds):
        self.send_key(QTE_KEY, down_time=seconds, after_sleep=0)

    def _release_f(self):
        """Release F through the guarded API, with a release-only fallback.

        ``send_key_up`` checks the task's stop/focus gate before dispatching,
        and the foreground backend can also refuse without raising when the
        game is not clickable.  The project's release-only adapter bypasses
        that gate and is used when the guarded release cannot dispatch.
        """
        executor = self.executor
        interaction = getattr(executor, "interaction", None)
        clickable = getattr(interaction, "clickable", None)
        guarded_allowed = True
        if callable(clickable):
            try:
                guarded_allowed = bool(clickable())
            except Exception:
                guarded_allowed = False
        original_error = None
        if guarded_allowed:
            try:
                self.send_key_up(QTE_KEY, after_sleep=0)
            except Exception as error:
                original_error = error
            else:
                still_clickable = True
                if callable(clickable):
                    try:
                        still_clickable = bool(clickable())
                    except Exception:
                        still_clickable = False
                if still_clickable:
                    self._qte_holding = False
                    mark_released(self, "key", QTE_KEY)
                    return
        try:
            released = force_release_input(
                interaction, "key", QTE_KEY, owner=executor or self
            )
        except Exception as fallback_error:
            if original_error is not None:
                raise original_error from fallback_error
            raise
        if released:
            self._qte_holding = False
            mark_released(self, "key", QTE_KEY)
            return
        if original_error is not None:
            raise original_error
        raise RuntimeError("F-key release was not dispatched")
