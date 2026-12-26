import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import cv2
from ok import Box
from ok.core.translation import get_translations
from ok.feature.FeatureSet import FeatureSet

from src.tasks.AutoCollectCluesTask import (
    CLUE_CORE_THRESHOLD,
    CLUE_CORE_TEMPLATE,
    CLUE_DECISION_FRAME_TIMEOUT_SECONDS,
    CLUE_INTERFACE_SEARCH_TO_X,
    CLUE_INTERFACE_SEARCH_TO_Y,
    CLUE_INTERFACE_SEARCH_X,
    CLUE_INTERFACE_SEARCH_Y,
    CLUE_INTERFACE_TEMPLATE,
    CLUE_SEARCH_TEMPLATES,
    CLUE_TEMPLATES,
    END_OBSERVATION_REARM_SECONDS,
    END_OBSERVATION_SEARCH_X,
    END_OBSERVATION_SEARCH_Y,
    END_OBSERVATION_TEMPLATE,
    END_OBSERVATION_TEMPLATES,
    END_OBSERVATION_TEXT_MIN_THRESHOLD,
    END_OBSERVATION_TEXT_TEMPLATE,
    END_OBSERVATION_TWO_BUTTON_TEMPLATE,
    SAME_CLUE_REARM_SECONDS,
    SEARCH_MOVE_HOLD_SECONDS,
    SEARCH_MOVE_KEY,
    SEARCH_MOVE_SETTLE_SECONDS,
    SEARCH_PROMPT_SEARCH_X,
    SEARCH_PROMPT_SEARCH_Y,
    SEARCH_PROMPT_TEMPLATE,
    AutoCollectCluesTask,
    deduplicate_clue_boxes,
)
from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, CLICK_HOVER_SECONDS
from src.input_guard import GuardDecision

UI_CLICK_OPTIONS = {
    "move": False,
    "down_time": CLICK_HOLD_SECONDS,
    "after_sleep": CLICK_AFTER_SLEEP,
}


class TestAutoCollectCluesTask(unittest.TestCase):
    CLUE_SOURCE_IMAGE = "clue_collection_16x9.png"
    CLUE_COMPLETE_IMAGE = "clue_collection_complete_16x9.png"
    NEGATIVE_IMAGES = (
        "login_screen.png",
        "auto_battle_pending.png",
        "auto_battle_locked.png",
        "auto_resolve_prompt.png",
        "auto_dodge_prompt.png",
        "skip_story_screen.png",
        "exploration_hud_16x9.png",
        "skip_story_screen_16x9.png",
        "skip_story_confirm_screen_16x9.png",
        "combat_16x9_pending_resolve.png",
    )
    # 1920x1080 标注原图（tests/images/clue_collection_16x9.png）上的实际匹配框。
    NATIVE_GEOMETRY = {
        CLUE_INTERFACE_TEMPLATE: (1443, 144, 202, 58),
        CLUE_TEMPLATES[0]: (1056, 285, 95, 61),
        CLUE_TEMPLATES[1]: (67, 926, 105, 81),
        CLUE_TEMPLATES[2]: (1285, 699, 101, 73),
    }
    # 同一张 16:9 截图缩到最低支持分辨率 1280x720 后的实际匹配框。
    SCALED_GEOMETRY = {
        CLUE_INTERFACE_TEMPLATE: (962, 96, 135, 39),
        CLUE_TEMPLATES[0]: (704, 190, 63, 41),
        CLUE_TEMPLATES[1]: (45, 617, 70, 54),
        CLUE_TEMPLATES[2]: (857, 466, 67, 49),
    }
    END_OBSERVATION_GEOMETRY = (1412, 959, 321, 59)
    END_OBSERVATION_TWO_BUTTON_GEOMETRY = (1578, 959, 298, 59)
    SEARCH_PROMPT_GEOMETRY = (1726, 974, 160, 67)
    CLUE_CORE_GEOMETRY = (659, 783, 60, 32)

    def make_task(self):
        task = AutoCollectCluesTask(Mock(), None)
        task.config = dict(task.default_config)
        task.executor.frame = Mock(shape=(1080, 1920, 3))
        task.executor.next_frame = Mock(side_effect=lambda **kwargs: task.executor.frame)
        task.click_box = Mock()
        task.move = Mock()
        task.sleep = Mock()
        task.send_key = Mock()
        task.info_set = Mock()
        task.log_info = Mock()
        task._is_foreground = lambda: True
        task._input_guard_check = Mock(return_value=GuardDecision.allow())
        task._test_interface_box = Mock(confidence=0.97)
        task._test_search_prompt_box = None
        task._test_end_box = None
        task._test_two_button_end_box = None
        task._test_end_text_box = Mock(confidence=0.99)
        task.find_one = Mock(
            side_effect=lambda name, **kwargs: (
                task._test_interface_box
                if name == CLUE_INTERFACE_TEMPLATE
                else task._test_search_prompt_box
                if name == SEARCH_PROMPT_TEMPLATE
                else task._test_end_box
                if name == END_OBSERVATION_TEMPLATE
                else task._test_two_button_end_box
                if name == END_OBSERVATION_TWO_BUTTON_TEMPLATE
                else task._test_end_text_box
                if name == END_OBSERVATION_TEXT_TEMPLATE
                else None
            )
        )
        task.find_feature = Mock(return_value=[])
        return task

    def set_candidates(self, task, candidates_by_template):
        task.find_feature = Mock(
            side_effect=lambda name, **kwargs: list(candidates_by_template.get(name, []))
        )

    def clue_threshold(self, template, threshold=0.8):
        return min(threshold, CLUE_CORE_THRESHOLD) if template == CLUE_CORE_TEMPLATE else threshold

    def full_frame_calls(self, task, frame, threshold=0.8):
        return [
            call(
                name,
                threshold=self.clue_threshold(name, threshold),
                frame=frame,
                x=0,
                y=0,
                to_x=1,
                to_y=1,
                limit=0,
            )
            for name in CLUE_SEARCH_TEMPLATES
        ]

    def clue_scan_calls(self, frame, matched_template, threshold=0.8):
        """首次全帧扫描与点击前重定位都会扫描全部线索外观，各自使用对应阈值。"""
        calls = self.full_frame_calls(None, frame, threshold)
        return [*calls, *calls]

    def find_one_calls(self, task, name):
        return [item for item in task.find_one.call_args_list if item.args[0] == name]

    def interface_call(self, frame, threshold=0.8, *, use_roi=True):
        return call(
            CLUE_INTERFACE_TEMPLATE,
            threshold=threshold,
            frame=frame,
            x=CLUE_INTERFACE_SEARCH_X if use_roi else 0,
            y=CLUE_INTERFACE_SEARCH_Y if use_roi else 0,
            to_x=CLUE_INTERFACE_SEARCH_TO_X if use_roi else 1,
            to_y=CLUE_INTERFACE_SEARCH_TO_Y if use_roi else 1,
        )

    def end_observation_calls(self, frame, threshold=0.8):
        return [
            call(
                template,
                threshold=threshold,
                frame=frame,
                x=END_OBSERVATION_SEARCH_X,
                y=END_OBSERVATION_SEARCH_Y,
                to_x=1,
                to_y=1,
            )
            for template in END_OBSERVATION_TEMPLATES
        ]

    def search_prompt_call(self, frame, threshold=0.8):
        return call(
            SEARCH_PROMPT_TEMPLATE,
            threshold=threshold,
            frame=frame,
            x=SEARCH_PROMPT_SEARCH_X,
            y=SEARCH_PROMPT_SEARCH_Y,
            to_x=1,
            to_y=1,
        )

    def end_observation_text_call(self, frame, box, threshold=0.8):
        return call(
            END_OBSERVATION_TEXT_TEMPLATE,
            threshold=max(threshold, END_OBSERVATION_TEXT_MIN_THRESHOLD),
            frame=frame,
            box=box,
        )

    def test_registered_as_default_enabled_top_level_trigger(self):
        from src.config import config

        self.assertIn(
            ["src.tasks.AutoCollectCluesTask", "AutoCollectCluesTask"],
            config["trigger_tasks"],
        )
        task = self.make_task()
        self.assertTrue(task.default_config["_enabled"])
        self.assertGreater(task.trigger_interval, 0)
        self.assertIsNone(getattr(task, "trigger_branch", None))
        self.assertIn("template_matching", config)

    def test_compiled_task_list_translation(self):
        task = self.make_task()
        tr = get_translations("zh_CN").gettext
        self.assertEqual(tr(task.name), "自动收集线索")
        self.assertEqual(
            tr(task.description),
            "识别到线索收集界面时自动点击画面中的线索；没有可见线索时按住 S 移动镜头继续搜索，"
            "线索收集完成后点击结束观察，仅在游戏窗口处于前台时生效。",
        )
        for text in (*task.config_description.keys(), *task.config_description.values()):
            self.assertNotEqual(tr(text), text)

    def test_default_config_and_validation(self):
        task = self.make_task()
        self.assertEqual(task.default_config["Match Threshold"], 0.8)
        self.assertEqual(task.default_config["Click Cooldown (s)"], 1.0)
        self.assertEqual(task.default_config["Clue Click Interval (s)"], 1.0)
        self.assertIsNone(task.validate_config("Match Threshold", 0.85))
        self.assertIsNotNone(task.validate_config("Match Threshold", 1.1))
        self.assertIsNotNone(task.validate_config("Match Threshold", True))
        self.assertIsNone(task.validate_config("Click Cooldown (s)", 5))
        self.assertIsNotNone(task.validate_config("Click Cooldown (s)", -1))
        self.assertIsNotNone(task.validate_config("Click Cooldown (s)", 61))
        self.assertIsNone(task.validate_config("Clue Click Interval (s)", 0))
        self.assertIsNone(task.validate_config("Clue Click Interval (s)", 2.5))
        self.assertIsNone(task.validate_config("Clue Click Interval (s)", 60))
        self.assertIsNotNone(task.validate_config("Clue Click Interval (s)", -0.1))
        self.assertIsNotNone(task.validate_config("Clue Click Interval (s)", 61))
        self.assertIsNotNone(task.validate_config("Clue Click Interval (s)", True))
        self.assertIsNotNone(task.validate_config("Clue Click Interval (s)", "2"))
        self.assertIsNone(task.validate_config("unknown", "ignored"))

    def test_without_interface_checks_prompt_then_end_without_searching_clue_markers(self):
        task = self.make_task()
        frame = task.executor.frame
        task._test_interface_box = None
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        self.assertEqual(
            task.find_one.call_args_list,
            [
                self.interface_call(frame),
                self.search_prompt_call(frame),
                *self.end_observation_calls(frame),
            ],
        )
        task.find_feature.assert_not_called()
        task.click_box.assert_not_called()
        task.send_key.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertEqual(task._recent_clicks, [])

    def test_non_16x9_legacy_frame_keeps_full_frame_interface_search(self):
        task = self.make_task()
        frame = Mock(shape=(1200, 1920, 3))
        task.executor.frame = frame
        task._test_interface_box = None
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        self.assertEqual(
            self.find_one_calls(task, CLUE_INTERFACE_TEMPLATE),
            [self.interface_call(frame, use_roi=False)],
        )

    def test_interface_without_visible_clue_or_end_button_holds_s_to_keep_searching(self):
        task = self.make_task()
        frame = task.executor.frame
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        self.assertEqual(task.find_feature.call_args_list, self.full_frame_calls(task, frame))
        self.assertEqual(
            task.find_one.call_args_list,
            [
                self.interface_call(frame),
                *self.end_observation_calls(frame),
            ],
        )
        self.assertEqual(
            task.send_key.call_args_list,
            [call(SEARCH_MOVE_KEY, down_time=SEARCH_MOVE_HOLD_SECONDS, after_sleep=SEARCH_MOVE_SETTLE_SECONDS)],
        )
        task.click_box.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertEqual(task._recent_clicks, [])

    def test_search_prompt_alone_marks_active_search_and_holds_s(self):
        task = self.make_task()
        frame = task.executor.frame
        task._test_interface_box = None
        task._test_search_prompt_box = Mock(confidence=0.93)
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        self.assertEqual(
            task.find_one.call_args_list,
            [
                self.interface_call(frame),
                self.search_prompt_call(frame),
                *self.end_observation_calls(frame),
            ],
        )
        self.assertEqual(task.find_feature.call_args_list, self.full_frame_calls(task, frame))
        task.send_key.assert_called_once_with(
            SEARCH_MOVE_KEY,
            down_time=SEARCH_MOVE_HOLD_SECONDS,
            after_sleep=SEARCH_MOVE_SETTLE_SECONDS,
        )
        task.click_box.assert_not_called()

    def test_search_prompt_alone_still_collects_a_visible_clue(self):
        task = self.make_task()
        task._test_interface_box = None
        task._test_search_prompt_box = Mock(confidence=0.93)
        clue = Box(500, 300, 105, 81, 0.99, CLUE_TEMPLATES[1])
        self.set_candidates(task, {CLUE_TEMPLATES[1]: [clue]})
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.click_box.assert_called_once_with(clue, **UI_CLICK_OPTIONS)
        task.send_key.assert_not_called()

    def test_end_observation_takes_priority_over_search_move(self):
        task = self.make_task()
        task._test_interface_box = None
        task._test_search_prompt_box = Mock(confidence=0.93)
        end_box = Box(1412, 959, 321, 59, 0.95, END_OBSERVATION_TEMPLATE)
        task._test_end_box = end_box
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.click_box.assert_called_once_with(end_box, **UI_CLICK_OPTIONS)
        task.send_key.assert_not_called()

    def test_drops_search_move_when_focus_changes_during_match(self):
        task = self.make_task()
        task._is_foreground = Mock(side_effect=[True, False])
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.send_key.assert_not_called()
        task.click_box.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertEqual(task._recent_clicks, [])

    def test_single_clue_is_clicked_once_then_skipped_while_it_lingers(self):
        task = self.make_task()
        frame = task.executor.frame
        clue = Box(500, 300, 105, 81, 0.99, CLUE_TEMPLATES[1])
        self.set_candidates(task, {CLUE_TEMPLATES[1]: [clue]})

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        self.assertEqual(
            task.find_feature.call_args_list,
            self.clue_scan_calls(frame, CLUE_TEMPLATES[1]),
        )
        task.click_box.assert_called_once_with(clue, **UI_CLICK_OPTIONS)
        self.assertEqual(task._last_click_at, 100.0)
        self.assertEqual(len(task._recent_clicks), 1)
        self.assertAlmostEqual(task._recent_clicks[0][0], (500 + 105 / 2) / 1920)
        self.assertAlmostEqual(task._recent_clicks[0][1], (300 + 81 / 2) / 1080)
        self.assertEqual(task.info_set.call_args.args, ("Last Match", "0.99"))
        task.log_info.assert_called_once()

        # 冷却期内不重检、不重复点击，即使线索图标仍然可见。
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.5):
            self.assertFalse(task.run())
        self.assertEqual(task.find_one.call_count, 1)
        self.assertEqual(task.click_box.call_count, 1)

        # 只有这一个线索且它仍停留：冷却结束也不立刻重复点它。
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=101.0):
            self.assertFalse(task.run())
        # 图标仍在时即使全部近期点过，也只等待图标消失，不会把它当作已收完而点结束观察。
        self.assertEqual(self.find_one_calls(task, END_OBSERVATION_TEMPLATE), [])
        self.assertEqual(task.click_box.call_count, 1)

        # 图标一直没消失时，超过重新允许点击的时限后才会重试。
        with patch(
            "src.tasks.AutoCollectCluesTask.time.monotonic",
            return_value=100.0 + SAME_CLUE_REARM_SECONDS + 0.1,
        ):
            self.assertTrue(task.run())
        self.assertEqual(task.click_box.call_count, 2)

    def test_clicks_all_five_visible_clues_once_even_if_icons_remain(self):
        task = self.make_task()
        task.config["Click Cooldown (s)"] = 0.0
        task.config["Clue Click Interval (s)"] = 0.0
        boxes = [
            Box(180, 180, 95, 61, 0.99, CLUE_TEMPLATES[0]),
            Box(480, 240, 105, 81, 0.99, CLUE_TEMPLATES[1]),
            Box(860, 180, 101, 73, 0.99, CLUE_TEMPLATES[2]),
            Box(1240, 300, 105, 81, 0.99, CLUE_TEMPLATES[1]),
            Box(1740, 520, 95, 61, 0.99, CLUE_TEMPLATES[0]),
        ]
        self.set_candidates(
            task,
            {
                CLUE_TEMPLATES[0]: [boxes[0], boxes[4]],
                CLUE_TEMPLATES[1]: [boxes[1], boxes[3]],
                CLUE_TEMPLATES[2]: [boxes[2]],
            },
        )

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            for _ in range(5):
                self.assertTrue(task.run())
            self.assertEqual(task.click_box.call_count, 5)
            self.assertCountEqual(
                [(box.x, box.y, box.width, box.height) for box in boxes],
                [
                    (clicked.args[0].x, clicked.args[0].y, clicked.args[0].width, clicked.args[0].height)
                    for clicked in task.click_box.call_args_list
                ],
            )
            # 五个都点过且都还在画面里时，不重复点任何一个。
            self.assertFalse(task.run())
            self.assertEqual(task.click_box.call_count, 5)
            self.assertEqual(len(task._recent_clicks), 5)

            # 超过重新允许点击的时限后，这些仍可见的线索才重新参与点击。
            with patch(
                "src.tasks.AutoCollectCluesTask.time.monotonic",
                return_value=100.0 + SAME_CLUE_REARM_SECONDS + 0.1,
            ):
                self.assertTrue(task.run())
            self.assertEqual(task.click_box.call_count, 6)

    def test_clue_click_interval_delays_next_clue_but_not_end_observation(self):
        task = self.make_task()
        task.config["Click Cooldown (s)"] = 0.0
        task.config["Clue Click Interval (s)"] = 2.0
        first = Box(180, 180, 95, 61, 0.99, CLUE_TEMPLATES[0])
        second = Box(480, 240, 105, 81, 0.97, CLUE_TEMPLATES[1])
        self.set_candidates(
            task,
            {CLUE_TEMPLATES[0]: [first], CLUE_TEMPLATES[1]: [second]},
        )

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.click_box.assert_called_once_with(first, **UI_CLICK_OPTIONS)
        self.assertEqual(task._last_clue_click_at, 100.0)

        # 全局冷却已关闭，但线索之间的间隔未到：第二个线索可见也不能提前点击。
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=101.9):
            self.assertFalse(task.run())
        self.assertEqual(task.click_box.call_count, 1)

        # 到达设置的间隔后才能继续点下一个线索，而不是沿用旧的全局冷却数值。
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=102.0):
            self.assertTrue(task.run())
        self.assertEqual(
            task.click_box.call_args_list,
            [call(first, **UI_CLICK_OPTIONS), call(second, **UI_CLICK_OPTIONS)],
        )
        self.assertEqual(task._last_clue_click_at, 102.0)

        # 线索全部消失后，即使离上一次线索点击还不到 2 秒，也可按全局冷却立即结束观察。
        self.set_candidates(task, {})
        task._test_interface_box = None
        end_box = Box(1412, 959, 321, 59, 0.96, END_OBSERVATION_TEMPLATE)
        task._test_end_box = end_box
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=102.1):
            self.assertTrue(task.run())
        self.assertEqual(task.click_box.call_args_list[-1], call(end_box, **UI_CLICK_OPTIONS))
        self.assertEqual(task._last_clue_click_at, 102.0)
        self.assertEqual(task._last_end_click_at, 102.1)

    def test_leaving_interface_clears_click_memory(self):
        task = self.make_task()
        clue = Box(500, 300, 105, 81, 0.99, CLUE_TEMPLATES[1])
        self.set_candidates(task, {CLUE_TEMPLATES[1]: [clue]})

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        self.assertEqual(task.click_box.call_count, 1)

        task._test_interface_box = None
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=101.0):
            self.assertFalse(task.run())
        self.assertEqual(task._recent_clicks, [])

        # 回到界面后，即使不到 5 秒，同一个位置的新线索也可以再次点击。
        task._test_interface_box = Mock(confidence=0.97)
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=101.1):
            self.assertTrue(task.run())
        self.assertEqual(task.click_box.call_count, 2)

    def test_skips_without_foreground_or_frame(self):
        task = self.make_task()
        task._is_foreground = lambda: False
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.find_one.assert_not_called()
        task.find_feature.assert_not_called()
        task.click_box.assert_not_called()

        task = self.make_task()
        task.executor.frame = None
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.find_one.assert_not_called()
        task.find_feature.assert_not_called()
        task.click_box.assert_not_called()

    def test_drops_result_when_focus_changes_during_match(self):
        task = self.make_task()
        task._is_foreground = Mock(side_effect=[True, False])
        clue = Box(500, 300, 105, 81, 0.99, CLUE_TEMPLATES[1])
        self.set_candidates(task, {CLUE_TEMPLATES[1]: [clue]})
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.click_box.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertEqual(task._recent_clicks, [])

    def test_clicks_end_observation_after_last_clue_disappears(self):
        task = self.make_task()
        frame = task.executor.frame
        clue = Box(500, 300, 105, 81, 0.99, CLUE_TEMPLATES[1])
        self.set_candidates(task, {CLUE_TEMPLATES[1]: [clue]})
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.click_box.assert_called_once_with(clue, **UI_CLICK_OPTIONS)

        # 刚点完的线索还在淡出：仍能看到线索时不搜索结束按钮。
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=101.0):
            self.assertFalse(task.run())
        self.assertEqual(self.find_one_calls(task, END_OBSERVATION_TEMPLATE), [])
        self.assertEqual(task.click_box.call_count, 1)

        # 新截图「线索已集齐」：线索收集界面标记不再出现，右下角出现「结束观察」。
        clue_lookups = task.find_feature.call_count
        task._test_interface_box = None
        end_box = Box(1412, 959, 321, 59, 0.96, END_OBSERVATION_TEMPLATE)
        task._test_end_box = end_box
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=101.1):
            self.assertTrue(task.run())

        # 没有界面标记时不去搜索线索图标，但仍会按阈值搜索右下角的结束按钮。
        self.assertEqual(task.find_feature.call_count, clue_lookups)
        self.assertEqual(
            self.find_one_calls(task, END_OBSERVATION_TEMPLATE),
            [self.end_observation_calls(frame)[0]],
        )
        self.assertEqual(
            task.click_box.call_args_list,
            [call(clue, **UI_CLICK_OPTIONS), call(end_box, **UI_CLICK_OPTIONS)],
        )
        self.assertEqual(task._last_click_at, 101.1)
        self.assertEqual(task._last_end_click_at, 101.1)
        self.assertEqual(task._recent_clicks, [])
        self.assertEqual(task.info_set.call_args.args, ("Last Match", "0.96"))
        self.assertIn("End Observation", task.log_info.call_args.args[0])
        self.assertTrue(task.log_info.call_args.kwargs["notify"])

    def test_interface_without_clues_can_also_finish_with_end_observation(self):
        task = self.make_task()
        end_box = Box(1412, 959, 321, 59, 0.95, END_OBSERVATION_TEMPLATE)
        task._test_end_box = end_box
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.click_box.assert_called_once_with(end_box, **UI_CLICK_OPTIONS)

    def test_two_button_completion_clicks_end_observation_with_alternate_template(self):
        task = self.make_task()
        frame = task.executor.frame
        task._test_interface_box = None
        end_box = Box(
            1578, 959, 298, 59, 0.99, END_OBSERVATION_TWO_BUTTON_TEMPLATE
        )
        task._test_two_button_end_box = end_box
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        self.assertEqual(
            self.find_one_calls(task, END_OBSERVATION_TEMPLATE),
            [self.end_observation_calls(frame)[0]],
        )
        self.assertEqual(
            self.find_one_calls(task, END_OBSERVATION_TWO_BUTTON_TEMPLATE),
            [self.end_observation_calls(frame)[1]],
        )
        task.click_box.assert_called_once_with(end_box, **UI_CLICK_OPTIONS)
        self.assertEqual(task._last_click_at, 100.0)
        self.assertEqual(task._last_end_click_at, 100.0)
        self.assertEqual(task.info_set.call_args.args, ("Last Match", "0.99"))

    def test_text_confirmation_rejects_button_shaped_false_positive(self):
        # 月卡界面的「续订」按钮会命中整按钮模板（模板 23 实测 0.834），但按钮内没有「结束观察」文字。
        task = self.make_task()
        frame = task.executor.frame
        task._test_interface_box = None
        false_button = Box(1551, 902, 321, 59, 0.834, END_OBSERVATION_TEMPLATE)
        task._test_end_box = false_button
        task._test_end_text_box = None
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())

        # 整按钮命中后必须用按钮框作为搜索区域做文字确认；文字不匹配时不能点击。
        self.assertEqual(
            self.find_one_calls(task, END_OBSERVATION_TEXT_TEMPLATE),
            [self.end_observation_text_call(frame, false_button)],
        )
        # 单个模板候选被文字确认否决后，仍会继续尝试双按钮模板，但同样不会点击。
        self.assertEqual(
            self.find_one_calls(task, END_OBSERVATION_TWO_BUTTON_TEMPLATE),
            [self.end_observation_calls(frame)[1]],
        )
        task.click_box.assert_not_called()
        task.send_key.assert_not_called()
        task.log_info.assert_not_called()
        task.info_set.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertIsNone(task._last_end_click_at)

    def test_text_confirmation_has_minimum_threshold_even_when_match_threshold_is_lowered(self):
        task = self.make_task()
        task.config["Match Threshold"] = 0.3
        frame = task.executor.frame
        task._test_interface_box = None
        end_box = Box(1412, 959, 321, 59, 0.96, END_OBSERVATION_TEMPLATE)
        task._test_end_box = end_box
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())

        # 用户降低整按钮阈值时，文字确认仍不得低于保底阈值，避免月卡界面的低分文字误命中。
        self.assertEqual(
            self.find_one_calls(task, END_OBSERVATION_TEXT_TEMPLATE),
            [self.end_observation_text_call(frame, end_box, threshold=0.3)],
        )
        text_call = self.find_one_calls(task, END_OBSERVATION_TEXT_TEMPLATE)[0]
        self.assertEqual(text_call.kwargs["threshold"], END_OBSERVATION_TEXT_MIN_THRESHOLD)
        task.click_box.assert_called_once_with(end_box, **UI_CLICK_OPTIONS)

    def test_single_button_candidate_without_text_falls_through_to_confirmed_two_button_template(self):
        task = self.make_task()
        frame = task.executor.frame
        task._test_interface_box = None
        rejected = Box(1310, 959, 321, 59, 0.9, END_OBSERVATION_TEMPLATE)
        right_button = Box(1578, 959, 298, 59, 0.99, END_OBSERVATION_TWO_BUTTON_TEMPLATE)
        confirmed_text = Box(1678, 973, 97, 31, 0.95, END_OBSERVATION_TEXT_TEMPLATE)
        task.find_one = Mock(
            side_effect=lambda name, **kwargs: {
                CLUE_INTERFACE_TEMPLATE: None,
                SEARCH_PROMPT_TEMPLATE: None,
                END_OBSERVATION_TEMPLATE: rejected,
                END_OBSERVATION_TWO_BUTTON_TEMPLATE: right_button,
                END_OBSERVATION_TEXT_TEMPLATE: (
                    confirmed_text if kwargs.get("box") is right_button else None
                ),
            }.get(name)
        )
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())

        self.assertEqual(
            self.find_one_calls(task, END_OBSERVATION_TEXT_TEMPLATE),
            [
                self.end_observation_text_call(frame, rejected),
                self.end_observation_text_call(frame, right_button),
            ],
        )
        task.click_box.assert_called_once_with(right_button, **UI_CLICK_OPTIONS)
        self.assertEqual(task._last_end_click_at, 100.0)

    def test_end_observation_retries_after_rearm_but_never_rapid_clicks(self):
        task = self.make_task()
        task._test_interface_box = None
        end_box = Box(1412, 959, 321, 59, 0.96, END_OBSERVATION_TEMPLATE)
        task._test_end_box = end_box

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        self.assertEqual(task.click_box.call_count, 1)
        self.assertEqual(len(self.find_one_calls(task, END_OBSERVATION_TEMPLATE)), 1)

        # 全局点击冷却内不重检。
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.5):
            self.assertFalse(task.run())
        self.assertEqual(task.click_box.call_count, 1)
        self.assertEqual(len(self.find_one_calls(task, END_OBSERVATION_TEMPLATE)), 1)

        # 若按钮仍在（界面动画未结束），结束观察的重新等待期内不连点、也不再匹配。
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=101.2):
            self.assertFalse(task.run())
        self.assertEqual(task.click_box.call_count, 1)
        self.assertEqual(len(self.find_one_calls(task, END_OBSERVATION_TEMPLATE)), 1)
        self.assertLess(101.2 - 100.0, END_OBSERVATION_REARM_SECONDS)

        # 超时后界面仍然存在，才允许再次点击结束观察。
        retry_time = 100.0 + END_OBSERVATION_REARM_SECONDS + 0.1
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=retry_time):
            self.assertTrue(task.run())
        self.assertEqual(task.click_box.call_count, 2)
        self.assertEqual(task._last_end_click_at, retry_time)

    def test_core_template_hit_does_not_skip_other_clues_from_legacy_templates(self):
        task = self.make_task()
        frame = task.executor.frame
        core = Box(500, 300, 60, 32, 0.97, CLUE_CORE_TEMPLATE)
        legacy = Box(100, 100, 105, 81, 0.99, CLUE_TEMPLATES[0])
        self.set_candidates(task, {CLUE_CORE_TEMPLATE: [core], CLUE_TEMPLATES[0]: [legacy]})

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())

        # 核心靶心命中后仍扫描全部外观并合并候选；置信度最高的独立线索优先点击。
        self.assertEqual(task.find_feature.call_args_list, self.clue_scan_calls(frame, CLUE_TEMPLATES[0]))
        task.click_box.assert_called_once_with(legacy, **UI_CLICK_OPTIONS)

    def test_fading_core_markers_below_default_threshold_are_all_collected(self):
        task = self.make_task()
        frame = task.executor.frame
        faded = [
            Box(739, 177, 60, 32, 0.719, CLUE_CORE_TEMPLATE),
            Box(916, 590, 60, 32, 0.788, CLUE_CORE_TEMPLATE),
            Box(775, 775, 60, 32, 0.741, CLUE_CORE_TEMPLATE),
        ]
        task.find_feature = Mock(
            side_effect=lambda name, **kwargs: (
                [box for box in faded if float(box.confidence) >= kwargs["threshold"]]
                if name == CLUE_CORE_TEMPLATE
                else []
            )
        )

        boxes = task._find_all_clues(frame, 0.8)

        self.assertEqual(
            [(box.x, box.y, box.confidence) for box in boxes],
            [(916, 590, 0.788), (775, 775, 0.741), (739, 177, 0.719)],
        )
        core_call = next(
            item for item in task.find_feature.call_args_list if item.args[0] == CLUE_CORE_TEMPLATE
        )
        self.assertEqual(core_call.kwargs["threshold"], CLUE_CORE_THRESHOLD)
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.click_box.assert_called_once_with(boxes[0], **UI_CLICK_OPTIONS)

    def test_click_uses_relocated_box_from_fresh_frame_captured_after_scan(self):
        task = self.make_task()
        scanned_frame = Mock(shape=(1080, 1920, 3))
        relocated_frame = Mock(shape=(1080, 1920, 3))
        task.executor.next_frame = Mock(side_effect=[scanned_frame, relocated_frame])
        scanned_box = Box(500, 300, 60, 32, 0.95, CLUE_CORE_TEMPLATE)
        moved_box = Box(500, 240, 60, 32, 0.97, CLUE_CORE_TEMPLATE)
        task.find_feature = Mock(
            side_effect=lambda name, **kwargs: (
                [scanned_box]
                if name == CLUE_CORE_TEMPLATE and kwargs.get("frame") is scanned_frame
                else [moved_box]
                if name == CLUE_CORE_TEMPLATE and kwargs.get("frame") is relocated_frame
                else []
            )
        )

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())

        # 首次决策帧与点击前重定位帧都通过公共 next_frame 新抓；旧扫描框只用于查找最近目标。
        self.assertEqual(
            task.executor.next_frame.call_args_list,
            [
                call(time_out=CLUE_DECISION_FRAME_TIMEOUT_SECONDS),
                call(time_out=CLUE_DECISION_FRAME_TIMEOUT_SECONDS),
            ],
        )
        task.click_box.assert_called_once_with(moved_box, **UI_CLICK_OPTIONS)
        task.move.assert_called_once_with(530, 256)
        self.assertEqual(task._recent_clicks[0][:2], (530 / 1920, 256 / 1080))

    def test_does_not_click_stale_box_when_target_disappears_in_fresh_frame(self):
        task = self.make_task()
        scanned_frame = Mock(shape=(1080, 1920, 3))
        relocated_frame = Mock(shape=(1080, 1920, 3))
        task.executor.next_frame = Mock(side_effect=[scanned_frame, relocated_frame])
        scanned_box = Box(500, 300, 60, 32, 0.95, CLUE_CORE_TEMPLATE)
        task.find_feature = Mock(
            side_effect=lambda name, **kwargs: (
                [scanned_box]
                if name == CLUE_CORE_TEMPLATE and kwargs.get("frame") is scanned_frame
                else []
            )
        )

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())

        task.click_box.assert_not_called()
        task.move.assert_not_called()
        task.sleep.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertEqual(task._recent_clicks, [])

    def test_does_not_follow_target_that_moved_too_far_in_fresh_frame(self):
        task = self.make_task()
        scanned_frame = Mock(shape=(1080, 1920, 3))
        relocated_frame = Mock(shape=(1080, 1920, 3))
        task.executor.next_frame = Mock(side_effect=[scanned_frame, relocated_frame])
        scanned_box = Box(500, 300, 60, 32, 0.95, CLUE_CORE_TEMPLATE)
        far_box = Box(1000, 300, 60, 32, 0.99, CLUE_CORE_TEMPLATE)
        task.find_feature = Mock(
            side_effect=lambda name, **kwargs: (
                [scanned_box]
                if name == CLUE_CORE_TEMPLATE and kwargs.get("frame") is scanned_frame
                else [far_box]
                if name == CLUE_CORE_TEMPLATE and kwargs.get("frame") is relocated_frame
                else []
            )
        )

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())

        task.click_box.assert_not_called()
        task.move.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)

    def test_does_not_click_when_no_fresh_frame_before_click(self):
        task = self.make_task()
        scanned_frame = Mock(shape=(1080, 1920, 3))
        task.executor.next_frame = Mock(side_effect=[scanned_frame, None])
        clue = Box(500, 300, 60, 32, 0.95, CLUE_CORE_TEMPLATE)
        self.set_candidates(task, {CLUE_CORE_TEMPLATE: [clue]})

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())

        task.click_box.assert_not_called()
        task.move.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)

    def test_fresh_frame_capture_exception_fails_closed_without_click(self):
        task = self.make_task()
        task.executor.next_frame = Mock(side_effect=RuntimeError("capture failed"))

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())

        task.find_one.assert_not_called()
        task.click_box.assert_not_called()
        task.send_key.assert_not_called()

    def test_clue_click_hovers_then_rechecks_guard_before_standard_hold_click(self):
        task = self.make_task()
        clue = Box(500, 300, 100, 80, 0.99, CLUE_CORE_TEMPLATE)
        self.set_candidates(task, {CLUE_CORE_TEMPLATE: [clue]})
        manager = Mock()
        manager.attach_mock(task.move, "move")
        manager.attach_mock(task.sleep, "sleep")
        manager.attach_mock(task._input_guard_check, "guard")
        manager.attach_mock(task.click_box, "click_box")

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())

        self.assertEqual(
            manager.mock_calls,
            [
                call.move(550, 340),
                call.sleep(CLICK_HOVER_SECONDS),
                call.guard(),
                call.click_box(clue, **UI_CLICK_OPTIONS),
            ],
        )

    def test_clue_click_is_aborted_when_hover_guard_denies_input(self):
        task = self.make_task()
        clue = Box(500, 300, 100, 80, 0.99, CLUE_CORE_TEMPLATE)
        self.set_candidates(task, {CLUE_CORE_TEMPLATE: [clue]})
        task._input_guard_check = Mock(return_value=GuardDecision.deny("user_busy", "Left mouse button"))

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())

        task.move.assert_called_once_with(550, 340)
        task.sleep.assert_called_once_with(CLICK_HOVER_SECONDS)
        task._input_guard_check.assert_called_once_with()
        task.click_box.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertEqual(task._recent_clicks, [])

    def test_end_observation_click_hovers_then_rechecks_guard_before_standard_hold_click(self):
        task = self.make_task()
        task._test_interface_box = None
        end_box = Box(1400, 950, 300, 80, 0.96, END_OBSERVATION_TEMPLATE)
        task._test_end_box = end_box
        manager = Mock()
        manager.attach_mock(task.move, "move")
        manager.attach_mock(task.sleep, "sleep")
        manager.attach_mock(task._input_guard_check, "guard")
        manager.attach_mock(task.click_box, "click_box")

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())

        self.assertEqual(
            manager.mock_calls,
            [
                call.move(1550, 990),
                call.sleep(CLICK_HOVER_SECONDS),
                call.guard(),
                call.click_box(end_box, **UI_CLICK_OPTIONS),
            ],
        )

    def test_end_observation_click_is_aborted_when_hover_guard_denies_input(self):
        task = self.make_task()
        task._test_interface_box = None
        end_box = Box(1400, 950, 300, 80, 0.96, END_OBSERVATION_TEMPLATE)
        task._test_end_box = end_box
        task._input_guard_check = Mock(return_value=GuardDecision.deny("stopped", "task stopped"))

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())

        task.move.assert_called_once_with(1550, 990)
        task.sleep.assert_called_once_with(CLICK_HOVER_SECONDS)
        task._input_guard_check.assert_called_once_with()
        task.click_box.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertIsNone(task._last_end_click_at)

    def test_drops_end_observation_when_focus_changes_during_match(self):
        task = self.make_task()
        task._test_interface_box = None
        task._test_end_box = Box(1412, 959, 321, 59, 0.96, END_OBSERVATION_TEMPLATE)
        task._is_foreground = Mock(side_effect=[True, False])
        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.click_box.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertIsNone(task._last_end_click_at)
        self.assertEqual(task._recent_clicks, [])
        task.log_info.assert_not_called()
        task.info_set.assert_not_called()

    def test_deduplicates_multiple_templates_matching_the_same_clue(self):
        # 这三个外观样本是同一类线索。降低阈值时，线索1模板也会命中线索2的外观，
        # 线索2模板也会命中线索1的外观；去重后仍只保留每个线索置信度最高的框。
        candidates = [
            Box(70, 936, 95, 61, 0.725, CLUE_TEMPLATES[0]),
            Box(67, 926, 105, 81, 1.0, CLUE_TEMPLATES[1]),
            Box(1053, 275, 105, 81, 0.648, CLUE_TEMPLATES[1]),
            Box(1056, 285, 95, 61, 1.0, CLUE_TEMPLATES[0]),
            Box(1285, 699, 101, 73, 1.0, CLUE_TEMPLATES[2]),
        ]
        unique = deduplicate_clue_boxes(candidates, 1920, 1080)
        self.assertEqual(
            [(box.x, box.y, box.width, box.height) for box in unique],
            [
                (1056, 285, 95, 61),
                (1285, 699, 101, 73),
                (67, 926, 105, 81),
            ],
        )

    def make_feature_set(self):
        root = Path(__file__).resolve().parents[1]
        from src.config import config

        matching = config["template_matching"]
        feature_set = FeatureSet(
            False,
            None,
            matching["default_horizontal_variance"],
            matching["default_vertical_variance"],
            default_threshold=matching["default_threshold"],
            template_folder=str(root / matching["template_folder"]),
        )
        return root, feature_set

    def bind_real_find_one(self, task, feature_set):
        def find_one(name, **kwargs):
            frame = kwargs.pop("frame")
            threshold = kwargs.pop("threshold")
            boxes = feature_set.find_feature(
                frame, name, threshold=threshold, limit=1, **kwargs
            )
            return max(boxes, key=lambda box: box.confidence) if boxes else None

        task.find_one = Mock(side_effect=find_one)

    def all_clue_hits(self, feature_set, frame, threshold):
        hits = []
        for name in CLUE_SEARCH_TEMPLATES:
            hits.extend(
                feature_set.find_feature(
                    frame,
                    name,
                    threshold=threshold,
                    x=0,
                    y=0,
                    to_x=1,
                    to_y=1,
                    limit=0,
                )
            )
        return hits

    def test_exported_templates_match_annotated_16x9_frame_only(self):
        root, feature_set = self.make_feature_set()
        frame = cv2.imread(str(root / "tests" / "images" / self.CLUE_SOURCE_IMAGE))
        self.assertIsNotNone(frame)

        for name, geometry in self.NATIVE_GEOMETRY.items():
            boxes = feature_set.find_feature(
                frame,
                name,
                threshold=0.8,
                x=0,
                y=0,
                to_x=1,
                to_y=1,
                limit=1,
            )
            self.assertEqual(len(boxes), 1, name)
            box = boxes[0]
            self.assertGreater(box.confidence, 0.99, name)
            self.assertEqual((box.x, box.y, box.width, box.height), geometry, name)

        # 同一画面有三个独立线索，外观各不相同。降低阈值会让同一外观的多个模板重复命中，
        # 但去重后仍是三个；置信度最高的框与标注位置一致。
        clue_geometry = {
            self.NATIVE_GEOMETRY[name]
            for name in CLUE_TEMPLATES
        }
        for threshold in (0.8, 0.65):
            unique = deduplicate_clue_boxes(
                self.all_clue_hits(feature_set, frame, threshold), 1920, 1080
            )
            self.assertEqual(len(unique), 3, f"threshold {threshold}")
            self.assertEqual(
                {(box.x, box.y, box.width, box.height) for box in unique},
                clue_geometry,
            )

        # 同一张 16:9 截图缩到最低支持分辨率 1280x720 后仍应命中，且线索数量仍是三个。
        scaled = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
        for name, geometry in self.SCALED_GEOMETRY.items():
            boxes = feature_set.find_feature(
                scaled,
                name,
                threshold=0.8,
                x=0,
                y=0,
                to_x=1,
                to_y=1,
                limit=1,
            )
            self.assertEqual(len(boxes), 1, name)
            box = boxes[0]
            self.assertGreater(box.confidence, 0.9, name)
            self.assertEqual((box.x, box.y, box.width, box.height), geometry, name)
        scaled_clue_geometry = {
            self.SCALED_GEOMETRY[name]
            for name in CLUE_TEMPLATES
        }
        for threshold in (0.8, 0.65):
            unique = deduplicate_clue_boxes(
                self.all_clue_hits(feature_set, scaled, threshold), 1280, 720
            )
            self.assertEqual(len(unique), 3, f"scaled threshold {threshold}")
            self.assertEqual(
                {(box.x, box.y, box.width, box.height) for box in unique},
                scaled_clue_geometry,
            )

        # 其它游戏画面都是负例：既没有「线索收集界面」，也不能命中任何线索外观模板。
        for filename in self.NEGATIVE_IMAGES:
            negative = cv2.imread(str(root / "tests" / "images" / filename))
            self.assertIsNotNone(negative)
            for name in CLUE_SEARCH_TEMPLATES:
                boxes = feature_set.find_feature(
                    negative,
                    name,
                    threshold=0.8,
                    x=0,
                    y=0,
                    to_x=1,
                    to_y=1,
                    limit=1,
                )
                self.assertEqual(boxes, [], f"{filename} unexpectedly matched {name}")

    def test_exported_clue_interface_template_matches_only_top_right_roi_across_16x9(self):
        root, feature_set = self.make_feature_set()
        frame = cv2.imread(str(root / "tests" / "images" / self.CLUE_SOURCE_IMAGE))
        self.assertIsNotNone(frame)
        # 16:9 标题实例完整落在定点区域内，并留出边距避免分辨率缩放后裁切。
        x, y, width, height = self.NATIVE_GEOMETRY[CLUE_INTERFACE_TEMPLATE]
        self.assertLess(CLUE_INTERFACE_SEARCH_X, x / 1920)
        self.assertLess(CLUE_INTERFACE_SEARCH_Y, y / 1080)
        self.assertGreater(CLUE_INTERFACE_SEARCH_TO_X, (x + width) / 1920)
        self.assertGreater(CLUE_INTERFACE_SEARCH_TO_Y, (y + height) / 1080)

        for width, height in (
            (1280, 720),
            (1600, 900),
            (1920, 1080),
            (2304, 1296),
            (2560, 1440),
        ):
            label = f"{width}x{height}"
            resized = (
                frame
                if (width, height) == (1920, 1080)
                else cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
            )
            boxes = feature_set.find_feature(
                resized,
                CLUE_INTERFACE_TEMPLATE,
                threshold=0.8,
                x=CLUE_INTERFACE_SEARCH_X,
                y=CLUE_INTERFACE_SEARCH_Y,
                to_x=CLUE_INTERFACE_SEARCH_TO_X,
                to_y=CLUE_INTERFACE_SEARCH_TO_Y,
                limit=1,
            )
            self.assertEqual(len(boxes), 1, label)
            box = boxes[0]
            self.assertGreater(box.confidence, 0.95, label)

        # 普通探索/战斗/剧情等负例不能因缩小查找区域而误命中标题。
        for filename in self.NEGATIVE_IMAGES:
            negative = cv2.imread(str(root / "tests" / "images" / filename))
            self.assertIsNotNone(negative)
            boxes = feature_set.find_feature(
                negative,
                CLUE_INTERFACE_TEMPLATE,
                threshold=0.8,
                x=CLUE_INTERFACE_SEARCH_X,
                y=CLUE_INTERFACE_SEARCH_Y,
                to_x=CLUE_INTERFACE_SEARCH_TO_X,
                to_y=CLUE_INTERFACE_SEARCH_TO_Y,
                limit=1,
            )
            self.assertEqual(boxes, [], f"{filename} unexpectedly matched in ROI")

    def test_exported_clue_core_template_matches_new_appearance_and_scales(self):
        root, feature_set = self.make_feature_set()
        source = cv2.imread(str(root / "ok_templates" / "3.png"))
        if source is None:
            self.skipTest("local ok_templates/3.png fixture is unavailable")
        self.assertIsNotNone(source)
        self.assertEqual(source.shape[:2], (1080, 1920))

        # 新外观的外围光芒变化较大，但中心白色靶心与旧线索相同，能够独立命中。
        boxes = feature_set.find_feature(
            source, CLUE_CORE_TEMPLATE, threshold=0.8,
            x=0, y=0, to_x=1, to_y=1, limit=1,
        )
        self.assertEqual(len(boxes), 1)
        box = boxes[0]
        self.assertGreater(box.confidence, 0.99)
        self.assertEqual((box.x, box.y, box.width, box.height), self.CLUE_CORE_GEOMETRY)

        # 核心模板会随游戏画面缩放，16:9 的支持分辨率都应稳定高于默认阈值。
        for (width, height), geometry in {
            (1280, 720): (439, 522, 40, 21),
            (1600, 900): (549, 652, 50, 27),
            (2304, 1296): (791, 940, 72, 38),
            (2560, 1440): (879, 1044, 80, 43),
        }.items():
            scaled = cv2.resize(source, (width, height), interpolation=cv2.INTER_AREA)
            boxes = feature_set.find_feature(
                scaled, CLUE_CORE_TEMPLATE, threshold=0.8,
                x=0, y=0, to_x=1, to_y=1, limit=1,
            )
            self.assertEqual(len(boxes), 1, f"{width}x{height}")
            self.assertGreater(boxes[0].confidence, 0.9, f"{width}x{height}")
            self.assertEqual(
                (boxes[0].x, boxes[0].y, boxes[0].width, boxes[0].height),
                geometry,
                f"{width}x{height}",
            )

        # 旧画面只有一个或五个线索时，核心模板的命中只是旧模板命中的重复，去重数量不变。
        original = cv2.imread(str(root / "tests" / "images" / self.CLUE_SOURCE_IMAGE))
        self.assertIsNotNone(original)
        unique = deduplicate_clue_boxes(
            self.all_clue_hits(feature_set, original, 0.8), 1920, 1080
        )
        self.assertEqual(len(unique), 3)

        # 已集齐画面、普通界面和寻找线索提示画面都不应误命中核心模板。
        for filename in (
            *self.NEGATIVE_IMAGES,
            "exit_confirm_dialog.png",
            self.CLUE_COMPLETE_IMAGE,
        ):
            negative = cv2.imread(str(root / "tests" / "images" / filename))
            self.assertIsNotNone(negative)
            boxes = feature_set.find_feature(
                negative, CLUE_CORE_TEMPLATE, threshold=0.8,
                x=0, y=0, to_x=1, to_y=1, limit=1,
            )
            self.assertEqual(boxes, [], f"{filename} unexpectedly matched core")

        prompt_without_clues = cv2.imread(str(root / "ok_templates" / "2.png"))
        self.assertIsNotNone(prompt_without_clues)
        boxes = feature_set.find_feature(
            prompt_without_clues, CLUE_CORE_TEMPLATE, threshold=0.8,
            x=0, y=0, to_x=1, to_y=1, limit=1,
        )
        self.assertEqual(boxes, [])

    def test_fading_core_markers_on_68_frame_are_all_found_by_real_template_matching(self):
        root, feature_set = self.make_feature_set()
        source = cv2.imread(str(root / "ok_templates" / "68.png"))
        if source is None:
            self.skipTest("local ok_templates/68.png fixture is unavailable")
        self.assertEqual(source.shape[:2], (1080, 1920))

        # 线索淡出后核心得分会低于默认 0.8，但仍明显高于普通画面的误峰。
        at_default = feature_set.find_feature(
            source, CLUE_CORE_TEMPLATE, threshold=0.8,
            x=0, y=0, to_x=1, to_y=1, limit=0,
        )
        self.assertEqual(at_default, [])

        task = self.make_task()

        def find_feature(name, **kwargs):
            frame = kwargs.pop("frame")
            return feature_set.find_feature(frame, name, **kwargs)

        task.find_feature = Mock(side_effect=find_feature)
        boxes = task._find_all_clues(source, 0.8)
        self.assertEqual(len(boxes), 3)
        self.assertEqual(
            {(box.x, box.y, box.width, box.height) for box in boxes},
            {(916, 590, 60, 32), (775, 775, 60, 32), (739, 177, 60, 32)},
        )
        self.assertGreater(min(float(box.confidence) for box in boxes), CLUE_CORE_THRESHOLD)

    def test_real_frame_supports_one_or_five_visible_clues(self):
        root, feature_set = self.make_feature_set()
        source = cv2.imread(str(root / "tests" / "images" / self.CLUE_SOURCE_IMAGE))
        background = cv2.imread(str(root / "tests" / "images" / "exploration_hud_16x9.png"))
        self.assertIsNotNone(source)
        self.assertIsNotNone(background)
        self.assertEqual(background.shape[:2], (1080, 1920))

        def frame_with(placements):
            frame = background.copy()
            for name, x, y in placements:
                tx, ty, width, height = self.NATIVE_GEOMETRY[name]
                frame[y:y + height, x:x + width] = source[ty:ty + height, tx:tx + width]
            return frame

        cases = [
            ([(CLUE_TEMPLATES[0], 420, 300)], 1),
            (
                [
                    (CLUE_TEMPLATES[0], 180, 180),
                    (CLUE_TEMPLATES[1], 480, 240),
                    (CLUE_TEMPLATES[2], 860, 180),
                    (CLUE_TEMPLATES[1], 1240, 300),
                    (CLUE_TEMPLATES[0], 1740, 520),
                ],
                5,
            ),
        ]
        for placements, expected_count in cases:
            frame = frame_with(placements)
            unique = deduplicate_clue_boxes(
                self.all_clue_hits(feature_set, frame, 0.8), 1920, 1080
            )
            self.assertEqual(len(unique), expected_count)
            for name, x, y in placements:
                _, _, width, height = self.NATIVE_GEOMETRY[name]
                expected_x = x + width / 2
                expected_y = y + height / 2
                self.assertTrue(
                    any(
                        abs(box.x + box.width / 2 - expected_x) <= 12
                        and abs(box.y + box.height / 2 - expected_y) <= 12
                        for box in unique
                    ),
                    f"missing clue pasted at ({x}, {y})",
                )

    def test_exported_end_observation_template_matches_only_the_completion_button(self):
        root, feature_set = self.make_feature_set()
        complete = cv2.imread(
            str(root / "tests" / "images" / self.CLUE_COMPLETE_IMAGE)
        )
        self.assertIsNotNone(complete)

        # 新截图是「线索已集齐」界面：线索收集界面模板和线索图标模板都不再命中，
        # 但右下角 ROI 内可以命中本次标注导出的「结束观察」按钮。
        for name in CLUE_SEARCH_TEMPLATES:
            self.assertEqual(
                feature_set.find_feature(
                    complete, name, threshold=0.8,
                    x=0, y=0, to_x=1, to_y=1, limit=1,
                ),
                [],
                f"completion screen unexpectedly matched {name}",
            )
        boxes = feature_set.find_feature(
            complete, END_OBSERVATION_TEMPLATE, threshold=0.8,
            x=END_OBSERVATION_SEARCH_X, y=END_OBSERVATION_SEARCH_Y,
            to_x=1, to_y=1, limit=1,
        )
        self.assertEqual(len(boxes), 1)
        box = boxes[0]
        self.assertGreater(box.confidence, 0.99)
        self.assertEqual(
            (box.x, box.y, box.width, box.height),
            self.END_OBSERVATION_GEOMETRY,
        )

        # 不同 16:9 分辨率下按钮会随画面等比缩放，普通匹配仍应超过 0.8 阈值。
        for (width, height), geometry in {
            (1280, 720): (941, 640, 214, 39),
            (1600, 900): (1176, 799, 268, 49),
            (2560, 1440): (1883, 1278, 428, 79),
        }.items():
            scaled = cv2.resize(complete, (width, height), interpolation=cv2.INTER_AREA)
            boxes = feature_set.find_feature(
                scaled, END_OBSERVATION_TEMPLATE, threshold=0.8,
                x=END_OBSERVATION_SEARCH_X, y=END_OBSERVATION_SEARCH_Y,
                to_x=1, to_y=1, limit=1,
            )
            self.assertEqual(len(boxes), 1, f"{width}x{height}")
            box = boxes[0]
            self.assertGreater(box.confidence, 0.9, f"{width}x{height}")
            self.assertEqual(
                (box.x, box.y, box.width, box.height), geometry, f"{width}x{height}"
            )

        # 普通收集界面（还有线索可点）以及其它画面在右下角 ROI 都不能命中结束按钮。
        # exit_confirm_dialog 的确认按钮全屏匹配时分数略高于 0.8，必须靠右下角 ROI 排除。
        for filename in (
            *self.NEGATIVE_IMAGES,
            "exit_confirm_dialog.png",
            self.CLUE_SOURCE_IMAGE,
        ):
            negative = cv2.imread(str(root / "tests" / "images" / filename))
            self.assertIsNotNone(negative)
            boxes = feature_set.find_feature(
                negative, END_OBSERVATION_TEMPLATE, threshold=0.8,
                x=END_OBSERVATION_SEARCH_X, y=END_OBSERVATION_SEARCH_Y,
                to_x=1, to_y=1, limit=1,
            )
            self.assertEqual(
                boxes, [], f"{filename} unexpectedly matched End Observation"
            )

    def test_exported_end_observation_text_template_confirms_buttons_and_rejects_monthly_card(self):
        root, feature_set = self.make_feature_set()
        complete = cv2.imread(
            str(root / "tests" / "images" / self.CLUE_COMPLETE_IMAGE)
        )
        self.assertIsNotNone(complete)
        monthly = cv2.imread(
            str(root / "tests" / "images" / "monthly_card_shop_16x9.png")
        )
        self.assertIsNotNone(monthly)
        self.assertEqual(monthly.shape[:2], (1080, 1920))

        resolutions = (
            (1280, 720),
            (1600, 900),
            (1920, 1080),
            (2304, 1296),
            (2560, 1440),
        )
        for width, height in resolutions:
            label = f"{width}x{height}"
            complete_frame = (
                complete
                if (width, height) == (1920, 1080)
                else cv2.resize(complete, (width, height), interpolation=cv2.INTER_AREA)
            )
            buttons = feature_set.find_feature(
                complete_frame, END_OBSERVATION_TEMPLATE, threshold=0.8,
                x=END_OBSERVATION_SEARCH_X, y=END_OBSERVATION_SEARCH_Y,
                to_x=1, to_y=1, limit=1,
            )
            self.assertEqual(len(buttons), 1, label)
            button = buttons[0]
            texts = feature_set.find_feature(
                complete_frame, END_OBSERVATION_TEXT_TEMPLATE, threshold=0.8,
                box=button, limit=1,
            )
            self.assertEqual(len(texts), 1, label)
            text = texts[0]
            self.assertGreater(text.confidence, 0.85, label)
            self.assertTrue(
                button.x <= text.x
                and button.y <= text.y
                and text.x + text.width <= button.x + button.width
                and text.y + text.height <= button.y + button.height,
                f"{label}: text box {text} is outside button box {button}",
            )

            # 月卡界面的「续订」按钮会命中整按钮模板，但按钮内没有「结束观察」文字。
            monthly_frame = (
                monthly
                if (width, height) == (1920, 1080)
                else cv2.resize(monthly, (width, height), interpolation=cv2.INTER_AREA)
            )
            false_buttons = feature_set.find_feature(
                monthly_frame, END_OBSERVATION_TEMPLATE, threshold=0.8,
                x=END_OBSERVATION_SEARCH_X, y=END_OBSERVATION_SEARCH_Y,
                to_x=1, to_y=1, limit=1,
            )
            self.assertEqual(len(false_buttons), 1, label)
            self.assertGreater(false_buttons[0].confidence, 0.8, label)
            self.assertEqual(
                feature_set.find_feature(
                    monthly_frame, END_OBSERVATION_TEXT_TEMPLATE,
                    threshold=END_OBSERVATION_TEXT_MIN_THRESHOLD,
                    box=false_buttons[0], limit=1,
                ),
                [],
                f"{label}: monthly card unexpectedly matched End Observation text",
            )
            self.assertEqual(
                feature_set.find_feature(
                    monthly_frame, END_OBSERVATION_TWO_BUTTON_TEMPLATE, threshold=0.8,
                    x=END_OBSERVATION_SEARCH_X, y=END_OBSERVATION_SEARCH_Y,
                    to_x=1, to_y=1, limit=1,
                ),
                [],
                f"{label}: monthly card unexpectedly matched two-button End Observation",
            )

        # 本地双按钮素材可用时，同一文字模板也要能确认右侧的「结束观察」按钮。
        double = cv2.imread(str(root / "ok_templates" / "4.png"))
        if double is not None:
            for width, height in resolutions:
                label = f"two-button {width}x{height}"
                frame = (
                    double
                    if (width, height) == (1920, 1080)
                    else cv2.resize(double, (width, height), interpolation=cv2.INTER_AREA)
                )
                buttons = feature_set.find_feature(
                    frame, END_OBSERVATION_TWO_BUTTON_TEMPLATE, threshold=0.8,
                    x=END_OBSERVATION_SEARCH_X, y=END_OBSERVATION_SEARCH_Y,
                    to_x=1, to_y=1, limit=1,
                )
                self.assertEqual(len(buttons), 1, label)
                texts = feature_set.find_feature(
                    frame, END_OBSERVATION_TEXT_TEMPLATE, threshold=0.8,
                    box=buttons[0], limit=1,
                )
                self.assertEqual(len(texts), 1, label)
                self.assertGreater(texts[0].confidence, 0.85, label)

    def test_monthly_card_shop_does_not_trigger_end_observation_with_real_templates(self):
        root, feature_set = self.make_feature_set()
        frame = cv2.imread(
            str(root / "tests" / "images" / "monthly_card_shop_16x9.png")
        )
        self.assertIsNotNone(frame)
        task = self.make_task()
        task.executor.frame = frame
        self.bind_real_find_one(task, feature_set)

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())

        # 整按钮模板确实在月卡界面命中，但按钮内没有「结束观察」文字，因此不会点击。
        self.assertEqual(len(self.find_one_calls(task, END_OBSERVATION_TEMPLATE)), 1)
        self.assertEqual(len(self.find_one_calls(task, END_OBSERVATION_TEXT_TEMPLATE)), 1)
        task.find_feature.assert_not_called()
        task.click_box.assert_not_called()
        task.send_key.assert_not_called()
        task.log_info.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)
        self.assertIsNone(task._last_end_click_at)

    def test_completion_screen_clicks_end_observation_after_text_confirmation_with_real_templates(self):
        root, feature_set = self.make_feature_set()
        frame = cv2.imread(
            str(root / "tests" / "images" / self.CLUE_COMPLETE_IMAGE)
        )
        self.assertIsNotNone(frame)
        task = self.make_task()
        task.executor.frame = frame
        self.bind_real_find_one(task, feature_set)

        with patch("src.tasks.AutoCollectCluesTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())

        task.click_box.assert_called_once()
        clicked = task.click_box.call_args.args[0]
        self.assertEqual(
            (clicked.x, clicked.y, clicked.width, clicked.height),
            self.END_OBSERVATION_GEOMETRY,
        )
        self.assertEqual(task.click_box.call_args.kwargs, UI_CLICK_OPTIONS)
        self.assertEqual(len(self.find_one_calls(task, END_OBSERVATION_TEXT_TEMPLATE)), 1)
        self.assertEqual(task._last_end_click_at, 100.0)

    def test_exported_two_button_end_observation_template_matches_only_the_right_button(self):
        root, feature_set = self.make_feature_set()
        source = cv2.imread(str(root / "ok_templates" / "4.png"))
        if source is None:
            self.skipTest("local ok_templates/4.png fixture is unavailable")
        self.assertIsNotNone(source)

        # 「线索已集齐」双按钮画面的右侧才是「结束观察」，左侧是「继续观察」。
        for name in CLUE_SEARCH_TEMPLATES:
            self.assertEqual(
                feature_set.find_feature(
                    source, name, threshold=0.8,
                    x=0, y=0, to_x=1, to_y=1, limit=1,
                ),
                [],
                f"dual-button completion screen unexpectedly matched {name}",
            )
        self.assertEqual(
            feature_set.find_feature(
                source, END_OBSERVATION_TEMPLATE, threshold=0.8,
                x=END_OBSERVATION_SEARCH_X, y=END_OBSERVATION_SEARCH_Y,
                to_x=1, to_y=1, limit=0,
            ),
            [],
        )
        boxes = feature_set.find_feature(
            source, END_OBSERVATION_TWO_BUTTON_TEMPLATE, threshold=0.8,
            x=END_OBSERVATION_SEARCH_X, y=END_OBSERVATION_SEARCH_Y,
            to_x=1, to_y=1, limit=0,
        )
        self.assertEqual(len(boxes), 1)
        box = boxes[0]
        self.assertGreater(box.confidence, 0.99)
        self.assertEqual(
            (box.x, box.y, box.width, box.height),
            self.END_OBSERVATION_TWO_BUTTON_GEOMETRY,
        )

        # 双按钮排布下按钮更窄，右下角仍须在常见 16:9 分辨率稳定命中。
        for (width, height), geometry in {
            (1280, 720): (1052, 639, 199, 39),
            (1600, 900): (1315, 799, 248, 49),
            (2304, 1296): (1893, 1151, 358, 71),
            (2560, 1440): (2104, 1278, 397, 79),
        }.items():
            scaled = cv2.resize(source, (width, height), interpolation=cv2.INTER_AREA)
            boxes = feature_set.find_feature(
                scaled, END_OBSERVATION_TWO_BUTTON_TEMPLATE, threshold=0.8,
                x=END_OBSERVATION_SEARCH_X, y=END_OBSERVATION_SEARCH_Y,
                to_x=1, to_y=1, limit=1,
            )
            self.assertEqual(len(boxes), 1, f"{width}x{height}")
            box = boxes[0]
            self.assertGreater(box.confidence, 0.9, f"{width}x{height}")
            self.assertEqual(
                (box.x, box.y, box.width, box.height), geometry, f"{width}x{height}"
            )

        # 单按钮完成画面、旧标注画面及其它场景均不能被双按钮模板误命中。
        old_complete = cv2.imread(
            str(root / "tests" / "images" / self.CLUE_COMPLETE_IMAGE)
        )
        self.assertIsNotNone(old_complete)
        for frame, label in (
            (old_complete, self.CLUE_COMPLETE_IMAGE),
            *(
                (
                    cv2.imread(str(root / "tests" / "images" / filename)),
                    filename,
                )
                for filename in (
                    *self.NEGATIVE_IMAGES,
                    "exit_confirm_dialog.png",
                    self.CLUE_SOURCE_IMAGE,
                )
            ),
        ):
            self.assertIsNotNone(frame, label)
            boxes = feature_set.find_feature(
                frame, END_OBSERVATION_TWO_BUTTON_TEMPLATE, threshold=0.8,
                x=END_OBSERVATION_SEARCH_X, y=END_OBSERVATION_SEARCH_Y,
                to_x=1, to_y=1, limit=0,
            )
            self.assertEqual(
                boxes, [], f"{label} unexpectedly matched two-button End Observation"
            )

    def test_exported_search_prompt_template_matches_bottom_right_prompt_only(self):
        root, feature_set = self.make_feature_set()
        source = cv2.imread(str(root / "ok_templates" / "2.png"))
        if source is None:
            self.skipTest("local ok_templates/2.png fixture is unavailable")
        self.assertIsNotNone(source)

        # 新素材是仍在寻找线索的暗屏画面，没有任何可点击线索；右下角整组操作提示
        # 本身也能独立判定仍在搜索界面，并在标题失配时驱动按 S 移动镜头。
        for name in CLUE_SEARCH_TEMPLATES:
            boxes = feature_set.find_feature(
                source, name, threshold=0.8,
                x=0, y=0, to_x=1, to_y=1, limit=1,
            )
            self.assertEqual(boxes, [], f"new search frame unexpectedly matched {name}")
        boxes = feature_set.find_feature(
            source, SEARCH_PROMPT_TEMPLATE, threshold=0.8,
            x=SEARCH_PROMPT_SEARCH_X, y=SEARCH_PROMPT_SEARCH_Y,
            to_x=1, to_y=1, limit=1,
        )
        self.assertEqual(len(boxes), 1)
        box = boxes[0]
        self.assertGreater(box.confidence, 0.99)
        self.assertEqual((box.x, box.y, box.width, box.height), self.SEARCH_PROMPT_GEOMETRY)

        # 16:9 各支持分辨率下提示随画面缩放；最低和较小的中间档也必须达到默认 0.8。
        for (width, height), geometry in {
            (1280, 720): (1151, 649, 107, 45),
            (1600, 900): (1438, 812, 133, 56),
            (2304, 1296): (2071, 1169, 192, 80),
            (2560, 1440): (2302, 1299, 213, 89),
        }.items():
            scaled = cv2.resize(source, (width, height), interpolation=cv2.INTER_AREA)
            boxes = feature_set.find_feature(
                scaled, SEARCH_PROMPT_TEMPLATE, threshold=0.8,
                x=SEARCH_PROMPT_SEARCH_X, y=SEARCH_PROMPT_SEARCH_Y,
                to_x=1, to_y=1, limit=1,
            )
            self.assertEqual(len(boxes), 1, f"{width}x{height}")
            box = boxes[0]
            self.assertGreater(box.confidence, 0.8, f"{width}x{height}")
            self.assertEqual(
                (box.x, box.y, box.width, box.height), geometry, f"{width}x{height}"
            )

        # 普通战斗/收集画面和完成画面右下角不能误命中寻找线索提示。
        for filename in (
            *self.NEGATIVE_IMAGES,
            "exit_confirm_dialog.png",
            self.CLUE_SOURCE_IMAGE,
            self.CLUE_COMPLETE_IMAGE,
        ):
            negative = cv2.imread(str(root / "tests" / "images" / filename))
            self.assertIsNotNone(negative)
            boxes = feature_set.find_feature(
                negative, SEARCH_PROMPT_TEMPLATE, threshold=0.8,
                x=SEARCH_PROMPT_SEARCH_X, y=SEARCH_PROMPT_SEARCH_Y,
                to_x=1, to_y=1, limit=1,
            )
            self.assertEqual(
                boxes, [], f"{filename} unexpectedly matched the search prompt"
            )


if __name__ == "__main__":
    unittest.main()
