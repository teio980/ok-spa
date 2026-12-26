"""Offline tests for map fast-travel recognition, state and guarded clicks."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, CLICK_HOVER_SECONDS
from src.combat_input import combat_input
from src.map_travel import (
    CONFIRM,
    CONFIRM_POINT,
    GONE_SECONDS,
    GOTO,
    MARKS,
    MAX_TRIES,
    RETRY_SECONDS,
    TRAVEL,
    MapTravelTracker,
    confirm_button,
    find_mark,
    panel_button,
    panel_open,
    same_title,
    title_mark,
)
from src.tasks.AutoMapTravelTask import AutoMapTravelTask

ASSET_DIR = "assets/navigation/templates/"


def _asset(name):
    return cv2.imdecode(
        np.fromfile(ASSET_DIR + MARKS[name][0], dtype=np.uint8), cv2.IMREAD_GRAYSCALE
    )


def _stamp(frame, name, left, top):
    template = _asset(name)
    height, width = template.shape
    frame[top:top + height, left:left + width] = cv2.cvtColor(template, cv2.COLOR_GRAY2BGR)


def map_frame(place="A", button=None, confirm=False, panel=True):
    """Synthetic map image: gold panel edge, place title and optional buttons."""
    frame = np.full((1080, 1920, 3), (36, 30, 26), dtype=np.uint8)
    if panel:
        # Bright gold vertical rule at the reference edge columns.
        frame[100:900, 1318:1327] = (60, 180, 220)
        label = "PLACE ALPHA" if place == "A" else "PLACE BRAVO"
        colour = (225, 225, 225) if place == "A" else (235, 235, 235)
        cv2.putText(frame, label, (1380, 150), cv2.FONT_HERSHEY_SIMPLEX, 2.4, colour, 5, cv2.LINE_AA)
        if place == "B":
            cv2.rectangle(frame, (1600, 70), (1740, 130), colour, thickness=-1)
        if button == TRAVEL:
            _stamp(frame, TRAVEL, 1567, 969)
        elif button == GOTO:
            _stamp(frame, GOTO, 1462, 971)
    if confirm:
        _stamp(frame, CONFIRM, 881, 510)
    return frame


BLANK = map_frame(panel=False, confirm=False)
TRAVEL_ONLY = map_frame(button=TRAVEL)
GOTO_ONLY = map_frame(button=GOTO)
GOTO_OTHER = map_frame(place="B", button=GOTO)
DIALOG = map_frame(panel=False, confirm=True)


class TestMapRecognition(unittest.TestCase):
    def test_panel_edge_and_buttons_are_recognised(self):
        self.assertTrue(panel_open(TRAVEL_ONLY))
        self.assertTrue(panel_open(GOTO_ONLY))
        self.assertFalse(panel_open(BLANK))
        self.assertFalse(panel_open(DIALOG))
        self.assertFalse(panel_open(None))
        self.assertEqual(panel_button(TRAVEL_ONLY), (TRAVEL, (1621, 988)))
        self.assertEqual(panel_button(GOTO_ONLY), (GOTO, (1490, 988)))
        self.assertIsNone(panel_button(BLANK))

    def test_title_masks_separate_places_but_not_identical_frames(self):
        title_a = title_mark(TRAVEL_ONLY)
        self.assertTrue(same_title(title_a, title_mark(TRAVEL_ONLY)))
        self.assertFalse(same_title(title_a, title_mark(GOTO_OTHER)))
        self.assertFalse(same_title(None, title_a))
        self.assertIsNone(title_mark(None))

    def test_confirm_button_is_recognised_only_on_the_dialog_artwork(self):
        self.assertEqual(confirm_button(DIALOG), (CONFIRM, CONFIRM_POINT))
        self.assertIsNone(confirm_button(BLANK))
        self.assertIsNone(confirm_button(TRAVEL_ONLY))

    def test_mark_scores_are_high_for_exact_artwork(self):
        score, point = find_mark(TRAVEL_ONLY, TRAVEL)
        self.assertGreater(score, 0.95)
        self.assertEqual(point, (1621, 988))
        with self.assertRaises(KeyError):
            find_mark(TRAVEL_ONLY, "missing")

    def test_resized_sixteen_by_nine_frames_still_recognise(self):
        for size in ((1280, 720), (2304, 1296)):
            with self.subTest(size=size):
                small = cv2.resize(TRAVEL_ONLY, size, interpolation=cv2.INTER_AREA)
                self.assertTrue(panel_open(small))
                button = panel_button(small)
                self.assertIsNotNone(button)
                self.assertEqual(button[0], TRAVEL)
                self.assertLessEqual(abs(button[1][0] - 1621), 4)
                self.assertLessEqual(abs(button[1][1] - 988), 4)
                dialog = cv2.resize(DIALOG, size, interpolation=cv2.INTER_AREA)
                self.assertEqual(confirm_button(dialog), (CONFIRM, CONFIRM_POINT))
                self.assertFalse(panel_open(cv2.resize(BLANK, size, interpolation=cv2.INTER_AREA)))


class TestMapTracker(unittest.TestCase):
    def test_confirm_dialog_is_not_clicked_without_our_goto_click(self):
        tracker = MapTravelTracker()
        self.assertIsNone(tracker.look(DIALOG, 0.0))
        self.assertIsNone(tracker.look(DIALOG, 0.5))
        self.assertFalse(tracker.dialog)
        self.assertEqual(tracker.tries, 0)

        # A teleport button click must not unlock the confirmation either.
        self.assertEqual(tracker.look(TRAVEL_ONLY, 1.0), (TRAVEL, (1621, 988)))
        tracker.clicked(1.0, TRAVEL)
        self.assertIsNone(tracker.look(DIALOG, 1.1))
        self.assertFalse(tracker.dialog)
        self.assertFalse(tracker.awaiting_confirm)

    def test_goto_opens_only_the_following_confirm_and_does_not_retry_after_cancel(self):
        tracker = MapTravelTracker()
        self.assertEqual(tracker.look(GOTO_ONLY, 0.0), (GOTO, (1490, 988)))
        tracker.clicked(0.0, GOTO)
        self.assertTrue(tracker.awaiting_confirm)
        self.assertEqual(tracker.look(DIALOG, 0.1), (CONFIRM, CONFIRM_POINT))
        self.assertTrue(tracker.dialog)
        self.assertEqual(tracker.tries, 0)

        # Player cancels: the place panel returns with no confirm click.
        self.assertIsNone(tracker.look(GOTO_ONLY, 0.2))
        self.assertTrue(tracker.done)
        self.assertFalse(tracker.dialog)
        for now in (0.5, 1.0, 1.3, 5.0, 20.0):
            self.assertIsNone(tracker.look(GOTO_ONLY, now))
        self.assertEqual(tracker.tries, 0)

    def test_confirm_is_clicked_once_and_panel_is_left_alone_afterwards(self):
        tracker = MapTravelTracker()
        self.assertEqual(tracker.look(GOTO_ONLY, 0.0), (GOTO, (1490, 988)))
        tracker.clicked(0.0, GOTO)
        self.assertEqual(tracker.look(DIALOG, 0.1), (CONFIRM, CONFIRM_POINT))
        tracker.clicked(0.1, CONFIRM)
        self.assertEqual(tracker.tries, 1)
        # Dialog still visible before the retry delay: no second click.
        self.assertIsNone(tracker.look(DIALOG, 0.2))
        # It closed and the same place panel is back: never click again.
        self.assertIsNone(tracker.look(GOTO_ONLY, 0.3))
        self.assertTrue(tracker.done)
        for now in (0.45, 1.0, 1.35, 8.0, 30.0):
            self.assertIsNone(tracker.look(GOTO_ONLY, now))
        self.assertEqual(tracker.tries, 0)

    def test_dialog_without_response_is_retried_at_most_ten_times(self):
        tracker = MapTravelTracker()
        self.assertEqual(tracker.look(GOTO_ONLY, 0.0), (GOTO, (1490, 988)))
        tracker.clicked(0.0, GOTO)
        now = 0.1
        for attempt in range(1, MAX_TRIES + 1):
            self.assertEqual(tracker.look(DIALOG, now), (CONFIRM, CONFIRM_POINT))
            tracker.clicked(now, CONFIRM)
            self.assertEqual(tracker.tries, attempt)
            now += RETRY_SECONDS + 0.001
        self.assertIsNone(tracker.look(DIALOG, now))
        self.assertIsNone(tracker.look(DIALOG, now + 5.0))
        self.assertEqual(tracker.tries, MAX_TRIES)

    def test_travel_button_without_response_is_retried_at_most_ten_times(self):
        tracker = MapTravelTracker()
        now = 0.0
        for attempt in range(1, MAX_TRIES + 1):
            self.assertEqual(tracker.look(TRAVEL_ONLY, now), (TRAVEL, (1621, 988)))
            tracker.clicked(now, TRAVEL)
            self.assertEqual(tracker.tries, attempt)
            now += RETRY_SECONDS + 0.001
            if attempt < MAX_TRIES:
                # Below the retry interval no click is due.
                self.assertIsNone(tracker.look(TRAVEL_ONLY, now - (RETRY_SECONDS + 0.001) / 2))
        self.assertIsNone(tracker.look(TRAVEL_ONLY, now))
        self.assertIsNone(tracker.look(TRAVEL_ONLY, now + 3.0))
        self.assertEqual(tracker.tries, MAX_TRIES)

    def test_new_place_resets_done_state_after_its_panel_settles(self):
        tracker = MapTravelTracker()
        self.assertEqual(tracker.look(GOTO_ONLY, 0.0), (GOTO, (1490, 988)))
        tracker.clicked(0.0, GOTO)
        self.assertEqual(tracker.look(DIALOG, 0.1), (CONFIRM, CONFIRM_POINT))
        tracker.clicked(0.1, CONFIRM)
        self.assertIsNone(tracker.look(GOTO_ONLY, 0.2))
        self.assertTrue(tracker.done)
        # Fade interval after dismissal ends at 1.2 s; the new title resets.
        self.assertIsNone(tracker.look(GOTO_ONLY, 1.1))
        self.assertTrue(tracker.done)
        self.assertEqual(tracker.look(GOTO_OTHER, 1.3), (GOTO, (1490, 988)))
        self.assertFalse(tracker.done)

    def test_closed_and_reopened_map_resets_the_same_place(self):
        tracker = MapTravelTracker()
        self.assertEqual(tracker.look(GOTO_ONLY, 0.0), (GOTO, (1490, 988)))
        tracker.clicked(0.0, GOTO)
        self.assertEqual(tracker.look(DIALOG, 0.1), (CONFIRM, CONFIRM_POINT))
        tracker.clicked(0.1, CONFIRM)
        self.assertIsNone(tracker.look(GOTO_ONLY, 0.2))
        self.assertTrue(tracker.done)
        self.assertIsNone(tracker.look(BLANK, 1.0))
        self.assertIsNone(tracker.look(BLANK, 1.0 + GONE_SECONDS + 0.01))
        self.assertEqual(tracker.look(GOTO_ONLY, 3.0), (GOTO, (1490, 988)))
        self.assertFalse(tracker.done)

    def test_short_missing_frames_do_not_reset(self):
        tracker = MapTravelTracker()
        self.assertEqual(tracker.look(TRAVEL_ONLY, 0.0), (TRAVEL, (1621, 988)))
        tracker.clicked(0.0, TRAVEL)
        self.assertIsNone(tracker.look(BLANK, 0.2))
        self.assertFalse(tracker.still(BLANK, TRAVEL))
        self.assertEqual(tracker.look(TRAVEL_ONLY, 0.5), (TRAVEL, (1621, 988)))
        self.assertEqual(tracker.tries, 1)
        tracker.clicked(0.5, TRAVEL)
        self.assertEqual(tracker.tries, 2)
        self.assertIsNone(tracker.look(TRAVEL_ONLY, 0.55))
        self.assertEqual(tracker.look(TRAVEL_ONLY, 0.5 + RETRY_SECONDS + 0.01)[0], TRAVEL)

    def test_still_requires_same_target_and_title(self):
        tracker = MapTravelTracker()
        self.assertEqual(tracker.look(TRAVEL_ONLY, 0.0), (TRAVEL, (1621, 988)))
        self.assertTrue(tracker.still(TRAVEL_ONLY, TRAVEL))
        self.assertFalse(tracker.still(GOTO_ONLY, TRAVEL))
        self.assertFalse(tracker.still(map_frame(place="B", button=TRAVEL), TRAVEL))
        self.assertFalse(tracker.still(DIALOG, TRAVEL))
        self.assertFalse(tracker.still(None, TRAVEL))

        goto_tracker = MapTravelTracker()
        self.assertEqual(goto_tracker.look(GOTO_ONLY, 0.0), (GOTO, (1490, 988)))
        goto_tracker.clicked(0.0, GOTO)
        self.assertEqual(goto_tracker.look(DIALOG, 0.1), (CONFIRM, CONFIRM_POINT))
        self.assertTrue(goto_tracker.still(DIALOG, CONFIRM))
        self.assertFalse(goto_tracker.still(GOTO_ONLY, CONFIRM))
        self.assertFalse(tracker.still(DIALOG, CONFIRM))

    def test_invalid_frames_do_nothing(self):
        tracker = MapTravelTracker()
        self.assertIsNone(tracker.look(None, 0.0))
        self.assertIsNone(tracker.look(np.zeros((3, 3, 2), dtype=np.uint8), 0.0))
        self.assertFalse(tracker.still(None, TRAVEL))


class FakeExecutor:
    pass


def make_task(frame):
    task = AutoMapTravelTask(Mock(), None)
    executor = FakeExecutor()
    executor.interaction = None
    executor.paused = False
    executor.current_task = task
    executor.exclusive_owner = None
    task._executor = executor
    task._read_frame = Mock(return_value=frame)
    task._now = Mock(return_value=1.0)
    task.move_relative = Mock()
    task.sleep = Mock()
    task.click_relative = Mock()
    task.info_set = Mock()
    task.log_debug = Mock()
    task.log_info = Mock()
    task.log_warning = Mock()
    task._input_guard_check = Mock(return_value=SimpleNamespace(ok=True, code="ok", detail=""))
    return task


OK = SimpleNamespace(ok=True, code="ok", detail="")
DENIED = SimpleNamespace(ok=False, code="user_busy", detail="user controls mouse")


class TestMapTask(unittest.TestCase):
    def test_defaults_are_off_and_registration_attributes_exist(self):
        task = AutoMapTravelTask(Mock(), None)
        self.assertIs(task.default_config.get("_enabled"), False)
        self.assertEqual(task.name, "Auto Map Fast Travel")
        self.assertEqual(task.trigger_interval, 0.05)
        self.assertFalse(hasattr(task, "trigger_branch"))

    def test_positive_travel_click_is_guard_checked_and_relative(self):
        task = make_task(TRAVEL_ONLY)
        with patch.object(combat_input, "can_drive", return_value=True):
            self.assertTrue(task.run())
        self.assertEqual(task._input_guard_check.call_count, 2)
        task.move_relative.assert_called_once()
        task.sleep.assert_called_once_with(CLICK_HOVER_SECONDS)
        task.click_relative.assert_called_once()
        args, kwargs = task.click_relative.call_args
        self.assertAlmostEqual(args[0], 1621 / 1920)
        self.assertAlmostEqual(args[1], 988 / 1080)
        self.assertEqual(kwargs, {"down_time": CLICK_HOLD_SECONDS,
                                  "after_sleep": CLICK_AFTER_SLEEP})
        self.assertEqual(task._tracker.tries, 1)
        task.info_set.assert_called_with("Map Travel", TRAVEL)
        task.log_info.assert_called_once()

    def test_goto_then_specific_confirm_then_same_place_no_more_clicks(self):
        task = make_task(GOTO_ONLY)
        frames = iter((GOTO_ONLY, GOTO_ONLY, DIALOG, DIALOG, GOTO_ONLY, GOTO_ONLY))
        clock = [1.0]
        task._read_frame = Mock(side_effect=lambda: next(frames))
        task._now = Mock(side_effect=lambda: clock[0])
        with patch.object(combat_input, "can_drive", return_value=True):
            self.assertTrue(task.run())       # click 前往
            clock[0] = 1.1
            self.assertTrue(task.run())       # click the one confirmation
            clock[0] = 1.3
            self.assertFalse(task.run())      # player cancelled / dialog closed
            clock[0] = 2.5
            self.assertFalse(task.run())      # same place must not be retried
        self.assertEqual(task.click_relative.call_count, 2)
        first = task.click_relative.call_args_list[0].args
        second = task.click_relative.call_args_list[1].args
        self.assertAlmostEqual(first[0], 1490 / 1920)
        self.assertAlmostEqual(first[1], 988 / 1080)
        self.assertAlmostEqual(second[0], CONFIRM_POINT[0] / 1920)
        self.assertAlmostEqual(second[1], CONFIRM_POINT[1] / 1080)
        self.assertTrue(task._tracker.done)
        self.assertEqual(task._tracker.tries, 0)

    def test_standalone_confirmation_is_not_clicked(self):
        task = make_task(DIALOG)
        with patch.object(combat_input, "can_drive", return_value=True):
            self.assertFalse(task.run())
        task.click_relative.assert_not_called()
        self.assertEqual(task._tracker.tries, 0)

    def test_guard_denied_before_click_sends_nothing(self):
        task = make_task(TRAVEL_ONLY)
        task._input_guard_check.return_value = DENIED
        with patch.object(combat_input, "can_drive", return_value=True):
            self.assertFalse(task.run())
        task.click_relative.assert_not_called()
        self.assertEqual(task._tracker.tries, 0)
        self.assertEqual(task._tracker.clicked_at, None)
        # Nothing was consumed; once allowed, the same place is still due.
        task._input_guard_check.return_value = OK
        with patch.object(combat_input, "can_drive", return_value=True):
            self.assertTrue(task.run())
        task.click_relative.assert_called_once()

    def test_guard_denied_between_fresh_frame_check_and_click(self):
        task = make_task(TRAVEL_ONLY)
        task._input_guard_check.side_effect = [OK, DENIED]
        with patch.object(combat_input, "can_drive", return_value=True):
            self.assertFalse(task.run())
        task.click_relative.assert_not_called()
        self.assertEqual(task._tracker.tries, 0)

    def test_fresh_frame_no_longer_showing_target_aborts_click(self):
        first = map_frame(button=TRAVEL)
        second = map_frame(place="B", button=TRAVEL)
        task = make_task(first)
        task._read_frame = Mock(side_effect=[first, second])
        with patch.object(combat_input, "can_drive", return_value=True):
            self.assertFalse(task.run())
        task.click_relative.assert_not_called()
        self.assertEqual(task._tracker.tries, 0)
        task._read_frame = Mock(return_value=first)
        with patch.object(combat_input, "can_drive", return_value=True):
            self.assertTrue(task.run())
        task.click_relative.assert_called_once()

    def test_click_exception_does_not_consume_attempt_and_retries_later(self):
        task = make_task(TRAVEL_ONLY)
        task.click_relative.side_effect = [RuntimeError("focus lost"), None]
        with patch.object(combat_input, "can_drive", return_value=True):
            self.assertFalse(task.run())
            self.assertEqual(task._tracker.tries, 0)
            self.assertIsNone(task._tracker.clicked_at)
            self.assertIn("RuntimeError", task._last_click_error)
            task.log_warning.assert_called_once()
            task._now.return_value = 2.0
            self.assertTrue(task.run())
        self.assertEqual(task.click_relative.call_count, 2)
        self.assertEqual(task._tracker.tries, 1)
        self.assertEqual(task._tracker.clicked_at, 2.0)

    def test_combat_input_ownership_and_missing_frames_skip(self):
        task = make_task(TRAVEL_ONLY)
        with patch.object(combat_input, "can_drive", return_value=False):
            self.assertFalse(task.run())
        task.click_relative.assert_not_called()
        self.assertEqual(task._tracker.tries, 0)
        task._read_frame.return_value = None
        with patch.object(combat_input, "can_drive", return_value=True):
            self.assertFalse(task.run())
        task.click_relative.assert_not_called()

    def test_maximum_retries_through_the_task(self):
        task = make_task(TRAVEL_ONLY)
        clock = [1.0]
        task._now = Mock(side_effect=lambda: clock[0])
        with patch.object(combat_input, "can_drive", return_value=True):
            for _ in range(MAX_TRIES):
                self.assertTrue(task.run())
                clock[0] += RETRY_SECONDS + 0.001
            self.assertFalse(task.run())
        self.assertEqual(task.click_relative.call_count, MAX_TRIES)
        self.assertEqual(task._tracker.tries, MAX_TRIES)


if __name__ == "__main__":
    unittest.main()
