"""Offline contract tests for the shared daily page-recovery module.

All frames are composed from the public UI templates (or solid tagged frames
for injected classifiers).  Fake sessions only record calls; no test sends
input to the game, reads live frames or depends on wall-clock time.
"""
from types import SimpleNamespace
import unittest

import cv2
import numpy as np
from ok.task.exceptions import FinishedException, TaskDisabledException

from src import keybindings
from src.daily_navigation import (
    BACK, DEFAULT_ACTIONS, DISMISS, DISMISS_POINT, MENU, RESTING_PAGES, UNKNOWN,
    WORLD, NavigationBlocked, NavigationResult, NavigationStep, PageObservation,
    classify_frame, return_home,
)
from tests.TestDailyRewards import T, blank, got, got_large, menu, pass_frame, plan_frame, put, roam, world


def template_frame(*keys):
    image = blank()
    for key in keys:
        put(image, key)
    return image


def tagged(code):
    """A valid BGR frame whose centre pixel names a page for an injected classifier."""
    image = np.zeros((720, 1280, 3), np.uint8)
    image[360, 640, 0] = code
    return image


TAGGED_NAMES = {1: "unknown_a", 2: WORLD, 3: "mystery", 4: "a", 5: "b", 6: "workshop"}


def tagged_classifier(image):
    code = int(image[360, 640, 0])
    return TAGGED_NAMES.get(code, UNKNOWN)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FakeSession:
    """TaskRewardsSession-shaped double whose page changes only on input."""

    def __init__(self, frames, initial, transitions=None, *, stopped=False,
                 foreground=True, input_ready=True, capture_error=None, clock=None):
        self.frames = frames
        self.current = initial
        self.transitions = transitions or {}
        self._stopped = stopped
        self._foreground = foreground
        self._input_ready = input_ready
        self.capture_error = capture_error
        self.clock = clock or Clock()
        self.events = []
        self.captures = 0
        self.presses = []
        self.clicks = []
        self.sleeps = []
        self.geometries = []

    @staticmethod
    def _value(value, session, *args):
        return value(session, *args) if callable(value) else value

    def capture(self):
        self.captures += 1
        self.events.append("capture")
        error = self._value(self.capture_error, self)
        if error is not None:
            raise error
        return self.frames[self.current]

    def _advance(self, action, sent):
        planned = self.transitions.get(action, {}).get(self.current, self.current)
        if isinstance(planned, list):
            planned = planned.pop(0)
        if callable(planned):
            planned = planned(self, sent)
        if isinstance(planned, BaseException):
            raise planned
        self.current = planned

    def press(self, key):
        self.events.append("press")
        self.presses.append(key)
        self._advance(BACK, key)

    def click(self, x, y):
        self.events.append("click")
        self.clicks.append((x, y))
        self._advance(DISMISS, (x, y))

    def sleep(self, seconds):
        self.events.append("sleep")
        self.sleeps.append(seconds)
        self.clock.now += seconds

    def stopped(self):
        self.events.append("stopped")
        return bool(self._value(self._stopped, self))

    def foreground(self):
        self.events.append("foreground")
        return bool(self._value(self._foreground, self))

    def input_ready(self):
        self.events.append("input_ready")
        return self._value(self._input_ready, self)

    def set_frame_geometry(self, geometry):
        self.geometries.append(geometry)


class BareSession:
    """Session exposing capture/press/sleep only: no guard hooks at all."""

    def __init__(self, frames, initial):
        self.frames = frames
        self.current = initial
        self.presses = []

    def capture(self):
        return self.frames[self.current]

    def press(self, key):
        self.presses.append(key)

    def sleep(self, seconds):
        pass


class FakeTask:
    """Small BaseTask surface consumed by TaskRewardsSession."""

    def __init__(self, frames, initial="roam", *, enabled=True, foreground=True,
                 guard=None, exit_set=False):
        self.frames = frames
        self.current = initial
        self.enabled = enabled
        self._foreground_flag = foreground
        self._guard = guard
        self._exit_set = exit_set
        self.paused = False
        self.exit_calls = 0
        self.keys = []
        self.key_kwargs = []
        self.clicks = []
        self.sleeps = []

    def next_frame(self):
        return self.frames[self.current]

    def send_key(self, key, **kwargs):
        self.keys.append(key)
        self.key_kwargs.append(kwargs)
        if self.current == "roam":
            self.current = "world"

    def move_relative(self, x, y):
        pass

    def click_relative(self, x, y, **kwargs):
        self.clicks.append((x, y, kwargs))

    def scroll_relative(self, x, y, count):
        pass

    def sleep(self, seconds):
        self.sleeps.append(seconds)

    def exit_is_set(self):
        self.exit_calls += 1
        return self._exit_set

    def _is_foreground(self):
        return self._foreground_flag

    def _input_guard_check(self):
        if self._guard is None:
            return True, "", ""
        return self._guard


class RestingPageTests(unittest.TestCase):
    def test_world_and_menu_succeed_with_one_fresh_frame_and_zero_input(self):
        for initial, frames, classifier in (
            ("world", {"world": world()}, None),
            ("menu", {"menu": menu()}, None),
            ("world", {"world": tagged(2)}, lambda image: WORLD),
            ("menu", {"menu": tagged(2)}, lambda image: MENU),
            ("world", {"world": tagged(2)}, lambda image: PageObservation(WORLD, "fresh")),
        ):
            with self.subTest(initial=initial):
                session = FakeSession(frames, initial, stopped=True)
                result = return_home(session=session, classify=classifier,
                                     clock=session.clock)
                self.assertIsInstance(result, NavigationResult)
                self.assertTrue(result.returned_home)
                self.assertEqual((result.start_page, result.end_page), (initial, initial))
                self.assertEqual(result.steps, ())
                self.assertEqual(result.reason, "")
                self.assertEqual(session.captures, 1)
                self.assertEqual(session.presses, [])
                self.assertEqual(session.clicks, [])
                self.assertNotIn("foreground", session.events)
                self.assertNotIn("input_ready", session.events)

    def test_default_classifier_recognises_real_template_world_and_menu(self):
        for initial, image in (("world", world()), ("menu", menu())):
            with self.subTest(initial=initial):
                self.assertEqual(classify_frame(image).page, initial)
                session = FakeSession({initial: image}, initial)
                result = return_home(session=session, clock=session.clock)
                self.assertTrue(result.returned_home)
                self.assertEqual(session.captures, 1)
                self.assertEqual(session.presses, [])


class DefaultActionsTests(unittest.TestCase):
    def test_got_dismiss_clicks_empty_point_and_confirms_world(self):
        session = FakeSession({"got": got(), "world": world()}, "got",
                              {DISMISS: {"got": "world"}})
        result = return_home(session=session, clock=session.clock)
        self.assertTrue(result.returned_home)
        self.assertEqual((result.start_page, result.end_page), ("got", WORLD))
        self.assertEqual(result.steps, (
            NavigationStep(DISMISS, "got", DISMISS_POINT, WORLD),
        ))
        self.assertEqual(session.clicks, [(640, 661)])
        self.assertEqual(session.presses, [])
        self.assertEqual(session.captures, 2)
        self.assertLess(session.events.index("input_ready"), session.events.index("click"))
        self.assertIn("sleep", session.events[session.events.index("click") + 1:])

    def test_large_got_overlay_is_also_dismissed_not_backed(self):
        self.assertEqual(classify_frame(got_large()).page, "got")

    def test_default_back_pages_use_semantic_back_key_once(self):
        training = template_frame("todo", "training", "training_side")
        cases = (
            ("roam", roam()),
            ("plan", plan_frame()),
            ("pass_tasks", pass_frame("pass_tasks")),
            ("pass_track", pass_frame("pass_track")),
            ("training", training),
        )
        for page, image in cases:
            with self.subTest(page=page):
                self.assertEqual(classify_frame(image).page, page)
                session = FakeSession({page: image, WORLD: world()}, page,
                                      {BACK: {page: WORLD}})
                result = return_home(session=session, clock=session.clock)
                self.assertTrue(result.returned_home)
                self.assertEqual((result.start_page, result.end_page), (page, WORLD))
                self.assertEqual(result.steps, (
                    NavigationStep(BACK, page, None, WORLD),
                ))
                self.assertEqual(session.presses, [keybindings.key_for("back")])
                self.assertEqual(session.clicks, [])
                self.assertLess(session.events.index("input_ready"), session.events.index("press"))

    def test_defaults_never_include_claim_or_confirmation_pages(self):
        for page in ("detail", "claim", "result", "estate_estate", "coffee_workshop", "gift_shop"):
            self.assertNotIn(page, DEFAULT_ACTIONS)
        self.assertEqual(set(DEFAULT_ACTIONS.values()), {BACK, DISMISS})
        self.assertEqual(RESTING_PAGES, frozenset((WORLD, MENU)))

    def test_estate_report_is_back_only_never_one_key_click(self):
        self.assertEqual(DEFAULT_ACTIONS["estate_report"], BACK)
        session = FakeSession({"report": tagged(2), WORLD: tagged(2)}, "report",
                              {BACK: {"report": WORLD}})
        result = return_home(session=session,
                             classify=lambda image: "estate_report" if session.current == "report" else WORLD,
                             clock=session.clock)
        self.assertTrue(result.returned_home)
        self.assertEqual(session.presses, [keybindings.key_for("back")])
        self.assertEqual(session.clicks, [])
        self.assertEqual(result.steps[0].action, BACK)

    def test_gift_profile_is_back_only_never_gift_or_leave_click(self):
        self.assertEqual(DEFAULT_ACTIONS["gift_profile"], BACK)
        session = FakeSession({"profile": tagged(2), WORLD: tagged(2)}, "profile",
                              {BACK: {"profile": WORLD}})
        result = return_home(session=session,
                             classify=lambda image: "gift_profile" if session.current == "profile" else WORLD,
                             clock=session.clock)
        self.assertTrue(result.returned_home)
        self.assertEqual((result.start_page, result.end_page), ("gift_profile", WORLD))
        self.assertEqual(session.presses, [keybindings.key_for("back")])
        self.assertEqual(session.clicks, [])
        self.assertEqual(result.steps[0].action, BACK)


class ClassificationContractTests(unittest.TestCase):
    def test_injected_classifier_may_return_reader_objects(self):
        got_view = SimpleNamespace(page="estate_report", detail="ocr title")
        for value, expected in ((got_view, "estate_report"), (None, UNKNOWN),
                                ("", UNKNOWN), (" World ", WORLD), (SimpleNamespace(kind="got"), "got")):
            with self.subTest(value=value):
                session = FakeSession({"x": tagged(2)}, "x")
                if expected in (WORLD, "estate_report", "got"):
                    session.transitions = {BACK: {"x": WORLD}, DISMISS: {"x": WORLD}}
                result = return_home(session=session, classify=lambda image, v=value: v,
                                     clock=session.clock, unrecognized_grace=0)
                self.assertEqual(result.start_page, expected)

    def test_estate_ocr_fallback_only_maps_confirmed_report(self):
        from unittest.mock import patch

        task = FakeTask({}, guard=True)
        task.ocr = lambda **kwargs: []
        from src.estate import REPORT

        report = SimpleNamespace(view=SimpleNamespace(page=REPORT))
        with patch("src.estate_reader.EstateReader") as reader:
            reader.return_value.read.return_value = report
            observed = classify_frame(blank(), task=task)
        self.assertEqual(observed.page, "estate_report")
        reader.return_value.read.assert_called_once()

    def test_gift_ocr_fallback_only_maps_confirmed_profile(self):
        from unittest.mock import patch

        task = FakeTask({}, guard=True)
        task.ocr = lambda **kwargs: []
        estate_other = SimpleNamespace(view=SimpleNamespace(page="OTHER"))
        with patch("src.estate_reader.EstateReader") as estate, \
                patch("src.daily_gift_reader.GiftReader") as gift:
            estate.return_value.read.return_value = estate_other
            gift.return_value.read.return_value = SimpleNamespace(kind="profile")
            observed = classify_frame(blank(), task=task)
            self.assertEqual(observed.page, "gift_profile")
            gift.return_value.read.assert_called_once()
            # Other gift sub-pages are not implicitly declared as Esc-safe.
            for kind in ("shop", "bag", "selected", "gift_dialog", "office"):
                gift.return_value.read.return_value = SimpleNamespace(kind=kind)
                self.assertEqual(classify_frame(blank(), task=task).page, UNKNOWN)

    def test_default_classifier_rejects_non_aspect_and_unknown(self):
        self.assertEqual(classify_frame(np.zeros((800, 1280, 3), np.uint8)).page, UNKNOWN)
        self.assertEqual(classify_frame(blank()).page, UNKNOWN)
        self.assertEqual(classify_frame(None).page, UNKNOWN)


class CustomActionsAndUnknownTests(unittest.TestCase):
    FIELDS = {1: tagged(1), 2: tagged(2), 3: tagged(3), 6: tagged(6)}

    def test_explicit_custom_page_back_and_override_merge(self):
        session = FakeSession({6: self.FIELDS[6], WORLD: self.FIELDS[2]}, 6,
                              {BACK: {6: WORLD}})
        result = return_home(session=session, classify=tagged_classifier,
                             actions={"workshop": BACK}, clock=session.clock)
        self.assertTrue(result.returned_home)
        self.assertEqual(result.start_page, "workshop")
        self.assertEqual(session.presses, [keybindings.key_for("back")])
        self.assertEqual(session.clicks, [])

    def test_known_but_undeclared_page_is_unsupported_without_input(self):
        session = FakeSession({6: self.FIELDS[6], WORLD: self.FIELDS[2]}, 6)
        result = return_home(session=session, classify=tagged_classifier, clock=session.clock)
        self.assertFalse(result.returned_home)
        self.assertEqual((result.reason, result.start_page, result.end_page),
                         ("unsupported_page", "workshop", "workshop"))
        self.assertEqual(result.steps, ())
        self.assertEqual((session.captures, session.presses, session.clicks), (1, [], []))

    def test_unknown_page_polls_read_only_then_fails_unrecognized(self):
        session = FakeSession({1: self.FIELDS[1]}, 1)
        result = return_home(session=session, classify=lambda image: None,
                             clock=session.clock, unrecognized_grace=0.5,
                             poll=0.25, timeout=10)
        self.assertFalse(result.returned_home)
        self.assertEqual((result.reason, result.start_page, result.end_page),
                         ("unrecognized_page", UNKNOWN, UNKNOWN))
        self.assertEqual(result.steps, ())
        self.assertEqual(session.captures, 3)
        self.assertEqual(session.sleeps, [0.25, 0.25])
        self.assertAlmostEqual(session.clock.now, 0.5)
        self.assertEqual((session.presses, session.clicks), ([], []))

    def test_unknown_page_can_resolve_read_only_to_resting_without_input(self):
        session = FakeSession({1: self.FIELDS[1], 2: self.FIELDS[2]}, 1)
        calls = []

        def classifier(image):
            calls.append(1)
            if len(calls) == 1:
                return ""
            session.current = WORLD
            return WORLD

        result = return_home(session=session, classify=classifier, clock=session.clock)
        self.assertTrue(result.returned_home)
        self.assertEqual((result.start_page, result.end_page), (UNKNOWN, WORLD))
        self.assertEqual(result.steps, ())
        self.assertEqual(session.captures, 2)
        self.assertEqual(session.sleeps, [0.25])
        self.assertEqual((session.presses, session.clicks), ([], []))

    def test_unknown_then_recognised_page_waits_for_stable_back_page(self):
        calls = []

        def classifier(image):
            calls.append(1)
            if len(calls) == 1:
                session.current = "roam"
                return None
            return WORLD if session.current == WORLD else "roam"

        session = FakeSession({"x": tagged(2), "roam": roam(), WORLD: world()}, "x",
                              {BACK: {"roam": WORLD}})
        result = return_home(session=session, classify=classifier, actions={"roam": BACK},
                             clock=session.clock)
        self.assertTrue(result.returned_home)
        self.assertEqual([step.page for step in result.steps], ["roam"])
        self.assertEqual(result.start_page, UNKNOWN)

    def test_invalid_actions_and_arguments_raise_value_error(self):
        session = FakeSession({"world": world()}, WORLD)
        for actions in ({WORLD: BACK}, {MENU: BACK}, {UNKNOWN: BACK}, {"roam": "claim"}, {"roam": "F"}):
            with self.subTest(actions=actions), self.assertRaises(ValueError):
                return_home(session=session, actions=actions)
        for kwargs in ({"task": None, "session": None}, {"session": session, "timeout": 0},
                       {"session": session, "poll": 0}, {"session": session, "unrecognized_grace": -1},
                       {"session": session, "max_attempts": 0}, {"session": session, "max_steps": 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                return_home(**kwargs)


class GuardTests(unittest.TestCase):
    FRAMES = {"roam": roam(), WORLD: world()}
    TRANSITIONS = {BACK: {"roam": WORLD}}

    def make(self, **kwargs):
        session = FakeSession(self.FRAMES, "roam", self.TRANSITIONS, **kwargs)
        return session

    def test_stopped_before_any_action_sends_nothing(self):
        session = self.make(stopped=True)
        result = return_home(session=session, clock=session.clock)
        self.assertFalse(result.returned_home)
        self.assertEqual((result.reason, result.end_page), ("stopped", "roam"))
        self.assertEqual((session.captures, session.presses, session.clicks), (1, [], []))
        self.assertNotIn("foreground", session.events)
        self.assertNotIn("input_ready", session.events)

    def test_foreground_refusal_sends_nothing(self):
        session = self.make(foreground=False)
        result = return_home(session=session, clock=session.clock)
        self.assertFalse(result.returned_home)
        self.assertEqual((result.reason, result.end_page), ("foreground", "roam"))
        self.assertEqual((session.presses, session.clicks), ([], []))
        self.assertEqual(session.events.count("foreground"), 1)
        self.assertNotIn("input_ready", session.events)

    def test_input_guard_forms_and_details_are_preserved(self):
        cases = (
            (False, "guard", "输入守卫拒绝"),
            (None, "", ""),
            ((False, "user_input", "用户占用输入"), "user_input", "用户占用输入"),
            (SimpleNamespace(ok=False, code="keys_held", detail="按键被占用"), "keys_held", "按键被占用"),
            (SimpleNamespace(ok=False, reason="paused", message="已暂停"), "paused", "已暂停"),
        )
        for decision, reason, detail in cases:
            with self.subTest(decision=decision):
                session = self.make(input_ready=decision)
                result = return_home(session=session, clock=session.clock)
                if reason or detail:
                    self.assertFalse(result.returned_home)
                    self.assertEqual((result.reason, result.detail), (reason, detail))
                    self.assertEqual((session.presses, session.clicks), ([], []))
                else:
                    self.assertTrue(result.returned_home)
                    self.assertEqual(len(session.presses), 1)

    def test_custom_guard_false_exception_and_blocked_fail_closed(self):
        for decision, reason in ((False, "guard"), ((False, "custom", "no"), "custom"),
                                 (SimpleNamespace(ok=False, code="blocked", detail="x"), "blocked")):
            with self.subTest(decision=decision):
                session = self.make()
                result = return_home(session=session, clock=session.clock, guard=lambda d=decision: d)
                self.assertFalse(result.returned_home)
                self.assertEqual(result.reason, reason)
                self.assertEqual((session.presses, session.clicks), ([], []))

        session = self.make()

        def broken():
            raise RuntimeError("probe exploded")

        result = return_home(session=session, clock=session.clock, guard=broken)
        self.assertEqual(output_tuple(result), (False, "guard_error", "roam"))
        self.assertEqual((session.presses, session.clicks), ([], []))

        session = self.make()

        def blocked():
            raise NavigationBlocked("foreground", "窗口被遮挡")

        result = return_home(session=session, clock=session.clock, guard=blocked)
        self.assertEqual((result.reason, result.detail), ("foreground", "窗口被遮挡"))
        self.assertEqual(session.presses, [])

    def test_stop_after_guard_recheck_blocks_send(self):
        session = self.make()

        def guard_marks_stopped():
            session._stopped = True
            return True

        result = return_home(session=session, clock=session.clock, guard=guard_marks_stopped)
        self.assertFalse(result.returned_home)
        self.assertEqual(result.reason, "stopped")
        self.assertEqual((session.presses, session.clicks), ([], []))

    def test_stop_after_action_prevents_retry_and_never_claims_success(self):
        session = FakeSession(self.FRAMES, "roam", {BACK: {"roam": "roam"}})

        def stop_on_press(session, key):
            session._stopped = True
            return "roam"

        session.transitions = {BACK: {"roam": stop_on_press}}
        result = return_home(session=session, clock=session.clock)
        self.assertFalse(result.returned_home)
        self.assertEqual((result.reason, result.end_page), ("stopped", "roam"))
        self.assertEqual(len(session.presses), 1)
        self.assertEqual(result.steps[0].observed_after, "roam")

    def test_stop_after_action_that_reached_world_still_confirms_true(self):
        session = FakeSession(self.FRAMES, "roam", {BACK: {"roam": "world"}})

        def stop_on_press(session, key):
            session._stopped = True
            return WORLD

        session.transitions = {BACK: {"roam": stop_on_press}}
        result = return_home(session=session, clock=session.clock)
        self.assertTrue(result.returned_home)
        self.assertEqual((result.end_page, len(result.steps), session.presses), (WORLD, 1, [keybindings.key_for("back")]))

    def test_bare_session_without_guard_hooks_fails_closed(self):
        session = BareSession(self.FRAMES, "roam")
        result = return_home(session=session, classify=lambda image: "roam",
                             clock=Clock(), sleep=lambda seconds: None)
        self.assertFalse(result.returned_home)
        self.assertEqual(result.reason, "guard_unavailable")
        self.assertEqual(session.presses, [])


class BoundedRetryTests(unittest.TestCase):
    FRAMES = {4: tagged(4), 5: tagged(5), WORLD: tagged(2)}

    def test_repeated_unchanged_page_fails_after_max_attempts(self):
        session = FakeSession({WORLD: self.FRAMES[WORLD], 4: self.FRAMES[4]}, 4,
                              {BACK: {4: 4}})
        result = return_home(session=session, classify=lambda image: "a",
                             actions={"a": BACK}, clock=session.clock, max_attempts=2)
        self.assertFalse(result.returned_home)
        self.assertEqual((result.reason, result.end_page), ("no_progress", "a"))
        self.assertEqual(len(session.presses), 2)
        self.assertEqual(len(result.steps), 2)
        self.assertEqual([step.observed_after for step in result.steps], ["a", "a"])
        self.assertEqual(session.captures, 3)
        self.assertEqual(session.clicks, [])

    def test_progress_resets_consecutive_attempts(self):
        session = FakeSession(self.FRAMES, 4, {BACK: {4: 5, 5: WORLD}})
        result = return_home(session=session, classify=tagged_classifier,
                             actions={"a": BACK, "b": BACK}, clock=session.clock,
                             max_attempts=1)
        self.assertTrue(result.returned_home)
        self.assertEqual([(step.page, step.observed_after) for step in result.steps],
                         [("a", "b"), ("b", WORLD)])
        self.assertEqual(len(session.presses), 2)

    def test_cycle_is_bounded_by_max_steps(self):
        session = FakeSession(self.FRAMES, 4, {BACK: {4: 5, 5: 4}})
        result = return_home(session=session, classify=tagged_classifier,
                             actions={"a": BACK, "b": BACK}, clock=session.clock,
                             max_attempts=5, max_steps=3)
        self.assertFalse(result.returned_home)
        self.assertEqual(result.reason, "no_progress")
        self.assertEqual(len(session.presses), 3)
        self.assertEqual(len(result.steps), 3)
        self.assertEqual(result.end_page, "b")

    def test_timeout_uses_injected_clock_and_stops_sending(self):
        session = FakeSession({WORLD: self.FRAMES[WORLD], 4: self.FRAMES[4]}, 4,
                              {BACK: {4: 4}})
        result = return_home(session=session, classify=lambda image: "a",
                             actions={"a": BACK}, clock=session.clock,
                             timeout=0.5, poll=0.25, max_attempts=100)
        self.assertFalse(result.returned_home)
        self.assertEqual((result.reason, result.end_page), ("timeout", "a"))
        self.assertEqual(len(session.presses), 2)
        self.assertAlmostEqual(session.clock.now, 0.5)
        self.assertEqual(len(result.steps), 2)

    def test_unknown_polling_cannot_exceed_global_timeout(self):
        session = FakeSession({1: tagged(1)}, 1)
        result = return_home(session=session, classify=lambda image: None,
                             clock=session.clock, timeout=0.5, poll=0.25,
                             unrecognized_grace=10)
        self.assertFalse(result.returned_home)
        self.assertEqual(result.reason, "timeout")
        self.assertEqual(session.captures, 3)
        self.assertEqual((session.presses, session.clicks), ([], []))


class FailureAndIntegrationTests(unittest.TestCase):
    def test_capture_none_error_and_invalid_frame_are_structured(self):
        class Broken(FakeSession):
            def capture(self):
                self.captures += 1
                raise RuntimeError("capture exploded")

        broken = Broken({}, UNKNOWN)
        result = return_home(session=broken, classify=lambda image: WORLD, clock=broken.clock)
        self.assertEqual(output_tuple(result), (False, "capture_error", UNKNOWN))
        self.assertIn("capture exploded", result.detail)
        self.assertEqual(broken.presses, [])

        none_session = FakeSession({"x": None}, "x")
        result = return_home(session=none_session, classify=lambda image: WORLD, clock=none_session.clock)
        self.assertEqual((result.returned_home, result.reason), (False, "capture_error"))
        self.assertEqual(none_session.presses, [])

        portrait = FakeSession({"x": np.zeros((800, 1280, 3), np.uint8)}, "x")
        result = return_home(session=portrait, classify=lambda image: WORLD, clock=portrait.clock)
        self.assertEqual((result.returned_home, result.reason), (False, "capture_error"))
        self.assertIn("16:9", result.detail)

    def test_classifier_error_is_structured_and_sends_nothing(self):
        session = FakeSession({"roam": roam()}, "roam")

        def broken(image):
            raise ValueError("bad classifier")

        result = return_home(session=session, classify=broken, clock=session.clock)
        self.assertEqual(output_tuple(result), (False, "classifier_error", UNKNOWN))
        self.assertIn("bad classifier", result.detail)
        self.assertEqual((session.presses, session.clicks), ([], []))

    def test_framework_cancellation_is_reraised_at_every_stage(self):
        cancel = TaskDisabledException("stop")
        session = FakeSession({"roam": roam()}, "roam", capture_error=cancel)
        with self.assertRaises(TaskDisabledException):
            return_home(session=session, classify=lambda image: "roam", clock=session.clock)

        session = FakeSession({"roam": roam()}, "roam")
        with self.assertRaises(TaskDisabledException):
            return_home(session=session, classify=lambda image: (_ for _ in ()).throw(TaskDisabledException("stop")),
                        clock=session.clock)

        session = FakeSession({"roam": roam(), WORLD: world()}, "roam",
                              {BACK: {"roam": FinishedException()}})
        with self.assertRaises(FinishedException):
            return_home(session=session, classify=lambda image: "roam", clock=session.clock)

    def test_raw_1080p_got_overlay_is_normalised_and_geometry_forwarded(self):
        large = cv2.resize(got(), (1920, 1080), interpolation=cv2.INTER_NEAREST)
        session = FakeSession({"got": large, WORLD: world()}, "got",
                              {DISMISS: {"got": WORLD}})
        result = return_home(session=session, clock=session.clock)
        self.assertTrue(result.returned_home)
        self.assertEqual(session.clicks, [DISMISS_POINT])
        self.assertEqual(len(session.geometries), 2)
        self.assertEqual(tuple(session.geometries[0].client_size), (1920, 1080))

    def test_task_only_default_adapter_uses_semantic_escape_key(self):
        task = FakeTask({"roam": roam(), WORLD: world()}, "roam")
        clock = Clock()
        task.sleep = lambda seconds: (task.sleeps.append(seconds), setattr(clock, "now", clock.now + seconds))
        result = return_home(task=task, clock=lambda: clock.now)
        self.assertTrue(result.returned_home)
        self.assertEqual((result.start_page, result.end_page), ("roam", WORLD))
        self.assertEqual(task.keys, [keybindings.key_for("back")])
        self.assertEqual(len(task.key_kwargs), 1)
        self.assertEqual(task.clicks, [])
        self.assertEqual(task.current, WORLD)

    def test_task_only_default_guard_honours_stop_foreground_and_guard_probe(self):
        clock = Clock()

        def task(**kwargs):
            t = FakeTask({"roam": roam(), WORLD: world()}, "roam", **kwargs)
            orig = t.sleep

            def sleeping(seconds):
                orig(seconds)
                clock.now += seconds

            t.sleep = sleeping
            return t

        disabled = task(enabled=False)
        result = return_home(task=disabled, clock=lambda: clock.now)
        self.assertEqual((result.returned_home, result.reason), (False, "stopped"))
        self.assertEqual(disabled.keys, [])

        exited = task(exit_set=True)
        result = return_home(task=exited, clock=lambda: clock.now)
        self.assertEqual((result.returned_home, result.reason), (False, "stopped"))
        self.assertEqual(exited.keys, [])

        unfocused = task(foreground=False)
        result = return_home(task=unfocused, clock=lambda: clock.now)
        self.assertEqual((result.returned_home, result.reason), (False, "foreground"))
        self.assertEqual(unfocused.keys, [])

        probed = task(guard=SimpleNamespace(ok=False, code="keys_held", detail="按键占用"))
        result = return_home(task=probed, clock=lambda: clock.now)
        self.assertEqual((result.returned_home, result.reason, result.detail),
                         (False, "keys_held", "按键占用"))
        self.assertEqual(probed.keys, [])

    def test_task_only_guard_waits_while_paused_and_never_sends_during_pause(self):
        clock = Clock()
        task = FakeTask({"roam": roam(), WORLD: world()}, "roam")
        task.paused = True
        events = []
        original_send = task.send_key

        def send_key(key, **kwargs):
            events.append(("send", task.paused))
            return original_send(key, **kwargs)

        def sleeping(seconds):
            task.sleeps.append(seconds)
            clock.now += seconds
            if task.paused:
                task.paused = False
                events.append(("resume", seconds))

        task.send_key = send_key
        task.sleep = sleeping
        result = return_home(task=task, clock=lambda: clock.now)
        self.assertTrue(result.returned_home)
        self.assertEqual(events[0][0], "resume")
        self.assertEqual(events[1], ("send", False))
        self.assertEqual(task.keys, [keybindings.key_for("back")])


def output_tuple(result):
    return result.returned_home, result.reason, result.end_page


if __name__ == "__main__":
    unittest.main()
