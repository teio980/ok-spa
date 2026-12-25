"""Offline contract tests for the ordered daily queue runtime.

No screen, OCR or real input is involved.  Manual tasks are small classes with
the same idle/disabled constructor surface as ok-script tasks; the queue only
uses the public borrowed-child facade and an injectable recovery seam.
"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ok.task.exceptions import TaskDisabledException

from src.compat.ok_script.task_runner import borrowed_child, run_borrowed_child
from src.daily import ModuleResult
from src.daily_plan import PROGRESS_CURRENT_KEY, PROGRESS_DONE_KEY, PROGRESS_TOTAL_KEY
from src.daily_queue import (
    QUEUE_KEY, QUEUE_VERSION, QUEUE_VERSION_KEY, builtin_row, task_row,
)
from src.daily_queue_runtime import ConfigOverrides, QueueRuntime


class _ManualBase:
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


def manual_class(name, run):
    return type(name, (_ManualBase,), {"run": run})


def executor(on_run=lambda: None):
    return SimpleNamespace(
        method=object(),
        interaction=SimpleNamespace(on_run=on_run),
        onetime_tasks=[],
    )


def good(module, members):
    return ModuleResult(
        module=module, status="completed", success=True, returned_home=True,
        steps={member: "completed" for member in members}, report=f"{module} done.",
    )


class Host:
    def __init__(self):
        self.enabled = True
        self.config = {"Read Only (No Claim)": False}
        self.info = {}
        self.executor = executor()
        self.builtin_calls = []
        self.failures = []
        self.published = {}
        self.cleanup_calls = []
        self.recovery = SimpleNamespace(returned_home=True, reason="")

    def info_set(self, key, value):
        self.info[key] = value

    def _publish_plan_step(self, step_id, state, reason=""):
        self.published[step_id] = (state, reason)

    def _run_plan_group(self, kind, members):
        self.builtin_calls.append((kind, tuple(members)))
        from src.daily_plan import GROUP_BY_ID
        return good(GROUP_BY_ID[kind].module, members)

    def _stopped_group_result(self, module, label, members):
        return ModuleResult(
            module=module, status="stopped", success=False, outcome="stopped",
            report=f"{label} stopped.", reasons={member: "stopped by user" for member in members},
        )

    def capture_failure(self, *args, **kwargs):
        self.failures.append((args, kwargs))

    def _queue_leave_page(self, target):
        self.cleanup_calls.append(target)
        return self.recovery

    def add_manual(self, name, run):
        original = manual_class(name, run)(self.executor, None)
        self.executor.onetime_tasks.append(original)
        return original


class TestBorrowedChildFacade(unittest.TestCase):
    def test_child_gets_a_deep_config_copy_and_uses_parent_ownership(self):
        parent = SimpleNamespace(enabled=True, executor=executor(), info={})
        original = manual_class("AutoCoffeeTask", lambda self: True)(
            parent.executor, None)
        child = borrowed_child(parent, original)
        self.assertIsNot(child, original)
        self.assertEqual(type(child).__name__, "AutoCoffeeTask")
        self.assertIsNot(child.config, original.config)
        child.config["manual"].append("child only")
        self.assertEqual(original.config, {"manual": ["original"]})
        self.assertFalse(original.enabled)
        self.assertTrue(child.enabled)
        parent.enabled = False
        self.assertFalse(child.enabled)

    def test_not_started_is_none_but_an_executed_false_is_preserved(self):
        parent = SimpleNamespace(enabled=True, executor=executor(), info={})
        original = manual_class("AutoCoffeeTask", lambda self: False)(
            parent.executor, None)
        child = borrowed_child(parent, original)
        self.assertIs(run_borrowed_child(parent, child), False)
        parent.executor.interaction = SimpleNamespace()
        self.assertIsNone(run_borrowed_child(parent, child))

    def test_borrow_rejects_enabled_or_running_original_and_foreign_children(self):
        parent = SimpleNamespace(enabled=True, executor=executor(), info={})
        original = manual_class("AutoCoffeeTask", lambda self: True)(
            parent.executor, None)
        original._enabled = True
        with self.assertRaises(ValueError):
            borrowed_child(parent, original)
        original._enabled = False
        original.running = True
        with self.assertRaises(ValueError):
            borrowed_child(parent, original)
        original.running = False
        child = borrowed_child(parent, original)
        with self.assertRaises(ValueError):
            run_borrowed_child(SimpleNamespace(enabled=True, executor=parent.executor, info={}), child)

    def test_method_change_prevents_the_child_from_starting(self):
        parent = SimpleNamespace(enabled=True, executor=executor(), info={})
        original = manual_class("AutoCoffeeTask", lambda self: True)(
            parent.executor, None)
        child = borrowed_child(parent, original)
        parent.executor.method = object()
        self.assertFalse(child.enabled)
        self.assertIsNone(run_borrowed_child(parent, child))


class TestQueueRuntime(unittest.TestCase):
    def test_rows_run_in_order_and_external_success_is_followed_by_one_cleanup(self):
        host = Host()
        calls = []

        def coffee(self):
            calls.append(("coffee", list(self.config["manual"])))
            self.info["Task Result"] = "Coffee finished; two receipts verified."
            return True

        original = host.add_manual("AutoCoffeeTask", coffee)
        # Recovery is observable in the same timeline as the task calls.
        host.recovery = SimpleNamespace(returned_home=True, reason="")
        rows = [builtin_row("estate"), task_row("AutoCoffeeTask"), builtin_row("roam")]
        real_cleanup = host._queue_leave_page

        def cleanup(target):
            calls.append(("cleanup", target))
            return real_cleanup(target)

        host._queue_leave_page = cleanup
        outcome = QueueRuntime(host).run(rows)
        self.assertEqual(calls, [
            ("coffee", ["original"]), ("cleanup", "AutoCoffeeTask"),
        ])
        self.assertEqual(host.builtin_calls, [("estate", ("estate",)), ("rewards", ("roam",))])
        self.assertEqual([record["status"] for record in outcome.records],
                         ["completed", "completed", "completed"])
        self.assertEqual([record["returned_home"] for record in outcome.records],
                         [True, True, True])
        external = outcome.results[1]
        self.assertEqual(external.status, "completed")
        self.assertTrue(external.success)
        self.assertTrue(external.returned_home)
        self.assertFalse(external.claim_confirmed)
        self.assertIn("Coffee finished; two receipts verified.", external.report)
        self.assertEqual(outcome.completed, 3)
        self.assertEqual(host.info[PROGRESS_DONE_KEY], 3)
        self.assertEqual(host.info[PROGRESS_TOTAL_KEY], 3)
        self.assertEqual(host.info[PROGRESS_CURRENT_KEY], "")
        self.assertFalse(outcome.cancelled)
        self.assertFalse(outcome.cleanup_failed)
        self.assertFalse(original.enabled)
        self.assertEqual(original.config, {"manual": ["original"]})
        # The borrowed child's Task Result was restored, not leaked as parent output.
        self.assertNotIn("Task Result", host.info)

    def test_unconfirmed_return_keeps_original_success_text_but_fails_and_blocks_later_input(self):
        host = Host()
        host.add_manual("AutoCoffeeTask", lambda self: (
            self.info.__setitem__("Task Result", "Coffee done.") or True))
        host.recovery = SimpleNamespace(returned_home=False, reason="receipt did not close")
        outcome = QueueRuntime(host).run([
            task_row("AutoCoffeeTask"), builtin_row("roam"), builtin_row("plan"),
        ])
        self.assertEqual(host.builtin_calls, [])
        self.assertEqual(host.cleanup_calls, ["AutoCoffeeTask"])
        self.assertTrue(outcome.cleanup_failed)
        self.assertIn("receipt did not close", outcome.cleanup_reason)
        first, second, third = outcome.records
        self.assertEqual(first["status"], "failed")
        self.assertIs(first["returned_home"], False)
        self.assertIn("Coffee done.", first["reason"])
        self.assertIn("receipt did not close", first["reason"])
        self.assertEqual(second["status"], "blocked")
        self.assertEqual(third["status"], "blocked")
        self.assertIn("receipt did not close", second["reason"])
        self.assertIsNone(second["returned_home"])
        self.assertEqual(len(outcome.results), 1)
        self.assertFalse(outcome.results[0].success)
        self.assertFalse(outcome.results[0].returned_home)
        self.assertEqual(outcome.results[0].outcome, "return_unconfirmed")
        self.assertIn("Coffee done.", outcome.results[0].report)

    def test_external_failure_preserves_its_reason_and_later_rows_still_run(self):
        host = Host()

        def coffee(self):
            self.info["Task Result"] = "Gift quota was unreadable."
            return False

        host.add_manual("AutoCoffeeTask", coffee)
        outcome = QueueRuntime(host).run([
            task_row("AutoCoffeeTask"), builtin_row("roam"),
        ])
        self.assertEqual(host.cleanup_calls, ["AutoCoffeeTask"])
        self.assertEqual(host.builtin_calls, [("rewards", ("roam",))])
        first, second = outcome.records
        self.assertEqual(first["status"], "failed")
        self.assertIs(first["returned_home"], True)
        self.assertEqual(first["reason"], "Gift quota was unreadable.")
        self.assertEqual(second["status"], "completed")
        self.assertFalse(outcome.cleanup_failed)
        self.assertEqual(outcome.completed, 1)
        self.assertEqual(len(outcome.results), 2)
        self.assertFalse(outcome.results[0].success)
        self.assertTrue(outcome.results[0].returned_home)
        self.assertEqual(outcome.results[0].reasons,
                         {"task:AutoCoffeeTask": "Gift quota was unreadable."})

    def test_failed_child_plus_failed_cleanup_keeps_both_reasons(self):
        host = Host()
        host.add_manual("AutoCoffeeTask", lambda self: (
            self.info.__setitem__("Task Result", "Reward button missing.") or False))
        host.recovery = SimpleNamespace(returned_home=False, reason="unknown overlay")
        outcome = QueueRuntime(host).run([
            task_row("AutoCoffeeTask"), builtin_row("estate"),
        ])
        self.assertEqual(host.builtin_calls, [])
        record = outcome.records[0]
        self.assertEqual(record["status"], "failed")
        self.assertIs(record["returned_home"], False)
        self.assertIn("Reward button missing.", record["reason"])
        self.assertIn("unknown overlay", record["reason"])
        self.assertTrue(outcome.cleanup_failed)
        self.assertEqual(outcome.records[1]["status"], "blocked")

    def test_silent_child_failure_does_not_reuse_last_runs_task_result(self):
        host = Host()
        host.info["Task Result"] = "STALE: yesterday's success message"
        host.add_manual("AutoCoffeeTask", lambda self: False)
        outcome = QueueRuntime(host).run([task_row("AutoCoffeeTask")])
        record = outcome.records[0]
        self.assertEqual(record["status"], "failed")
        self.assertNotIn("STALE", record["reason"])
        self.assertIn("returned False", record["reason"])
        self.assertEqual(host.info["Task Result"], "STALE: yesterday's success message")

    def test_external_exception_is_recorded_then_cleanup_still_attempted(self):
        host = Host()

        def coffee(self):
            raise RuntimeError("frame reader failed")

        host.add_manual("AutoCoffeeTask", coffee)
        outcome = QueueRuntime(host).run([
            task_row("AutoCoffeeTask"), builtin_row("roam"),
        ])
        self.assertEqual(host.cleanup_calls, ["AutoCoffeeTask"])
        self.assertEqual(host.builtin_calls, [("rewards", ("roam",))])
        first = outcome.records[0]
        self.assertEqual(first["status"], "failed")
        self.assertIs(first["returned_home"], True)
        self.assertIn("RuntimeError: frame reader failed", first["reason"])
        self.assertEqual(outcome.records[1]["status"], "completed")

    def test_stopped_child_sends_no_cleanup_and_later_rows_never_start(self):
        host = Host()

        def coffee(self):
            raise TaskDisabledException()

        host.add_manual("AutoCoffeeTask", coffee)
        outcome = QueueRuntime(host).run([
            task_row("AutoCoffeeTask"), builtin_row("roam"),
        ])
        self.assertEqual(host.cleanup_calls, [])
        self.assertEqual(host.builtin_calls, [])
        self.assertTrue(outcome.cancelled)
        self.assertEqual([record["status"] for record in outcome.records], ["stopped", "stopped"])
        self.assertIsNone(outcome.records[0]["returned_home"])
        self.assertIn("stopped before this step started", outcome.records[1]["reason"])
        self.assertEqual([result.status for result in outcome.results], ["stopped"])

    def test_disabling_parent_during_child_prevents_cleanup_and_later_input(self):
        host = Host()

        def coffee(self):
            host.enabled = False
            return True

        host.add_manual("AutoCoffeeTask", coffee)
        outcome = QueueRuntime(host).run([
            task_row("AutoCoffeeTask"), builtin_row("roam"),
        ])
        self.assertEqual(host.cleanup_calls, [])
        self.assertEqual(host.builtin_calls, [])
        self.assertTrue(outcome.cancelled)
        self.assertEqual([record["status"] for record in outcome.records], ["stopped", "stopped"])

    def test_stop_during_cleanup_does_not_report_a_completed_row(self):
        host = Host()
        host.add_manual("AutoCoffeeTask", lambda self: True)

        def cleanup(target):
            host.cleanup_calls.append(target)
            host.enabled = False
            return SimpleNamespace(returned_home=True, reason="")

        host._queue_leave_page = cleanup
        outcome = QueueRuntime(host).run([
            task_row("AutoCoffeeTask"), builtin_row("roam"),
        ])
        self.assertEqual(host.cleanup_calls, ["AutoCoffeeTask"])
        self.assertEqual(host.builtin_calls, [])
        self.assertTrue(outcome.cancelled)
        self.assertEqual([record["status"] for record in outcome.records], ["stopped", "stopped"])
        self.assertIs(outcome.records[0]["returned_home"], True)
        self.assertEqual(outcome.results[0].status, "stopped")
        self.assertFalse(outcome.results[0].success)
        self.assertEqual(outcome.completed, 0)

    def test_not_started_child_is_blocked_without_cleanup_and_next_builtin_runs(self):
        host = Host()
        host.add_manual("AutoCoffeeTask", lambda self: True)
        host.executor.interaction = SimpleNamespace()  # no on_run hook
        outcome = QueueRuntime(host).run([
            task_row("AutoCoffeeTask"), builtin_row("roam"),
        ])
        self.assertEqual(host.cleanup_calls, [])
        self.assertEqual(host.builtin_calls, [("rewards", ("roam",))])
        self.assertEqual([record["status"] for record in outcome.records], ["blocked", "completed"])
        self.assertEqual([result.status for result in outcome.results], ["blocked", "completed"])
        self.assertEqual(outcome.results[0].outcome, "not_started")
        self.assertIsNone(outcome.results[0].returned_home)

    def test_unavailable_registered_task_is_blocked_in_results_and_next_builtin_runs(self):
        for condition in ("missing", "enabled", "running"):
            with self.subTest(condition=condition):
                host = Host()
                if condition != "missing":
                    original = host.add_manual("AutoCoffeeTask", lambda self: True)
                    if condition == "enabled":
                        original._enabled = True
                    else:
                        original.running = True
                outcome = QueueRuntime(host).run([
                    task_row("AutoCoffeeTask"), builtin_row("roam"),
                ])
                self.assertEqual(host.cleanup_calls, [])
                self.assertEqual(host.builtin_calls, [("rewards", ("roam",))])
                self.assertEqual([record["status"] for record in outcome.records],
                                 ["blocked", "completed"])
                self.assertEqual(len(outcome.results), 2)
                blocked = outcome.results[0]
                self.assertEqual(blocked.module, "task:AutoCoffeeTask")
                self.assertEqual(blocked.status, "blocked")
                self.assertFalse(blocked.success)
                self.assertEqual(blocked.outcome, "not_started")
                self.assertIsNone(blocked.returned_home)
                self.assertFalse(blocked.claim_confirmed)
                self.assertIn("AutoCoffeeTask", blocked.report)
                self.assertIn("AutoCoffeeTask",
                              blocked.reasons["task:AutoCoffeeTask"])
                self.assertEqual(outcome.results[1].status, "completed")
                self.assertEqual(outcome.completed, 1)
                self.assertFalse(outcome.cleanup_failed)

    def test_missing_or_truthy_non_bool_cleanup_never_confirms_a_safe_page(self):
        for recovery in (None, SimpleNamespace(returned_home=1, reason="")):
            with self.subTest(recovery=recovery):
                host = Host()
                host.add_manual("AutoCoffeeTask", lambda self: True)
                host.recovery = recovery
                outcome = QueueRuntime(host).run([
                    task_row("AutoCoffeeTask"), builtin_row("roam"),
                ])
                self.assertEqual(outcome.records[0]["status"], "failed")
                self.assertIs(outcome.records[0]["returned_home"], False)
                self.assertTrue(outcome.cleanup_failed)
                self.assertEqual(outcome.records[1]["status"], "blocked")
                self.assertEqual(host.builtin_calls, [])

    def test_builtin_success_with_unconfirmed_home_is_not_counted_completed(self):
        host = Host()
        host._run_plan_group = Mock(return_value=ModuleResult(
            module="daily_rewards", status="completed", success=True,
            returned_home=False, steps={"roam": "completed"}, report="claimed",
        ))
        outcome = QueueRuntime(host).run([builtin_row("roam")])
        self.assertEqual(outcome.records[0]["status"], "failed")
        self.assertIs(outcome.records[0]["returned_home"], False)
        self.assertEqual(outcome.results[0].outcome, "return_unconfirmed")
        self.assertFalse(outcome.results[0].success)
        self.assertEqual(outcome.completed, 0)

    def test_read_only_still_runs_enabled_estate_and_skips_tasks_without_cleanup(self):
        host = Host()
        host.config = {"Read Only (No Claim)": True}
        def must_not_run(self):
            raise AssertionError("child must not run in read-only mode")

        host.add_manual("AutoCoffeeTask", must_not_run)
        outcome = QueueRuntime(host).run([
            builtin_row("estate"), task_row("AutoCoffeeTask"), builtin_row("roam"),
        ])
        self.assertEqual(host.builtin_calls, [("estate", ("estate",))])
        self.assertEqual(host.cleanup_calls, [])
        self.assertEqual([record["status"] for record in outcome.records],
                         ["completed", "skipped", "skipped"])
        self.assertTrue(any("Read Only (No Claim)" in notice for notice in outcome.notices))

    def test_not_applicable_builtin_is_skipped_and_does_not_claim_completion(self):
        host = Host()
        unavailable = ModuleResult(
            module="auto_training", status="not_applicable", success=False,
            returned_home=False, outcome="not_applicable",
            report="No training dungeon selected.", reasons={"training": "No dungeon."},
        )
        host._run_plan_group = Mock(side_effect=[
            unavailable, good("daily_rewards", ["roam"]),
        ])
        outcome = QueueRuntime(host).run([builtin_row("training"), builtin_row("roam")])
        self.assertEqual(outcome.records[0]["status"], "skipped")
        self.assertEqual(outcome.records[0]["reason"], "No dungeon.")
        self.assertEqual(len(outcome.results), 1)
        self.assertEqual(outcome.results[0].status, "completed")
        self.assertEqual(outcome.completed, 1)
        self.assertEqual(outcome.total, 1)
        self.assertIn("No training dungeon selected.", outcome.notices)


class TestTaskQueueIntegration(unittest.TestCase):
    def make_task(self, rows):
        import tempfile
        from pathlib import Path
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = AutoDailyTask(Mock(), None)
        task._enabled = True
        task.config = dict(task.default_config)
        task.config.update({
            QUEUE_VERSION_KEY: QUEUE_VERSION, QUEUE_KEY: rows,
            "Read Only (No Claim)": False,
        })
        task.log_info = Mock()
        task.log_warning = Mock()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        task._reports_dir = lambda: self.temp / "reports" / "daily"
        return task

    def saved_report(self, task):
        import json
        files = list(task._reports_dir().glob("*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text(encoding="utf-8"))

    def test_gift_row_is_authoritative_without_mutating_legacy_switches(self):
        task = self.make_task([{"key": "builtin:gifts", "kind": "builtin",
                                "target": "gifts", "enabled": True}])
        before = dict(task.config)
        seen = {}
        made = Mock()

        def run(config):
            seen["read_only"] = config["Read Only (No Claim)"]
            seen["enabled"] = config["Enable Partner Gifts"]
            seen["is_task_config"] = config is task.config
            seen["config_at_call"] = dict(task.config)
            return ModuleResult(
                module="partner_gifts", status="completed", success=True,
                returned_home=True, claim_confirmed=True, outcome="completed",
                report="Partner gifts verified.", steps={"gifts": "completed"},
            )

        made.run.side_effect = run
        with patch("src.daily_gifts.GiftRunner", return_value=made), \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"), \
                patch("src.tasks.AutoDailyTask.close_game_after_daily", return_value=None):
            self.assertTrue(task.run())
        self.assertNotEqual(seen["config_at_call"], before)  # run's normal legacy migration
        config_at_call = seen.pop("config_at_call")
        self.assertEqual(seen, {"read_only": False, "enabled": True, "is_task_config": False})
        self.assertEqual(task.config, config_at_call)
        report = self.saved_report(task)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["queue"][0]["status"], "completed")
        self.assertIs(report["queue"][0]["returned_home"], True)
        self.assertIn("Partner gifts verified.", report["message"])

    def test_invalid_queue_is_failed_closed_with_recorded_reason_and_no_runner_call(self):
        task = self.make_task([{"key": "builtin:roam", "kind": "builtin",
                                "target": "roam", "enabled": "yes"}])
        with patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            self.assertFalse(task.run())
        report = self.saved_report(task)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["modules"], [])
        self.assertEqual(report["queue"], [])
        self.assertIn("Daily Task Queue could not be loaded", report["message"])
        self.assertIn("queue_error", report)

    def test_config_overrides_is_a_read_only_mapping_view(self):
        base = {"a": 1, "b": True}
        overlay = ConfigOverrides(base, {"b": False, "c": 3})
        self.assertEqual(overlay["a"], 1)
        self.assertIs(overlay["b"], False)
        self.assertEqual(overlay.get("c"), 3)
        self.assertEqual(set(overlay), {"a", "b", "c"})
        self.assertEqual(len(overlay), 3)
        self.assertEqual(base, {"a": 1, "b": True})

    def test_cleanup_routes_coffee_through_its_verified_exit_and_others_through_shared_navigation(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = AutoDailyTask(Mock(), None)
        coffee = object()
        shared = object()
        with patch("src.coffee.navigation.leave_workshop", return_value=coffee) as leave:
            self.assertIs(task._queue_leave_page("AutoCoffeeTask"), coffee)
        leave.assert_called_once_with(task)
        with patch("src.daily_navigation.return_home", return_value=shared) as home:
            self.assertIs(task._queue_leave_page("AutoEstateTask"), shared)
        home.assert_called_once_with(task=task)


if __name__ == "__main__":
    unittest.main()
