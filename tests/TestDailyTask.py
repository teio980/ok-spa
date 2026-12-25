"""Daily-task regression entry point and queue report aggregation tests.

The original task suite lives in ``tests.TestDaily``.  This module keeps
``run_tests.py DailyTask`` as a valid selector and adds end-to-end
``AutoDailyTask.run`` regressions for externally blocked queue rows.
"""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests.TestDaily import *  # noqa: F401,F403

from src.daily_queue import (
    QUEUE_KEY, QUEUE_VERSION, QUEUE_VERSION_KEY, TASK_OPTIONS, builtin_row, task_row,
)
from src.daily_rewards import RewardsReport
from src.tasks.AutoDailyTask import AutoDailyTask


class _RegisteredManualTask:
    """Idle manual-task shape used only by the blocked-row integration checks."""

    _run_calls = []

    def __init__(self, executor=None, app=None):
        self.executor = executor
        self._app = app
        self.config = {"manual": ["original"]}
        self._enabled = False
        self.running = False
        self.info = {}

    @property
    def enabled(self):
        return self._enabled


class TestBlockedExternalQueueReportIntegration(unittest.TestCase):
    """A blocked external row must aggregate as failure, not disappear."""

    def make_task(self, rows):
        task = AutoDailyTask(Mock(), None)
        task._enabled = True
        task.config = dict(task.default_config)
        task.config.update({
            QUEUE_VERSION_KEY: QUEUE_VERSION,
            QUEUE_KEY: rows,
            "Read Only (No Claim)": False,
        })
        task.executor.onetime_tasks = []
        task.log_info = Mock()
        task.log_warning = Mock()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        task._reports_dir = lambda: self.temp / "reports" / "daily"
        return task

    def saved_report(self, task):
        files = list(task._reports_dir().glob("*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text(encoding="utf-8"))

    def add_manual(self, task, *, enabled=False, running=False):
        calls = []

        class AutoCoffeeTask(_RegisteredManualTask):
            def run(self):
                calls.append("coffee")
                self.info["Task Result"] = "Coffee finished; receipt verified."
                return True

        original = AutoCoffeeTask(task.executor, None)
        original._enabled = enabled
        original.running = running
        original.test_calls = calls
        task.executor.onetime_tasks.append(original)
        return original

    @staticmethod
    def completed_roam():
        return RewardsReport(
            outcome="completed", returned_home=True, claim_confirmed=True,
            sections={"roam": "claimed"}, notes=[],
        )

    def test_blocked_external_rows_remain_in_modules_and_force_unsuccessful_report(self):
        self.assertIn("AutoCoffeeTask", {option.task_id for option in TASK_OPTIONS})
        rows = [task_row("AutoCoffeeTask"), builtin_row("roam")]
        for condition in ("missing", "enabled", "running"):
            with self.subTest(condition=condition):
                task = self.make_task(rows)
                original = None
                if condition != "missing":
                    original = self.add_manual(
                        task, enabled=condition == "enabled",
                        running=condition == "running",
                    )
                with patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                        patch("src.tasks.AutoDailyTask.record_event"), \
                        patch("src.tasks.AutoDailyTask.record_diagnostic"), \
                        patch("src.tasks.AutoDailyTask.close_game_after_daily",
                              return_value=None) as close:
                    runner.return_value.run.return_value = self.completed_roam()
                    self.assertFalse(task.run())
                    close.assert_not_called()
                if original is not None:
                    self.assertEqual(original.test_calls, [])
                runner.return_value.run.assert_called_once()
                self.assertEqual(runner.call_args.kwargs["sections"], ["roam"])
                report = self.saved_report(task)
                self.assertIs(report["success"], False)
                self.assertNotEqual(report["status"], "completed")
                self.assertEqual(report["status"], "blocked")
                self.assertEqual(
                    [(item["key"], item["target"], item["status"])
                     for item in report["queue"]],
                    [("task:AutoCoffeeTask", "AutoCoffeeTask", "blocked"),
                     ("builtin:roam", "roam", "completed")],
                )
                self.assertEqual(len(report["modules"]), 2)
                blocked, completed = report["modules"]
                self.assertEqual(blocked["module"], "task:AutoCoffeeTask")
                self.assertEqual(blocked["status"], "blocked")
                self.assertIs(blocked["success"], False)
                self.assertEqual(blocked["outcome"], "not_started")
                self.assertIsNone(blocked["returned_home"])
                self.assertIn("AutoCoffeeTask", report["message"])
                self.assertEqual(completed["module"], "daily_rewards")
                self.assertEqual(completed["status"], "completed")
                self.assertIs(completed["success"], True)
                self.assertIs(completed["returned_home"], True)
                self.assertIn("roam=claimed", completed["outcome"])

    def test_all_completed_external_and_builtin_rows_still_report_success(self):
        task = self.make_task([task_row("AutoCoffeeTask"), builtin_row("roam")])
        original = self.add_manual(task)
        recovery = SimpleNamespace(returned_home=True, reason="")
        with patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"), \
                patch("src.tasks.AutoDailyTask.close_game_after_daily",
                      return_value=None), \
                patch.object(task, "_queue_leave_page", return_value=recovery) as cleanup:
            runner.return_value.run.return_value = self.completed_roam()
            self.assertTrue(task.run())
            cleanup.assert_called_once_with("AutoCoffeeTask")
        self.assertEqual(original.test_calls, ["coffee"])
        self.assertFalse(original.enabled)
        self.assertFalse(original.running)
        self.assertEqual(original.config, {"manual": ["original"]})
        report = self.saved_report(task)
        self.assertEqual(report["status"], "completed")
        self.assertIs(report["success"], True)
        self.assertEqual([record["status"] for record in report["queue"]],
                         ["completed", "completed"])
        self.assertEqual([record["returned_home"] for record in report["queue"]],
                         [True, True])
        self.assertEqual([module["status"] for module in report["modules"]],
                         ["completed", "completed"])
        self.assertTrue(all(module["success"] for module in report["modules"]))
        self.assertEqual(report["modules"][0]["module"], "task:AutoCoffeeTask")
        self.assertEqual(report["modules"][1]["module"], "daily_rewards")
        # The child's text was captured for the row report, while the parent's
        # final info belongs to the completed daily run itself.
        self.assertIn("Coffee finished; receipt verified.",
                      report["modules"][0]["report"])
        self.assertTrue(str(task.info["Task Result"]).startswith("Daily Automation"))


if __name__ == "__main__":
    unittest.main()
