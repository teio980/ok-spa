import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, Mock, PropertyMock, call, patch

import cv2
import numpy as np

from ok import TriggerTask
from ok.test.TaskTestCase import TaskTestCase

from src.config import config
from src.combat_input import combat_input
from src.tasks.AutoBattleTask import AutoBattleTask
from src.tasks.AutoEstateTask import AutoEstateTask

IMAGE_DIR = os.path.join(os.path.dirname(__file__), 'images')
IMAGE = os.path.join(IMAGE_DIR, 'main.png')
RESOLVE_IMAGE = os.path.join(IMAGE_DIR, 'auto_resolve_prompt.png')
DODGE_IMAGE = os.path.join(IMAGE_DIR, 'auto_dodge_prompt.png')
EXIT_CONFIRM_IMAGE = os.path.join(IMAGE_DIR, 'exit_confirm_dialog.png')
# TaskTestCase.setUpClass clears config['trigger_tasks'] before init_ok; capture the
# shipped registration while the module is imported.
REGISTERED_TRIGGER_TASKS = list(config.get('trigger_tasks', []))
REGISTERED_ONETIME_TASKS = list(config.get('onetime_tasks', []))


class TestIcons(unittest.TestCase):
    def test_windows_icon_matches_png(self):
        from PIL import Image
        from src.app_icon import ROOT

        with Image.open(ROOT / 'icons/icon.png') as png, Image.open(ROOT / 'icons/icon.ico') as ico:
            self.assertEqual(png.size, (512, 512))
            self.assertEqual(ico.ico.sizes(), {(s, s) for s in (16, 24, 32, 48, 64, 128, 256)})
            for size in ico.ico.sizes():
                with self.subTest(size=size):
                    expected = png.convert('RGBA').resize(size, Image.Resampling.LANCZOS)
                    self.assertTrue(expected.tobytes() == ico.ico.getimage(size).convert('RGBA').tobytes(),
                                    'Regenerate both icons with tools/make_icon.py')


class TestOkSpaTasks(TaskTestCase):
    """All OCR-based tests share one ok instance (init_ok cannot be repeated per class)."""

    task_class = AutoEstateTask
    config = config
    battle_task = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from ok import og
        from ok.test import ok
        cls.battle_task = AutoBattleTask(og.executor, None)
        cls.battle_task.after_init(executor=ok.task_executor, scene=ok.task_executor.scene)

    def setUp(self):
        self.task.config.reset_to_default()
        self.battle_task.config.reset_to_default()
        self.battle_task._last_click_at = 0.0
        self.battle_task._last_press_at = 0.0
        # Trigger tasks take this runtime flag from their saved config in
        # on_create(); resetting default_config here does not re-run on_create.
        self.battle_task._enabled = True
        self.battle_task._holding_attack = False
        self.battle_task._cancel_grace_timer_locked()
        self.battle_task._lock_session_active = False
        self.battle_task._last_hud_at = 0.0
        self.battle_task._last_diagnostic_state = None
        combat_input._response_depth = 0
        combat_input._suspended_attacker = None
        combat_input.bind_attacker(self.battle_task)
        # Never let a unit test inject a real lock-button event.
        sender = patch("src.tasks.AutoBattleTask.send_lock_click")
        self.send_lock_click = sender.start()
        self.addCleanup(sender.stop)

    # ---- target configuration and task registration ----

    def test_removed_tasks_are_not_registered(self):
        self.assertEqual(
            REGISTERED_ONETIME_TASKS,
            [
                ['src.tasks.AutoDailyTask', 'AutoDailyTask'],
                ['src.tasks.AutoTrainingTask', 'AutoTrainingTask'],
                ['src.tasks.AutoEstateTask', 'AutoEstateTask'],
                ['src.tasks.AutoRedeemCodeTask', 'AutoRedeemCodeTask'],
                ['src.tasks.AutoCardGameTask', 'AutoCardGameTask'],
                ['src.tasks.AutoCoffeeTask', 'AutoCoffeeTask'],
                ['src.tasks.AutoHotelTask', 'AutoHotelTask'],
                ['src.tasks.AutoBountyTask', 'AutoBountyTask'],
                ['src.tasks.TaskProfileTask', 'TaskProfileTask'],
                ['src.tasks.DailyAssistanceTask', 'DailyAssistanceTask'],
            ],
        )
        self.assertEqual(
            {tuple(item) for item in REGISTERED_TRIGGER_TASKS},
            {
                ('src.tasks.AutoLoginTask', 'AutoLoginTask'),
                ('src.tasks.AutoSkipStoryTask', 'AutoSkipStoryTask'),
                ('src.tasks.AutoCollectCluesTask', 'AutoCollectCluesTask'),
                ('src.tasks.AutoBattleTask', 'AutoBattleTask'),
                ('src.tasks.AutoMapTravelTask', 'AutoMapTravelTask'),
                ('src.tasks.AutoQteAssistTask', 'AutoQteAssistTask'),
            },
        )

    def test_target_config(self):
        # 辅助战斗和需要切换界面的鼠标点击依赖真实前台输入，默认仍是
        # Pynput/PyDirect；第三项是光标同步后台点击
        # （CursorSyncBackground），需要用户显式选择，不改变默认行为。
        interactions = config['windows']['interaction']
        self.assertEqual(interactions[:2], ['Pynput', 'PyDirect'])
        self.assertEqual(
            interactions[2].__name__, 'CursorSyncBackground'
        )
        self.assertEqual(config['windows']['capture_method'][0], 'WGC')
        # 子会话后台运行（ok-script 内置 ChildSession）：存在该键界面才显示
        # 「Child Session」页并开放 ChildSession 连接方式；默认连接仍是宿主前台。
        self.assertIn('child_session', config)
        self.assertEqual(config['child_session']['resolution'], (1920, 1080))
        # 项目只支持 PC 客户端：不配置 adb，否则框架会启动/探测 MuMu 等模拟器。
        self.assertNotIn('adb', config)

    def test_unattended_tasks_opt_in_to_the_schedule_tab(self):
        from ok import og
        from src.tasks.AutoCardGameTask import AutoCardGameTask
        from src.tasks.AutoCoffeeTask import AutoCoffeeTask
        from src.tasks.AutoDailyTask import AutoDailyTask
        from src.tasks.AutoTrainingTask import AutoTrainingTask

        for task_class in (
            AutoEstateTask, AutoDailyTask, AutoTrainingTask,
            AutoCardGameTask, AutoCoffeeTask,
        ):
            task = task_class(og.executor, None)
            self.assertTrue(task.support_schedule_task, task_class.__name__)

    # ---- 合并后的自动战斗：设置项、注册与提示响应 ----

    def test_prompt_polling_uses_twenty_five_hertz_for_attack_and_prompts(self):
        self.assertEqual(self.battle_task.trigger_interval, 0.04)

    def test_merged_combat_task_is_enabled_trigger_and_only_one_is_registered(self):
        task = self.battle_task
        self.assertIsInstance(task, TriggerTask)
        self.assertGreater(task.trigger_interval, 0)
        self.assertTrue(task.config.get("_enabled"))
        self.assertEqual(task.name, "Auto Battle")
        self.assertFalse(hasattr(task, "trigger_branch"))
        self.assertIsNone(task.group_name)
        names = [name for _, name in REGISTERED_TRIGGER_TASKS]
        self.assertIn("AutoBattleTask", names)
        self.assertNotIn("AutoResolveTask", names)
        self.assertNotIn("AutoDodgeTask", names)
        for retired in ("AutoResolveTask", "AutoDodgeTask"):
            self.assertFalse(
                os.path.exists(os.path.join(os.path.dirname(__file__), "..", "src", "tasks", f"{retired}.py")),
                retired,
            )

    def test_merged_prompt_defaults_live_in_the_combat_task(self):
        task = self.battle_task
        self.assertNotIn("Prompt Text", task.config)
        self.assertNotIn("OCR Threshold", task.config)
        for legacy_key in ("Left", "Top", "Right", "Bottom", "Match Threshold",
                           "Click Cooldown (s)", "Key Hold (s)", "Press Cooldown (s)"):
            self.assertNotIn(legacy_key, task.config, legacy_key)
        for prefix in ("Resolve ", "Dodge "):
            self.assertEqual(task.config.get(f"{prefix}Left"), 0.42)
            self.assertEqual(task.config.get(f"{prefix}Top"), 0.62)
            self.assertEqual(task.config.get(f"{prefix}Right"), 0.58)
            self.assertEqual(task.config.get(f"{prefix}Bottom"), 0.76)
            self.assertEqual(task.config.get(f"{prefix}Match Threshold"), 0.60)
            self.assertEqual(task.config.get(f"{prefix}Cooldown (s)"), 0.8)
            for suffix in ("Left", "Top", "Right", "Bottom", "Match Threshold", "Cooldown (s)"):
                self.assertIn(f"{prefix}{suffix}", task.config_description)
        self.assertIs(task.config.get("Auto Resolve"), True)
        self.assertIs(task.config.get("Auto Dodge"), True)
        self.assertEqual(task.config.get("Dodge Key"), "shift")
        self.assertEqual(task.config.get("Dodge Key Hold (s)"), 0.05)

    def test_merged_prompt_validate_region(self):
        task = self.battle_task
        for prefix in ("Resolve ", "Dodge "):
            for edge, value in (("Left", 0.1), ("Right", 0.9), ("Top", 0.1), ("Bottom", 0.9)):
                self.assertIsNone(task.validate_config(f"{prefix}{edge}", value), f"{prefix}{edge}")
            for edge, value in (("Left", -0.01), ("Left", 1.01), ("Top", -1), ("Bottom", 2),
                                ("Left", "0.5"), ("Left", True), ("Right", True)):
                self.assertIsNotNone(task.validate_config(f"{prefix}{edge}", value), (prefix, edge, value))
            self.assertIsNotNone(task.validate_config(f"{prefix}Left", 0.8))   # Left >= Right
            self.assertIsNotNone(task.validate_config(f"{prefix}Right", 0.2))
            self.assertIsNotNone(task.validate_config(f"{prefix}Top", 0.8))
            self.assertIsNotNone(task.validate_config(f"{prefix}Bottom", 0.25))

    def test_merged_prompt_validate_threshold_cooldown_and_switches(self):
        task = self.battle_task
        for prefix in ("Resolve ", "Dodge "):
            self.assertIsNone(task.validate_config(f"{prefix}Match Threshold", 0.3))
            self.assertIsNone(task.validate_config(f"{prefix}Match Threshold", 0.99))
            for bad in (-0.1, 1.1, True, "0.6"):
                self.assertIsNotNone(task.validate_config(f"{prefix}Match Threshold", bad), bad)
            self.assertIsNone(task.validate_config(f"{prefix}Cooldown (s)", 0))
            self.assertIsNone(task.validate_config(f"{prefix}Cooldown (s)", 10))
            for bad in (-1, 11, True, "0.8"):
                self.assertIsNotNone(task.validate_config(f"{prefix}Cooldown (s)", bad), bad)
        for key, value in (("Dodge Key", "shift"), ("Dodge Key", "Space"), ("Dodge Key", "e"),
                           ("Dodge Key Hold (s)", 0.1), ("Dodge Key Hold (s)", 0.0)):
            self.assertIsNone(task.validate_config(key, value), (key, value))
        for key, bad in (("Dodge Key Hold (s)", -0.1), ("Dodge Key Hold (s)", 1.1),
                         ("Dodge Key Hold (s)", False), ("Dodge Key", ""),
                         ("Dodge Key", "not_a_key"), ("Dodge Key", 1)):
            self.assertIsNotNone(task.validate_config(key, bad), (key, bad))
        for flag in ("Auto Resolve", "Auto Dodge"):
            self.assertIsNone(task.validate_config(flag, False))
            self.assertIsNone(task.validate_config(flag, True))
            for bad in (1, 0, "true", None):
                self.assertIsNotNone(task.validate_config(flag, bad), (flag, bad))

    def test_auto_resolve_presses_space_on_prompt(self):
        self.set_image(RESOLVE_IMAGE)
        with patch.object(self.battle_task, "_is_foreground", return_value=True), \
                patch.object(self.battle_task, "right_click") as right_click, \
                patch.object(self.battle_task, "mouse_down") as mouse_down, \
                patch.object(self.battle_task, "mouse_up") as mouse_up, \
                patch.object(self.battle_task, "send_key") as send_key:
            result = self.battle_task.run()
        self.assertTrue(result)
        right_click.assert_not_called()
        mouse_down.assert_not_called()
        mouse_up.assert_not_called()
        send_key.assert_called_once_with("space", down_time=0.045, after_sleep=0.05)
        self.assertEqual(self.battle_task.info_get("Last Prompt"), "化解")

    def test_auto_resolve_never_moves_or_clicks_the_mouse_on_any_backend(self):
        self.set_image(RESOLVE_IMAGE)
        for backend_supports_stationary in (False, True):
            with self.subTest(stationary=backend_supports_stationary), \
                    patch.object(self.battle_task, "_is_foreground", return_value=True), \
                    patch("src.tasks.AutoBattleTask.supports_stationary_click",
                          return_value=backend_supports_stationary), \
                    patch.object(self.battle_task, "right_click") as right_click, \
                    patch.object(self.battle_task, "mouse_down") as mouse_down, \
                    patch.object(self.battle_task, "mouse_up") as mouse_up, \
                    patch.object(self.battle_task, "send_key") as send_key:
                self.battle_task._last_click_at = 0.0
                self.assertTrue(self.battle_task.run())
            right_click.assert_not_called()
            mouse_down.assert_not_called()
            mouse_up.assert_not_called()
            send_key.assert_called_once_with("space", down_time=0.045, after_sleep=0.05)

    def test_prompt_actions_do_nothing_on_plain_frame(self):
        self.set_image(IMAGE)
        with patch.object(self.battle_task, "_is_foreground", return_value=True), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=None), \
                patch.object(self.battle_task, "mouse_down") as mouse_down, \
                patch.object(self.battle_task, "send_key") as send_key:
            result = self.battle_task.run()
        self.assertFalse(result)
        mouse_down.assert_not_called()
        send_key.assert_not_called()

    def test_merged_task_does_nothing_on_exit_confirm_dialog(self):
        self.set_image(EXIT_CONFIRM_IMAGE)
        with patch.object(self.battle_task, "_is_foreground", return_value=True), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=None), \
                patch.object(self.battle_task, "mouse_down") as mouse_down, \
                patch.object(self.battle_task, "mouse_up") as mouse_up, \
                patch.object(self.battle_task, "send_key") as send_key:
            self.assertFalse(self.battle_task.run())
        mouse_down.assert_not_called()
        mouse_up.assert_not_called()
        send_key.assert_not_called()

    def test_auto_resolve_does_nothing_when_game_is_not_foreground(self):
        self.set_image(RESOLVE_IMAGE)
        with patch.object(self.battle_task, "_is_foreground", return_value=False), \
                patch.object(self.battle_task, "mouse_up") as mouse_up, \
                patch.object(self.battle_task, "send_key") as send_key:
            result = self.battle_task.run()
        self.assertFalse(result)
        mouse_up.assert_not_called()
        send_key.assert_not_called()

    def test_auto_resolve_cooldown_prevents_double_click(self):
        self.set_image(RESOLVE_IMAGE)
        self.battle_task._last_click_at = time.monotonic()
        with patch.object(self.battle_task, "_is_foreground", return_value=True), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=None), \
                patch.object(self.battle_task, "mouse_down") as mouse_down, \
                patch.object(self.battle_task, "send_key") as send_key:
            result = self.battle_task.run()
        self.assertFalse(result)
        mouse_down.assert_not_called()
        send_key.assert_not_called()

    def test_combat_discards_prompt_on_focus_loss(self):
        task = self.battle_task
        for clock, image in (("_last_click_at", RESOLVE_IMAGE), ("_last_press_at", DODGE_IMAGE)):
            self.set_image(image)
            with self.subTest(clock=clock), \
                    patch.object(task, clock, 0), \
                    patch.object(task, "_is_foreground", side_effect=[True, False]), \
                    patch.object(task, "mouse_up") as mouse_up, \
                    patch.object(task, "send_key") as send:
                self.assertFalse(task.run())
                send.assert_not_called()
                mouse_up.assert_not_called()
                self.assertEqual(getattr(task, clock), 0)

    def test_foreground_guard_uses_hwnd_window(self):
        hwnd_window = Mock()
        hwnd_window.is_foreground.return_value = True
        task = self.battle_task
        with patch.object(task.executor, 'paused', False), \
                patch.object(AutoBattleTask, "hwnd", new_callable=PropertyMock, return_value=hwnd_window):
            self.assertTrue(task._is_foreground())
        hwnd_window.is_foreground.assert_called_once_with()

        hwnd_window.is_foreground.return_value = False
        with patch.object(AutoBattleTask, "hwnd", new_callable=PropertyMock, return_value=hwnd_window):
            self.assertFalse(task._is_foreground())

        with patch.object(AutoBattleTask, "hwnd", new_callable=PropertyMock, return_value=None):
            self.assertFalse(task._is_foreground())

        hwnd_window.is_foreground.side_effect = RuntimeError("window was destroyed")
        with patch.object(AutoBattleTask, "hwnd", new_callable=PropertyMock, return_value=hwnd_window):
            self.assertFalse(task._is_foreground())

    # ---- 合并后的闪避设置与开关 ----

    def test_auto_dodge_presses_key_on_prompt(self):
        self.set_image(DODGE_IMAGE)
        with patch.object(self.battle_task, "_is_foreground", return_value=True), \
                patch.object(self.battle_task, "mouse_down") as mouse_down, \
                patch.object(self.battle_task, "send_key") as send_key:
            result = self.battle_task.run()
        self.assertTrue(result)
        mouse_down.assert_not_called()
        send_key.assert_called_once()
        self.assertEqual(send_key.call_args.args[0], "shift")
        self.assertEqual(send_key.call_args.kwargs.get("down_time"), 0.05)
        self.assertEqual(self.battle_task.info_get("Last Prompt"), "闪避")

    def test_auto_dodge_uses_configured_key_and_hold(self):
        self.set_image(DODGE_IMAGE)
        task = self.battle_task
        task.config["Dodge Key"] = "e"
        task.config["Dodge Key Hold (s)"] = 0.12
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(task, "mouse_down"), \
                patch.object(task, "send_key") as send_key:
            self.assertTrue(task.run())
        send_key.assert_called_once()
        self.assertEqual(send_key.call_args.args[0], "e")
        self.assertEqual(send_key.call_args.kwargs.get("down_time"), 0.12)

    def test_auto_dodge_cooldown_prevents_double_press(self):
        self.set_image(DODGE_IMAGE)
        self.battle_task._last_press_at = time.monotonic()
        with patch.object(self.battle_task, "_is_foreground", return_value=True), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=None), \
                patch.object(self.battle_task, "mouse_down") as mouse_down, \
                patch.object(self.battle_task, "send_key") as send_key:
            result = self.battle_task.run()
        self.assertFalse(result)
        mouse_down.assert_not_called()
        send_key.assert_not_called()

    def test_prompt_settings_off_leave_the_prompt_to_the_player(self):
        task = self.battle_task
        for setting, image in (("Auto Resolve", RESOLVE_IMAGE), ("Auto Dodge", DODGE_IMAGE)):
            with self.subTest(setting=setting):
                task.config.reset_to_default()
                task.config[setting] = False
                self.set_image(image)
                with patch.object(task, "_is_foreground", return_value=True), \
                        patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=None), \
                        patch.object(task, "mouse_down") as mouse_down, \
                        patch.object(task, "send_key") as send_key:
                    self.assertFalse(task.run())
                mouse_down.assert_not_called()
                send_key.assert_not_called()

    # ---- AutoBattleTask: configurable target lock and HUD-driven hold ----

    def test_auto_battle_settings_defaults_and_removed_movement_options(self):
        task = self.battle_task
        self.assertIsInstance(task, TriggerTask)
        self.assertFalse(hasattr(task, "trigger_branch"))
        self.assertTrue(task.config.get("_enabled"))
        expected = {
            "Auto Lock": True,
            "Lock Button": "middle",
            "Lock Threshold": 0.72,
            "Combat HUD Threshold": 0.55,
            "HUD Loss Grace (s)": 0.35,
            "Lock Session Gap (s)": 5.0,
        }
        for key, value in expected.items():
            self.assertEqual(task.config.get(key), value, key)
            self.assertIn(key, task.config_description)
        self.assertEqual(task.config_type["Lock Button"]["options"], ["left", "middle", "right"])
        for obsolete in ("Pending Threshold", "Lock Cooldown (s)", "Lock Loss Grace (s)"):
            self.assertNotIn(obsolete, task.config)
        for removed in (
            "Move Up Key", "Move Down Key", "Move Left Key",
            "Move Right Key", "Aim Dead Zone",
        ):
            self.assertNotIn(removed, task.config)

    def test_auto_battle_validate_restored_settings(self):
        task = self.battle_task
        valid = {
            "Auto Lock": True,
            "Lock Button": "right",
            "Lock Threshold": 0.3,
            "Combat HUD Threshold": 0.99,
            "HUD Loss Grace (s)": 0,
            "Lock Session Gap (s)": 60,
        }
        for key, value in valid.items():
            self.assertIsNone(task.validate_config(key, value), (key, value))
        invalid = (
            ("Auto Lock", 1), ("Auto Lock", "true"),
            ("Lock Button", "side"), ("Lock Button", None),
            ("Lock Threshold", True), ("Lock Threshold", 0.29), ("Lock Threshold", 1.0),
            ("Combat HUD Threshold", "0.55"), ("Combat HUD Threshold", 0.2),
            ("HUD Loss Grace (s)", -0.1), ("HUD Loss Grace (s)", 10.1),
            ("Lock Session Gap (s)", True), ("Lock Session Gap (s)", 60.1),
        )
        for key, value in invalid:
            self.assertIsNotNone(task.validate_config(key, value), (key, value))

    def test_auto_battle_manual_mode_still_holds_left_without_auto_click(self):
        task = self.battle_task
        task.config["Auto Lock"] = False
        hud = SimpleNamespace(confidence=0.91)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud",
                      return_value=hud) as find_hud, \
                patch.object(task, "click") as click, \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertTrue(task.run())
            self.assertTrue(task.run())
            self.assertEqual(find_hud.call_count, 2)
            click.assert_not_called()
            mouse_down.assert_called_once_with(key="left")
            mouse_up.assert_not_called()
            self.assertTrue(task._holding_attack)
            self.assertEqual(task.info_get("State"), "Attacking")
        self.send_lock_click.assert_not_called()

    def test_auto_battle_holds_on_a_real_combat_frame_without_prompts_or_reticle(self):
        task = self.battle_task
        task._holding_attack = False
        frame = cv2.imread(os.path.join(IMAGE_DIR, "combat_16x9_compact_legend.png"), cv2.IMREAD_COLOR)
        self.assertIsNotNone(frame)
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch.object(task, "click") as click, \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up, \
                patch.object(task, "send_key") as send_key:
            self.assertTrue(task.run())
            click.assert_not_called()
            mouse_down.assert_called_once_with(key="left")
            mouse_up.assert_not_called()
            send_key.assert_not_called()
            self.assertTrue(task._holding_attack)
            self.assertEqual(task.info_get("State"), "Attacking")

    def test_merged_task_answers_prompts_on_real_combat_frames(self):
        task = self.battle_task
        cases = (
            ("combat_16x9_locked_a.png", "space", 0.045, "化解"),
            ("combat_16x9_locked_b.png", "space", 0.045, "化解"),
            ("combat_16x9_resolve_a.png", "space", 0.045, "化解"),
            ("combat_16x9_pending_resolve.png", "space", 0.045, "化解"),
            ("combat_16x9_dodge_a.png", "shift", 0.05, "闪避"),
            ("combat_16x9_dodge_b.png", "shift", 0.05, "闪避"),
        )
        for name, key, hold, label in cases:
            with self.subTest(name=name):
                task._holding_attack = False
                task._last_click_at = 0.0
                task._last_press_at = 0.0
                frame = cv2.imread(os.path.join(IMAGE_DIR, name), cv2.IMREAD_COLOR)
                self.assertIsNotNone(frame)
                with patch.object(task, "_is_foreground", return_value=True), \
                        patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                                     return_value=frame), \
                        patch.object(task, "mouse_down") as mouse_down, \
                        patch.object(task, "mouse_up") as mouse_up, \
                        patch.object(task, "send_key") as send_key:
                    self.assertTrue(task.run())
                    mouse_down.assert_not_called()
                    mouse_up.assert_not_called()
                    send_key.assert_called_once_with(key, down_time=hold, after_sleep=0.05)
                    self.assertEqual(task.info_get("Last Prompt"), label)
                self.assertFalse(task._holding_attack)

    def test_auto_battle_locks_a_new_target_before_holding_left(self):
        task = self.battle_task
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        events = []
        self.send_lock_click.side_effect = (
            lambda button, interaction=None, stopped=None: events.append(button)
        )
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=hud), \
                patch("src.tasks.AutoBattleTask.find_locked_marker", return_value=None) as find_locked, \
                patch.object(task, "mouse_down",
                             side_effect=lambda **kwargs: events.append(kwargs["key"])), \
                patch.object(task, "mouse_up"):
            self.assertTrue(task.run())
            self.assertTrue(task.run())
        self.assertEqual(events, ["middle", "left"])
        self.send_lock_click.assert_called_once_with(
            "middle", interaction=self.battle_task.executor.interaction, stopped=ANY)
        find_locked.assert_called_once_with(frame, threshold=0.72)

    def test_auto_battle_keeps_attacking_when_the_lock_click_is_refused(self):
        task = self.battle_task
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        self.send_lock_click.return_value = False
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=hud), \
                patch("src.tasks.AutoBattleTask.find_locked_marker", return_value=None), \
                patch("src.tasks.AutoBattleTask.record_diagnostic") as diagnostic, \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up"):
            self.assertTrue(task.run())
        self.send_lock_click.assert_called_once_with(
            "middle", interaction=self.battle_task.executor.interaction, stopped=ANY)
        stopped = self.send_lock_click.call_args.kwargs["stopped"]
        self.assertFalse(stopped())
        # A refused lock click is logged and does not abort the left hold.
        mouse_down.assert_called_once_with(key="left")
        self.assertTrue(task._holding_attack)
        refused = [
            call.kwargs for call in diagnostic.call_args_list
            if call.args[1:] == ("target_lock",) and call.kwargs.get("result") == "refused"
        ]
        self.assertEqual(refused, [{
            "action": "press", "result": "refused", "reason": "input_guard", "button": "middle",
        }])

    def test_auto_battle_uses_configured_lock_button_and_hud_threshold(self):
        task = self.battle_task
        task.config["Lock Button"] = "right"
        task.config["Lock Threshold"] = 0.8
        task.config["Combat HUD Threshold"] = 0.63
        hud = SimpleNamespace(confidence=0.91)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock, return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=hud) as find_hud, \
                patch("src.tasks.AutoBattleTask.find_locked_marker", return_value=None) as find_locked, \
                patch.object(task, "mouse_down"), patch.object(task, "mouse_up"):
            self.assertTrue(task.run())
        find_hud.assert_called_once_with(frame, threshold=0.63)
        find_locked.assert_called_once_with(frame, threshold=0.8)
        self.send_lock_click.assert_called_once_with(
            "right", interaction=self.battle_task.executor.interaction, stopped=ANY)

    def test_auto_battle_uses_configured_grace_and_session_gap(self):
        task = self.battle_task
        task.config["HUD Loss Grace (s)"] = 0.8
        task.config["Lock Session Gap (s)"] = 10.0
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        clock = [300.0]
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock, return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud",
                      side_effect=[hud, None, None, hud]), \
                patch("src.tasks.AutoBattleTask.time.monotonic",
                      side_effect=lambda: clock[0]), \
                patch("src.tasks.AutoBattleTask.find_locked_marker", return_value=None), \
                patch.object(task, "_arm_grace_timer_locked") as arm, \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertTrue(task.run())
            clock[0] = 300.5
            self.assertTrue(task.run())
            arm.assert_called_once()
            self.assertAlmostEqual(arm.call_args.args[0], 300.8)
            clock[0] = 301.0
            self.assertFalse(task.run())
            mouse_up.assert_called_once_with(key="left")
            clock[0] = 310.5
            self.assertTrue(task.run())
        self.assertEqual(self.send_lock_click.call_count, 2)
        self.assertEqual(mouse_down.call_count, 2)

    def test_auto_battle_does_not_toggle_a_manually_locked_target(self):
        task = self.battle_task
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=hud), \
                patch("src.tasks.AutoBattleTask.find_locked_marker",
                      return_value=SimpleNamespace(confidence=0.99)), \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertTrue(task.run())
        self.send_lock_click.assert_not_called()
        mouse_down.assert_called_once_with(key="left")
        mouse_up.assert_not_called()
        self.assertTrue(task._holding_attack)

    def test_auto_battle_survives_brief_hud_gap_and_locks_once_per_fight(self):
        task = self.battle_task
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        clock = [300.0]
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud",
                      side_effect=[hud, hud, None, hud, None, hud, hud]), \
                patch("src.tasks.AutoBattleTask.time.monotonic",
                      side_effect=lambda: clock[0]), \
                patch("src.tasks.AutoBattleTask.find_locked_marker", return_value=None), \
                patch.object(task, "_arm_grace_timer_locked") as arm, \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertTrue(task.run())
            clock[0] = 300.1
            self.assertTrue(task.run())
            self.send_lock_click.assert_called_once_with(
                "middle", interaction=self.battle_task.executor.interaction, stopped=ANY)
            self.assertEqual(mouse_down.call_count, 1)

            # A short HUD gap from an attack effect keeps the existing hold
            # and arms a real deadline instead of waiting for the next poll.
            clock[0] = 300.25
            self.assertTrue(task.run())
            self.assertTrue(task._holding_attack)
            self.assertEqual(task.info_get("State"), "Attacking")
            arm.assert_called_once()
            self.assertAlmostEqual(arm.call_args.args[0], 300.45)

            # The HUD returns before the deadline: same hold, no extra input.
            clock[0] = 300.30
            self.assertTrue(task.run())
            self.assertEqual(mouse_down.call_count, 1)
            self.assertEqual(self.send_lock_click.call_count, 1)
            mouse_up.assert_not_called()

            # The deadline has passed without a fresh HUD observation.
            clock[0] = 300.70
            self.assertFalse(task.run())
            mouse_up.assert_called_once_with(key="left")
            self.assertFalse(task._holding_attack)
            self.assertEqual(task.info_get("State"), "Waiting for Combat HUD")

            # Re-entering the same fight resumes the hold without toggling
            # the existing target lock off with a second middle click.
            clock[0] = 301.10
            self.assertTrue(task.run())
            self.assertEqual(self.send_lock_click.call_count, 1)
            self.assertEqual(mouse_down.call_count, 2)

            # A new fight after the lock-retention gap gets one fresh lock.
            clock[0] = 306.30
            self.assertTrue(task.run())
            self.assertEqual(self.send_lock_click.call_count, 2)
            self.assertEqual(mouse_down.call_count, 3)

    def test_hud_loss_deadline_releases_even_without_another_trigger_tick(self):
        task = self.battle_task
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        released = threading.Event()
        release_attack = task._release_attack

        def release_and_signal(reason="release_attack"):
            release_attack(reason)
            released.set()

        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud",
                      side_effect=[hud, None]), \
                patch("src.tasks.AutoBattleTask.find_locked_marker", return_value=None), \
                patch.object(task, "_release_attack", side_effect=release_and_signal), \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertTrue(task.run())
            self.assertTrue(task.run())
            self.assertTrue(task._holding_attack)
            # Timer may wake a fraction early and re-arm itself for the last
            # few microseconds. Wait for the release, not just one timer.
            self.assertTrue(released.wait(timeout=1.0))
            self.assertFalse(task._holding_attack)
        mouse_down.assert_called_once_with(key="left")
        mouse_up.assert_called_once_with(key="left")

    def test_auto_battle_keeps_one_hold_then_releases_and_resumes_with_hud(self):
        task = self.battle_task
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        clock = [100.0]
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud",
                      side_effect=[hud, hud, None, hud]), \
                patch("src.tasks.AutoBattleTask.time.monotonic",
                      side_effect=lambda: clock[0]), \
                patch.object(task, "click") as click, \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertTrue(task.run())
            clock[0] = 100.1
            self.assertTrue(task.run())
            mouse_down.assert_called_once_with(key="left")
            mouse_up.assert_not_called()
            self.assertTrue(task._holding_attack)

            # Once the brief combat-effect grace has elapsed without a HUD,
            # the held button is released in exploration.
            clock[0] = 100.46
            self.assertFalse(task.run())
            mouse_up.assert_called_once_with(key="left")
            self.assertFalse(task._holding_attack)
            self.assertEqual(task.info_get("State"), "Waiting for Combat HUD")

            # Re-entering combat starts one fresh hold, even with no reticle.
            clock[0] = 100.5
            self.assertTrue(task.run())
            self.assertEqual(mouse_down.call_count, 2)
            mouse_up.assert_called_once_with(key="left")
            self.assertTrue(task._holding_attack)
            click.assert_not_called()

    def test_auto_battle_requires_combat_hud_and_releases_a_stale_hold(self):
        task = self.battle_task
        task._holding_attack = True
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=None) as hud, \
                patch.object(task, "click") as click, \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertFalse(task.run())
            self.assertFalse(task._holding_attack)
            hud.assert_called_once()
            click.assert_not_called()
            mouse_down.assert_not_called()
            mouse_up.assert_called_once_with(key="left")
            self.assertEqual(task.info_get("State"), "Waiting for Combat HUD")
            # Once the stale hold is released, further out-of-combat frames
            # must not produce another release call or any new input.
            self.assertFalse(task.run())
            mouse_up.assert_called_once_with(key="left")
            click.assert_not_called()
            mouse_down.assert_not_called()

    def test_auto_battle_prompt_resume_is_blocked_without_combat_hud(self):
        task = self.battle_task
        task._holding_attack = True
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=np.zeros((1440, 2304, 3), dtype=np.uint8)), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=None), \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertFalse(task.resume_attack_after_prompt())
            mouse_down.assert_not_called()
            mouse_up.assert_called_once_with(key="left")
            self.assertFalse(task._holding_attack)

    def test_auto_battle_prompt_resume_yields_to_mcp_combat_input_hold(self):
        task = self.battle_task
        with combat_input.exclusive_input("mcp:run-1"):
            task._holding_attack = True
            with patch.object(task, "mouse_down") as mouse_down, \
                    patch.object(task, "mouse_up") as mouse_up:
                self.assertFalse(task.resume_attack_after_prompt())
            mouse_down.assert_not_called()
            mouse_up.assert_called_once_with(key="left")
            self.assertFalse(task._holding_attack)

    def test_auto_battle_does_not_attack_without_frame_and_releases_stale_hold(self):
        task = self.battle_task
        task._holding_attack = True
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=None), \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertFalse(task.run())
            mouse_down.assert_not_called()
            mouse_up.assert_called_once_with(key="left")
            self.assertFalse(task._holding_attack)
            self.assertEqual(task.info_get("State"), "Waiting for Combat HUD")

    def test_auto_battle_releases_attack_when_foreground_is_lost(self):
        task = self.battle_task
        task._holding_attack = True
        with patch.object(task, "_is_foreground", return_value=False), \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertFalse(task.run())
            mouse_up.assert_called_once_with(key="left")
        self.assertFalse(task._holding_attack)

    def test_auto_battle_pause_callback_releases_held_attack(self):
        task = self.battle_task
        task._holding_attack = True
        with patch.object(task, "mouse_up") as mouse_up:
            task._on_executor_paused(True)
            mouse_up.assert_called_once_with(key="left")
            task._on_executor_paused(False)
        self.assertFalse(task._holding_attack)

    def test_auto_battle_destroy_releases_attack_and_unbinds(self):
        task = self.battle_task
        task._holding_attack = True
        with patch.object(task, "mouse_up") as mouse_up, \
                patch.object(TriggerTask, "on_destroy"):
            task.on_destroy()
        mouse_up.assert_called_once_with(key="left")
        self.assertFalse(task._holding_attack)
        self.assertIsNone(combat_input._attacker)

    # ---- Prompt responses release the held attack, act, then resume it ----

    def _events_for_prompt_with_held_attack(self, image, expected_key, expected_hold):
        self.set_image(image)
        task = self.battle_task
        task._holding_attack = True
        events = []
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(task, "mouse_up",
                             side_effect=lambda **kwargs: events.append(("up", kwargs))), \
                patch.object(task, "mouse_down",
                             side_effect=lambda **kwargs: events.append(("down", kwargs))), \
                patch.object(task, "send_key",
                             side_effect=lambda *args, **kwargs: events.append(
                                 ("send_key", args, kwargs))):
            self.assertTrue(task.run())
        self.assertTrue(task._holding_attack)
        self.assertEqual(events, [
            ("up", {"key": "left"}),
            ("send_key", (expected_key,),
             {"down_time": expected_hold, "after_sleep": 0.05}),
            ("down", {"key": "left"}),
        ])

    def test_auto_resolve_chains_held_left_attack_after_space_press(self):
        self._events_for_prompt_with_held_attack(RESOLVE_IMAGE, "space", 0.045)

    def test_auto_dodge_chains_held_left_attack_after_key_press(self):
        self._events_for_prompt_with_held_attack(DODGE_IMAGE, "shift", 0.05)

    def test_combat_task_reads_a_fresh_frame_for_each_decision(self):
        sentinel = np.zeros((1440, 2304, 3), dtype=np.uint8)
        task = self.battle_task
        with patch.object(task.executor, "next_frame", return_value=sentinel) as next_frame:
            self.assertIs(task.frame, sentinel)
            next_frame.assert_called_once_with(time_out=task.decision_frame_timeout)
        self.assertGreater(task.decision_frame_timeout, 0)
        self.assertLessEqual(task.decision_frame_timeout, 2)

    def test_prompt_resume_uses_a_frame_captured_after_the_action(self):
        from ok.test import ok
        self.set_image(DODGE_IMAGE)
        task = self.battle_task
        task._holding_attack = True
        seen_frames = []

        def dodge_action(*args, **kwargs):
            # The game moved on while the key was pressed; the old cached
            # prompt frame must not be reused to confirm the combat HUD.
            ok.device_manager.capture_method.set_images([IMAGE])

        def no_hud(frame, **kwargs):
            seen_frames.append(frame)
            return None

        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(task, "mouse_up"), \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "send_key", side_effect=dodge_action), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", side_effect=no_hud):
            self.assertTrue(task.run())
        mouse_down.assert_not_called()
        self.assertFalse(task._holding_attack)
        self.assertEqual(len(seen_frames), 1)
        expected = ok.task_executor.next_frame(time_out=1.0)
        self.assertTrue(np.array_equal(seen_frames[0], expected))

    def test_prompt_action_restores_attack_even_when_action_raises(self):
        self.set_image(RESOLVE_IMAGE)
        task = self.battle_task
        task._holding_attack = True
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(task, "mouse_up"), \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "send_key",
                             side_effect=RuntimeError("input failed")):
            with self.assertRaises(RuntimeError):
                task.run()
        mouse_down.assert_called_once_with(key="left")
        self.assertTrue(task._holding_attack)

    def test_prompt_resume_holds_while_hud_is_visible_then_releases_without_it(self):
        task = self.battle_task
        resolve_frame = cv2.imread(RESOLVE_IMAGE, cv2.IMREAD_COLOR)
        self.assertIsNotNone(resolve_frame)
        zero = np.zeros((1440, 2304, 3), dtype=np.uint8)
        task._holding_attack = True
        hud = SimpleNamespace(confidence=0.94)
        clock = [200.0]
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             side_effect=[resolve_frame, zero, zero, zero]), \
                patch("src.tasks.AutoBattleTask.find_combat_hud",
                      side_effect=[hud, hud, None]) as find_hud, \
                patch("src.tasks.AutoBattleTask.time.monotonic",
                      side_effect=lambda: clock[0]), \
                patch.object(task, "mouse_up") as mouse_up, \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "send_key") as send_key:
            # Tick 1: the resolve prompt interrupts the hold, Space is pressed,
            # and the fresh post-action frame (with HUD) resumes the hold.
            self.assertTrue(task.run())
            send_key.assert_called_once_with("space", down_time=0.045, after_sleep=0.05)
            mouse_up.assert_called_once_with(key="left")
            mouse_down.assert_called_once_with(key="left")
            self.assertTrue(task._holding_attack)
            self.assertEqual(task.info_get("State"), "Attacking")
            # A normal Auto Battle tick keeps the same hold, with or without
            # any visible reticle, for as long as the combat HUD remains.
            clock[0] = 200.05
            self.assertTrue(task.run())
            self.assertEqual(find_hud.call_count, 2)
            mouse_up.assert_called_once_with(key="left")
            mouse_down.assert_called_once_with(key="left")
            self.assertTrue(task._holding_attack)
            self.assertEqual(task.info_get("State"), "Attacking")
            # When the combat HUD disappears, release instead of keeping a
            # grace-period hold alive outside combat.
            clock[0] = 200.45
            self.assertFalse(task.run())
            self.assertEqual(find_hud.call_count, 3)
            self.assertEqual(mouse_up.call_count, 2)
            self.assertFalse(task._holding_attack)
            self.assertEqual(task.info_get("State"), "Waiting for Combat HUD")

    def test_prompt_frame_does_not_cross_trigger_the_other_response(self):
        task = self.battle_task
        self.set_image(RESOLVE_IMAGE)
        before = time.monotonic()
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(task, "send_key") as send_key:
            self.assertTrue(task.run())
        send_key.assert_called_once_with("space", down_time=0.045, after_sleep=0.05)
        self.assertEqual(task.info_get("Last Prompt"), "化解")
        clicked_at = task._last_click_at
        self.assertGreaterEqual(clicked_at, before)
        self.assertEqual(task._last_press_at, 0.0)

        # While resolve is still cooling down, a dodge prompt in the same task
        # is still answered normally instead of being starved by the cooldown.
        self.set_image(DODGE_IMAGE)
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(task, "send_key") as send_key:
            self.assertTrue(task.run())
        send_key.assert_called_once_with("shift", down_time=0.05, after_sleep=0.05)
        self.assertEqual(task.info_get("Last Prompt"), "闪避")
        self.assertEqual(task._last_click_at, clicked_at)
        self.assertGreater(task._last_press_at, 0.0)

    def test_first_ready_prompt_wins_when_both_icons_are_visible(self):
        task = self.battle_task
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        match = SimpleNamespace(x=100, y=100, width=40, height=40, confidence=0.98)
        clock = [100.0]
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.time.monotonic",
                      side_effect=lambda: clock[0]), \
                patch("src.tasks.AutoBattleTask.find_resolve_prompt",
                      return_value=match) as find_resolve, \
                patch("src.tasks.AutoBattleTask.find_dodge_prompt",
                      return_value=match) as find_dodge, \
                patch("src.tasks.AutoBattleTask.find_combat_hud") as find_hud, \
                patch.object(task, "mouse_down"), \
                patch.object(task, "mouse_up"):
            with patch.object(task, "send_key") as send_key:
                self.assertTrue(task.run())
            send_key.assert_called_once_with("space", down_time=0.045, after_sleep=0.05)
            self.assertEqual(task.info_get("Last Prompt"), "化解")
            find_resolve.assert_called_once()
            find_dodge.assert_not_called()
            find_hud.assert_not_called()

            # Resolve is now cooling down: the dodge prompt is answered next
            # on the same frame without re-pressing Space.
            clock[0] = 100.1
            with patch.object(task, "send_key") as second_send:
                self.assertTrue(task.run())
            second_send.assert_called_once_with("shift", down_time=0.05, after_sleep=0.05)
            self.assertEqual(task.info_get("Last Prompt"), "闪避")
            # Resolve is skipped inside its cooldown without even searching again.
            self.assertEqual(find_resolve.call_count, 1)
            self.assertEqual(find_dodge.call_count, 1)
            find_hud.assert_not_called()
    # ---- A hold interrupted outside the task is noticed and re-established ----

    def _lost_events(self, diagnostic):
        return [
            call.kwargs for call in diagnostic.call_args_list
            if call.args[1:] == ("attack_hold",) and call.kwargs.get("action") == "lost"
        ]

    def test_auto_battle_represses_after_a_manual_left_click_released_the_hold(self):
        task = self.battle_task
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=hud), \
                patch("src.tasks.AutoBattleTask.find_locked_marker",
                      return_value=SimpleNamespace(confidence=0.99)), \
                patch("src.tasks.AutoBattleTask.supports_stationary_click",
                      return_value=True), \
                patch("src.tasks.AutoBattleTask.host_left_button_down",
                      side_effect=[True, False, True]) as button_down, \
                patch("src.tasks.AutoBattleTask.drain_interrupt_presses",
                      return_value=()) as drain, \
                patch("src.tasks.AutoBattleTask.clear_interrupt_presses") as clear, \
                patch("src.tasks.AutoBattleTask.record_diagnostic") as diagnostic, \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            # First tick starts the hold and never probes before pressing.
            self.assertTrue(task.run())
            self.assertEqual(mouse_down.call_count, 1)
            # The OS button is still down: keep the same hold untouched.
            self.assertTrue(task.run())
            self.assertEqual(mouse_down.call_count, 1)
            mouse_up.assert_not_called()
            # A manual left click released the button behind the task's back.
            self.assertTrue(task.run())
            self.assertEqual(mouse_up.call_count, 1)
            self.assertEqual(mouse_down.call_count, 2)
            self.assertTrue(task._holding_attack)
            self.assertEqual(task.info_get("State"), "Attacking")
            # The fresh hold is intact and is not pressed a third time.
            self.assertTrue(task.run())
            self.assertEqual(mouse_down.call_count, 2)
            self.assertEqual(mouse_up.call_count, 1)
        button_down.assert_called()
        drain.assert_called()
        # One clear per press: our own down must not read as a foreign input.
        self.assertEqual(clear.call_count, 2)
        self.send_lock_click.assert_not_called()
        self.assertEqual(self._lost_events(diagnostic), [
            {"action": "lost", "result": "ok", "reason": "left_button_released"},
        ])

    def test_auto_battle_represses_after_a_manual_right_click_resolve(self):
        task = self.battle_task
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=hud), \
                patch("src.tasks.AutoBattleTask.find_locked_marker",
                      return_value=SimpleNamespace(confidence=0.99)), \
                patch("src.tasks.AutoBattleTask.supports_stationary_click",
                      return_value=True), \
                patch("src.tasks.AutoBattleTask.host_left_button_down",
                      return_value=True) as button_down, \
                patch("src.tasks.AutoBattleTask.drain_interrupt_presses",
                      side_effect=[(), ("right_button",), ()]) as drain, \
                patch("src.tasks.AutoBattleTask.clear_interrupt_presses") as clear, \
                patch("src.tasks.AutoBattleTask.record_diagnostic") as diagnostic, \
                patch.object(task, "mouse_down") as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertTrue(task.run())
            self.assertTrue(task.run())
            self.assertEqual(mouse_down.call_count, 1)
            mouse_up.assert_not_called()
            # The user right-clicked (resolve): the button is still down, but
            # the game dropped the combo, so the hold must be re-pressed.
            self.assertTrue(task.run())
            self.assertEqual(mouse_up.call_count, 1)
            self.assertEqual(mouse_down.call_count, 2)
            self.assertTrue(task._holding_attack)
            self.assertTrue(task.run())
            self.assertEqual(mouse_down.call_count, 2)
            self.assertEqual(mouse_up.call_count, 1)
        button_down.assert_called()
        self.assertEqual(drain.call_count, 3)
        self.assertEqual(clear.call_count, 2)
        self.assertEqual(self._lost_events(diagnostic), [
            {"action": "lost", "result": "ok", "reason": "foreign_right_button"},
        ])

    def test_auto_battle_represses_after_a_manual_shift_dodge(self):
        task = self.battle_task
        task._holding_attack = True
        with patch.object(task, "_uses_host_pointer", return_value=True), \
                patch("src.tasks.AutoBattleTask.host_left_button_down", return_value=True), \
                patch("src.tasks.AutoBattleTask.drain_interrupt_presses",
                    return_value=("shift",)):
            self.assertEqual(task._attack_hold_lost(), "foreign_shift")

    def test_auto_battle_represses_after_the_backend_route_becomes_stale(self):
        task = self.battle_task
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        route = {"current": True}
        ownership = {"held": False}
        fake = SimpleNamespace(
            mouse_hold_state=lambda _key: (
                SimpleNamespace(current=route["current"], mode="real")
                if ownership["held"] else None
            ),
        )

        def down(**_kwargs):
            ownership["held"] = True
            route["current"] = True
            # BaseTask.mouse_down swallows the backend's boolean.
            return None

        def up(**_kwargs):
            ownership["held"] = False
            route["current"] = False
            return None

        with patch.object(task, "_interaction", return_value=fake), \
                patch.object(task, "_uses_host_pointer", return_value=False), \
                patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=hud), \
                patch("src.tasks.AutoBattleTask.find_locked_marker",
                      return_value=SimpleNamespace(confidence=0.99)), \
                patch("src.tasks.AutoBattleTask.record_diagnostic") as diagnostic, \
                patch.object(task, "mouse_down", side_effect=down) as mouse_down, \
                patch.object(task, "mouse_up", side_effect=up) as mouse_up:
            self.assertTrue(task.run())
            self.assertEqual((mouse_down.call_count, mouse_up.call_count), (1, 0))
            # The backend saw a foreground route change.  Its state is still
            # owned, but the hold sent on the old route no longer reaches the
            # game.  The task must lift it and press again inside this same
            # fresh-HUD tick, without waiting for a parry or a timeout.
            route["current"] = False
            self.assertTrue(task.run())
            self.assertEqual((mouse_down.call_count, mouse_up.call_count), (2, 1))
            self.assertTrue(task._holding_attack)
            self.assertEqual(task.info_get("State"), "Attacking")
            self.assertTrue(task.run())
            self.assertEqual((mouse_down.call_count, mouse_up.call_count), (2, 1))
        self.assertEqual(self._lost_events(diagnostic), [
            {"action": "lost", "result": "ok", "reason": "real_route_stale"},
        ])

    def test_auto_battle_refreshes_posted_hold_only_on_a_followup_hud(self):
        task = self.battle_task
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        fake = SimpleNamespace(
            mouse_hold_state=lambda _key: SimpleNamespace(current=True, mode="posted"),
            refresh_mouse_hold=Mock(return_value=True),
        )
        with patch.object(task, "_interaction", return_value=fake), \
                patch.object(task, "_uses_host_pointer", return_value=False), \
                patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud",
                      return_value=hud) as find_hud, \
                patch("src.tasks.AutoBattleTask.find_locked_marker",
                      return_value=SimpleNamespace(confidence=0.99)), \
                patch("src.tasks.AutoBattleTask.record_diagnostic"), \
                patch.object(task, "mouse_down", return_value=None) as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertTrue(task.run())
            self.assertEqual(mouse_down.call_count, 1)

            # A later fresh HUD frame confirms the hold is still wanted.  A
            # background delivery has no receipt, so retry at most on those
            # confirmations; never on a missing frame in the grace period.
            self.assertTrue(task.run())
            fake.refresh_mouse_hold.assert_called_once_with("left")
            self.assertEqual(mouse_down.call_count, 1)
            find_hud.return_value = None
            self.assertTrue(task.run())
            self.assertEqual(fake.refresh_mouse_hold.call_count, 1)
            self.assertEqual(mouse_up.call_count, 0)
            self.assertTrue(task._holding_attack)

    def test_auto_battle_does_not_take_ownership_when_the_press_is_refused(self):
        task = self.battle_task
        hud = SimpleNamespace(confidence=0.93)
        frame = np.zeros((1440, 2304, 3), dtype=np.uint8)
        fake = SimpleNamespace(mouse_hold_state=lambda _key: None)
        with patch.object(task, "_interaction", return_value=fake), \
                patch.object(task, "_uses_host_pointer", return_value=False), \
                patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                             return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=hud), \
                patch("src.tasks.AutoBattleTask.find_locked_marker",
                      return_value=SimpleNamespace(confidence=0.99)), \
                patch("src.tasks.AutoBattleTask.record_diagnostic"), \
                patch.object(task, "mouse_down", return_value=None) as mouse_down, \
                patch.object(task, "mouse_up") as mouse_up:
            self.assertFalse(task.run())
            self.assertEqual(mouse_down.call_count, 1)
            mouse_up.assert_not_called()
            self.assertFalse(task._holding_attack)

    def test_auto_battle_keeps_ownership_when_wrapped_release_still_holds(self):
        task = self.battle_task
        task._holding_attack = True
        fake = SimpleNamespace(
            mouse_hold_state=lambda _key: SimpleNamespace(current=False, mode="real"),
        )
        with patch.object(task, "_interaction", return_value=fake), \
                patch.object(task, "mouse_up", return_value=None) as mouse_up, \
                patch("src.tasks.AutoBattleTask.record_diagnostic") as diagnostic:
            task._release_attack("test_release")
        mouse_up.assert_called_once_with(key="left")
        self.assertTrue(task._holding_attack)
        self.assertEqual(diagnostic.call_args.kwargs["result"], "failed")

    def test_auto_battle_hold_probe_is_ignored_for_non_host_backends(self):
        task = self.battle_task
        task._holding_attack = True
        with patch.object(task, "_uses_host_pointer", return_value=False), \
                patch("src.tasks.AutoBattleTask.host_left_button_down") as button_down, \
                patch("src.tasks.AutoBattleTask.drain_interrupt_presses") as drain:
            self.assertIsNone(task._attack_hold_lost())
        button_down.assert_not_called()
        drain.assert_not_called()

    def test_auto_battle_ignores_hold_probe_when_os_state_is_unavailable(self):
        task = self.battle_task
        task._holding_attack = True
        with patch.object(task, "_uses_host_pointer", return_value=True), \
                patch("src.tasks.AutoBattleTask.host_left_button_down", return_value=None), \
                patch("src.tasks.AutoBattleTask.drain_interrupt_presses") as drain:
            self.assertIsNone(task._attack_hold_lost())
        drain.assert_not_called()

if __name__ == '__main__':
    unittest.main()
