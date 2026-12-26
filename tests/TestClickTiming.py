"""Contract tests for the shared guarded UI click sequence."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.click_timing import (
    CLICK_AFTER_SLEEP,
    CLICK_HOLD_SECONDS,
    CLICK_HOVER_SECONDS,
    click_sequence,
    click_task_relative,
)


class TestClickSequence(unittest.TestCase):
    def test_shared_timings_keep_the_80ms_press_and_faster_hover_settle(self):
        self.assertEqual(
            (CLICK_HOVER_SECONDS, CLICK_HOLD_SECONDS, CLICK_AFTER_SLEEP),
            (0.03, 0.08, 0.06),
        )

    def test_runs_move_hover_recheck_press_settle_in_order(self):
        events = []
        task = SimpleNamespace(
            move_relative=lambda x, y: events.append(("move", x, y)),
            sleep=lambda seconds: events.append(("sleep", seconds)),
            click_relative=lambda x, y, **timing: events.append(
                ("click", x, y, timing)),
        )

        def recheck():
            events.append("recheck")
            return SimpleNamespace(ok=True)

        self.assertTrue(click_task_relative(task, 0.25, 0.5, recheck=recheck))
        self.assertEqual(events, [
            ("move", 0.25, 0.5),
            ("sleep", CLICK_HOVER_SECONDS),
            "recheck",
            ("click", 0.25, 0.5, {
                "down_time": CLICK_HOLD_SECONDS,
                "after_sleep": CLICK_AFTER_SLEEP,
            }),
        ])

    def test_false_decision_after_hover_skips_the_press(self):
        for decision in (False, SimpleNamespace(ok=False, code="busy")):
            with self.subTest(decision=decision):
                events = []
                self.assertFalse(click_sequence(
                    lambda: events.append("move"),
                    lambda seconds: events.append(("sleep", seconds)),
                    lambda: events.append("recheck") or decision,
                    Mock(),
                ))
                self.assertEqual(events, [
                    "move", ("sleep", CLICK_HOVER_SECONDS), "recheck"])

    def test_recheck_exception_aborts_before_the_press(self):
        press = Mock()
        with self.assertRaisesRegex(RuntimeError, "stopped"):
            click_sequence(
                Mock(), Mock(),
                Mock(side_effect=RuntimeError("stopped")), press)
        press.assert_not_called()

    def test_caller_can_override_only_the_post_click_settle(self):
        press = Mock()
        self.assertTrue(click_sequence(Mock(), Mock(), Mock(), press, after_sleep=0.25))
        press.assert_called_once_with(
            down_time=CLICK_HOLD_SECONDS, after_sleep=0.25)

    def test_task_without_its_own_clock_falls_back_to_time_sleep(self):
        task = SimpleNamespace(move_relative=Mock(), click_relative=Mock())
        with patch("src.click_timing.time.sleep") as sleep:
            self.assertTrue(click_task_relative(task, 0.1, 0.2))
        sleep.assert_called_once_with(CLICK_HOVER_SECONDS)
        task.click_relative.assert_called_once_with(
            0.1, 0.2, down_time=CLICK_HOLD_SECONDS,
            after_sleep=CLICK_AFTER_SLEEP)


if __name__ == "__main__":
    unittest.main()
