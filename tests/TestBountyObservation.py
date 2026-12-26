# -*- coding: utf-8 -*-
"""Offline tests for bounded bounty dialogue and clue-observation stepping.

All frames, observations, inputs and time are fake.  No game window, capture,
OCR engine, real clock or real keyboard/mouse input is touched.
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from src import keybindings
from src.bounty import observation as observation_module
from src.bounty.model import Page
from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, CLICK_HOVER_SECONDS
from src.bounty.observation import (
    BountyObservationDriver,
    BountyObservationError,
    CHOICE_FIRST,
    CHOICE_LAST,
    CHOICE_PREFER,
    CLUE_CLICK_LIMIT,
    DialogueView,
    EYE_FEEDBACK_POLLS,
    FULL_PROGRESS_WAIT_SECONDS,
    ObservationOutcome,
    OBSERVE_TIMEOUT,
    STORY_CHOICE_MODE_KEY,
    STORY_PREFERRED_OPTIONS_KEY,
    StoryOption,
    TALK_TIMEOUT,
    UNKNOWN_FRAME_LIMIT,
    VIEW_STEP_LIMIT,
    VIEW_STEPS,
    _StoryDialogueReader,
    _extract_story_options,
    choose_story_option,
    is_clue_progress_full,
    parse_preferred_options,
    parse_story_choice_mode,
    story_choice_settings,
)
from src.story_vision import StoryText, StoryTarget, StoryTextDecision, StoryVisualResult


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeTask:
    def __init__(self, clock, *, config=None, on_click=None, on_key=None):
        self.clock = clock
        self.config = dict(config or {})
        self.exit_ = False
        self.exit_calls = 0
        self.paused = False
        self.enabled = True
        self.clicks = []
        self.keys = []
        self._on_click = on_click
        self._on_key = on_key

    def exit_is_set(self):
        self.exit_calls += 1
        return self.exit_

    def click_relative(self, rx, ry, down_time=0.05, after_sleep=0.08):
        record = {
            "kind": "relative",
            "rx": rx,
            "ry": ry,
            "down_time": down_time,
            "after_sleep": after_sleep,
        }
        self.clicks.append(record)
        if self._on_click is not None:
            self._on_click(record, len(self.clicks))

    def click(self, x, y):
        record = {"kind": "absolute", "x": x, "y": y}
        self.clicks.append(record)
        if self._on_click is not None:
            self._on_click(record, len(self.clicks))

    def send_key(self, key, down_time=0.05, after_sleep=0.08):
        record = {
            "key": key,
            "down_time": down_time,
            "after_sleep": after_sleep,
        }
        self.keys.append(record)
        if self._on_key is not None:
            self._on_key(record, len(self.keys))


class FakeVision:
    def __init__(self, observe=None, find_eyes=None):
        self._observe = observe
        self._find_eyes = find_eyes
        self.observed_frames = []
        self.eye_frames = []

    def observe(self, frame):
        self.observed_frames.append(frame)
        return self._observe(frame)

    def find_eyes(self, frame):
        self.eye_frames.append(frame)
        return self._find_eyes(frame)


def dialogue_obs(page=Page.DIALOGUE, *, has_talk=True, end_observation=False):
    return SimpleNamespace(
        page=page,
        has_talk=has_talk,
        end_observation=end_observation,
        has_new_clue=False,
        result=None,
        clue_progress=None,
    )


def clue_obs(progress="2/5", *, end=False, page=Page.CLUE, words=None):
    word_map = {word.text: word for word in (words or ())}

    def find(text):
        return word_map.get(text)

    return SimpleNamespace(
        page=page,
        has_talk=False,
        end_observation=end,
        has_new_clue=False,
        result=None,
        clue_progress=progress,
        find=find,
    )


class ChoiceRulesTests(unittest.TestCase):
    def test_parse_preferred_splits_and_deduplicates_in_order(self):
        self.assertEqual(
            parse_preferred_options(" 线索 ，调查、线索;银刃；调查\n "),
            ("线索", "调查", "银刃"),
        )
        self.assertEqual(parse_preferred_options(None), ())
        self.assertEqual(parse_preferred_options(" ,，;；、\n "), ())
        self.assertEqual(parse_preferred_options(["银刃, 线索", "银刃"]), ("银刃", "线索"))

    def test_choice_mode_aliases_and_default(self):
        self.assertEqual(parse_story_choice_mode(None), CHOICE_FIRST)
        self.assertEqual(parse_story_choice_mode(" FIRST "), CHOICE_FIRST)
        self.assertEqual(parse_story_choice_mode("last"), CHOICE_LAST)
        self.assertEqual(parse_story_choice_mode("最后一个"), CHOICE_LAST)
        self.assertEqual(parse_story_choice_mode("prefer"), CHOICE_PREFER)
        self.assertEqual(parse_story_choice_mode("优先选项"), CHOICE_PREFER)
        self.assertEqual(parse_story_choice_mode("未知模式"), CHOICE_FIRST)

    def test_first_last_and_none(self):
        options = [StoryOption("调查线索", 10, 20), StoryOption("直接交差", 10, 30)]
        self.assertEqual(choose_story_option(options), options[0])
        self.assertEqual(choose_story_option(options, "last"), options[1])
        self.assertIsNone(choose_story_option([], "first"))

    def test_prefer_uses_phrase_order_not_configured_character_order(self):
        options = [
            StoryOption("我可以交差", 10, 20),
            StoryOption("让我调查", 10, 30),
            StoryOption("这是线索", 10, 40),
        ]
        self.assertEqual(choose_story_option(options, "prefer", "线索,调查"), options[2])
        self.assertEqual(choose_story_option(options, "prefer", "不存在, 交差"), options[0])
        self.assertEqual(choose_story_option(options, "prefer", ""), options[0])

    def test_prefer_accepts_case_insensitive_contains_and_ignores_empty(self):
        options = ["Accept reward", "Ask about CLaW", "Leave"]
        self.assertEqual(choose_story_option(options, "prefer", "clue, claw"), options[1])
        self.assertEqual(choose_story_option(options, "prefer", [None, "leave"]), options[2])

    def test_settings_reads_final_config_keys(self):
        task = SimpleNamespace(config={
            STORY_CHOICE_MODE_KEY: "prefer",
            STORY_PREFERRED_OPTIONS_KEY: "调查，线索",
        })
        self.assertEqual(story_choice_settings(task), ("prefer", ("调查", "线索")))
        self.assertEqual(story_choice_settings(SimpleNamespace(config={})), ("first", ()))
        self.assertEqual(story_choice_settings(SimpleNamespace(config=None)), ("first", ()))

    def test_progress_full_requires_valid_nonzero_counter(self):
        self.assertFalse(is_clue_progress_full(None))
        self.assertFalse(is_clue_progress_full(""))
        self.assertFalse(is_clue_progress_full("1/5"))
        self.assertFalse(is_clue_progress_full("0/0"))
        self.assertFalse(is_clue_progress_full("5/0"))
        self.assertFalse(is_clue_progress_full("没有计数"))
        self.assertTrue(is_clue_progress_full("5/5"))
        self.assertTrue(is_clue_progress_full("6/5"))
        self.assertTrue(is_clue_progress_full("线索 3 ／ 3"))
        self.assertTrue(is_clue_progress_full(" 05 / 05 "))


class StoryReaderAdapterTests(unittest.TestCase):
    def test_right_hand_fragments_become_rows_and_unsafe_rows_are_omitted(self):
        words = [
            StoryText("左", 1200, 500, 40, 30, 0.9),
            StoryText("交给你", 1700, 500, 90, 30, 0.9),
            StoryText("了", 1798, 504, 24, 30, 0.9),
            StoryText("购买", 1700, 560, 50, 30, 0.9),
            StoryText("线索", 1754, 560, 50, 30, 0.9),
            StoryText("我有", 1700, 620, 50, 30, 0.9),
            StoryText("线索", 1754, 622, 50, 30, 0.9),
            StoryText("购买", 1700, 680, 50, 30, 0.9),
            StoryText("线索", 1754, 680, 50, 30, 0.9),
        ]
        options = _extract_story_options(words)
        self.assertEqual([option.text for option in options], ["交给你了", "我有线索"])
        # The right-hand option click uses the calibrated reference frame.
        self.assertAlmostEqual(options[0].x, ((1700 - 45 + 1798 + 12) / 2) * 0.75)
        self.assertAlmostEqual(options[0].y, 500 * 0.75)
        self.assertLess(options[0].y, options[1].y)

    def test_default_reader_reuses_shared_visual_and_text_classifier(self):
        class Vision:
            def scan(self, gray, *, skip_enabled):
                self.skip_enabled = skip_enabled
                return StoryVisualResult(
                    exploration=False,
                    target=StoryTarget("skip", 2390, 54, confidence=0.95),
                    scores={"arrows": 0.95, "pause": 0.9, "tip": 0.9, "hud": 0.1, "esc": 0.1},
                )

        class Ocr:
            def __init__(self, name, x, y, width=60, height=30):
                self.name = name
                self.x = x
                self.y = y
                self.width = width
                self.height = height
                self.confidence = 0.95

        class OcrTask:
            def __init__(self):
                self.calls = []

            def ocr(self, frame=None, threshold=0.0, **kwargs):
                self.calls.append((frame.shape, threshold))
                return []

        vision = Vision()
        task = OcrTask()
        reader = _StoryDialogueReader(task, story_vision=vision)
        view = reader(observation_module.np.zeros((1080, 1920, 3), dtype=observation_module.np.uint8))
        self.assertTrue(vision.skip_enabled)
        self.assertTrue(view.present)
        self.assertIsNotNone(view.skip)
        # 2390,54 on the 2560x1440 story canvas maps to 1920x1080 reference.
        self.assertEqual(view.skip, (2390 * 0.75, 54 * 0.75))
        self.assertEqual(len(task.calls), 4)
        self.assertEqual(task.calls[-1][0][0], 351)  # mid-region crop height

    def test_skip_confirmation_is_read_before_another_skip_click(self):
        class Vision:
            def scan(self, gray, *, skip_enabled):
                return StoryVisualResult(
                    exploration=False,
                    target=None,
                    scores={"arrows": 0.2, "pause": 0.2, "tip": 0.2, "hud": 0.1, "esc": 0.1},
                )

        class Ocr:
            def __init__(self, name, x, y):
                self.name = name
                self.x = x
                self.y = y
                self.width = 60
                self.height = 30
                self.confidence = 0.95

        class OcrTask:
            def __init__(self):
                self.calls = 0

            def ocr(self, frame=None, threshold=0.0, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return [
                        Ocr("是否跳过", 200, 100),
                        Ocr("本次剧情", 260, 100),
                        Ocr("剧情", 320, 100),
                        Ocr("对话", 380, 100),
                        Ocr("取消", 200, 750),
                        Ocr("确定", 500, 760),
                    ]
                return []

        task = OcrTask()
        reader = _StoryDialogueReader(task, story_vision=Vision())
        reader.on_action("skip")
        view = reader(observation_module.np.zeros((1080, 1920, 3), dtype=observation_module.np.uint8))
        self.assertIsNotNone(view.confirm)
        self.assertIsNone(view.skip)
        self.assertAlmostEqual(view.confirm[0], 890.25)
        self.assertAlmostEqual(view.confirm[1], 1014.75)


class DialogueDriverTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.frames = ["frame"]
        self.task = FakeTask(self.clock)
        self.obs = dialogue_obs()
        self.view = DialogueView(present=True, busy=True)
        self.view_calls = []
        self.reader = self._reader
        self.vision = FakeVision(observe=lambda frame: self.obs)

    def _reader(self, frame):
        self.view_calls.append(frame)
        view = self.view
        return view() if callable(view) else view

    def _driver(self, **kwargs):
        kwargs.setdefault("vision", self.vision)
        kwargs.setdefault("clock", self.clock)
        kwargs.setdefault("sleep", self.clock.sleep)
        kwargs.setdefault("frame_source", lambda: self.frames[0])
        kwargs.setdefault("guard", lambda: None)
        kwargs.setdefault("dialogue_reader", self.reader)
        return BountyObservationDriver(self.task, **kwargs)

    def test_constants_match_bounded_contract(self):
        self.assertEqual(TALK_TIMEOUT, 120.0)
        self.assertEqual(CLUE_CLICK_LIMIT, 30)
        self.assertEqual(VIEW_STEP_LIMIT, 15)
        self.assertEqual(VIEW_STEPS, ("s" * 6 + "w" * 9))
        self.assertEqual(OBSERVE_TIMEOUT, 180.0)
        self.assertEqual(UNKNOWN_FRAME_LIMIT, 6)

    def test_dialogue_clicks_an_option_in_reference_space_then_completes(self):
        option = StoryOption("交出线索", 960, 540)
        self.view = DialogueView(present=True, options=(option,), skip=(40, 40))

        def after_click(record, count):
            self.obs = dialogue_obs(Page.WORLD, has_talk=False)

        self.task._on_click = after_click
        result = self._driver().run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertGreater(result.elapsed, 0.0)
        self.assertEqual(len(self.task.clicks), 1)
        click = self.task.clicks[0]
        self.assertEqual(click["kind"], "relative")
        self.assertAlmostEqual(click["rx"], 0.5)
        self.assertAlmostEqual(click["ry"], 0.5)
        self.assertEqual(click["down_time"], CLICK_HOLD_SECONDS)
        self.assertEqual(click["after_sleep"], CLICK_AFTER_SLEEP)
        self.assertEqual(self.task.keys, [])
        self.assertEqual(result.reason, "已确认对话结束，进入可操作界面")

    def test_preferred_option_is_clicked_using_task_config(self):
        self.task.config = {
            STORY_CHOICE_MODE_KEY: "prefer",
            STORY_PREFERRED_OPTIONS_KEY: "调查, 交差",
        }
        self.view = DialogueView(
            present=True,
            options=(
                StoryOption("直接交差", 600, 500),
                StoryOption("让我调查", 700, 600),
            ),
        )

        def after_click(record, count):
            self.obs = dialogue_obs(Page.CLUE, has_talk=False)

        self.task._on_click = after_click
        result = self._driver().run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(len(self.task.clicks), 1)
        self.assertAlmostEqual(self.task.clicks[0]["rx"], 700 / 1920)
        self.assertAlmostEqual(self.task.clicks[0]["ry"], 600 / 1080)

    def test_last_mode_uses_last_option(self):
        self.task.config = {STORY_CHOICE_MODE_KEY: "last"}
        self.view = DialogueView(
            present=True,
            options=(StoryOption("甲", 100, 200), StoryOption("乙", 300, 400)),
        )

        def after_click(record, count):
            self.obs = dialogue_obs(Page.RESULT, has_talk=False)

        self.task._on_click = after_click
        result = self._driver().run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertAlmostEqual(self.task.clicks[0]["rx"], 300 / 1920)

    def test_confirm_precedes_option_skip_and_key_precedes_skip(self):
        first = DialogueView(
            present=True,
            options=(StoryOption("选项", 800, 500),),
            skip=(100, 100),
            confirm=(200, 200),
        )
        second = DialogueView(
            present=True,
            options=(StoryOption("选项", 800, 500),),
            skip=(100, 100),
            advance=(300, 300),
            advance_key=True,
        )
        third = DialogueView(present=True, skip=(100, 100), advance=(300, 300))
        fourth = DialogueView(ready=True)
        self.view = lambda: first if len(self.task.clicks) == 0 else (
            second if len(self.task.clicks) == 1 else (
                third if len(self.task.clicks) == 2 else fourth
            )
        )
        result = self._driver().run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(len(self.task.clicks), 3)
        # confirm wins over option/skip, option wins over advance, skip wins over advance.
        self.assertAlmostEqual(self.task.clicks[0]["rx"], 200 / 1920)
        self.assertAlmostEqual(self.task.clicks[1]["rx"], 800 / 1920)
        self.assertAlmostEqual(self.task.clicks[2]["rx"], 100 / 1920)
        self.assertEqual(self.task.keys, [])

    def test_dialogue_click_hovers_then_holds_and_settles_before_retrying(self):
        events = []

        class HoverTask(FakeTask):
            def move_relative(self, rx, ry):
                events.append(("move", rx, ry))

            def click_relative(self, rx, ry, down_time=0.05, after_sleep=0.08):
                events.append(("click", rx, ry, down_time, after_sleep))
                super().click_relative(rx, ry, down_time, after_sleep)

        self.task = HoverTask(self.clock)
        self.task._on_click = lambda record, count: setattr(
            self, "obs", dialogue_obs(Page.WORLD, has_talk=False)
        )
        self.view = DialogueView(
            present=True, options=(StoryOption("选择第一项", 960, 540),)
        )
        result = self._driver().run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(len(self.task.clicks), 1)
        self.assertEqual(
            events,
            [("move", 0.5, 0.5),
             ("click", 0.5, 0.5, CLICK_HOLD_SECONDS, CLICK_AFTER_SLEEP)],
        )
        self.assertEqual(self.clock.sleeps[:1], [CLICK_HOVER_SECONDS])

    def test_advance_key_uses_configured_story_advance_key(self):
        self.view = DialogueView(present=True, advance_key=True)

        def after_key(record, count):
            self.view = DialogueView(ready=True)

        self.task._on_key = after_key
        result = self._driver().run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(len(self.task.keys), 1)
        self.assertEqual(self.task.keys[0]["key"], keybindings.key_for("advance_story"))
        self.assertEqual(self.task.keys[0]["down_time"], 0.05)
        self.assertEqual(self.task.clicks, [])

    def test_recognized_wait_state_sends_no_input_and_waits_for_controls(self):
        remaining = [2]
        self.view = lambda: (
            DialogueView(present=True, busy=True, note="过场") if remaining[0] > 0 else DialogueView(ready=True)
        )

        def reader(frame):
            self.view_calls.append(frame)
            if remaining[0] > 0:
                remaining[0] -= 1
                return DialogueView(present=True, busy=True, note="过场")
            return DialogueView(ready=True)

        result = self._driver(dialogue_reader=reader).run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(result.elapsed, 1.0)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.task.keys, [])
        self.assertEqual(len(self.view_calls), 3)

    def test_has_talk_without_controls_reopens_interaction_with_bounded_cooldown(self):
        self.obs = dialogue_obs(Page.WORLD, has_talk=True)
        self.view = DialogueView()

        def after_key(record, count):
            if count >= 2:
                self.obs = dialogue_obs(Page.RESULT, has_talk=False)

        self.task._on_key = after_key
        result = self._driver().run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(len(self.task.keys), 2)
        self.assertTrue(all(key["key"] == keybindings.key_for("interact") for key in self.task.keys))
        self.assertEqual(result.elapsed, 1.5)
        self.assertEqual(self.task.clicks, [])

    def test_dialogue_timeout_is_bounded_and_sends_no_blind_input_after_deadline(self):
        self.view = DialogueView(present=True, busy=True)
        result = self._driver().run_dialogue(max_seconds=3.0)
        self.assertEqual(result.outcome, ObservationOutcome.TIMEOUT)
        self.assertEqual(result.elapsed, 3.0)
        self.assertIn("超过最大对话时长 3.0 秒", result.reason)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.task.keys, [])
        self.assertEqual(sum(self.clock.sleeps), 3.0)
        self.assertTrue(all(seconds <= 0.5 for seconds in self.clock.sleeps))

    def test_unknown_frames_fail_after_bounded_streak(self):
        self.obs = dialogue_obs(Page.UNKNOWN, has_talk=False)
        self.view = DialogueView()
        driver = self._driver(unknown_limit=3)
        with self.assertRaises(BountyObservationError) as caught:
            driver.run_dialogue()
        self.assertIn("连续 3 次无法识别", str(caught.exception))
        self.assertEqual(self.clock.now, 1.0)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.task.keys, [])

    def test_stopped_task_returns_stopped_without_observing_or_clicking(self):
        self.task.exit_ = True
        result = self._driver().run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.STOPPED)
        self.assertEqual(result.elapsed, 0.0)
        self.assertEqual(self.vision.observed_frames, [])
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.task.keys, [])

    def test_guard_false_returns_stopped(self):
        self.view = DialogueView(present=True, skip=(100, 100))
        result = self._driver(guard=lambda: False).run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.STOPPED)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.vision.observed_frames, [])

    def test_pause_waits_without_observing_and_sends_no_input_while_paused(self):
        self.task.paused = True
        pause_sleeps = []

        def sleep(seconds):
            pause_sleeps.append(seconds)
            if self.task.paused:
                # Resume only after the pause loop has waited; the fake active
                # clock deliberately does not advance while paused.
                self.task.paused = False
            else:
                self.clock.sleep(seconds)

        self.obs = dialogue_obs(Page.RESULT, has_talk=False)
        result = self._driver(sleep=sleep).run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(pause_sleeps, [observation_module.PAUSE_POLL_SECONDS])
        self.assertEqual(result.elapsed, 0.0)
        self.assertEqual(len(self.vision.observed_frames), 1)

    def test_stop_during_pause_aborts_before_any_input(self):
        self.task.paused = True
        self.view = DialogueView(present=True, skip=(100, 100))

        def sleep(seconds):
            self.task.exit_ = True

        result = self._driver(sleep=sleep).run_dialogue()
        self.assertEqual(result.outcome, ObservationOutcome.STOPPED)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.vision.observed_frames, [])

    def test_skip_talk_alias_honours_budget(self):
        self.view = DialogueView(present=True, busy=True)
        result = self._driver().skip_talk(max_seconds=1.0)
        self.assertEqual(result.outcome, ObservationOutcome.TIMEOUT)
        self.assertEqual(result.elapsed, 1.0)

    def test_hidden_dialogue_without_ready_state_fails_after_grace(self):
        self.view = DialogueView(present=True, busy=True)
        self.obs = dialogue_obs(Page.DIALOGUE, has_talk=True)
        calls = [0]

        def reader(frame):
            calls[0] += 1
            if calls[0] == 1:
                return DialogueView(present=True, skip=(100, 100))
            return DialogueView()

        def after_click(record, count):
            self.obs = dialogue_obs(Page.UNKNOWN, has_talk=False)

        self.task._on_click = after_click
        driver = self._driver(dialogue_reader=reader, unknown_limit=100)
        with self.assertRaises(BountyObservationError) as caught:
            driver.run_dialogue(max_seconds=30.0)
        self.assertIn("对话交互已消失 15 秒", str(caught.exception))
        self.assertEqual(self.clock.now, 15.5)
        self.assertEqual(len(self.task.clicks), 1)


class ObservationDriverTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.frames = ["frame"]
        self.task = FakeTask(self.clock)
        self.state = {
            "obs": clue_obs("2/5"),
            "eyes": [(120, 180)],
        }
        self.vision = FakeVision(
            observe=lambda frame: self.state["obs"],
            find_eyes=lambda frame: self.state["eyes"],
        )

    def _driver(self, **kwargs):
        kwargs.setdefault("vision", self.vision)
        kwargs.setdefault("clock", self.clock)
        kwargs.setdefault("sleep", self.clock.sleep)
        kwargs.setdefault("frame_source", lambda: self.frames[0])
        kwargs.setdefault("guard", lambda: None)
        return BountyObservationDriver(self.task, **kwargs)

    def test_clicks_new_eye_and_finishes_when_end_observation_is_reported(self):
        self.state["eyes"] = [(120, 180)]

        def after_click(record, count):
            self.state["obs"] = clue_obs("3/5", end=True)
            self.state["eyes"] = []

        self.task._on_click = after_click
        result = self._driver().observe("观察线索")
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(len(self.task.clicks), 1)
        click = self.task.clicks[0]
        self.assertAlmostEqual(click["rx"], 120 / 1920)
        self.assertAlmostEqual(click["ry"], 180 / 1080)
        self.assertEqual(click["down_time"], CLICK_HOLD_SECONDS)
        self.assertEqual(click["after_sleep"], CLICK_AFTER_SLEEP)
        self.assertEqual(self.task.keys, [])
        self.assertEqual(result.elapsed, 0.4)
        self.assertIn("结束观察", result.reason)

    def test_duplicate_eye_is_not_clicked_again_and_view_turns_are_bounded(self):
        self.state["eyes"] = [(120, 180)]
        result = self._driver().observe("观察线索", max_view_steps=7)
        self.assertEqual(result.outcome, ObservationOutcome.CLUE_LIMIT)
        self.assertEqual(len(self.task.clicks), 1)
        self.assertEqual(
            [record["key"] for record in self.task.keys],
            ["s", "s", "s", "s", "s", "s", "w"],
        )
        self.assertEqual(self.task.keys[0]["down_time"], 0.4)
        self.assertIn("观察视角已用尽（7 步）", result.reason)

    def test_no_new_eye_with_zero_view_steps_returns_clue_limit_without_input(self):
        self.state["eyes"] = []
        result = self._driver().observe("观察线索", max_view_steps=0)
        self.assertEqual(result.outcome, ObservationOutcome.CLUE_LIMIT)
        self.assertEqual(result.elapsed, 0.0)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.task.keys, [])
        self.assertIn("观察视角已用尽（0 步）", result.reason)

    def test_click_limit_returns_clue_limit_before_a_new_eye_is_clicked(self):
        self.state["eyes"] = [(100, 100)]
        self.state["obs"] = clue_obs("1/5")
        result = self._driver().observe("观察线索", max_clicks=0, max_view_steps=0)
        self.assertEqual(result.outcome, ObservationOutcome.CLUE_LIMIT)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(result.elapsed, 0.0)
        self.assertIn("已点击 0 次眼睛线索", result.reason)

    def test_click_limit_counts_distinct_moving_eyes_only_once_each(self):
        def find_eyes(frame):
            return [(100 + 100 * len(self.task.clicks), 200)]

        self.vision = FakeVision(observe=lambda frame: self.state["obs"], find_eyes=find_eyes)
        self.state["obs"] = clue_obs("1/5")
        result = self._driver().observe("观察线索", max_clicks=2)
        self.assertEqual(result.outcome, ObservationOutcome.CLUE_LIMIT)
        self.assertEqual(len(self.task.clicks), 2)
        self.assertEqual([round(c["rx"] * 1920) for c in self.task.clicks], [100, 200])
        self.assertAlmostEqual(result.elapsed, 0.8)
        self.assertIn("已点击 2 次眼睛线索", result.reason)
        self.assertEqual(self.task.keys, [])

    def test_full_progress_waits_but_never_clicks_finish_by_default(self):
        finish = SimpleNamespace(text="结束观察", x=1500.0, y=1000.0, width=110.0, height=36.0)
        self.state["obs"] = clue_obs("5/5", end=False, words=[finish])
        self.state["eyes"] = [(120, 180)]
        result = self._driver().observe("观察线索", max_clicks=30)
        self.assertEqual(result.outcome, ObservationOutcome.CLUE_LIMIT)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.task.keys, [])
        self.assertIn("线索进度已满（5/5）", result.reason)
        self.assertIn("未确认到结束观察", result.reason)
        self.assertGreaterEqual(result.elapsed, FULL_PROGRESS_WAIT_SECONDS)
        self.assertLessEqual(result.elapsed, FULL_PROGRESS_WAIT_SECONDS + 0.5)
        self.assertEqual(self.vision.eye_frames, [])
        self.assertEqual(len(self.task.clicks), 0)

    def test_full_progress_with_no_finish_button_is_bounded(self):
        self.state["obs"] = clue_obs("3/3", end=False, words=[])
        result = self._driver().run_observation()
        self.assertEqual(result.outcome, ObservationOutcome.CLUE_LIMIT)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.task.keys, [])
        self.assertIn("线索进度已满（3/3）", result.reason)

    def test_full_progress_only_clicks_finish_with_explicit_opt_in(self):
        finish = SimpleNamespace(text="结束观察", x=1500.0, y=1000.0, width=110.0, height=36.0)
        self.state["obs"] = clue_obs("5/5", end=False, words=[finish])
        result = self._driver().observe("观察线索", click_finish=True)
        self.assertEqual(result.outcome, ObservationOutcome.CLUE_LIMIT)
        self.assertEqual(len(self.task.clicks), 3)
        self.assertEqual(self.task.keys, [])
        self.assertEqual(self.vision.eye_frames, [])
        for click in self.task.clicks:
            self.assertAlmostEqual(click["rx"], 1555.0 / 1920.0)
            self.assertAlmostEqual(click["ry"], 1018.0 / 1080.0)
        self.assertIn("线索进度已满（5/5）", result.reason)

    def test_end_observation_true_returns_done_before_full_progress_wait(self):
        finish = SimpleNamespace(text="结束观察", x=1500.0, y=1000.0, width=110.0, height=36.0)
        self.state["obs"] = clue_obs("5/5", end=True, words=[finish])
        result = self._driver().observe("观察线索")
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(result.elapsed, 0.0)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.vision.eye_frames, [])

    def test_result_page_without_end_observation_is_not_done(self):
        self.state["obs"] = clue_obs(None, page=Page.RESULT)
        result = self._driver().observe("观察线索")
        self.assertEqual(result.outcome, ObservationOutcome.CLUE_LIMIT)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.task.keys, [])
        self.assertIn("未确认结束观察", result.reason)

    def test_leaving_clue_without_end_observation_is_not_done(self):
        self.state["obs"] = clue_obs(None, page=Page.WORLD)
        result = self._driver().observe("观察线索")
        self.assertEqual(result.outcome, ObservationOutcome.CLUE_LIMIT)
        self.assertEqual(self.task.clicks, [])
        self.assertIn("未确认结束观察", result.reason)

    def test_unknown_observation_frames_fail_with_bounded_streak(self):
        self.state["obs"] = SimpleNamespace(
            page=Page.UNKNOWN,
            has_talk=False,
            end_observation=False,
            has_new_clue=False,
            result=None,
            clue_progress=None,
            find=lambda text: None,
        )
        self.state["eyes"] = []
        driver = self._driver(unknown_limit=2)
        with self.assertRaises(BountyObservationError) as caught:
            driver.observe("观察线索")
        self.assertIn("连续 2 次无法识别线索观察界面", str(caught.exception))
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.task.keys, [])
        self.assertEqual(self.clock.now, 0.4)

    def test_observation_timeout_is_bounded(self):
        self.state["eyes"] = [(100, 100), (200, 200)]
        result = self._driver().observe("观察线索", max_seconds=0.2, max_view_steps=0)
        self.assertEqual(result.outcome, ObservationOutcome.TIMEOUT)
        self.assertEqual(result.elapsed, 0.2)
        self.assertEqual(len(self.task.clicks), 1)
        self.assertEqual(sum(self.clock.sleeps), 0.2)
        self.assertIn("超过最大观察时长 0.2 秒", result.reason)

    def test_observation_stopped_task_sends_no_input_and_does_not_find_eyes(self):
        self.task.exit_ = True
        result = self._driver().observe("观察线索")
        self.assertEqual(result.outcome, ObservationOutcome.STOPPED)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.vision.eye_frames, [])
        self.assertEqual(self.vision.observed_frames, [])

    def test_observation_guard_false_returns_stopped_before_capture(self):
        result = self._driver(guard=lambda: False).observe("观察线索")
        self.assertEqual(result.outcome, ObservationOutcome.STOPPED)
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.vision.eye_frames, [])

    def test_observation_pause_waits_then_continues_without_counting_active_time(self):
        self.task.paused = True
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            if self.task.paused:
                self.task.paused = False
            else:
                self.clock.sleep(seconds)

        self.state["obs"] = clue_obs("2/5", end=True)
        result = self._driver(sleep=sleep).observe("观察线索")
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(sleeps, [observation_module.PAUSE_POLL_SECONDS])
        self.assertEqual(result.elapsed, 0.0)

    def test_eye_click_maps_through_letterboxed_frame_geometry(self):
        geometry_frame = SimpleNamespace(client_size=(2304, 1296), content_rect=(0, 50, 2304, 1246))
        self.state["obs"] = clue_obs("2/5")
        self.state["eyes"] = [(100, 200)]

        def after_click(record, count):
            self.state["obs"] = clue_obs("3/5", end=True)

        self.task._on_click = after_click
        driver = BountyObservationDriver(
            self.task,
            vision=self.vision,
            clock=self.clock,
            sleep=self.clock.sleep,
            frame_source=lambda: "raw",
            normalize=lambda raw: geometry_frame,
            guard=lambda: None,
        )
        result = driver.observe("观察线索")
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        expected_x = 100 / 1920
        expected_y = (50 + (200 / 1080) * (1246 - 50)) / 1296
        self.assertAlmostEqual(self.task.clicks[0]["rx"], expected_x, places=6)
        self.assertAlmostEqual(self.task.clicks[0]["ry"], expected_y, places=6)

    def test_absolute_click_fallback_is_used_only_without_relative_api(self):
        self.state["obs"] = clue_obs("2/5")

        class AbsoluteOnlyTask(FakeTask):
            def click_relative(self, *args, **kwargs):
                raise AssertionError("click_relative should not be used when absent")

            click_relative = None

        task = AbsoluteOnlyTask(self.clock)
        task.clicks = []
        task._on_click = lambda record, count: self.state.update(obs=clue_obs("3/5", end=True))
        driver = BountyObservationDriver(
            task,
            vision=self.vision,
            clock=self.clock,
            sleep=self.clock.sleep,
            frame_source=lambda: "raw",
            guard=lambda: None,
        )
        result = driver.observe("观察线索")
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(task.clicks[0]["kind"], "absolute")
        self.assertEqual(task.clicks[0]["x"], 120.0)
        self.assertEqual(task.clicks[0]["y"], 180.0)

    def test_task_next_frame_is_the_default_source(self):
        class NextFrameTask(FakeTask):
            def __init__(self, clock):
                super().__init__(clock)
                self.next_frame_calls = 0

            def next_frame(self):
                self.next_frame_calls += 1
                return "normalized-frame"

        task = NextFrameTask(self.clock)
        task._on_click = lambda record, count: self.state.update(obs=clue_obs("3/5", end=True))
        driver = BountyObservationDriver(
            task,
            vision=self.vision,
            clock=self.clock,
            sleep=self.clock.sleep,
            normalize=lambda raw: {"image": raw},
            guard=lambda: None,
        )
        result = driver.observe("观察线索")
        self.assertEqual(result.outcome, ObservationOutcome.DONE)
        self.assertEqual(task.next_frame_calls, 2)
        self.assertEqual(self.vision.observed_frames, [{"image": "normalized-frame"}] * 2)

    def test_none_frame_is_a_clear_error_and_no_input(self):
        self.clock.now = 0.0
        driver = BountyObservationDriver(
            self.task,
            vision=self.vision,
            clock=self.clock,
            sleep=self.clock.sleep,
            frame_source=lambda: None,
            guard=lambda: None,
        )
        with self.assertRaises(BountyObservationError) as caught:
            driver.observe("观察线索")
        self.assertIn("未捕获到游戏画面", str(caught.exception))
        self.assertEqual(self.task.clicks, [])
        self.assertEqual(self.task.keys, [])


if __name__ == "__main__":
    unittest.main()
