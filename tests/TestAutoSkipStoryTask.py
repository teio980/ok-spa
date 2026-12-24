import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock, call, patch

import cv2
from ok.core.translation import get_translations
from ok.feature.FeatureSet import FeatureSet
from src.input_guard import GuardDecision
from src.story_vision import (
    STORY_OCR_TEXT_THRESHOLD,
    STORY_OPTION_CONFIG_KEY,
    STORY_OPTION_DEFAULT,
    STORY_OPTION_FIRST,
    STORY_OPTION_MODES,
    STORY_OPTION_PAUSE,
    STORY_OPTION_UNIQUE,
    STORY_TEXT_PENDING_REGION,
)
from src.tasks.AutoSkipStoryTask import (
    AutoSkipStoryTask,
    CURSOR_WAKE_DISTANCE_PX,
    CURSOR_WAKE_SETTLE_SECONDS,
    SKIP_BUTTON_TEMPLATE,
    SKIP_BUTTON_TEMPLATE_16X9,
    SKIP_CONFIRM_PENDING_POLLS,
    SKIP_CONFIRM_PENDING_SECONDS,
    SKIP_STORY_CONFIRM_BUTTON_TEMPLATE,
    STORY_OCR_MIN_INTERVAL,
)


def ocr_word(name, confidence=0.96, x=10, y=10, width=80, height=30):
    return SimpleNamespace(
        name=name, confidence=confidence, x=x, y=y, width=width, height=height,
    )


class TestAutoSkipStoryTask(unittest.TestCase):
    def make_task(self, *, frame=None, skip_enabled=False):
        task = AutoSkipStoryTask(Mock(), None)
        task.config = dict(task.default_config)
        task.config["Skip Story"] = skip_enabled
        if frame is not None:
            task.executor.frame = frame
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

    def image(self, name):
        root = Path(__file__).resolve().parents[1]
        frame = cv2.imread(str(root / "tests" / "images" / name))
        self.assertIsNotNone(frame, name)
        return frame

    def test_registered_as_default_enabled_top_level_trigger(self):
        from src.config import config

        self.assertIn(["src.tasks.AutoSkipStoryTask", "AutoSkipStoryTask"], config["trigger_tasks"])
        task = self.make_task()
        self.assertTrue(task.default_config["_enabled"])
        self.assertEqual(task.trigger_interval, 0.15)
        self.assertIsNone(getattr(task, "trigger_branch", None))
        self.assertIn("template_matching", config)

    def test_compiled_task_list_translation(self):
        task = self.make_task()
        tr = get_translations("zh_CN").gettext
        self.assertEqual(tr(task.name), "自动推进剧情")
        self.assertEqual(
            tr(task.description),
            "自动点击推进剧情提示或发送空格键推进对话。开启“跳过剧情”后改为识别并点击跳过按钮及确认按钮。仅在游戏窗口处于前台时生效。",
        )
        for text in task.config_description.values():
            self.assertNotEqual(tr(text), text)
        self.assertEqual(
            tr(task.config_description["Skip Story"]),
            "开启后改为点击剧情跳过按钮及确认按钮，而不是只推进对话；关闭时仅推进对话。",
        )
        self.assertEqual(
            tr(task.config_description["Click Cooldown (s)"]),
            "两次自动剧情操作之间的最小间隔（秒）。",
        )

    def test_default_config_and_validation(self):
        task = self.make_task()
        self.assertEqual(task.default_config["Match Threshold"], 0.8)
        self.assertEqual(task.default_config["Click Cooldown (s)"], 1.0)
        self.assertIs(task.default_config["Skip Story"], False)
        self.assertIsNone(task.validate_config("Match Threshold", 0.85))
        self.assertIsNotNone(task.validate_config("Match Threshold", 1.1))
        self.assertIsNotNone(task.validate_config("Match Threshold", True))
        self.assertIsNone(task.validate_config("Click Cooldown (s)", 5))
        self.assertIsNotNone(task.validate_config("Click Cooldown (s)", -1))
        self.assertIsNotNone(task.validate_config("Click Cooldown (s)", 61))
        self.assertIsNone(task.validate_config("Skip Story", True))
        self.assertIsNone(task.validate_config("Skip Story", False))
        self.assertIsNotNone(task.validate_config("Skip Story", 1))
        self.assertIsNone(task.validate_config("unknown", "ignored"))

    def test_default_disabled_clicks_dialogue_anchor_without_skip_templates_or_ocr(self):
        frame = self.image("skip_story_screen_16x9.png")
        task = self.make_task(frame=frame, skip_enabled=False)
        task.find_one = Mock(side_effect=AssertionError("skip templates must not run"))
        task.ocr = Mock(side_effect=AssertionError("anchors should advance without OCR"))
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.find_one.assert_not_called()
        task.ocr.assert_not_called()
        task.click_box.assert_called_once()
        box = task.click_box.call_args.args[0]
        # 视觉锚点给出 2560x1440 画布坐标，点击框必须落回 1920x1080 原始帧。
        self.assertEqual((box.x, box.y, box.width, box.height), (960, 989, 1, 1))
        self.assertEqual(box.name, "next")
        self.assertGreater(box.confidence, 0.99)
        self.assertEqual(task.click_box.call_args.kwargs, {"after_sleep": 0.1, "move_back": True})
        self.assertEqual(task._last_click_at, 100.0)
        self.assertEqual(task._skip_pending_until, 0.0)
        self.assertEqual(task.info_set.call_args.args, ("Last Match", "1.00"))
        self.assertTrue(task.log_info.called)
        self.assertFalse(task.log_info.call_args.kwargs.get("notify", False))
        task.send_key.assert_not_called()

    def test_skip_visual_target_is_scaled_to_1280x720_window(self):
        frame = cv2.resize(
            self.image("skip_story_screen_16x9.png"), (1280, 720), interpolation=cv2.INTER_AREA,
        )
        task = self.make_task(frame=frame, skip_enabled=True)
        task.find_one = Mock(return_value=None)
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.click_box.assert_called_once()
        box = task.click_box.call_args.args[0]
        # 日志中 1280x720 窗口曾把标准化坐标 (2458, 104) 直接当成点击位置。
        self.assertEqual((box.x, box.y, box.width, box.height), (1228, 52, 1, 1))
        self.assertEqual(box.name, "skip")
        self.assertGreater(box.confidence, 0.95)
        self.assertTrue(0 <= box.x < 1280 and 0 <= box.y < 720)
        self.assertEqual(task._skip_pending_until, 100.0 + SKIP_CONFIRM_PENDING_SECONDS)

    def test_enabled_template_skip_click_enters_pending_confirmation_window(self):
        task = self.make_task(skip_enabled=True)
        legacy = Mock(confidence=0.95, name="legacy")
        task.find_one = Mock(side_effect=[None, legacy, None])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        self.assertEqual(task.find_one.call_args_list, [
            call(SKIP_STORY_CONFIRM_BUTTON_TEMPLATE, threshold=0.8),
            call(SKIP_BUTTON_TEMPLATE, threshold=0.8),
            call(SKIP_BUTTON_TEMPLATE_16X9, threshold=0.8),
        ])
        task.click_box.assert_called_once_with(legacy, after_sleep=0.1, move_back=True)
        self.assertEqual(task._last_click_at, 100.0)
        self.assertEqual(task._skip_pending_until, 100.0 + SKIP_CONFIRM_PENDING_SECONDS)
        self.assertEqual(task._skip_pending_polls, SKIP_CONFIRM_PENDING_POLLS)
        task._wake_cursor.assert_called_once_with(legacy)
        self.assertEqual(task.info_set.call_args.args, ("Last Match", "0.95"))
        task.log_info.assert_called_once()
        self.assertIn("Skip button", task.log_info.call_args.args[0])
        self.assertTrue(task.log_info.call_args.kwargs["notify"])

    def test_cooldown_then_pending_only_accepts_confirmation_not_skip_or_talk(self):
        task = self.make_task(skip_enabled=True)
        skip_box = Mock(confidence=0.99)
        task.find_one = Mock(side_effect=[None, None, skip_box])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        self.assertEqual(task.find_one.call_count, 3)
        self.assertEqual(task.click_box.call_count, 1)

        # 冷却期内完全不再匹配或点击。
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.5):
            self.assertFalse(task.run())
        self.assertEqual(task.find_one.call_count, 3)
        self.assertEqual(task.click_box.call_count, 1)

        # In the pending window the skip template must not be queried again;
        # only confirmation template + OCR are allowed.
        task.find_one = Mock(return_value=None)
        task.executor.frame = self.image("skip_story_screen_16x9.png")
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=101.0):
            self.assertFalse(task.run())
        self.assertEqual(task.find_one.call_args_list[-1], call(
            SKIP_STORY_CONFIRM_BUTTON_TEMPLATE, threshold=0.8,
        ))
        self.assertEqual(task.find_one.call_count, 1)
        self.assertEqual(task.click_box.call_count, 1)
        self.assertEqual(task._skip_pending_until, 104.0)
        self.assertEqual(task._skip_pending_polls, SKIP_CONFIRM_PENDING_POLLS - 1)
        self.assertGreater(task.ocr.call_count, 0)

        # 时间窗到期也不能在未观察确认弹窗的情况下恢复首次跳过匹配。
        task.find_one = Mock(return_value=None)
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=104.0):
            self.assertFalse(task.run())
        self.assertEqual(task.find_one.call_args_list, [
            call(SKIP_STORY_CONFIRM_BUTTON_TEMPLATE, threshold=0.8),
        ])
        self.assertEqual(task.click_box.call_count, 1)
        self.assertEqual(task._skip_pending_until, 104.0)
        self.assertEqual(task._skip_pending_polls, 0)

        # Only after both the time window and required pending observations are exhausted.
        replacement = Mock(confidence=0.97)
        task.find_one = Mock(side_effect=[None, replacement, None])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=104.01):
            self.assertTrue(task.run())
        self.assertEqual(task.click_box.call_count, 2)
        task.click_box.assert_called_with(replacement, after_sleep=0.1, move_back=True)
        self.assertEqual(task._skip_pending_until, 108.01)
        self.assertEqual(task._skip_pending_polls, SKIP_CONFIRM_PENDING_POLLS)

    def test_confirmation_template_takes_priority_and_is_clicked(self):
        task = self.make_task(skip_enabled=True)
        confirm = Mock(confidence=0.98)
        task.find_one = Mock(return_value=confirm)
        task._skip_pending_until = 102.0
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.find_one.assert_called_once_with(SKIP_STORY_CONFIRM_BUTTON_TEMPLATE, threshold=0.8)
        task.click_box.assert_called_once_with(confirm, after_sleep=0.1, move_back=True)
        self.assertEqual(task._last_click_at, 100.0)
        self.assertEqual(task._skip_pending_until, 0.0)
        self.assertEqual(task.info_set.call_args.args, ("Last Match", "0.98"))
        task.log_info.assert_called_once()
        self.assertIn("confirmation", task.log_info.call_args.args[0])
        self.assertTrue(task.log_info.call_args.kwargs["notify"])

    def test_pending_synopsis_ocr_clicks_skip_story_button_and_scales_to_window(self):
        frame = cv2.resize(
            self.image("skip_story_confirm_screen_16x9.png"),
            (1920, 1080),
            interpolation=cv2.INTER_AREA,
        )
        task = self.make_task(frame=frame, skip_enabled=True)
        task.find_one = Mock(return_value=None)
        left, top, _, _, scale = STORY_TEXT_PENDING_REGION

        def crop_word(text, x, y, width, height):
            # Convert a 2560x1440-canvas OCR result back into the coordinates
            # that PaddleOCR reports for the resized pending-region crop.
            return ocr_word(
                text,
                confidence=0.99,
                x=(x - width / 2.0 - left) * scale,
                y=(y - height / 2.0 - top) * scale,
                width=width * scale,
                height=height * scale,
            )

        task.ocr = Mock(return_value=[
            crop_word("剧情梗概", 1268, 400, 206, 63),
            crop_word("继续观看", 862, 1126, 131, 45),
            crop_word("跳过剧情", 1671, 1125, 132, 54),
        ])
        # The value of the pending window has elapsed while other trigger tasks
        # occupied the executor; the required pending observations still apply.
        task._skip_pending_until = 104.0
        task._skip_pending_polls = SKIP_CONFIRM_PENDING_POLLS
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=105.0):
            self.assertTrue(task.run())

        task.find_one.assert_called_once_with(
            SKIP_STORY_CONFIRM_BUTTON_TEMPLATE, threshold=0.8,
        )
        task.ocr.assert_called_once()
        task.click_box.assert_called_once()
        box = task.click_box.call_args.args[0]
        self.assertEqual(box.name, "confirm")
        self.assertEqual((box.x, box.y, box.width, box.height), (1204, 824, 99, 40))
        self.assertIn("confirmation", task.log_info.call_args.args[0])
        self.assertTrue(task.log_info.call_args.kwargs["notify"])
        self.assertEqual(task._last_click_at, 105.0)
        self.assertEqual(task._skip_pending_until, 0.0)
        self.assertEqual(task._skip_pending_polls, 0)

    def test_confirmation_result_is_dropped_when_focus_changes_during_match(self):
        task = self.make_task(skip_enabled=True)
        task._is_foreground = Mock(side_effect=[True, False])
        task.find_one = Mock(return_value=Mock(confidence=0.98))
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.find_one.assert_called_once_with(SKIP_STORY_CONFIRM_BUTTON_TEMPLATE, threshold=0.8)
        task.click_box.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertEqual(task._skip_pending_until, 0.0)

    def test_disabled_ignores_template_search_and_background_is_never_acted_on(self):
        task = self.make_task(frame=self.image("skip_story_confirm_screen_16x9.png"))
        task.find_one = Mock(side_effect=AssertionError("disabled must not search skip templates"))
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.find_one.assert_not_called()
        task.click_box.assert_not_called()
        task.send_key.assert_not_called()

        task = self.make_task(skip_enabled=True)
        task._is_foreground = lambda: False
        task.find_one = Mock(side_effect=AssertionError("background must return before matching"))
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.find_one.assert_not_called()
        task.click_box.assert_not_called()

    def test_drops_skip_result_when_focus_changes_during_match(self):
        task = self.make_task(skip_enabled=True)
        task._is_foreground = Mock(side_effect=[True, False])
        task.find_one = Mock(side_effect=[None, Mock(confidence=0.99), Mock(confidence=0.99)])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.click_box.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertEqual(task._skip_pending_until, 0.0)

    def test_selects_the_higher_confidence_profile_match(self):
        task = self.make_task(skip_enabled=True)
        legacy = Mock(confidence=0.91)
        native_169 = Mock(confidence=0.97)
        task.find_one = Mock(side_effect=[None, legacy, native_169])
        task._is_foreground = Mock(side_effect=[True, True, True])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.click_box.assert_called_once_with(native_169, after_sleep=0.1, move_back=True)
        self.assertEqual(task.info_set.call_args.args, ("Last Match", "0.97"))

        task = self.make_task(skip_enabled=True)
        legacy = Mock(confidence=0.95)
        task.find_one = Mock(side_effect=[None, legacy, None])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.click_box.assert_called_once_with(legacy, after_sleep=0.1, move_back=True)

    def test_disabled_ignores_skip_and_confirm_ocr_text(self):
        frame = self.image("skip_story_confirm_screen_16x9.png")
        task = self.make_task(frame=frame, skip_enabled=False)
        task.find_one = Mock(side_effect=AssertionError("disabled must not search skip templates"))
        task.ocr = Mock(return_value=[
            ocr_word("跳过剧情"), ocr_word("确定"), ocr_word("确认跳过"),
        ])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.click_box.assert_not_called()
        task.send_key.assert_not_called()
        task.find_one.assert_not_called()

    def test_ocr_fallback_sends_space_for_dialogue_subtitle(self):
        frame = self.image("skip_story_confirm_screen_16x9.png")
        task = self.make_task(frame=frame, skip_enabled=False)
        top_auto = [ocr_word("自动播放", x=100, y=50, width=80, height=30)]
        bottom_subtitle = [ocr_word("这是一段对话字幕", x=100, y=10, width=200, height=30)]
        task.ocr = Mock(side_effect=[top_auto, [], bottom_subtitle, []])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        self.assertEqual(task.ocr.call_count, 4)
        for ocr_call in task.ocr.call_args_list:
            self.assertEqual(ocr_call.kwargs["threshold"], STORY_OCR_TEXT_THRESHOLD)
            self.assertIn("frame", ocr_call.kwargs)
        task.send_key.assert_called_once_with("Space", after_sleep=0.1)
        task.click_box.assert_not_called()
        self.assertEqual(task._last_click_at, 100.0)
        self.assertEqual(task.info_set.call_args.args, ("Last Match", "0.96"))
        self.assertIn("Space", task.log_info.call_args.args[0])
        self.assertFalse(task.log_info.call_args.kwargs.get("notify", False))

    def test_ocr_fallback_clicks_continue_prompt(self):
        frame = self.image("login_screen.png")
        task = self.make_task(frame=frame, skip_enabled=False)
        top_auto = [ocr_word("自动", x=100, y=50, width=80, height=30)]
        bottom_continue = [ocr_word("继续对话", x=100, y=10, width=200, height=30)]
        task.ocr = Mock(side_effect=[top_auto, [], bottom_continue, []])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.send_key.assert_not_called()
        task.click_box.assert_called_once()
        box = task.click_box.call_args.args[0]
        # OCR 框使用 2560x1440 画布坐标，需按 1920x1080 原始帧缩放。
        self.assertEqual(box.name, "next")
        self.assertEqual((box.x, box.y, box.width, box.height), (364, 776, 218, 32))
        self.assertEqual(task.click_box.call_args.kwargs, {"after_sleep": 0.1, "move_back": True})

    def test_ocr_target_is_scaled_to_1280x720_window(self):
        frame = cv2.resize(
            self.image("login_screen.png"), (1280, 720), interpolation=cv2.INTER_AREA,
        )
        task = self.make_task(frame=frame, skip_enabled=False)
        top_auto = [ocr_word("自动", x=100, y=50, width=80, height=30)]
        bottom_continue = [ocr_word("继续对话", x=100, y=10, width=200, height=30)]
        task.ocr = Mock(side_effect=[top_auto, [], bottom_continue, []])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.click_box.assert_called_once()
        box = task.click_box.call_args.args[0]
        self.assertEqual((box.x, box.y, box.width, box.height), (242, 517, 145, 22))
        self.assertEqual(box.name, "next")
        self.assertTrue(0 <= box.x < 1280 and box.x + box.width <= 1280)
        self.assertTrue(0 <= box.y < 720 and box.y + box.height <= 720)

    def test_ocr_fallback_is_throttled_but_can_act_again_after_interval(self):
        frame = self.image("login_screen.png")
        task = self.make_task(frame=frame, skip_enabled=False)
        task.ocr = Mock(return_value=[])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        self.assertEqual(task.ocr.call_count, 2)  # two top regions, then early stop
        self.assertEqual(task._last_ocr_at, 100.0)

        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.5):
            self.assertFalse(task.run())
        self.assertEqual(task.ocr.call_count, 2)

        with patch(
            "src.tasks.AutoSkipStoryTask.time.monotonic",
            return_value=100.0 + STORY_OCR_MIN_INTERVAL + 0.1,
        ):
            self.assertFalse(task.run())
        self.assertEqual(task.ocr.call_count, 4)

    def test_exploration_ui_is_detected_before_ocr_fallback(self):
        frame = self.image("exploration_hud_16x9.png")
        task = self.make_task(frame=frame, skip_enabled=False)
        task.ocr = Mock(side_effect=AssertionError("free-roaming HUD must skip OCR"))
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.ocr.assert_not_called()
        task.click_box.assert_not_called()
        task.send_key.assert_not_called()

    def test_missing_or_invalid_frame_is_handled_without_clicking(self):
        for bad_frame in (None, "not-an-image"):
            with self.subTest(frame=bad_frame):
                task = self.make_task(skip_enabled=True)
                task.executor.frame = bad_frame
                task.find_one = Mock(return_value=None)
                task.ocr = Mock(side_effect=AssertionError("must not OCR invalid frame"))
                with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
                    self.assertFalse(task.run())
                task.click_box.assert_not_called()
                task.ocr.assert_not_called()

    def test_focus_loss_after_anchor_detection_drops_click(self):
        frame = self.image("skip_story_screen_16x9.png")
        task = self.make_task(frame=frame, skip_enabled=False)
        task._is_foreground = Mock(side_effect=[True, False])
        task.ocr = Mock(side_effect=AssertionError("no OCR needed"))
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.click_box.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)

    def test_disabling_skip_while_pending_clears_pending_and_returns_to_talk(self):
        frame = self.image("skip_story_screen_16x9.png")
        task = self.make_task(frame=frame, skip_enabled=True)
        skip_box = Mock(confidence=0.99)
        task.find_one = Mock(side_effect=[None, None, skip_box])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        self.assertEqual(task._skip_pending_until, 104.0)
        self.assertEqual(task._skip_pending_polls, SKIP_CONFIRM_PENDING_POLLS)

        # User turns the Skip Story switch off before the confirmation appears.
        task.config["Skip Story"] = False
        task.find_one = Mock(side_effect=AssertionError("disabled must return to talk path"))
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=101.0):
            self.assertTrue(task.run())
        self.assertEqual(task._skip_pending_until, 0.0)
        self.assertEqual(task._skip_pending_polls, 0)
        task.find_one.assert_not_called()
        task.click_box.assert_called_with(
            ANY, after_sleep=0.1, move_back=True,
        )
        self.assertEqual(task.click_box.call_args.args[0].name, "next")

    def test_foreground_click_wakes_cursor_before_clicking_and_restores_afterwards(self):
        task = self.make_task(skip_enabled=True)
        events = []
        task._wake_cursor = Mock(side_effect=lambda box: events.append("wake") or (500, 400))
        task._restore_cursor = Mock(side_effect=lambda position: events.append(("restore", position)))
        task.click_box = Mock(side_effect=lambda *args, **kwargs: events.append("click"))
        task.find_one = Mock(side_effect=[None, None, Mock(confidence=0.99)])
        with patch("src.tasks.AutoSkipStoryTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        self.assertEqual(events, ["wake", "click", ("restore", (500, 400))])
        task._wake_cursor.assert_called_once()

    def test_wake_cursor_moves_to_target_and_sends_relative_motion(self):
        task = self.make_task()
        box = SimpleNamespace(x=1000, y=600, width=100, height=40, confidence=0.9)
        api = SimpleNamespace(
            GetCursorPos=Mock(side_effect=[(500, 400), (1050, 620)]),
            GetSystemMetrics=Mock(return_value=1920),
            mouse_event=Mock(),
        )
        with patch.dict(sys.modules, {
            "win32api": api,
            "win32con": SimpleNamespace(MOUSEEVENTF_MOVE=1),
        }), patch("src.tasks.AutoSkipStoryTask.time.sleep") as sleep, \
                patch("src.tasks.AutoSkipStoryTask.record_diagnostic"):
            original = AutoSkipStoryTask._wake_cursor(task, box)
        self.assertEqual(original, (500, 400))
        task.move.assert_called_once_with(1050, 620)
        self.assertEqual(api.mouse_event.call_args_list, [
            call(1, CURSOR_WAKE_DISTANCE_PX, 0, 0, 0),
            call(1, -CURSOR_WAKE_DISTANCE_PX, 0, 0, 0),
        ])
        self.assertEqual(sleep.call_args_list, [
            call(CURSOR_WAKE_SETTLE_SECONDS),
            call(CURSOR_WAKE_SETTLE_SECONDS),
        ])

    def test_child_session_click_leaves_the_host_cursor_alone(self):
        from ok.device.interaction_methods.child_session import (
            ChildSessionInteraction as FrameworkChildSessionInteraction,
        )

        class ChildSessionInteraction(FrameworkChildSessionInteraction):
            def __init__(self):
                pass

        task = self.make_task()
        task.executor.interaction = ChildSessionInteraction()
        box = SimpleNamespace(x=1000, y=600, width=100, height=40, confidence=0.9)
        never = Mock(side_effect=AssertionError("must not touch the host cursor"))
        api = SimpleNamespace(
            GetCursorPos=never, GetSystemMetrics=never, mouse_event=never, SetCursorPos=never,
        )
        with patch.dict(sys.modules, {
            "win32api": api,
            "win32con": SimpleNamespace(MOUSEEVENTF_MOVE=1),
        }):
            # The agent moves the pointer inside the child session for each click,
            # so the host pointer neither needs waking nor restoring.
            self.assertIsNone(task._wake_cursor(box))
            task._restore_cursor((500, 400))
        for probe in (api.GetCursorPos, api.GetSystemMetrics, api.mouse_event, api.SetCursorPos):
            probe.assert_not_called()
        task.move.assert_not_called()

    def test_exported_template_matches_skip_story_screenshot(self):
        root = Path(__file__).resolve().parents[1]
        frame = cv2.imread(str(root / "tests" / "images" / "skip_story_screen.png"))
        self.assertIsNotNone(frame)
        feature_set = FeatureSet(
            False,
            None,
            0.002,
            0.002,
            default_threshold=0.8,
            template_folder=str(root / "assets" / "templates"),
        )
        boxes = feature_set.find_feature(frame, SKIP_BUTTON_TEMPLATE, threshold=0.8, limit=1)
        self.assertEqual(len(boxes), 1)
        self.assertGreater(boxes[0].confidence, 0.99)
        self.assertEqual((boxes[0].x, boxes[0].y, boxes[0].width, boxes[0].height),
                         (2158, 56, 102, 84))

        # 同一 16:10 比例缩到最小支持分辨率后仍应命中跳过按钮。
        scaled = cv2.resize(frame, (1280, 800), interpolation=cv2.INTER_AREA)
        boxes = feature_set.find_feature(scaled, SKIP_BUTTON_TEMPLATE, threshold=0.8, limit=1)
        self.assertEqual(len(boxes), 1)
        self.assertGreater(boxes[0].confidence, 0.95)
        self.assertEqual((boxes[0].x, boxes[0].y, boxes[0].width, boxes[0].height),
                         (1199, 31, 57, 47))

    def test_native_sixteen_by_nine_skip_template_and_legacy_do_not_cross_match(self):
        root = Path(__file__).resolve().parents[1]
        frame = cv2.imread(str(root / "tests" / "images" / "skip_story_screen_16x9.png"))
        self.assertIsNotNone(frame)
        self.assertEqual(frame.shape[:2], (1080, 1920))
        feature_set = FeatureSet(
            False,
            None,
            0.002,
            0.002,
            default_threshold=0.8,
            template_folder=str(root / "assets" / "templates"),
        )
        boxes = feature_set.find_feature(frame, SKIP_BUTTON_TEMPLATE_16X9, threshold=0.8, limit=1)
        self.assertEqual(len(boxes), 1)
        self.assertGreater(boxes[0].confidence, 0.95)
        self.assertEqual((boxes[0].x, boxes[0].y, boxes[0].width, boxes[0].height),
                         (1803, 53, 87, 61))
        self.assertEqual(feature_set.find_feature(frame, SKIP_BUTTON_TEMPLATE, threshold=0.8, limit=1), [])

        scaled = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
        boxes = feature_set.find_feature(scaled, SKIP_BUTTON_TEMPLATE_16X9, threshold=0.8, limit=1)
        self.assertEqual(len(boxes), 1)
        self.assertGreater(boxes[0].confidence, 0.94)
        self.assertEqual((boxes[0].x, boxes[0].y, boxes[0].width, boxes[0].height),
                         (1202, 35, 58, 41))
        self.assertEqual(feature_set.find_feature(scaled, SKIP_BUTTON_TEMPLATE, threshold=0.8, limit=1), [])

    def test_exported_confirmation_template_matches_dialog_across_sixteen_by_nine_resolutions(self):
        root = Path(__file__).resolve().parents[1]
        frame = cv2.imread(str(root / "tests" / "images" / "skip_story_confirm_screen_16x9.png"))
        self.assertIsNotNone(frame)
        self.assertEqual(frame.shape[:2], (1440, 2560))
        feature_set = FeatureSet(
            False,
            None,
            0.002,
            0.002,
            default_threshold=0.8,
            template_folder=str(root / "assets" / "templates"),
        )
        cases = [
            ((2560, 1440), 0.99, (1460, 1088, 427, 77)),
            ((2304, 1296), 0.94, (1314, 979, 384, 69)),
            ((1920, 1080), 0.97, (1095, 816, 320, 58)),
            ((1280, 720), 0.90, (730, 544, 214, 38)),
        ]
        for (width, height), min_confidence, geometry in cases:
            with self.subTest(size=(width, height)):
                resized = frame if (width, height) == (2560, 1440) else cv2.resize(
                    frame, (width, height), interpolation=cv2.INTER_AREA
                )
                boxes = feature_set.find_feature(
                    resized, SKIP_STORY_CONFIRM_BUTTON_TEMPLATE, threshold=0.8, limit=1
                )
                self.assertEqual(len(boxes), 1)
                self.assertGreater(boxes[0].confidence, min_confidence)
                self.assertEqual(
                    (boxes[0].x, boxes[0].y, boxes[0].width, boxes[0].height), geometry
                )

        # 二次确认模板不能把只有右上角首次跳过按钮的旧剧情画面当成确认窗口。
        for name in ("skip_story_screen.png", "skip_story_screen_16x9.png"):
            with self.subTest(old_frame=name):
                old_frame = cv2.imread(str(root / "tests" / "images" / name))
                self.assertEqual(
                    feature_set.find_feature(
                        old_frame, SKIP_STORY_CONFIRM_BUTTON_TEMPLATE, threshold=0.8, limit=1
                    ),
                    [],
                )


if __name__ == "__main__":
    unittest.main()
