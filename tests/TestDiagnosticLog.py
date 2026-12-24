import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok import TriggerTask

from src import diagnostic_log
from src.task_diagnostics import TaskDiagnosticsMixin


def read_entries(path):
    if not Path(path).exists():
        return []
    return [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


class TestDiagnosticLog(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "diagnostics.jsonl"
        self.path_patch = patch.object(diagnostic_log, "DIAGNOSTIC_FILE", self.path)
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)
        diagnostic_log.reset_throttle_state()
        self.addCleanup(diagnostic_log.reset_throttle_state)

    def test_writes_json_and_sanitizes_paths_and_long_strings(self):
        self.assertTrue(
            diagnostic_log.record_diagnostic(
                "ExampleTask", "decision", reason="no_match",
                path="C:\\Users\\secret\\capture.png",
                message="x" * 500,
                nested={"confidence": 0.987654321, "items": list(range(20))},
            )
        )
        entries = read_entries(self.path)
        self.assertEqual(1, len(entries))
        entry = entries[0]
        self.assertEqual("ExampleTask", entry["task"])
        self.assertEqual("decision", entry["event"])
        self.assertEqual("no_match", entry["reason"])
        self.assertEqual("<path>", entry["path"])
        self.assertLessEqual(len(entry["message"]), diagnostic_log._MAX_STRING)
        self.assertEqual(0.9877, entry["nested"]["confidence"])
        self.assertIn("...(+8)", entry["nested"]["items"][-1])
        self.assertNotIn("secret", self.path.read_text(encoding="utf-8"))

    def test_reuses_the_handler_for_repeated_records(self):
        diagnostic_log.record_diagnostic("ExampleTask", "first")
        handler = diagnostic_log._handler
        self.assertIsNotNone(handler)
        diagnostic_log.record_diagnostic("ExampleTask", "second")
        self.assertIs(handler, diagnostic_log._handler)
        self.assertEqual(2, len(read_entries(self.path)))

    def test_throttle_records_suppressed_count(self):
        with patch.object(diagnostic_log.time, "monotonic", side_effect=[10.0, 10.2, 11.1]):
            self.assertTrue(diagnostic_log.record_diagnostic(
                "ExampleTask", "poll", throttle_key="no_match", interval=1.0, reason="no_match"
            ))
            self.assertFalse(diagnostic_log.record_diagnostic(
                "ExampleTask", "poll", throttle_key="no_match", interval=1.0, reason="no_match"
            ))
            self.assertTrue(diagnostic_log.record_diagnostic(
                "ExampleTask", "poll", throttle_key="no_match", interval=1.0, reason="no_match"
            ))
        entries = read_entries(self.path)
        self.assertEqual(2, len(entries))
        self.assertNotIn("suppressed", entries[0])
        self.assertEqual(1, entries[1]["suppressed"])

    def test_rotates_and_keeps_only_two_backups(self):
        with patch.object(diagnostic_log, "MAX_BYTES", 260), \
                patch.object(diagnostic_log, "BACKUP_COUNT", 2):
            for index in range(30):
                diagnostic_log.record_diagnostic(
                    "ExampleTask", "heartbeat", index=index, payload="z" * 120
                )
        self.assertTrue(self.path.exists())
        self.assertTrue(Path(str(self.path) + ".1").exists())
        self.assertTrue(Path(str(self.path) + ".2").exists())
        self.assertFalse(Path(str(self.path) + ".3").exists())
        for candidate in (self.path, Path(str(self.path) + ".1"), Path(str(self.path) + ".2")):
            for line in candidate.read_text(encoding="utf-8").splitlines():
                json.loads(line)

    def test_write_failure_is_swallowed(self):
        directory = Path(self.temp_dir.name) / "not-a-file"
        directory.mkdir()
        with patch.object(diagnostic_log, "DIAGNOSTIC_FILE", directory):
            self.assertFalse(
                diagnostic_log.record_diagnostic("ExampleTask", "heartbeat")
            )


class DummyBase:
    def __init__(self):
        self.calls = []
        self.feature_boxes = []
        self.ocr_boxes = []
        self.fail_click = False

    def after_init(self):
        return "initialized"

    def enable(self):
        self.enabled = True

    def disable(self):
        self.enabled = False

    def click(self, x=-1, y=-1, key="left", down_time=0.02, after_sleep=0, name=None):
        if isinstance(x, float) and 0 < x < 1:
            return self.click(int(x * 1000), int(y * 1000), key=key)
        if self.fail_click:
            raise RuntimeError("click failed")
        self.calls.append(("click", x, y, key))
        return True

    def mouse_down(self, x=-1, y=-1, name=None, key="left"):
        self.calls.append(("mouse_down", key))

    def mouse_up(self, key="left"):
        self.calls.append(("mouse_up", key))

    def send_key(self, key, down_time=0.02, after_sleep=0):
        self.calls.append(("send_key", key))
        return True

    def send_key_down(self, key):
        self.calls.append(("send_key_down", key))

    def send_key_up(self, key):
        self.calls.append(("send_key_up", key))

    def move(self, x, y):
        self.calls.append(("move", x, y))

    def scroll(self, x, y, count):
        self.calls.append(("scroll", x, y, count))

    def find_feature(self, feature_name, threshold=0, template=None, limit=1,
                     x=-1, y=-1, to_x=-1, to_y=-1, box=None, frame=None):
        return list(self.feature_boxes)

    def ocr(self, x=-1, y=-1, to_x=-1, to_y=-1, width=-1, height=-1,
            box=None, name=None, threshold=0, **kwargs):
        return list(self.ocr_boxes)

    def run(self):
        return "done"


class DummyTask(TaskDiagnosticsMixin, DummyBase):
    pass


class FailingTask(TaskDiagnosticsMixin, DummyBase):
    def run(self):
        raise ValueError("run failed")


class DummyTriggerTask(TaskDiagnosticsMixin, TriggerTask):
    def run(self):
        return False


class FailingTriggerTask(TaskDiagnosticsMixin, TriggerTask):
    def run(self):
        raise RuntimeError("trigger failed")


class TestTaskDiagnosticsMixin(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "diagnostics.jsonl"
        self.path_patch = patch.object(diagnostic_log, "DIAGNOSTIC_FILE", self.path)
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)
        diagnostic_log.reset_throttle_state()
        self.addCleanup(diagnostic_log.reset_throttle_state)
        self.task = DummyTask()

    def events(self):
        return [entry["event"] for entry in read_entries(self.path)]

    def test_lifecycle_and_onetime_run(self):
        self.assertEqual("initialized", self.task.after_init())
        self.task.enable()
        self.assertEqual("done", self.task.run())
        self.task.disable()
        self.assertEqual(
            ["task_initialized", "task_enabled", "run_start", "run_finish", "task_disabled"],
            self.events(),
        )

    def test_run_exception_is_logged_and_reraised(self):
        with self.assertRaisesRegex(ValueError, "run failed"):
            FailingTask().run()
        entries = read_entries(self.path)
        self.assertEqual(["run_start", "run_error"], [entry["event"] for entry in entries])
        self.assertEqual("ValueError", entries[-1]["error_type"])
        site = entries[-1]["failure_site"]
        self.assertEqual("tests/TestDiagnosticLog.py", site["file"])
        self.assertEqual("run", site["function"])
        self.assertGreater(site["line"], 0)

    def test_trigger_normal_polls_are_not_logged_but_errors_are(self):
        trigger = object.__new__(DummyTriggerTask)
        self.assertFalse(trigger.run())
        self.assertEqual([], read_entries(self.path))
        failing = object.__new__(FailingTriggerTask)
        with self.assertRaisesRegex(RuntimeError, "trigger failed"):
            failing.run()
        self.assertEqual(["run_error"], self.events())
        site = read_entries(self.path)[-1]["failure_site"]
        self.assertEqual("tests/TestDiagnosticLog.py", site["file"])
        self.assertEqual("run", site["function"])

    def test_terminal_click_is_logged_once_and_relative_call_is_deduplicated(self):
        self.assertTrue(self.task.click(0.5, 0.5))
        self.assertTrue(self.task.click(320, 240, key="right", down_time=0.03, name="target"))
        entries = read_entries(self.path)
        self.assertEqual(2, len(entries))
        self.assertTrue(all(entry["event"] == "input" for entry in entries))
        self.assertEqual((500, 500, "left"), (entries[0]["x"], entries[0]["y"], entries[0]["button"]))
        self.assertEqual("target", entries[1]["target"])
        self.assertEqual("right", entries[1]["button"])

    def test_mouse_and_keyboard_calls_are_logged(self):
        self.task.mouse_down(key="left")
        self.task.mouse_up(key="left")
        self.task.send_key("shift", down_time=0.05)
        self.task.send_key_down("w")
        self.task.send_key_up("w")
        self.task.move(10, 20)
        self.task.scroll(10, 20, -3)
        entries = read_entries(self.path)
        self.assertEqual(
            ["mouse_down", "mouse_up", "send_key", "send_key_down", "send_key_up", "move", "scroll"],
            [entry["action"] for entry in entries],
        )
        self.assertEqual("shift", entries[2]["key"])

    def test_input_exception_is_logged_and_reraised(self):
        self.task.fail_click = True
        with self.assertRaisesRegex(RuntimeError, "click failed"):
            self.task.click(100, 200)
        entries = read_entries(self.path)
        self.assertEqual("input_error", entries[-1]["event"])
        self.assertEqual("RuntimeError", entries[-1]["error_type"])

    def test_feature_success_and_empty_throttle(self):
        box = SimpleNamespace(
            x=100, y=200, width=40, height=20, confidence=0.91, name="login_title"
        )
        self.task.feature_boxes = [box]
        self.assertIs(box, self.task.find_feature("login_title", threshold=0.8, x=0, y=0, to_x=1, to_y=1)[0])
        self.task.feature_boxes = []
        self.task.find_feature("login_title", threshold=0.8)
        self.task.find_feature("login_title", threshold=0.8)
        entries = read_entries(self.path)
        self.assertEqual(2, len(entries))
        self.assertEqual("login_title", entries[0]["template"])
        self.assertEqual(1, entries[0]["matches"])
        self.assertEqual("login_title", entries[0]["top"]["name"])
        self.assertEqual(0, entries[1]["matches"])

    def test_ocr_logs_counts_but_never_text(self):
        self.task.ocr_boxes = [
            SimpleNamespace(x=1, y=2, width=3, height=4, confidence=0.88, text="secret typed text")
        ]
        self.task.ocr(name="dialog", threshold=0.7, x=0, y=0, to_x=1, to_y=1)
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("secret typed text", raw)
        entries = read_entries(self.path)
        self.assertEqual(1, entries[0]["matches"])
        self.assertEqual("dialog", entries[0]["name"])

    def test_real_task_base_classes_inherit_mixin(self):
        from src.tasks.GameTriggerTask import GameTriggerTask
        from src.tasks.MyBaseTask import MyBaseTask

        self.assertTrue(issubclass(MyBaseTask, TaskDiagnosticsMixin))
        self.assertTrue(issubclass(GameTriggerTask, TaskDiagnosticsMixin))


class TestTaskDecisionDiagnostics(unittest.TestCase):
    def test_story_skip_logs_no_match_click_and_cooldown(self):
        from src.tasks.AutoSkipStoryTask import AutoSkipStoryTask

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "diagnostics.jsonl"
            with patch.object(diagnostic_log, "DIAGNOSTIC_FILE", path):
                diagnostic_log.reset_throttle_state()
                task = AutoSkipStoryTask(Mock(), None)
                task.config = dict(task.default_config)
                task.config["Skip Story"] = True
                task._is_foreground = lambda: True
                task.exit_is_set = lambda: False
                task._enabled = True
                task.click_box = Mock()
                task.info_set = Mock()
                task.log_info = Mock()
                task.find_one = Mock(return_value=None)
                self.assertFalse(task.run())
                box = Mock(confidence=0.95)
                box.name = "skip_button"
                task._find_confirm_button = Mock(return_value=None)
                task._find_skip_button = Mock(return_value=box)
                self.assertTrue(task.run())
                self.assertFalse(task.run())
                entries = read_entries(path)
                reasons = [entry.get("reason") for entry in entries if entry["event"] == "poll"]
                events = [entry["event"] for entry in entries]
                self.assertIn("no_frame", reasons)
                self.assertIn("cooldown", reasons)
                self.assertIn("match", events)
                self.assertIn("skip_clicked", events)
                clicked = next(entry for entry in entries if entry["event"] == "skip_clicked")
                self.assertEqual("button", clicked["stage"])
                self.assertEqual("skip_button", clicked["box"]["name"])
                diagnostic_log.close_diagnostic_handler()


if __name__ == "__main__":
    unittest.main()
