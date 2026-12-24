"""Offline tests for story choice detection, stability and option policies.

Choice rows are built from OCR words in a normalized 2560x1440 canvas.  No
real option-menu capture exists in the repository's test images yet, so these
cases pin the decision logic and its conservative failure modes rather than
claiming calibrated screen geometry.
"""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2

from src.input_guard import GuardDecision
from src.story_vision import (
    STORY_OPTION_CONFIG_KEY,
    STORY_OPTION_DEFAULT,
    STORY_OPTION_FIRST,
    STORY_OPTION_MODES,
    STORY_OPTION_PAUSE,
    STORY_OPTION_UNIQUE,
    STORY_OPTIONS_LABEL,
    STORY_OPTIONS_UNCERTAIN_LABEL,
    STORY_TEXT_BOTTOM_REGION,
    STORY_TEXT_MID_REGION,
    StoryOption,
    StoryOptionStability,
    StoryText,
    choose_story_option,
    classify_story_texts,
    scan_story_options,
    story_option_signature,
)
from src.tasks.AutoSkipStoryTask import AutoSkipStoryTask
from src.tasks.AutoSkipStoryTask import SKIP_STORY_CONFIRM_BUTTON_TEMPLATE


def word(text, x=1700, y=700, width=80, height=30, confidence=0.96):
    return StoryText(
        text=text, x=x, y=y, width=width, height=height, confidence=confidence,
    )


def option(text, x=1700, y=700, width=80, height=30, confidence=0.96):
    return StoryOption(
        text=text, x=x, y=y, width=width, height=30, confidence=confidence,
    )


class TestStoryOptionDetection(unittest.TestCase):
    def test_single_option_merges_fragments_into_one_clickable_row(self):
        mid = [
            word("打开", x=1700, y=700, width=80, height=30),
            word("大门", x=1769, y=702, width=58, height=28, confidence=0.90),
        ]
        scan = scan_story_options(mid)
        self.assertFalse(scan.uncertain)
        self.assertEqual(len(scan.options), 1)
        row = scan.options[0]
        self.assertEqual(row.text, "打开大门")
        # Union box: x 1660..1798 -> center 1729, y 685..716 -> center 700.
        self.assertEqual((row.x, row.y), (1729, 700))
        self.assertEqual((row.width, row.height), (138, 31))
        self.assertEqual(row.confidence, 0.90)
        target = row.as_target()
        self.assertEqual(target.kind, "option")
        self.assertEqual(target.stage, "story option click")
        self.assertEqual((target.x, target.y, target.width, target.height), (1729, 700, 138, 31))

    def test_multiple_options_are_sorted_top_to_bottom_regardless_of_input_order(self):
        mid = [
            word("返回营地", x=1750, y=860, width=120),
            word("直接前往码头", x=1720, y=610, width=160),
            word("先去找船长", x=1740, y=735, width=140),
        ]
        scan = scan_story_options(mid)
        self.assertFalse(scan.uncertain)
        self.assertEqual([row.text for row in scan.options], ["直接前往码头", "先去找船长", "返回营地"])
        self.assertEqual([row.y for row in scan.options], [610, 735, 860])

    def test_no_option_rows_in_empty_or_outside_bands(self):
        self.assertEqual(scan_story_options([]).options, ())
        outside = [
            word("这是一段对白", x=800, y=700),      # left dialogue text
            word("底部对话字幕", x=1700, y=1150),    # subtitle band
            word("顶部提示", x=1700, y=300),         # above the choice band
            word("太靠右", x=2500, y=700),           # outside clickable width
            word("是", x=1700, y=650),               # one character is not evidence
        ]
        scan = scan_story_options(outside)
        self.assertEqual(scan.options, ())
        self.assertFalse(scan.uncertain)

    def test_story_controls_are_never_treated_as_options(self):
        controls = (
            "跳过剧情", "跳过", "确定", "确认跳过", "取消",
            "自动播放", "自动", "对话记录", "剧情梗概", "继续观看",
        )
        for control in controls:
            with self.subTest(control=control):
                scan = scan_story_options([
                    word("前往码头", x=1700, y=650),
                    word(control, x=1700, y=760),
                ])
                self.assertEqual(scan.options, ())
                self.assertTrue(scan.uncertain)
                self.assertEqual(scan.reason, "story_control_text")

    def test_narration_and_risky_wording_make_the_reading_uncertain(self):
        narration_cases = (
            "这是一段很长的旁白文字说明，不是可以点击的选项",
            "我们快离开这里吧。",
            "真的要继续吗？",
            "不要回头……",
            "先等等，",
        )
        for text in narration_cases:
            with self.subTest(text=text):
                scan = scan_story_options([word(text, x=1700, y=700, width=40)])
                self.assertEqual(scan.options, ())
                self.assertTrue(scan.uncertain)
                self.assertEqual(scan.reason, "narration_text")

        for text in ("消耗金币", "购买体力", "解锁此路线", "支付费用", "充值", "兑换"):
            with self.subTest(text=text):
                scan = scan_story_options([word(text, x=1700, y=700)])
                self.assertEqual(scan.options, ())
                self.assertTrue(scan.uncertain)
                self.assertEqual(scan.reason, "unsafe_text")

    def test_low_confidence_wide_or_overlapping_rows_are_not_options(self):
        scan = scan_story_options([word("低置信选项", confidence=0.5)])
        self.assertEqual(scan.options, ())
        self.assertTrue(scan.uncertain)
        self.assertEqual(scan.reason, "low_confidence")

        scan = scan_story_options([word("很宽的选项行", width=700)])
        self.assertEqual(scan.options, ())
        self.assertTrue(scan.uncertain)
        self.assertEqual(scan.reason, "wide_option_row")

        # The 700 and 730 words belong to the first row by the 30px grouping;
        # the 731 word starts a second row whose center is only 16px below it.
        scan = scan_story_options([
            word("选项一", x=1700, y=700),
            word("补充", x=1740, y=730, width=40, height=20),
            word("选项二", x=1700, y=731, width=80, height=20),
        ])
        self.assertEqual(scan.options, ())
        self.assertTrue(scan.uncertain)
        self.assertEqual(scan.reason, "overlapping_option_rows")

    def test_choose_policy(self):
        first = option("前往码头", y=620)
        second = option("返回营地", y=760)
        self.assertEqual(choose_story_option([first, second], STORY_OPTION_FIRST), first)
        self.assertEqual(choose_story_option([first], STORY_OPTION_FIRST), first)
        self.assertIsNone(choose_story_option([first, second], STORY_OPTION_UNIQUE))
        self.assertEqual(choose_story_option([first], STORY_OPTION_UNIQUE), first)
        self.assertIsNone(choose_story_option([first], STORY_OPTION_PAUSE))
        self.assertIsNone(choose_story_option([first, second], STORY_OPTION_PAUSE))
        self.assertIsNone(choose_story_option([first, second], "unknown"))
        self.assertIsNone(choose_story_option([], STORY_OPTION_FIRST))

    def test_option_stability_requires_consecutive_matching_frames(self):
        tracker = StoryOptionStability()
        rows = [option("前往码头", x=1700, y=620), option("返回营地", x=1700, y=760)]
        self.assertIsNone(tracker.observe(rows))
        self.assertEqual(tracker.consecutive, 1)

        jitter = [option("前往码头", x=1703, y=618), option("返回营地", x=1698, y=762)]
        stable = tracker.observe(jitter)
        self.assertIsNotNone(stable)
        self.assertEqual([row.text for row in stable], ["前往码头", "返回营地"])
        self.assertEqual(tracker.consecutive, 2)

        # The next reading is compared with the latest accepted geometry.
        self.assertIsNotNone(tracker.observe([option("前往码头", x=1701, y=617), option("返回营地", x=1700, y=760)]))
        self.assertIsNone(tracker.observe([option("前往码头", x=1701, y=640), option("返回营地", x=1700, y=760)]))
        self.assertEqual(tracker.consecutive, 1)

        self.assertIsNotNone(tracker.observe([option("前往码头", x=1701, y=640), option("返回营地", x=1700, y=760)]))
        # A label change, a changed count or an empty frame all restart the streak.
        self.assertIsNone(tracker.observe([option("前往商店", x=1701, y=640), option("返回营地", x=1700, y=760)]))
        self.assertEqual(tracker.consecutive, 1)
        self.assertIsNone(tracker.observe([option("前往商店", x=1701, y=640)]))
        self.assertEqual(tracker.consecutive, 1)
        self.assertIsNone(tracker.observe([]))
        self.assertEqual(tracker.consecutive, 0)
        self.assertIsNone(tracker.observe([option("前往商店", x=1701, y=640)]))

    def test_option_stability_supports_a_longer_confirmation_window(self):
        tracker = StoryOptionStability(required_frames=3)
        rows = [option("前往码头")]
        self.assertIsNone(tracker.observe(rows))
        self.assertIsNone(tracker.observe(rows))
        self.assertIsNotNone(tracker.observe(rows))
        with self.assertRaises(ValueError):
            StoryOptionStability(required_frames=0)
        with self.assertRaises(ValueError):
            StoryOptionStability(center_tolerance=-1)

    def test_classifier_exposes_options_instead_of_advancing_or_ignoring_them(self):
        top = [word("自动播放", x=100, y=50)]
        bottom = [word("这是一段普通对白字幕", x=800, y=1150, width=200)]
        mid = [word("前往码头", x=1700, y=760), word("返回营地", x=1700, y=620)]
        decision = classify_story_texts(top, bottom, mid, skip_enabled=False)
        self.assertIsNone(decision.target)
        self.assertEqual(decision.label, STORY_OPTIONS_LABEL)
        self.assertEqual([row.text for row in decision.options], ["返回营地", "前往码头"])
        self.assertEqual(story_option_signature(decision.options), ("返回营地", "前往码头"))

    def test_classifier_waits_on_unclear_mid_readings(self):
        top = [word("自动播放", x=100, y=50)]
        bottom = [word("这是一段普通对白字幕", x=800, y=1150, width=200)]
        for mid in (
            [word("我们快离开这里吧。", x=1700, y=700)],
            [word("消耗金币购买", x=1700, y=700)],
            [word("跳过剧情", x=1700, y=700)],
            [word("前往码头", x=1700, y=700, confidence=0.4)],
        ):
            with self.subTest(text=mid[0].text):
                decision = classify_story_texts(top, bottom, mid, skip_enabled=False)
                self.assertIsNone(decision.target)
                self.assertEqual(decision.label, STORY_OPTIONS_UNCERTAIN_LABEL)
                self.assertEqual(decision.options, ())

    def test_skip_button_still_takes_priority_when_skipping_is_enabled(self):
        top = [word("自动播放", x=100, y=50), word("跳过剧情", x=120, y=70)]
        bottom = [word("这是一段普通对白字幕", x=800, y=1150, width=200)]
        mid = [word("前往码头", x=1700, y=700)]
        decision = classify_story_texts(top, bottom, mid, skip_enabled=True)
        self.assertIsNotNone(decision.target)
        self.assertEqual(decision.target.kind, "skip")
        # With skipping turned off the very same frame is an option menu, not a
        # subtitle to advance.
        decision = classify_story_texts(top, bottom, mid, skip_enabled=False)
        self.assertIsNone(decision.target)
        self.assertEqual(decision.label, STORY_OPTIONS_LABEL)
        self.assertEqual(len(decision.options), 1)


class TestAutoSkipStoryOptions(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        frame = cv2.imread(str(root / "tests" / "images" / "login_screen.png"))
        self.assertIsNotNone(frame)
        self.frame = frame

    def make_task(self, *, mode=STORY_OPTION_DEFAULT, skip_enabled=False):
        task = AutoSkipStoryTask(Mock(), None)
        task.config = dict(task.default_config)
        task.config["Skip Story"] = skip_enabled
        task.config[STORY_OPTION_CONFIG_KEY] = mode
        task.executor.frame = self.frame
        task.click_box = Mock()
        task.send_key = Mock()
        task.info_set = Mock()
        task.log_info = Mock()
        task.ocr = Mock(return_value=[])
        task.move = Mock()
        task._is_foreground = lambda: True
        task._wake_cursor = Mock(return_value=None)
        task._restore_cursor = Mock()
        task._input_guard_check = Mock(return_value=GuardDecision.allow())
        return task

    # OCR crop helpers: convert normalized-canvas geometry back into the crop
    # coordinates an OCR result would use for each region.
    def top_word(self, text="自动播放"):
        return SimpleNamespace(name=text, confidence=0.98, x=100, y=50, width=80, height=30)

    def region_word(self, region, text, *, x, y, width=80, height=30, confidence=0.96):
        left, top, _right, _bottom, scale = region
        return SimpleNamespace(
            name=text,
            confidence=confidence,
            x=(x - width / 2.0 - left) * scale,
            y=(y - height / 2.0 - top) * scale,
            width=width * scale,
            height=height * scale,
        )

    def mid_word(self, text, *, x=1700, y=700, width=80, height=30, confidence=0.96):
        return self.region_word(
            STORY_TEXT_MID_REGION, text,
            x=x, y=y, width=width, height=height, confidence=confidence,
        )

    def bottom_subtitle(self):
        return [self.region_word(
            STORY_TEXT_BOTTOM_REGION, "这是一段普通对白字幕",
            x=1000, y=1150, width=300, height=36,
        )]

    def frame_readings(self, mid, *, bottom=True, with_subtitle=True):
        """OCR results for one dialogue poll: top region 1, top region 2, bottom, mid."""
        return [
            [self.top_word()],
            [],
            self.bottom_subtitle() if bottom and with_subtitle else [],
            list(mid),
        ]

    def run_at(self, task, timestamp):
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=timestamp):
            return task.run()

    def test_option_config_defaults_options_and_validation(self):
        task = self.make_task()
        self.assertEqual(task.default_config[STORY_OPTION_CONFIG_KEY], STORY_OPTION_DEFAULT)
        self.assertEqual(STORY_OPTION_DEFAULT, STORY_OPTION_UNIQUE)
        self.assertEqual(list(STORY_OPTION_MODES), [
            STORY_OPTION_FIRST, STORY_OPTION_UNIQUE, STORY_OPTION_PAUSE,
        ])
        self.assertEqual(task.config_type[STORY_OPTION_CONFIG_KEY]["options"], list(STORY_OPTION_MODES))
        self.assertNotIn("Auto Play", task.default_config)
        self.assertNotIn("Auto-Play", task.default_config)
        self.assertTrue(task.config_description[STORY_OPTION_CONFIG_KEY])
        for mode in STORY_OPTION_MODES:
            self.assertIsNone(task.validate_config(STORY_OPTION_CONFIG_KEY, mode))
        for invalid in ("", "First", "auto pick first", "Unique", "Pause on Options ", None, 1):
            with self.subTest(invalid=invalid):
                self.assertIsNotNone(task.validate_config(STORY_OPTION_CONFIG_KEY, invalid))

    def test_unique_mode_clicks_single_stable_option_once_then_respects_cooldown_and_dedup(self):
        task = self.make_task(mode=STORY_OPTION_UNIQUE)
        one = [self.mid_word("前往码头", x=1727, y=703, width=94, height=32)]
        task.ocr = Mock(side_effect=(
            self.frame_readings(one) + self.frame_readings(one)
        ))

        # First reading is not yet stable: nothing is clicked or advanced.
        self.assertFalse(self.run_at(task, 100.0))
        task.click_box.assert_not_called()
        task.send_key.assert_not_called()
        self.assertEqual(task._option_stability.consecutive, 1)

        # Second identical reading confirms the unique option and clicks its center.
        self.assertTrue(self.run_at(task, 100.7))
        task.click_box.assert_called_once()
        box = task.click_box.call_args.args[0]
        self.assertEqual(box.name, "option")
        self.assertAlmostEqual(box.x + box.width / 2.0, 1727 * 0.75, delta=1.0)
        self.assertAlmostEqual(box.y + box.height / 2.0, 703 * 0.75, delta=1.0)
        self.assertEqual(task.click_box.call_args.kwargs, {"after_sleep": 0.1, "move_back": True})
        task.send_key.assert_not_called()
        self.assertEqual(task._last_click_at, 100.7)
        self.assertEqual(task.info_set.call_args.args, ("Last Match", "0.96"))
        self.assertIn("option", task.log_info.call_args.args[0])
        self.assertTrue(task.log_info.call_args.kwargs.get("notify"))
        self.assertEqual(task._consumed_option_signature, ("前往码头",))

        # Cooldown blocks even OCR; a later identical frame is deduplicated.
        task.ocr = Mock(side_effect=AssertionError("cooldown must return before OCR"))
        self.assertFalse(self.run_at(task, 101.0))
        task.ocr.assert_not_called()
        task.ocr = Mock(side_effect=self.frame_readings(one))
        self.assertFalse(self.run_at(task, 101.8))
        self.assertEqual(task.click_box.call_count, 1)
        task.send_key.assert_not_called()

        # A confirmed prompt-only dialogue screen clears the consumed menu.
        task.ocr = Mock(side_effect=self.frame_readings([], bottom=False))
        self.assertFalse(self.run_at(task, 102.9))
        self.assertIsNone(task._consumed_option_signature)
        self.assertEqual(task._option_stability.consecutive, 0)

        # The same option menu may act again only after two fresh stable readings.
        task.ocr = Mock(side_effect=(
            self.frame_readings(one) + self.frame_readings(one)
        ))
        self.assertFalse(self.run_at(task, 104.0))
        self.assertEqual(task.click_box.call_count, 1)
        self.assertTrue(self.run_at(task, 104.7))
        self.assertEqual(task.click_box.call_count, 2)
        task.send_key.assert_not_called()

    def test_first_mode_clicks_only_the_topmost_of_multiple_stable_options(self):
        task = self.make_task(mode=STORY_OPTION_FIRST)
        top = self.mid_word("前往码头", x=1700, y=620, width=110, height=32)
        bottom = self.mid_word("返回营地", x=1710, y=770, width=100, height=32)
        # OCR may return rows in any order; the topmost canvas row must win.
        readings = [bottom, top]
        task.ocr = Mock(side_effect=(
            self.frame_readings(readings) + self.frame_readings(readings)
        ))
        self.assertFalse(self.run_at(task, 200.0))
        task.click_box.assert_not_called()
        self.assertTrue(self.run_at(task, 200.7))
        task.click_box.assert_called_once()
        box = task.click_box.call_args.args[0]
        self.assertEqual(box.name, "option")
        self.assertAlmostEqual(box.x + box.width / 2.0, 1700 * 0.75, delta=1.0)
        self.assertAlmostEqual(box.y + box.height / 2.0, 620 * 0.75, delta=1.5)
        self.assertLess(box.y + box.height / 2.0, 770 * 0.75)
        task.send_key.assert_not_called()
        self.assertTrue(task.log_info.call_args.kwargs.get("notify"))

        # The same two-row menu is consumed as a whole after the first click.
        task.ocr = Mock(side_effect=self.frame_readings(readings))
        self.assertFalse(self.run_at(task, 202.0))
        self.assertEqual(task.click_box.call_count, 1)
        # A partially faded leftover row is still part of the consumed menu and
        # must not be clicked as if it were a fresh single choice.
        task.ocr = Mock(side_effect=self.frame_readings([bottom]) + self.frame_readings([bottom]))
        self.assertFalse(self.run_at(task, 203.1))
        self.assertFalse(self.run_at(task, 203.8))
        self.assertEqual(task.click_box.call_count, 1)
        self.assertEqual(task._consumed_option_signature, ("前往码头", "返回营地"))

    def test_unique_mode_waits_when_multiple_options_are_stable(self):
        task = self.make_task(mode=STORY_OPTION_UNIQUE)
        rows = [
            self.mid_word("前往码头", x=1700, y=620, width=110),
            self.mid_word("返回营地", x=1700, y=760, width=110),
        ]
        task.ocr = Mock(side_effect=(
            self.frame_readings(rows) + self.frame_readings(rows)
            + self.frame_readings(rows) + self.frame_readings(rows)
        ))
        for timestamp in (300.0, 300.7, 301.4):
            self.assertFalse(self.run_at(task, timestamp))
        task.click_box.assert_not_called()
        task.send_key.assert_not_called()
        self.assertEqual(task._consumed_option_signature, None)
        self.assertEqual(task._option_stability.consecutive, 3)
        # Nothing was consumed, so switching to auto-pick-first can act now.
        task.config[STORY_OPTION_CONFIG_KEY] = STORY_OPTION_FIRST
        self.assertTrue(self.run_at(task, 302.1))
        task.click_box.assert_called_once()
        box = task.click_box.call_args.args[0]
        self.assertAlmostEqual(box.y + box.height / 2.0, 620 * 0.75, delta=1.5)
        task.send_key.assert_not_called()

    def test_pause_and_unknown_modes_never_click_options_or_advance(self):
        for mode in (STORY_OPTION_PAUSE, "Auto Pick First ", None):
            with self.subTest(mode=mode):
                task = self.make_task(mode=mode)
                one = self.mid_word("前往码头", x=1700, y=700, width=96)
                task.ocr = Mock(side_effect=(
                    self.frame_readings([one]) + self.frame_readings([one])
                    + self.frame_readings([one])
                ))
                for timestamp in (400.0, 400.7, 401.4):
                    self.assertFalse(self.run_at(task, timestamp))
                task.click_box.assert_not_called()
                task.send_key.assert_not_called()
                self.assertIsNone(task._consumed_option_signature)

    def test_option_change_requires_two_fresh_frames(self):
        task = self.make_task(mode=STORY_OPTION_UNIQUE)
        first = [self.mid_word("前往码头", x=1700, y=700, width=96)]
        second = [self.mid_word("返回营地", x=1700, y=710, width=96)]
        task.ocr = Mock(side_effect=(
            self.frame_readings(first) + self.frame_readings(second)
            + self.frame_readings(second) + self.frame_readings(second)
        ))
        self.assertFalse(self.run_at(task, 600.0))
        self.assertFalse(self.run_at(task, 600.7))
        task.click_box.assert_not_called()
        self.assertEqual(task._option_stability.consecutive, 1)
        self.assertTrue(self.run_at(task, 601.4))
        task.click_box.assert_called_once()
        box = task.click_box.call_args.args[0]
        self.assertAlmostEqual(box.y + box.height / 2.0, 710 * 0.75, delta=1.0)
        task.log_info.assert_called_once()
        self.assertIn("option detected", task.log_info.call_args.args[0])
        # The second option menu is now consumed as well.
        self.assertFalse(self.run_at(task, 602.6))
        self.assertEqual(task.click_box.call_count, 1)
        task.send_key.assert_not_called()

    def test_uncertain_reading_breaks_stability_and_never_clicks_or_advances(self):
        task = self.make_task(mode=STORY_OPTION_UNIQUE)
        good = self.mid_word("前往码头", x=1700, y=700, width=96)
        low = self.mid_word("前往码头", x=1700, y=700, width=96, confidence=0.42)
        task.ocr = Mock(side_effect=(
            self.frame_readings([good]) + self.frame_readings([low])
            + self.frame_readings([good]) + self.frame_readings([good])
        ))
        self.assertFalse(self.run_at(task, 700.0))
        self.assertFalse(self.run_at(task, 700.7))
        self.assertEqual(task._option_stability.consecutive, 0)
        self.assertFalse(self.run_at(task, 701.4))
        task.click_box.assert_not_called()
        self.assertEqual(task._option_stability.consecutive, 1)
        self.assertTrue(self.run_at(task, 702.1))
        task.click_box.assert_called_once()
        task.send_key.assert_not_called()

    def test_ocr_failure_is_not_an_empty_reading_and_never_sends_space(self):
        task = self.make_task(mode=STORY_OPTION_UNIQUE)
        good = self.mid_word("前往码头", x=1700, y=700, width=96)
        task.ocr = Mock(side_effect=(
            self.frame_readings([good])
            + [[self.top_word()], [], self.bottom_subtitle(), RuntimeError("ocr engine failed")]
            + self.frame_readings([good]) + self.frame_readings([good])
        ))
        self.assertFalse(self.run_at(task, 800.0))
        self.assertFalse(self.run_at(task, 800.7))
        task.click_box.assert_not_called()
        task.send_key.assert_not_called()
        self.assertEqual(task._option_stability.consecutive, 0)
        self.assertEqual(task._consumed_option_signature, None)
        self.assertFalse(self.run_at(task, 801.4))
        self.assertEqual(task.click_box.call_count, 0)
        self.assertTrue(self.run_at(task, 802.1))
        task.click_box.assert_called_once()
        task.send_key.assert_not_called()

    def test_top_region_ocr_failure_returns_without_action(self):
        task = self.make_task(mode=STORY_OPTION_UNIQUE)
        task.ocr = Mock(side_effect=RuntimeError("ocr engine failed"))
        self.assertFalse(self.run_at(task, 900.0))
        task.click_box.assert_not_called()
        task.send_key.assert_not_called()

    def test_guard_denial_before_polling_stops_before_ocr_or_input(self):
        for code in ("stopped", "not_foreground", "user_busy", "guard_error"):
            with self.subTest(code=code):
                task = self.make_task(mode=STORY_OPTION_FIRST)
                task._input_guard_check = Mock(return_value=GuardDecision.deny(code, "blocked"))
                task.ocr = Mock(side_effect=AssertionError("guard must stop before OCR"))
                self.assertFalse(self.run_at(task, 1000.0))
                task.ocr.assert_not_called()
                task.click_box.assert_not_called()
                task.send_key.assert_not_called()
                self.assertEqual(task._last_click_at, 0.0)

    def test_guard_denied_click_is_not_consumed_and_retries_after_release(self):
        for code in ("stopped", "user_busy", "not_foreground"):
            with self.subTest(code=code):
                task = self.make_task(mode=STORY_OPTION_UNIQUE)
                one = [self.mid_word("前往码头", x=1700, y=700, width=96)]
                task.ocr = Mock(side_effect=(
                    self.frame_readings(one) + self.frame_readings(one)
                    + self.frame_readings(one) + self.frame_readings(one)
                ))
                task._input_guard_check = Mock(side_effect=[
                    GuardDecision.allow(),
                    GuardDecision.allow(),
                    GuardDecision.deny(code, "input unavailable"),
                    GuardDecision.allow(),
                    GuardDecision.allow(),
                    GuardDecision.allow(),
                ])
                self.assertFalse(self.run_at(task, 1100.0))  # first stable frame
                self.assertFalse(self.run_at(task, 1100.7))  # click guard denies
                task.click_box.assert_not_called()
                self.assertIsNone(task._consumed_option_signature)
                self.assertEqual(task._last_click_at, 0.0)
                self.assertFalse(task.log_info.called)
                # The denial reset the streak; two fresh stable frames are needed.
                self.assertFalse(self.run_at(task, 1101.4))
                self.assertTrue(self.run_at(task, 1102.1))
                task.click_box.assert_called_once()
                box = task.click_box.call_args.args[0]
                self.assertEqual(box.name, "option")
                task.send_key.assert_not_called()
                self.assertEqual(task._input_guard_check.call_count, 6)

    def test_focus_loss_during_stability_resets_the_streak(self):
        task = self.make_task(mode=STORY_OPTION_UNIQUE)
        one = [self.mid_word("前往码头", x=1700, y=700, width=96)]
        task.ocr = Mock(side_effect=(
            self.frame_readings(one) + self.frame_readings(one) + self.frame_readings(one)
        ))
        self.assertFalse(self.run_at(task, 1200.0))
        self.assertEqual(task._option_stability.consecutive, 1)
        task._is_foreground = lambda: False
        self.assertFalse(self.run_at(task, 1200.7))
        self.assertEqual(task._option_stability.consecutive, 0)
        task._is_foreground = lambda: True
        self.assertFalse(self.run_at(task, 1201.4))
        task.click_box.assert_not_called()
        self.assertEqual(task._option_stability.consecutive, 1)

    def test_skip_or_confirm_templates_still_win_and_clear_option_streak(self):
        task = self.make_task(mode=STORY_OPTION_FIRST, skip_enabled=True)
        one = [self.mid_word("前往码头", x=1700, y=700, width=96)]
        task.ocr = Mock(side_effect=self.frame_readings(one))
        task.find_one = Mock(return_value=None)
        # One option reading is stable enough to be pending, but not clicked yet.
        self.assertFalse(self.run_at(task, 1299.4))
        self.assertEqual(task._option_stability.consecutive, 1)
        task.click_box.assert_not_called()
        confirm = Mock(confidence=0.97)
        task.find_one = Mock(return_value=confirm)
        self.assertTrue(self.run_at(task, 1300.6))
        task.find_one.assert_called_once_with(SKIP_STORY_CONFIRM_BUTTON_TEMPLATE, threshold=0.8)
        task.click_box.assert_called_once_with(confirm, after_sleep=0.1, move_back=True)
        self.assertEqual(task._option_stability.consecutive, 0)
        self.assertIsNone(task._consumed_option_signature)
        self.assertEqual(task.ocr.call_count, 4)  # only the first poll used OCR

    def test_ordinary_subtitle_path_without_options_still_sends_space(self):
        task = self.make_task(mode=STORY_OPTION_UNIQUE)
        task.ocr = Mock(side_effect=self.frame_readings([], with_subtitle=True))
        self.assertTrue(self.run_at(task, 1400.0))
        task.send_key.assert_called_once_with("Space", after_sleep=0.1)
        task.click_box.assert_not_called()


if __name__ == "__main__":
    unittest.main()
