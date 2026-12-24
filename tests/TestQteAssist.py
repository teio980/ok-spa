"""Offline tests for central-disc QTE recognition, response and trigger policy."""
from __future__ import annotations

import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.combat_input import combat_input
from src.held_inputs import held_controls, mark_held, mark_released
from src.qte import (
    HOLD_SECONDS,
    STATUS_FINISHED,
    STATUS_INTERRUPTED,
    STATUS_UNFINISHED,
    DiscHit,
    QteOutcome,
    QteTracker,
    inspect,
    play_qte,
    pressed_user_keys,
)
from src.tasks.AutoQteAssistTask import AutoQteAssistTask

ASSET = Path(__file__).resolve().parents[1] / "assets" / "navigation" / "templates" / (
    "sp_auto_training_interact_1920x1080_930_548.png"
)


def _keycap_gray():
    image = cv2.imdecode(np.fromfile(str(ASSET), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    return image[2:30, 1:29]


def disc_frame(
    width=1920,
    height=1080,
    center=None,
    fill=(64, 64, 64),
    edge=(190, 190, 190),
    keycap=True,
    edge_radius=82,
):
    """Build a synthetic BGR frame with a filled disc and optional F keycap."""
    scale = width / 1920.0
    frame = np.full((height, width, 3), 64, dtype=np.uint8)
    if center is None:
        center = (width // 2, height // 2)
    cx, cy = (int(round(value)) for value in center)
    radius = max(1, int(round(edge_radius * scale)))
    if fill != (64, 64, 64):
        cv2.circle(frame, (cx, cy), radius, fill, thickness=-1, lineType=cv2.LINE_AA)
    cv2.circle(frame, (cx, cy), radius, edge, thickness=max(1, int(round(2 * scale))), lineType=cv2.LINE_AA)
    if keycap:
        size = max(8, int(round(28 * scale)))
        cap = cv2.resize(_keycap_gray(), (size, size), interpolation=cv2.INTER_AREA)
        top = cy - size // 2
        left = cx - size // 2
        frame[top:top + size, left:left + size] = cv2.cvtColor(cap, cv2.COLOR_GRAY2BGR)
    return frame


def _hit_from_tuple(item):
    present, flashing = item
    return DiscHit((0, 0), flashing) if present else None


class Timeline:
    """Deterministic clock and key trace for play_qte."""

    def __init__(self, present_until=5.0, flash_from=None, step=0.05):
        self.t = 0.0
        self.present_until = present_until
        self.flash_from = flash_from
        self.step = step
        self.events = []
        self.held = False
        self.guard_error_at = None

    def now(self):
        return self.t

    def read_frame(self):
        self.t += self.step
        present = self.t < self.present_until
        flashing = bool(present and self.flash_from is not None and self.t >= self.flash_from)
        return present, flashing

    def press(self):
        self.events.append(("down", self.t))
        self.held = True

    def release(self):
        self.events.append(("up", self.t))
        self.held = False

    def tap(self, seconds):
        self.events.append(("tap", self.t, seconds))
        self.t += seconds

    def guard(self):
        if self.guard_error_at is not None and self.t >= self.guard_error_at:
            raise KeyError("guard failure")
        return None

    def run(self, guard=None, **kwargs):
        return play_qte(
            self.read_frame,
            self.now,
            press=self.press,
            release=self.release,
            tap=self.tap,
            guard=guard or self.guard,
            inspect_fn=_hit_from_tuple,
            **kwargs,
        )

    def kinds(self):
        return [event[0] for event in self.events]

    def first_event(self, kind):
        return next(event for event in self.events if event[0] == kind)


class TestDiscRecognition(unittest.TestCase):
    def test_recognises_centre_disc_at_reference_and_other_aspect_frames(self):
        for width, height, center in (
            (1920, 1080, (960, 540)),
            (1280, 720, (640, 360)),
            (2304, 1296, (1152, 648)),
            (1920, 1080, (734, 421)),
        ):
            with self.subTest(size=(width, height), center=center):
                frame = disc_frame(width, height, center, edge_radius=82)
                hit = inspect(frame)
                self.assertIsNotNone(hit)
                expected_x = center[0] * 1920.0 / width
                expected_y = center[1] * 1080.0 / height
                self.assertLessEqual(abs(hit.center[0] - expected_x), 2)
                self.assertLessEqual(abs(hit.center[1] - expected_y), 2)
                self.assertFalse(hit.flashing)

    def test_flashing_yellow_fill_is_reported(self):
        frame = disc_frame(1920, 1080, fill=(40, 210, 210), edge=(40, 210, 210))
        hit = inspect(frame)
        self.assertIsNotNone(hit)
        self.assertTrue(hit.flashing)

    def test_plain_f_prompts_are_not_disc_qte(self):
        self.assertIsNone(inspect(disc_frame(keycap=True, edge=(64, 64, 64))))
        off_center = disc_frame(center=(330, 760), fill=(40, 210, 210), edge=(40, 210, 210))
        self.assertIsNone(inspect(off_center))
        self.assertIsNone(inspect(disc_frame(keycap=False)))
        self.assertIsNone(inspect(np.full((1080, 1920, 3), 64, dtype=np.uint8)))
        self.assertIsNone(inspect(None))
        self.assertIsNone(inspect(np.zeros((10, 10), dtype=np.uint8)))

    def test_orange_fire_glow_is_not_yellow_flashing(self):
        frame = disc_frame(1920, 1080, fill=(30, 100, 220), edge=(30, 100, 220))
        hit = inspect(frame)
        self.assertIsNotNone(hit)
        self.assertFalse(hit.flashing)


class TestKeyActivityProbe(unittest.TestCase):
    def test_lists_held_keys_except_f(self):
        states = {0x41: 0x8001, 0x20: 0x8000, 0x46: 0x8000, 0x10: 0x0001}
        held = pressed_user_keys(async_state=lambda code: states.get(code, 0))
        self.assertEqual(set(held), {"A", "Space"})
        self.assertEqual(pressed_user_keys(async_state=lambda code: 0x8000 if code == 0x46 else 0), ())
        self.assertEqual(pressed_user_keys(async_state=lambda code: 0), ())

    def test_missing_state_fails_closed(self):
        with self.assertRaises(OSError):
            pressed_user_keys(async_state=lambda code: None)


class TestPlayQte(unittest.TestCase):
    def test_flashing_releases_hold_early_then_taps_until_gone(self):
        timeline = Timeline(present_until=3.0, flash_from=0.5)
        outcome = timeline.run()
        self.assertEqual(outcome.status, STATUS_FINISHED)
        self.assertEqual(timeline.kinds()[:3], ["down", "up", "tap"])
        # The first frame sampled at or after 0.5 s is taken at 0.55 s.
        self.assertAlmostEqual(timeline.first_event("up")[1], 0.55, places=6)
        first_tap = timeline.first_event("tap")
        self.assertAlmostEqual(first_tap[1], 0.55, places=6)
        self.assertEqual(first_tap[2], 0.06)
        self.assertEqual(outcome.taps, timeline.kinds().count("tap"))
        self.assertGreater(outcome.taps, 5)
        self.assertTrue(outcome.flashing)
        self.assertEqual(timeline.kinds().count("down"), 1)
        self.assertEqual(timeline.kinds().count("up"), 1)
        self.assertFalse(timeline.held)
        last_tap = [event for event in timeline.events if event[0] == "tap"][-1]
        self.assertLess(last_tap[1], 3.0 + 0.4 + 0.2)

    def test_steady_disc_is_held_for_about_2_2_seconds_then_tapped(self):
        timeline = Timeline(present_until=5.0)
        outcome = timeline.run()
        self.assertEqual(outcome.status, STATUS_FINISHED)
        self.assertAlmostEqual(timeline.first_event("up")[1], HOLD_SECONDS, places=6)
        self.assertEqual(timeline.kinds()[:3], ["down", "up", "tap"])
        self.assertGreater(outcome.taps, 0)

    def test_disc_gone_for_more_than_0_4_seconds_ends_without_tapping(self):
        timeline = Timeline(present_until=1.0)
        outcome = timeline.run()
        self.assertEqual(outcome.status, STATUS_FINISHED)
        self.assertEqual(outcome.taps, 0)
        self.assertEqual(timeline.kinds(), ["down", "up"])
        # Last seen at 0.95; the first loop check after 0.4 s of absence is 1.35.
        self.assertAlmostEqual(timeline.first_event("up")[1], 1.35, places=6)

    def test_twelve_second_limit_returns_unfinished_after_releasing(self):
        timeline = Timeline(present_until=30.0, flash_from=0.5)
        outcome = timeline.run()
        self.assertEqual(outcome.status, STATUS_UNFINISHED)
        self.assertGreater(outcome.taps, 0)
        self.assertEqual(timeline.kinds().count("down"), 1)
        self.assertEqual(timeline.kinds().count("up"), 1)
        self.assertFalse(timeline.held)
        last_tap = [event for event in timeline.events if event[0] == "tap"][-1]
        self.assertLessEqual(last_tap[1], 12.0)
        self.assertAlmostEqual(timeline.first_event("up")[1], 0.55, places=6)

    def test_guard_interrupt_releases_held_f(self):
        timeline = Timeline()
        outcome = timeline.run(guard=lambda: "user keys held: W" if timeline.t >= 0.3 else None)
        self.assertEqual(outcome.status, STATUS_INTERRUPTED)
        self.assertIn("user keys held", outcome.reason)
        self.assertEqual(timeline.kinds(), ["down", "up"])
        self.assertFalse(timeline.held)
        self.assertEqual(outcome.taps, 0)

    def test_guard_block_before_press_sends_nothing(self):
        timeline = Timeline()
        outcome = timeline.run(guard=lambda: "game not in foreground")
        self.assertEqual(outcome.status, STATUS_INTERRUPTED)
        self.assertEqual(timeline.events, [])

    def test_read_failure_still_releases(self):
        timeline = Timeline()
        calls = 0

        def broken_read():
            nonlocal calls
            calls += 1
            raise IOError("capture unavailable")

        with self.assertRaises(IOError):
            play_qte(
                broken_read,
                timeline.now,
                press=timeline.press,
                release=timeline.release,
                tap=timeline.tap,
                guard=lambda: None,
                inspect_fn=_hit_from_tuple,
            )
        self.assertEqual(timeline.kinds(), ["down", "up"])
        self.assertFalse(timeline.held)

    def test_guard_failure_propagates_after_release(self):
        timeline = Timeline()
        timeline.guard_error_at = 0.2
        with self.assertRaises(KeyError):
            timeline.run()
        self.assertEqual(timeline.kinds(), ["down", "up"])
        self.assertFalse(timeline.held)

    def test_release_failure_on_normal_path_is_not_swallowed(self):
        timeline = Timeline()
        attempts = []

        def failing_release():
            attempts.append(timeline.t)
            raise RuntimeError("release rejected")

        with self.assertRaisesRegex(RuntimeError, "release rejected"):
            play_qte(
                timeline.read_frame,
                timeline.now,
                press=timeline.press,
                release=failing_release,
                tap=timeline.tap,
                guard=lambda: None,
                inspect_fn=_hit_from_tuple,
            )
        self.assertEqual(len(attempts), 2)
        self.assertTrue(timeline.held)

    def test_release_failure_does_not_mask_the_active_error(self):
        timeline = Timeline()
        release_attempts = []

        def broken_read():
            raise IOError("capture unavailable")

        def failing_release():
            release_attempts.append(timeline.t)
            raise RuntimeError("release rejected")

        with self.assertRaises(IOError):
            play_qte(
                broken_read,
                timeline.now,
                press=timeline.press,
                release=failing_release,
                tap=timeline.tap,
                guard=lambda: None,
                inspect_fn=_hit_from_tuple,
            )
        self.assertEqual(len(release_attempts), 1)


class TestQteLatch(unittest.TestCase):
    def test_abandoned_disc_ignored_until_gone_for_over_0_4_seconds(self):
        tracker = QteTracker(gone_seconds=0.4)
        hit = DiscHit((960, 540), flashing=True)
        self.assertFalse(tracker.hold(None, 0.0))
        tracker.abandon(12.0)
        self.assertTrue(tracker.hold(hit, 12.1))
        self.assertTrue(tracker.hold(None, 12.2))
        self.assertTrue(tracker.hold(None, 12.45))
        self.assertTrue(tracker.abandoned)
        self.assertTrue(tracker.hold(hit, 12.5))
        self.assertFalse(tracker.hold(None, 12.9))
        self.assertFalse(tracker.abandoned)
        self.assertFalse(tracker.hold(hit, 13.0))
        self.assertFalse(tracker.hold(None, 13.1))
        self.assertFalse(tracker.hold(None, 14.0))

    def test_reset_clears_abandonment(self):
        tracker = QteTracker()
        tracker.abandon(12.0)
        tracker.reset()
        self.assertFalse(tracker.hold(DiscHit((0, 0), False), 12.1))


class FakeExecutor:
    pass


def make_task():
    task = AutoQteAssistTask(Mock(), None)
    executor = FakeExecutor()
    executor.interaction = None
    executor.paused = False
    executor.current_task = task
    executor.exclusive_owner = None
    task._executor = executor
    task._is_foreground = Mock(return_value=True)
    task._read_frame = Mock(return_value=object())
    task._now = Mock(return_value=1.0)
    task._pressed_keys = Mock(return_value=())
    for name in ("info_set", "log_warning", "log_info", "log_debug", "send_key_down", "send_key_up", "send_key"):
        setattr(task, name, Mock())
    return task


HIT = DiscHit((960, 540), flashing=False)
RUN_PATCHES = (
    patch.object(combat_input, "can_drive", return_value=True),
    patch("src.tasks.AutoQteAssistTask.inspect", return_value=HIT),
)


class TestQteTaskPolicy(unittest.TestCase):
    def test_defaults_are_off_and_registration_attributes_exist(self):
        task = AutoQteAssistTask(Mock(), None)
        self.assertIs(task.default_config.get("_enabled"), False)
        self.assertEqual(task.name, "Auto Disc QTE")
        self.assertEqual(task.trigger_interval, 0.05)
        self.assertGreater(task.decision_frame_timeout, 0.0)
        self.assertFalse(hasattr(task, "trigger_branch"))

    def test_positive_flow_engages_once_and_reports_done(self):
        task = make_task()
        task._engage = Mock(return_value=QteOutcome(STATUS_FINISHED, taps=3, flashing=True))
        with RUN_PATCHES[0], RUN_PATCHES[1]:
            self.assertTrue(task.run())
        task._engage.assert_called_once_with()
        task.info_set.assert_called_with("Disc QTE", "Done")

    def test_no_frame_or_no_disc_does_nothing(self):
        task = make_task()
        task._engage = Mock()
        with RUN_PATCHES[0], patch("src.tasks.AutoQteAssistTask.inspect", return_value=None):
            self.assertFalse(task.run())
        task._read_frame.return_value = None
        with RUN_PATCHES[0], RUN_PATCHES[1]:
            self.assertFalse(task.run())
        task._engage.assert_not_called()
        task.send_key_down.assert_not_called()
        task.send_key.assert_not_called()

    def test_player_keyboard_activity_blocks_initial_engagement(self):
        task = make_task()
        task._pressed_keys.return_value = ("W",)
        task._engage = Mock()
        with RUN_PATCHES[0], RUN_PATCHES[1]:
            self.assertFalse(task.run())
        task._engage.assert_not_called()

    def test_keyboard_probe_failure_skips_and_warns(self):
        task = make_task()
        task._pressed_keys.side_effect = OSError("probe missing")
        task._engage = Mock()
        with RUN_PATCHES[0], RUN_PATCHES[1]:
            self.assertFalse(task.run())
        task._engage.assert_not_called()
        task.log_warning.assert_called_once()

    def test_foreground_required(self):
        task = make_task()
        task._is_foreground.return_value = False
        task._engage = Mock()
        with RUN_PATCHES[0], RUN_PATCHES[1]:
            self.assertFalse(task.run())
        task._engage.assert_not_called()

    def test_other_task_contexts_block(self):
        task = make_task()
        task._engage = Mock()
        with patch.object(combat_input, "can_drive", return_value=False), RUN_PATCHES[1]:
            self.assertFalse(task.run())
        with RUN_PATCHES[0], RUN_PATCHES[1]:
            task._executor.exclusive_owner = "mcp-run"
            self.assertFalse(task.run())
            task._executor.exclusive_owner = None
            task._executor.current_task = SimpleNamespace(running=True, name="training")
            self.assertFalse(task.run())
        task._engage.assert_not_called()

    def test_unfinished_warns_and_stays_abandoned_until_disc_gone(self):
        task = make_task()
        task._engage = Mock(side_effect=[
            QteOutcome(STATUS_UNFINISHED, taps=9, flashing=True),
            QteOutcome(STATUS_FINISHED, taps=1, flashing=True),
        ])
        task._now.side_effect = [1.0, 12.0]
        with RUN_PATCHES[0], RUN_PATCHES[1]:
            self.assertTrue(task.run())
        self.assertTrue(task._tracker.abandoned)
        self.assertEqual(task._engage.call_count, 1)
        task.log_warning.assert_called_once()
        self.assertIn("12 seconds", task.log_warning.call_args.args[0])
        self.assertFalse(task.log_warning.call_args.kwargs.get("notify", False))

        task._now.side_effect = None
        task._now.return_value = 12.1
        with RUN_PATCHES[0], RUN_PATCHES[1]:
            self.assertFalse(task.run())
        self.assertEqual(task._engage.call_count, 1)

        # A missing frame is not evidence of disappearance.
        task._read_frame.return_value = None
        task._now.return_value = 13.0
        with RUN_PATCHES[0], RUN_PATCHES[1]:
            self.assertFalse(task.run())
        self.assertTrue(task._tracker.abandoned)

        task._read_frame.return_value = object()
        task._now.return_value = 12.45
        with RUN_PATCHES[0], patch("src.tasks.AutoQteAssistTask.inspect", return_value=None):
            self.assertFalse(task.run())
        self.assertTrue(task._tracker.abandoned)

        task._now.return_value = 12.9
        with RUN_PATCHES[0], patch("src.tasks.AutoQteAssistTask.inspect", return_value=None):
            self.assertFalse(task.run())
        self.assertFalse(task._tracker.abandoned)

        task._now.return_value = 13.0
        with RUN_PATCHES[0], RUN_PATCHES[1]:
            self.assertTrue(task.run())
        self.assertEqual(task._engage.call_count, 2)

    def test_interrupt_returns_false_without_warning(self):
        task = make_task()
        task._engage = Mock(return_value=QteOutcome(STATUS_INTERRUPTED, reason="user keys held"))
        with RUN_PATCHES[0], RUN_PATCHES[1]:
            self.assertFalse(task.run())
        task.log_warning.assert_not_called()


class TestQteTaskInput(unittest.TestCase):
    def test_still_allowed_checks_keys_foreground_pause_and_context(self):
        task = make_task()
        self.assertIsNone(task._still_allowed())
        task._pressed_keys.return_value = ("W", "Space")
        self.assertIn("W", task._still_allowed())
        task._pressed_keys.return_value = ()
        task._pressed_keys.side_effect = OSError("probe missing")
        self.assertIn("probe", task._still_allowed())
        task._pressed_keys.side_effect = None
        task._pressed_keys.return_value = ()
        task._is_foreground.return_value = False
        self.assertIn("foreground", task._still_allowed())
        task._is_foreground.return_value = True
        task._executor.paused = True
        self.assertIn("paused", task._still_allowed())
        task._executor.paused = False
        task._executor.current_task = SimpleNamespace(running=True, name="hotel")
        self.assertIn("task", task._still_allowed())

    def test_press_marks_held_before_key_down(self):
        task = make_task()
        order = []
        with patch("src.tasks.AutoQteAssistTask.mark_held", side_effect=lambda *a: order.append("held")):
            task.send_key_down.side_effect = lambda key: order.append(("down", key))
            task._press_f()
        self.assertEqual(order, ["held", ("down", "f")])
        task.send_key.assert_not_called()

    def test_tap_uses_short_timed_f_press(self):
        task = make_task()
        task._tap_f(0.06)
        task.send_key.assert_called_once_with("f", down_time=0.06, after_sleep=0)

    def test_external_pause_release_interrupts_instead_of_tapping_without_hold(self):
        task = make_task()
        task._press_f()
        self.assertTrue(task._qte_holding)
        self.assertIsNone(task._still_allowed())
        mark_released(task, "key", "f")   # pause/stop cleanup has released F
        self.assertIn("released", task._still_allowed())
        task._release_f()
        self.assertFalse(task._qte_holding)

    def test_guarded_release_marks_released_and_is_not_forceful(self):
        task = make_task()
        with patch("src.tasks.AutoQteAssistTask.force_release_input") as force, patch(
            "src.tasks.AutoQteAssistTask.mark_released"
        ) as released:
            task._release_f()
        task.send_key_up.assert_called_once_with("f", after_sleep=0)
        released.assert_called_once_with(task, "key", "f")
        force.assert_not_called()

    def test_release_after_stop_uses_release_only_fallback(self):
        task = make_task()
        task.send_key_up.side_effect = RuntimeError("stopped")
        mark_held(task, "key", "f")
        self.assertIn(("key", "f"), held_controls(task))
        with patch("src.tasks.AutoQteAssistTask.force_release_input", return_value=True) as force:
            task._release_f()
        force.assert_called_once()
        args, kwargs = force.call_args
        self.assertEqual(args, (None, "key", "f"))
        self.assertIs(kwargs["owner"], task.executor)
        self.assertNotIn(("key", "f"), held_controls(task))

    def test_release_on_focus_loss_bypasses_refusing_public_gate(self):
        task = make_task()
        task._executor.interaction = SimpleNamespace(clickable=Mock(return_value=False))
        task._press_f()
        task.send_key_down.assert_called_once_with("f")
        with patch("src.tasks.AutoQteAssistTask.force_release_input", return_value=True) as force:
            task._release_f()
        task.send_key_up.assert_not_called()
        force.assert_called_once_with(task._executor.interaction, "key", "f", owner=task.executor)
        self.assertFalse(task._qte_holding)
        self.assertNotIn(("key", "f"), held_controls(task))

    def test_release_refused_by_focus_gate_with_failed_fallback_raises(self):
        task = make_task()
        task._executor.interaction = SimpleNamespace(clickable=Mock(return_value=False))
        task._press_f()
        with patch("src.tasks.AutoQteAssistTask.force_release_input", return_value=False):
            with self.assertRaises(RuntimeError):
                task._release_f()
        self.assertTrue(task._qte_holding)
        self.assertIn(("key", "f"), held_controls(task))

    def test_failed_fallback_raises_original_error_and_keeps_ledger(self):
        task = make_task()
        task.send_key_up.side_effect = RuntimeError("stopped")
        mark_held(task, "key", "f")
        with patch("src.tasks.AutoQteAssistTask.force_release_input", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "stopped"):
                task._release_f()
        self.assertIn(("key", "f"), held_controls(task))

    def test_engagement_failure_still_releases_f(self):
        task = make_task()
        task._release_f = Mock()
        with patch.object(combat_input, "prompt_response", return_value=nullcontext()), patch(
            "src.tasks.AutoQteAssistTask.play_qte", side_effect=RuntimeError("capture lost")
        ), RUN_PATCHES[0], RUN_PATCHES[1]:
            with self.assertRaisesRegex(RuntimeError, "capture lost"):
                task.run()
        task._release_f.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
