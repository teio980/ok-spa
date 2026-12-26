import json
import unittest
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, PropertyMock, patch

import cv2
from ok.core.translation import get_translations
from ok.feature.FeatureSet import FeatureSet
from src.tasks.AutoLoginTask import AutoLoginTask, LOGIN_CLICK_POINT, LOGIN_TEMPLATE


class TestAutoLoginTask(unittest.TestCase):
    def make_task(self):
        task = AutoLoginTask(Mock(), None)
        task.config = dict(task.default_config)
        task.move_relative = Mock()
        task.sleep = Mock()
        task.click_relative = Mock()
        task.info_set = Mock()
        task.log_info = Mock()
        task._is_foreground = lambda: True
        task._input_guard_check = Mock(
            return_value=SimpleNamespace(ok=True, code="", detail=""))
        return task

    def test_registered_as_default_enabled_trigger(self):
        from src.config import config

        self.assertIn(["src.tasks.AutoLoginTask", "AutoLoginTask"], config["trigger_tasks"])
        task = self.make_task()
        self.assertTrue(task.default_config["_enabled"])
        self.assertEqual(task.trigger_interval, 1.0)
        self.assertEqual(task.default_config["Click Cooldown (s)"], 1)
        self.assertIn("template_matching", config)

    def test_compiled_task_list_translation(self):
        task = self.make_task()
        tr = get_translations("zh_CN").gettext
        self.assertEqual(tr(task.name), "自动登录")
        self.assertEqual(tr(task.description), "游戏启动后，识别到登录界面时自动点击屏幕进入游戏。")
        for text in (*task.config_description.keys(), *task.config_description.values()):
            self.assertNotEqual(tr(text), text)

    def test_default_config_and_validation(self):
        task = self.make_task()
        self.assertIsNone(task.validate_config("Match Threshold", 0.85))
        self.assertIsNotNone(task.validate_config("Match Threshold", 1.1))
        self.assertIsNotNone(task.validate_config("Match Threshold", True))
        self.assertIsNone(task.validate_config("Click Cooldown (s)", 5))
        self.assertIsNotNone(task.validate_config("Click Cooldown (s)", -1))
        self.assertIsNotNone(task.validate_config("Click Cooldown (s)", 61))
        self.assertIsNone(task.validate_config("unknown", "ignored"))

    def test_legacy_ten_second_saved_default_is_migrated_once(self):
        with TemporaryDirectory() as folder:
            config_file = Path(folder) / "AutoLoginTask.json"
            config_file.write_text(json.dumps({
                "_enabled": True,
                "Match Threshold": 0.8,
                "Click Cooldown (s)": 10,
            }), encoding="utf-8")
            with patch("ok.util.config.Config.config_folder", folder):
                task = AutoLoginTask(Mock(), None)
                task.load_config()
                task.on_create()
                self.assertEqual(task.config["Click Cooldown (s)"], 1)
                self.assertTrue(task.config["_cooldown_default_v2"])
                saved = json.loads(config_file.read_text(encoding="utf-8"))
                self.assertEqual(saved["Click Cooldown (s)"], 1)

                # 迁移标记已落盘，用户之后主动设置 10 秒不会在重载时被覆盖。
                task.config["Click Cooldown (s)"] = 10
                task.load_config()
                task.on_create()
                self.assertEqual(task.config["Click Cooldown (s)"], 10)
                self.assertTrue(task.config["_cooldown_default_v2"])

    def test_clicks_screen_once_when_login_screen_matches(self):
        task = self.make_task()
        box = Mock(confidence=0.99)
        task.find_one = Mock(return_value=box)
        with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.0):
            self.assertTrue(task.run())
        task.find_one.assert_called_once_with(LOGIN_TEMPLATE, threshold=0.8)
        task.move_relative.assert_called_once_with(*LOGIN_CLICK_POINT)
        task.sleep.assert_called_once_with(0.03)
        task.click_relative.assert_called_once_with(
            *LOGIN_CLICK_POINT, down_time=0.08, after_sleep=0.06)
        self.assertEqual(task._last_click_at, 100.0)
        task.log_info.assert_called_once()
        self.assertEqual(task.info_set.call_args.args, ("Last Match", "0.99"))

        # 默认冷却 1 秒：冷却期内不重复点击，冷却结束后若登录画面仍停留可补点一次。
        with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.5):
            self.assertFalse(task.run())
        self.assertEqual(task.find_one.call_count, 1)
        self.assertEqual(task.click_relative.call_count, 1)
        with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=101.0):
            self.assertTrue(task.run())
        self.assertEqual(task.find_one.call_count, 2)
        self.assertEqual(task.click_relative.call_count, 2)

    def test_input_guard_denial_after_hover_skips_the_login_click(self):
        task = self.make_task()
        task.find_one = Mock(return_value=Mock(confidence=0.99))
        task._input_guard_check = Mock(return_value=SimpleNamespace(
            ok=False, code="user_input", detail="user is using input"))
        with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.move_relative.assert_called_once_with(*LOGIN_CLICK_POINT)
        task.sleep.assert_called_once_with(0.03)
        task.click_relative.assert_not_called()
        self.assertEqual(task._last_click_at, 0)

    def test_skips_without_match_or_foreground(self):
        task = self.make_task()
        task.find_one = Mock(return_value=None)
        with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.find_one.assert_called_once_with(LOGIN_TEMPLATE, threshold=0.8)
        task.click_relative.assert_not_called()

        task = self.make_task()
        task._is_foreground = lambda: False
        task.find_one = Mock(return_value=Mock(confidence=0.99))
        with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.find_one.assert_not_called()
        task.click_relative.assert_not_called()

    def test_drops_result_when_focus_changes_during_match(self):
        task = self.make_task()
        task._is_foreground = Mock(side_effect=[True, False])
        task.find_one = Mock(return_value=Mock(confidence=0.99))
        with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.0):
            self.assertFalse(task.run())
        task.click_relative.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)

    def test_missing_template_waits_without_raising_or_spamming(self):
        task = self.make_task()
        task.find_one = Mock(side_effect=ValueError(
            f"FeatureSet: {LOGIN_TEMPLATE} not found in featureDict"
        ))
        with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.0), \
                patch("src.tasks.AutoLoginTask.logger.warning") as warning:
            self.assertFalse(task.run())
            self.assertFalse(task.run())
        self.assertEqual(task.find_one.call_count, 2)
        warning.assert_called_once()
        task.click_relative.assert_not_called()
        self.assertEqual(task._last_click_at, 0.0)

    class _Box:
        def __init__(self, name, x=600, y=500, width=320, height=44):
            self.name = name
            self.x = x
            self.y = y
            self.width = width
            self.height = height

    def make_rotation_task(self, script, *, ocr=None):
        """A login task whose frames come from a scripted rotation observer."""
        from src import account_rotation, accounts

        task = self.make_task()
        task.find_one = Mock(return_value=None)  # the open world has no title
        task.ocr = Mock(side_effect=ocr or (lambda **kwargs: []))
        state = accounts.AccountState(
            (accounts.normalize_entry({
                "label": "主号", "phone_prefix": "138", "phone_suffix": "5678",
                "uid": "123456789",
            }),),
            True,
            ("主号",),
        )
        session = account_rotation.LoginRotation(state)
        frames = list(script)
        session.driver = account_rotation.make_driver(
            task, session.session, observe_fn=lambda _task: frames.pop(0),
        )
        task._rotation = session
        task._rotation_checked = True
        task._rotation_stamp = 0
        task._executor = Mock()
        task._executor.get_all_tasks = Mock(return_value=[])
        return task, session

    def _screen(self, full=(), confirm=()):
        from src import account_rotation

        def ocr(x=0, y=0, to_x=1, to_y=1, **kwargs):
            if (round(x, 3), round(y, 3), round(to_x, 3), round(to_y, 3)) == account_rotation.CONFIRM_REGION:
                return list(confirm)
            return list(full)

        return ocr

    def test_rotation_finishes_in_the_open_world_without_a_login_template(self):
        from src import account_rotation

        saved = account_rotation.ScreenObservation(
            account_rotation.SAVED_LIST, (("138", "5678"),)
        )
        confirm = account_rotation.ScreenObservation(account_rotation.CONFIRM_DIALOG)
        world = account_rotation.ScreenObservation(account_rotation.WORLD, uid="12***89")
        task, session = self.make_rotation_task(
            [saved, confirm, world],
            ocr=self._screen(
                full=[self._Box("138****5678")], confirm=[self._Box("确认")]
            ),
        )
        with patch.object(AutoLoginTask, "width", new_callable=PropertyMock, return_value=1920),                 patch.object(AutoLoginTask, "height", new_callable=PropertyMock, return_value=1080):
            for _ in range(3):
                with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.0):
                    self.assertFalse(task.run())
        self.assertTrue(session.done)
        self.assertEqual(task.click_relative.call_count, 2)
        task._executor.get_all_tasks.assert_called_once()

    def test_a_stopped_rotation_never_clicks_click_to_start(self):
        from src import account_rotation

        captcha = account_rotation.ScreenObservation(account_rotation.CAPTCHA)
        task, session = self.make_rotation_task([captcha, captcha])
        task.find_one = Mock(return_value=Mock(confidence=0.99))
        with patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.0):
            for _ in range(3):
                self.assertFalse(task.run())
        self.assertIn("验证码", session.last_stop)
        task.click_relative.assert_not_called()
        task.find_one.assert_not_called()

    def test_exported_template_matches_new_and_existing_login_screenshots(self):
        root = Path(__file__).resolve().parents[1]
        cases = [("tests/images/login_screen.png", 0.92)]
        # ok_templates holds optional local annotation sources and is ignored.
        if (root / "ok_templates" / "5.png").is_file():
            cases.insert(0, ("ok_templates/5.png", 0.999))
        for relative_path, minimum_confidence in cases:
            with self.subTest(relative_path=relative_path):
                feature_set = FeatureSet(
                    False,
                    None,
                    0.002,
                    0.002,
                    default_threshold=0.8,
                    template_folder=str(root / "assets" / "templates"),
                )
                frame = cv2.imread(str(root / relative_path))
                self.assertIsNotNone(frame)
                boxes = feature_set.find_feature(frame, LOGIN_TEMPLATE, threshold=0.8, limit=1)
                self.assertEqual(len(boxes), 1)
                self.assertGreater(boxes[0].confidence, minimum_confidence)
                self.assertEqual((boxes[0].x, boxes[0].y, boxes[0].width, boxes[0].height),
                                 (735, 428, 422, 137))

    def test_exported_template_matches_supported_16_9_resolutions(self):
        root = Path(__file__).resolve().parents[1]
        frame = cv2.imread(str(root / "ok_templates" / "5.png"))
        if frame is None:
            self.skipTest("local ok_templates/5.png fixture is unavailable")
        self.assertIsNotNone(frame)
        for width, height, minimum_confidence in (
                (1280, 720, 0.95),
                (2304, 1296, 0.98)):
            with self.subTest(width=width, height=height):
                feature_set = FeatureSet(
                    False,
                    None,
                    0.002,
                    0.002,
                    default_threshold=0.8,
                    template_folder=str(root / "assets" / "templates"),
                )
                resized = cv2.resize(
                    frame, (width, height),
                    interpolation=cv2.INTER_AREA if width < 1920 else cv2.INTER_CUBIC,
                )
                boxes = feature_set.find_feature(resized, LOGIN_TEMPLATE, threshold=0.8, limit=1)
                self.assertEqual(len(boxes), 1)
                self.assertGreater(boxes[0].confidence, minimum_confidence)
                self.assertLessEqual(abs(boxes[0].x - 735 * width / 1920), 2)
                self.assertLessEqual(abs(boxes[0].y - 428 * height / 1080), 2)

    def test_exported_template_does_not_match_other_game_screens(self):
        root = Path(__file__).resolve().parents[1]
        feature_set = FeatureSet(
            False,
            None,
            0.002,
            0.002,
            default_threshold=0.8,
            template_folder=str(root / "assets" / "templates"),
        )
        checked = 0
        for path in (root / "tests" / "images").iterdir():
            if path.name == "login_screen.png" or path.suffix.lower() not in (".png", ".jpg"):
                continue
            frame = cv2.imread(str(path))
            if frame is None or frame.shape[:2] != (1080, 1920):
                continue
            checked += 1
            with self.subTest(path=path.name):
                boxes = feature_set.find_feature(frame, LOGIN_TEMPLATE, threshold=0.8, limit=1)
                self.assertEqual(boxes, [])
        self.assertGreater(checked, 0)


if __name__ == "__main__":
    unittest.main()
