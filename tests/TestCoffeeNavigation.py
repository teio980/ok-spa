"""Offline tests for the fail-closed Coffee Workshop exit adapter.

Receipt/menu frames are synthetic composites of the repository's calibrated
coffee templates.  A small fake task supplies frames and records semantic key
presses; no game window, real input, real sleep, ledger, or MCP call is used.
"""
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from ok.task.exceptions import FinishedException, TaskDisabledException

from src import keybindings
from src.coffee import navigation, vision
from src.daily_navigation import (
    BACK,
    MENU,
    UNKNOWN,
    WORLD,
    NavigationResult,
    PageObservation,
)

RECEIPT = navigation.COFFEE_RECEIPT
COFFEE_MENU = navigation.COFFEE_MENU


def coffee_frame(*keys, size=None):
    """Paint only the named calibrated coffee templates on a black canvas."""
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    for key in keys:
        x, y = (int(value) for value in vision.UI[key + "xy"])
        template = vision.UI[key]
        height, width = template.shape[:2]
        frame[y:y + height, x:x + width] = template
    if size is not None:
        frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
    return frame


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FramesTask:
    """The tiny task surface shared recovery reads, plus recorded inputs."""

    def __init__(self, frames, start, *, on_key=None, clock=None,
                 fail_frame=None, fail_key=None):
        self.frames = frames
        self.state = start
        self.on_key = on_key
        self.clock = clock
        self.fail_frame = fail_frame
        self.fail_key = fail_key
        self.enabled = True
        self.exit_set = False
        self.foreground = True
        self.keys = []
        self.move_calls = []
        self.click_calls = []
        self.sleeps = []
        self.frame_reads = []

    def next_frame(self):
        self.frame_reads.append(self.state)
        if self.fail_frame is not None:
            raise self.fail_frame
        return self.frames[self.state]

    def send_key(self, key, **kwargs):
        self.keys.append(key)
        if self.fail_key is not None:
            raise self.fail_key
        if self.on_key is not None:
            self.state = self.on_key(self.state, key)

    def move_relative(self, x, y):
        self.move_calls.append((x, y))

    def click_relative(self, x, y, **kwargs):
        self.click_calls.append((x, y, kwargs))

    def scroll_relative(self, x, y, count):
        self.click_calls.append(("scroll", x, y, count))

    def sleep(self, seconds):
        self.sleeps.append(float(seconds))
        if self.clock is not None:
            self.clock.now += float(seconds)

    def exit_is_set(self):
        return self.exit_set

    def _is_foreground(self):
        return self.foreground

    def _input_guard_check(self):
        return True, "", ""


class ClassifierTests(unittest.TestCase):
    def test_receipt_templates_are_recognised_native_and_at_720p(self):
        fallback = Mock(side_effect=AssertionError("resting classifier must not run"))
        with patch.object(navigation.daily_navigation, "classify_frame", fallback):
            for size in (None, (1280, 720)):
                with self.subTest(size=size):
                    observation = navigation.classify_workshop(
                        coffee_frame("exit", "again", size=size))
                    self.assertEqual(observation.page, RECEIPT)
        fallback.assert_not_called()

    def test_daily_and_peak_menu_templates_are_recognised_native_and_720p(self):
        fallback = Mock(side_effect=AssertionError("resting classifier must not run"))
        with patch.object(navigation.daily_navigation, "classify_frame", fallback):
            for keys, detail in ((("daily",), "daily"),
                                 (("peak", "peakstart"), "peak")):
                for size in (None, (1280, 720)):
                    with self.subTest(keys=keys, size=size):
                        observation = navigation.classify_workshop(
                            coffee_frame(*keys, size=size))
                        self.assertEqual(observation.page, COFFEE_MENU)
                        self.assertEqual(observation.detail, detail)
        fallback.assert_not_called()

    def _classified_with_scores(self, scores):
        with patch.object(navigation.vision, "match",
                          side_effect=lambda frame, key: float(scores.get(key, 0.0))), \
                patch.object(navigation.daily_navigation, "classify_frame",
                             return_value=PageObservation(UNKNOWN)):
            return navigation.classify_workshop(np.zeros((1080, 1920, 3), dtype=np.uint8))

    def test_menu_thresholds_are_strict_and_peak_needs_both_templates(self):
        cases = (
            ({"daily": 0.79}, UNKNOWN),
            ({"daily": 0.791}, COFFEE_MENU),
            ({"peak": 0.851, "peakstart": 0.851}, COFFEE_MENU),
            ({"peak": 0.851, "peakstart": 0.85}, UNKNOWN),
            ({"peak": 0.85, "peakstart": 0.9}, UNKNOWN),
        )
        for scores, expected in cases:
            with self.subTest(scores=scores):
                self.assertEqual(self._classified_with_scores(scores).page, expected)

    def test_receipt_uses_the_engine_thresholds_exactly(self):
        receipt_border = {"exit": 0.801, "again": 0.781,
                          "claim": 0.75, "claim3": 0.75, "refill": 0.8}
        cases = (
            (receipt_border, RECEIPT),
            ({"exit": 0.9, "again": 0.9, "failed": 0.84}, RECEIPT),
            ({"exit": 0.8, "again": 0.9}, UNKNOWN),
            ({"exit": 0.9, "again": 0.78}, UNKNOWN),
            ({"exit": 0.9, "again": 0.9, "claim": 0.751}, UNKNOWN),
            ({"exit": 0.9, "again": 0.9, "claim3": 0.751}, UNKNOWN),
            ({"exit": 0.9, "again": 0.9, "refill": 0.801}, UNKNOWN),
            ({"exit": 0.9, "again": 0.9, "failed": 0.841}, UNKNOWN),
            ({"exit": 0.9, "again": 0.9, "done": 0.801}, UNKNOWN),
            ({"exit": 0.9, "again": 0.9, "rating": 0.801}, UNKNOWN),
            ({"exit": 0.9, "again": 0.9, "beans": 0.781}, UNKNOWN),
            ({"exit": 0.9, "again": 0.9, "mix": 0.781}, UNKNOWN),
            ({"exit": 0.9, "again": 0.9, "heat": 0.751}, UNKNOWN),
            ({"exit": 0.9, "again": 0.9, "foam": 0.691}, UNKNOWN),
            ({"exit": 0.9, "again": 0.9, "paused": 0.751}, UNKNOWN),
        )
        for scores, expected in cases:
            with self.subTest(scores=scores):
                self.assertEqual(self._classified_with_scores(scores).page, expected)

    def test_in_progress_reward_and_result_frames_never_become_a_menu(self):
        with patch.object(navigation.daily_navigation, "classify_frame",
                          return_value=PageObservation(UNKNOWN)):
            cases = (
                ("beans",), ("daily", "beans"), ("mix",), ("heat",), ("foam",),
                ("paused", "daily"), ("claim3",), ("daily", "claim3"),
                ("daily", "claim"), ("daily", "refill"),
                ("failed", "exit", "again"),
                ("done", "rating", "peak", "peakstart"),
            )
            for keys in cases:
                with self.subTest(keys=keys):
                    observation = navigation.classify_workshop(coffee_frame(*keys))
                    self.assertEqual(observation.page, UNKNOWN)
                    self.assertEqual(observation.detail, "coffee_busy_or_result")

    def test_invalid_or_unrecognised_frames_are_unknown(self):
        with patch.object(navigation.daily_navigation, "classify_frame",
                          return_value=PageObservation(UNKNOWN)):
            for frame in (None, np.zeros((100, 100, 3), dtype=np.uint8),
                          np.zeros((1080, 1920, 3), dtype=np.uint8)):
                with self.subTest(shape=getattr(frame, "shape", None)):
                    self.assertEqual(navigation.classify_workshop(frame).page, UNKNOWN)

    def test_only_shared_resting_pages_are_accepted_from_the_fallback(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        task = object()
        with patch.object(navigation.vision, "match", return_value=0.0):
            for page, expected in ((WORLD, WORLD), (MENU, MENU),
                                   ("training", UNKNOWN), ("roam", UNKNOWN),
                                   ("got", UNKNOWN), ("estate_report", UNKNOWN)):
                with self.subTest(page=page):
                    fallback = Mock(return_value=PageObservation(page))
                    with patch.object(navigation.daily_navigation, "classify_frame",
                                      fallback):
                        observation = navigation.classify_workshop(frame, task=task)
                    self.assertEqual(observation.page, expected)
                    fallback.assert_called_once_with(frame, task=task)

    def test_fallback_error_is_unknown_but_cancellation_propagates(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        with patch.object(navigation.vision, "match", return_value=0.0):
            with patch.object(navigation.daily_navigation, "classify_frame",
                              side_effect=RuntimeError("reader unavailable")):
                observation = navigation.classify_workshop(frame)
            self.assertEqual(observation.page, UNKNOWN)
            self.assertEqual(observation.detail, "resting_classifier_error")
            error = TaskDisabledException("stop while classifying")
            with patch.object(navigation.daily_navigation, "classify_frame", side_effect=error):
                with self.assertRaises(TaskDisabledException) as raised:
                    navigation.classify_workshop(frame)
            self.assertIs(raised.exception, error)


class DelegationTests(unittest.TestCase):
    def test_only_back_actions_are_whitelisted_for_the_two_coffee_pages(self):
        self.assertEqual(dict(navigation.WORKSHOP_ACTIONS),
                         {RECEIPT: BACK, COFFEE_MENU: BACK})
        self.assertEqual(set(navigation.WORKSHOP_ACTIONS.values()), {BACK})
        for forbidden in (UNKNOWN, WORLD, MENU, "coffee", "claim", "dismiss"):
            self.assertNotIn(forbidden, navigation.WORKSHOP_ACTIONS)
        with self.assertRaises(TypeError):
            navigation.WORKSHOP_ACTIONS["other"] = BACK

    def test_leave_workshop_delegates_once_to_shared_return_home(self):
        sentinel = NavigationResult(True, RECEIPT, WORLD, (), "", "")
        shared = Mock(return_value=sentinel)
        task = object()
        observation = PageObservation(RECEIPT)
        with patch.object(navigation.daily_navigation, "return_home", shared), \
                patch.object(navigation, "classify_workshop",
                             return_value=observation) as classify:
            result = navigation.leave_workshop(task)
            self.assertIs(result, sentinel)
            self.assertTrue(result.returned_home)
            self.assertIsInstance(result.reason, str)
            classifier = shared.call_args.kwargs["classify"]
            frame = object()
            self.assertIs(classifier(frame), observation)
            classify.assert_called_once_with(frame, task=task)
        shared.assert_called_once()
        kwargs = shared.call_args.kwargs
        self.assertEqual(set(kwargs), {"task", "classify", "actions"})
        self.assertIs(kwargs["task"], task)
        self.assertEqual(dict(kwargs["actions"]), {RECEIPT: BACK, COFFEE_MENU: BACK})

    def test_shared_false_result_and_reason_are_returned_unchanged(self):
        sentinel = NavigationResult(False, RECEIPT, RECEIPT, (), "no_progress",
                                    "still on receipt")
        with patch.object(navigation.daily_navigation, "return_home",
                          return_value=sentinel) as shared:
            result = navigation.leave_workshop(object())
        self.assertIs(result, sentinel)
        self.assertFalse(result.returned_home)
        self.assertEqual(result.reason, "no_progress")
        shared.assert_called_once()


class LeaveWorkshopFlowTests(unittest.TestCase):
    def run_leave(self, task, clock=None, fallback=None):
        clock = clock or FakeClock()
        fallback = fallback or (lambda frame, *, task=None: PageObservation(UNKNOWN))
        with patch.object(navigation.daily_navigation, "classify_frame", fallback), \
                patch.object(navigation.daily_navigation.time, "monotonic", clock):
            return navigation.leave_workshop(task)

    def world_fallback(self, frame, *, task=None):
        # The synthetic world frame is a bright flat canvas; coffee frames are
        # black with only a few pasted templates, so their mean stays small.
        if float(np.asarray(frame).mean()) >= 20.0:
            return PageObservation(WORLD)
        return PageObservation(UNKNOWN)

    def test_receipt_to_menu_to_world_confirms_with_two_semantic_backs(self):
        clock = FakeClock()
        frames = {
            "receipt": coffee_frame("exit", "again"),
            "menu": coffee_frame("daily"),
            "world": np.full((1080, 1920, 3), 50, dtype=np.uint8),
        }
        task = FramesTask(frames, "receipt", clock=clock,
                          on_key=lambda state, key: {"receipt": "menu", "menu": "world"}[state])
        with patch("src.coffee.engine.CoffeeEngine.run", side_effect=AssertionError("engine")):
            result = self.run_leave(task, clock, self.world_fallback)
        self.assertTrue(result.returned_home)
        self.assertEqual(result.reason, "")
        self.assertEqual(result.start_page, RECEIPT)
        self.assertEqual(result.end_page, WORLD)
        self.assertEqual([(step.action, step.page, step.observed_after)
                          for step in result.steps],
                         [(BACK, RECEIPT, COFFEE_MENU), (BACK, COFFEE_MENU, WORLD)])
        self.assertTrue(all(step.target is None for step in result.steps))
        self.assertEqual(task.keys, [keybindings.key_for("back")] * 2)
        self.assertEqual(task.move_calls, [])
        self.assertEqual(task.click_calls, [])
        self.assertEqual(task.sleeps, [0.25, 0.25])

    def test_already_at_world_or_main_menu_returns_without_any_input(self):
        for page in (WORLD, MENU):
            with self.subTest(page=page):
                clock = FakeClock()
                task = FramesTask({"home": np.zeros((1080, 1920, 3), dtype=np.uint8)},
                                  "home", clock=clock)
                called = []

                def fallback(frame, *, task=None, page=page):
                    called.append(page)
                    return PageObservation(page)

                result = self.run_leave(task, clock, fallback)
                self.assertTrue(result.returned_home)
                self.assertEqual(result.start_page, page)
                self.assertEqual(result.end_page, page)
                self.assertEqual(result.steps, ())
                self.assertEqual(result.reason, "")
                self.assertEqual(task.frame_reads, ["home"])
                self.assertEqual(called, [page])
                self.assertEqual(task.keys, [])
                self.assertEqual(task.move_calls, [])
                self.assertEqual(task.click_calls, [])
                self.assertEqual(task.sleeps, [])

    def test_unknown_page_polls_without_input_then_fails_with_reason(self):
        clock = FakeClock()
        task = FramesTask({"unknown": np.zeros((1080, 1920, 3), dtype=np.uint8)},
                          "unknown", clock=clock)
        result = self.run_leave(task, clock)
        self.assertFalse(result.returned_home)
        self.assertIsInstance(result.reason, str)
        self.assertEqual(result.reason, "unrecognized_page")
        self.assertTrue(result.detail)
        self.assertEqual(result.start_page, UNKNOWN)
        self.assertEqual(result.end_page, UNKNOWN)
        self.assertEqual(result.steps, ())
        self.assertEqual(task.keys, [])
        self.assertEqual(task.move_calls, [])
        self.assertEqual(task.click_calls, [])
        self.assertEqual(set(task.sleeps), {0.25})
        self.assertGreaterEqual(len(task.frame_reads), 2)

    def test_busy_coffee_shop_page_gets_no_input_and_no_menu_fallback(self):
        clock = FakeClock()
        task = FramesTask({"busy": coffee_frame("daily", "beans")}, "busy", clock=clock)
        fallback = Mock(side_effect=AssertionError("busy coffee page must stay unknown"))
        result = self.run_leave(task, clock, fallback)
        self.assertFalse(result.returned_home)
        self.assertEqual(result.reason, "unrecognized_page")
        self.assertEqual(result.start_page, UNKNOWN)
        self.assertEqual(result.steps, ())
        self.assertEqual(task.keys, [])
        self.assertEqual(task.move_calls, [])
        self.assertEqual(task.click_calls, [])
        fallback.assert_not_called()

    def test_repeated_press_without_fresh_world_confirmation_never_claims_home(self):
        clock = FakeClock()
        task = FramesTask({"receipt": coffee_frame("exit", "again")}, "receipt",
                          clock=clock)
        result = self.run_leave(task, clock, self.world_fallback)
        self.assertFalse(result.returned_home)
        self.assertEqual(result.reason, "no_progress")
        self.assertTrue(result.detail)
        self.assertEqual(result.start_page, RECEIPT)
        self.assertEqual(result.end_page, RECEIPT)
        self.assertEqual(len(result.steps), 2)
        self.assertEqual([(step.action, step.page, step.observed_after)
                          for step in result.steps],
                         [(BACK, RECEIPT, RECEIPT), (BACK, RECEIPT, RECEIPT)])
        self.assertEqual(task.keys, [keybindings.key_for("back")] * 2)
        self.assertEqual(task.click_calls, [])

    def test_receipt_that_becomes_unknown_gets_no_further_input(self):
        clock = FakeClock()
        frames = {"receipt": coffee_frame("exit", "again"),
                  "unknown": np.zeros((1080, 1920, 3), dtype=np.uint8)}
        task = FramesTask(frames, "receipt", clock=clock,
                          on_key=lambda state, key: "unknown")
        result = self.run_leave(task, clock, self.world_fallback)
        self.assertFalse(result.returned_home)
        self.assertEqual(result.reason, "unrecognized_page")
        self.assertEqual(result.end_page, UNKNOWN)
        self.assertEqual(len(result.steps), 1)
        self.assertEqual(result.steps[0].observed_after, UNKNOWN)
        self.assertEqual(task.keys, [keybindings.key_for("back")])
        self.assertEqual(task.click_calls, [])

    def test_disabled_task_is_reported_stopped_without_input(self):
        clock = FakeClock()
        task = FramesTask({"receipt": coffee_frame("exit", "again")}, "receipt",
                          clock=clock)
        task.enabled = False
        result = self.run_leave(task, clock, self.world_fallback)
        self.assertFalse(result.returned_home)
        self.assertEqual(result.reason, "stopped")
        self.assertEqual(result.steps, ())
        self.assertEqual(task.keys, [])
        self.assertEqual(task.click_calls, [])

    def test_cancellation_during_capture_press_or_classification_propagates(self):
        for where in ("capture", "press", "fallback"):
            with self.subTest(where=where):
                clock = FakeClock()
                error = TaskDisabledException(f"cancelled during {where}")
                if where == "fallback":
                    error = FinishedException("finished during classification")
                    task = FramesTask({"blank": np.zeros((1080, 1920, 3), dtype=np.uint8)},
                                      "blank", clock=clock)

                    def fallback(frame, *, task=None, error=error):
                        raise error
                    with self.assertRaises(type(error)) as raised:
                        self.run_leave(task, clock, fallback)
                else:
                    task = FramesTask(
                        {"receipt": coffee_frame("exit", "again")}, "receipt",
                        clock=clock,
                        fail_frame=error if where == "capture" else None,
                        fail_key=error if where == "press" else None,
                    )
                    with self.assertRaises(TaskDisabledException) as raised:
                        self.run_leave(task, clock, self.world_fallback)
                self.assertIs(raised.exception, error)
                self.assertEqual(task.click_calls, [])
                if where == "capture":
                    self.assertEqual(task.keys, [])


if __name__ == "__main__":
    unittest.main()
