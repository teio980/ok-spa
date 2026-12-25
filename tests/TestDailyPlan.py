"""Tests for the per-step daily plan, its persistence migration and UI tasks."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import Mock, patch

from src.daily_plan import (
    DAILY_GROUPS, DAILY_STEPS, DEFAULT_PLAN_ORDER, GROUP_BY_ID, LEGACY_MASTER_KEY, ORDER_KEY,
    STEP_BY_ID, STEP_CONFIG_KEYS, VERSION_KEY, PLAN_VERSION, DailyStep, enabled_steps,
    execution_groups, migrate_plan, normalize_order, place_step, shift_step,
    step_text, validate_order,
)
from src.daily_rewards import DailyRewardsRunner, RewardsError, RewardsReport


ROOT = Path(__file__).resolve().parents[1]


class TestDailyPlanModel(unittest.TestCase):
    def test_step_and_group_metadata_cover_every_step_once(self):
        self.assertEqual(len(DAILY_STEPS), len({step.id for step in DAILY_STEPS}))
        self.assertEqual({step.id for step in DAILY_STEPS}, set(STEP_BY_ID))
        self.assertEqual({step.group for step in DAILY_STEPS}, set(GROUP_BY_ID))
        self.assertEqual(len(DAILY_GROUPS), len(GROUP_BY_ID))
        for step in DAILY_STEPS:
            self.assertEqual(
                step_text(step.id),
                (step.title_zh, step.help_zh, step.title_en, step.help_en),
            )
            self.assertTrue(all((step.title_zh, step.help_zh, step.title_en, step.help_en)))
            self.assertIn(step.group, GROUP_BY_ID)

    def test_training_defaults_have_one_runtime_source(self):
        from src import training_options
        from src.daily_tasks_page import _default_display_config
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = AutoDailyTask(Mock(), None)
        task._enabled = True  # executor enables a task before run()
        display = _default_display_config()
        for key, value in training_options.TRAINING_DEFAULTS.items():
            self.assertEqual(task.default_config[key], value)
            self.assertEqual(display[key], value)
        self.assertEqual(
            tuple(task.config_type["Training Mode"]["options"]),
            training_options.TRAINING_MODES,
        )
        self.assertEqual(
            tuple(task.config_type["Training Claim Multiplier"]["options"]),
            training_options.TRAINING_CLAIM_MULTIPLIERS,
        )

    def test_order_must_list_every_known_step_exactly_once(self):
        self.assertIsNone(validate_order(list(DEFAULT_PLAN_ORDER)))
        self.assertIsNotNone(validate_order("roam,pass,plan"))
        self.assertIsNotNone(validate_order(["roam", "roam", "pass"]))
        self.assertIsNotNone(validate_order(["roam", "coffee"]))
        self.assertIsNotNone(validate_order(["roam", "pass", 3]))
        self.assertIsNotNone(validate_order(["roam"]))
        self.assertIn("missing", validate_order(["roam"]))
        self.assertIn("unknown", validate_order([*DEFAULT_PLAN_ORDER[:-1], "coffee"]))
        self.assertIn("duplicate", validate_order([*DEFAULT_PLAN_ORDER[:-1], "roam"]))

    def test_invalid_saved_order_normalizes_to_default_instead_of_dropping_steps(self):
        self.assertEqual(normalize_order(["bad"]), list(DEFAULT_PLAN_ORDER))
        self.assertEqual(normalize_order(None), list(DEFAULT_PLAN_ORDER))
        saved = ["training", "mail", "roam", "estate", "signin", "pass", "plan"]
        self.assertEqual(normalize_order(saved), [
            "training", "mail", "roam", "estate", "activity", "pass", "plan",
            "gifts", "coffee_idle",
        ])

    def test_migration_runs_once_and_legacy_off_does_not_reactivate_claims(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        legacy = dict(AutoDailyTask(Mock(), None).default_config)
        for key in ("Claim Sign-in Rewards", "Claim Mail Rewards"):
            legacy[key] = True
        legacy[LEGACY_MASTER_KEY] = False
        self.assertTrue(migrate_plan(legacy))
        self.assertEqual(legacy[VERSION_KEY], PLAN_VERSION)
        self.assertTrue(legacy[LEGACY_MASTER_KEY])
        self.assertEqual(enabled_steps(legacy), [DAILY_STEPS[0]])
        for key in STEP_CONFIG_KEYS[1:]:
            self.assertFalse(legacy[key])
        # A later manual edit of the hidden legacy key cannot override switches.
        legacy[LEGACY_MASTER_KEY] = True
        self.assertFalse(migrate_plan(legacy))
        self.assertEqual(enabled_steps(legacy), [DAILY_STEPS[0]])
        legacy["Claim Mail Rewards"] = True
        self.assertEqual([step.id for step in enabled_steps(legacy)], ["estate", "mail"])

    def test_migration_preserves_individual_switches_when_legacy_master_was_on(self):
        defaults = {step.config_key: step.default_enabled for step in DAILY_STEPS}
        defaults.update({ORDER_KEY: list(DEFAULT_PLAN_ORDER), VERSION_KEY: 0,
                         LEGACY_MASTER_KEY: True})
        defaults["Claim Mail Rewards"] = True
        defaults["Claim Pass Rewards"] = False
        self.assertTrue(migrate_plan(defaults))
        self.assertEqual(
            [step.id for step in enabled_steps(defaults)],
            ["estate", "roam", "plan", "mail"],
        )
        self.assertFalse(migrate_plan(defaults))

    def test_upgrade_inserts_training_into_saved_six_step_order(self):
        old_order = ["mail", "roam", "estate", "signin", "pass", "plan"]
        config = {ORDER_KEY: list(old_order), VERSION_KEY: 1,
                  "Run Auto Training": True}
        self.assertTrue(migrate_plan(config))
        self.assertEqual(config[ORDER_KEY], [
            "training", "mail", "roam", "estate", "activity", "pass", "plan",
            "gifts", "coffee_idle",
        ])
        self.assertEqual(config[VERSION_KEY], PLAN_VERSION)
        self.assertFalse(migrate_plan(config))

    def test_new_default_runs_opt_in_training_before_existing_steps(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        config = dict(AutoDailyTask(Mock(), None).default_config)
        self.assertFalse(config["Run Auto Training"])
        self.assertEqual(config[ORDER_KEY], list(DEFAULT_PLAN_ORDER))
        self.assertEqual([step.id for step in enabled_steps(config)],
                         ["estate", "roam", "pass", "plan"])

    def test_enabled_steps_follow_saved_order_and_each_own_switch(self):
        config = {step.config_key: step.default_enabled for step in DAILY_STEPS}
        order = ["mail", "plan", "training", "activity", "estate", "pass", "roam",
                 "gifts", "coffee_idle"]
        config.update({ORDER_KEY: order, VERSION_KEY: 1, LEGACY_MASTER_KEY: True})
        self.assertEqual([s.id for s in enabled_steps(config)], ["plan", "estate", "pass", "roam"])
        config["Claim Pass Rewards"] = False
        config["Claim Mail Rewards"] = True
        config["Claim Activity Rewards"] = True
        config["Run Auto Training"] = True
        self.assertEqual([s.id for s in enabled_steps(config)],
                         ["mail", "plan", "training", "activity", "estate", "roam"])
        # The legacy master is migration-only; it cannot override visible switches.
        config[LEGACY_MASTER_KEY] = False
        self.assertEqual(
            [s.id for s in enabled_steps(config)],
            ["mail", "plan", "training", "activity", "estate", "roam"],
        )

    def test_execution_groups_coalesce_adjacent_steps_without_reordering(self):
        by_id = {step.id: step for step in DAILY_STEPS}
        steps = [by_id[x] for x in ("roam", "pass", "mail", "plan", "activity", "estate")]
        self.assertEqual(execution_groups(steps), [
            ("rewards", ("roam", "pass")), ("extras", ("mail",)),
            ("rewards", ("plan",)), ("extras", ("activity",)), ("estate", ("estate",)),
        ])
        self.assertEqual(execution_groups([]), [])

    def test_shift_and_drop_helpers_preserve_all_steps_and_handle_edges(self):
        original = list(DEFAULT_PLAN_ORDER)
        self.assertEqual(shift_step(original, "training", -1), original)
        self.assertEqual(shift_step(original, "gifts", 1),
                         ["training", "estate", "roam", "gifts", "pass", "plan",
                          "activity", "mail", "coffee_idle"])
        self.assertEqual(shift_step(original, "unknown", 1), original)
        self.assertEqual(shift_step(original, "plan", 1)[4:7], ["pass", "activity", "plan"])
        self.assertEqual(shift_step(original, "plan", -1)[4:7], ["plan", "pass", "activity"])
        # Drop before/after accounts for removing the source first, both ways.
        self.assertEqual(place_step(original, "mail", "estate", True),
                         ["training", "mail", "estate", "gifts", "roam", "pass", "plan",
                          "activity", "coffee_idle"])
        self.assertEqual(place_step(original, "estate", "mail", False),
                         ["training", "gifts", "roam", "pass", "plan", "activity", "mail",
                          "estate", "coffee_idle"])
        self.assertEqual(place_step(original, "mail", "roam", False)[:5],
                         ["training", "estate", "gifts", "roam", "mail"])
        self.assertEqual(place_step(original, "roam", "roam", True), original)
        self.assertEqual(place_step(original, "unknown", "mail", True), original)


class TestOrderedRunners(unittest.TestCase):
    def test_rewards_runner_executes_requested_order_and_can_report_only_this_pass(self):
        calls = []
        runner = DailyRewardsRunner(Mock(), reader=Mock(), sections=["plan", "roam"],
                                    report_unselected=False)
        for name in ("plan", "roam"):
            def perform(name=name):
                calls.append(name)
                runner.report.sections[name] = "completed"
            setattr(runner, f"_{name}", perform)
        runner._home = lambda: True
        report = runner.run()
        self.assertEqual(calls, ["plan", "roam"])
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.sections, {"plan": "completed", "roam": "completed"})

    def test_runner_continues_with_later_sections_after_a_failure(self):
        calls = []
        homes = []
        runner = DailyRewardsRunner(Mock(), reader=Mock(), sections=["plan", "roam"],
                                    report_unselected=False)
        def fail_plan():
            calls.append("plan")
            runner.report.sections["plan"] = "nothing_ready"
            raise RewardsError("expected page absent")
        def claim_roam():
            calls.append("roam")
            runner.report.sections["roam"] = "claimed"
        runner._plan = fail_plan
        runner._roam = claim_roam
        runner._home = lambda: homes.append(True) or True
        report = runner.run()
        self.assertEqual(calls, ["plan", "roam"])
        self.assertGreaterEqual(len(homes), 1)
        self.assertEqual(report.outcome, "partial")
        self.assertEqual(report.sections, {"plan": "failed", "roam": "claimed"})
        self.assertIn("plan: expected page absent", report.reason)

    def test_failed_section_with_no_success_is_failed_and_all_sections_are_attempted(self):
        calls = []
        runner = DailyRewardsRunner(Mock(), reader=Mock(), sections=["plan", "roam"],
                                    report_unselected=False)
        def fail(name):
            def perform():
                calls.append(name)
                raise RewardsError(f"{name} page absent")
            return perform
        runner._plan = fail("plan")
        runner._roam = fail("roam")
        runner._home = lambda: True
        report = runner.run()
        self.assertEqual(calls, ["plan", "roam"])
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(report.sections, {"plan": "failed", "roam": "failed"})
        self.assertIn("plan: plan page absent; roam: roam page absent", report.reason)

    def test_unconfirmed_claim_is_reported_and_later_sections_still_run(self):
        calls = []
        runner = DailyRewardsRunner(Mock(), reader=Mock(), sections=["plan", "roam"],
                                    report_unselected=False)
        def fail_plan():
            calls.append("plan")
            runner._active_claim = {"section": "plan", "label": "stage reward"}
            raise RewardsError("The stage reward claim was not confirmed; not clicking again.",
                               code="plan_receipt")
        def claim_roam():
            calls.append("roam")
            runner.report.sections["roam"] = "claimed"
        runner._plan = fail_plan
        runner._roam = claim_roam
        runner._home = lambda: True
        report = runner.run()
        self.assertEqual(calls, ["plan", "roam"])
        self.assertIsNone(runner._active_claim)
        self.assertFalse(report.claim_confirmed)
        self.assertEqual(report.outcome, "partial")
        self.assertEqual(report.sections, {"plan": "failed", "roam": "claimed"})
        self.assertIn("plan: The stage reward claim was not confirmed", report.reason)

    def test_stopped_task_marks_the_section_stopped_and_skips_the_rest(self):
        calls = []
        runner = DailyRewardsRunner(Mock(), reader=Mock(), sections=["plan", "roam"],
                                    report_unselected=False)
        def stop_plan():
            calls.append("plan")
            raise RewardsError("The task was stopped; no further input was sent.", code="stopped")
        runner._plan = stop_plan
        runner._roam = lambda: calls.append("roam")
        runner._home = lambda: True
        report = runner.run()
        self.assertEqual(calls, ["plan"])
        self.assertEqual(report.outcome, "stopped")
        self.assertEqual(report.sections, {"plan": "stopped"})

    def test_switches_off_are_reported_as_disabled_without_input(self):
        session = Mock()
        calls = []
        runner = DailyRewardsRunner(session, reader=Mock(), sections=["plan"])
        def claim_plan():
            calls.append("plan")
            runner.report.sections["plan"] = "nothing_ready"
        runner._plan = claim_plan
        runner._home = lambda: True
        report = runner.run()
        self.assertEqual(calls, ["plan"])
        self.assertEqual(report.outcome, "completed")
        self.assertEqual(report.sections, {"plan": "nothing_ready", "roam": "disabled", "pass": "disabled"})
        session.click.assert_not_called()


class TestAutoDailyPlanIntegration(unittest.TestCase):
    def make_task(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = AutoDailyTask(Mock(), None)
        task._enabled = True  # executor enables a task before run()
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.sleep = Mock()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        task._reports_dir = lambda: self.temp / "reports" / "daily"
        return task

    def saved_report(self, task):
        files = list(task._reports_dir().glob("*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text(encoding="utf-8"))

    @staticmethod
    def fake_estate(task, sink):
        from src.estate import EstateRun

        run = EstateRun(0)
        run.outcome, run.home, run.confirmed, run.notes = "verified", True, True, []
        sink.append("estate")
        task._report(run)
        return True

    def test_task_uses_each_switch_and_requested_order_even_when_kinds_interleave(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = self.make_task()
        order = ["plan", "estate", "signin", "roam", "mail", "pass"]
        task.config.update({
            ORDER_KEY: order, VERSION_KEY: 1, "Read Only (No Claim)": False,
            "Claim Mail Rewards": True, "Claim Sign-in Rewards": True,
            "Run Auto Training": True,
        })
        from src.training import TrainingReport
        task._run_training = Mock(return_value=(TrainingReport(
            outcome="not_applicable", mode="until_empty",
            reason="No training session is available in this daily-only test."), None))
        calls = []

        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task, calls)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            # The task module imported both runner classes by name at import time.
            def make_rewards(*args, **kwargs):
                def execute():
                    calls.append(("rewards", list(kwargs["sections"])))
                    self.assertFalse(kwargs["report_unselected"])
                    return RewardsReport(outcome="completed", returned_home=True,
                                         claim_confirmed=True,
                                         sections={s: "claimed" for s in kwargs["sections"]})
                made = Mock()
                made.run.side_effect = execute
                return made
            def make_extras(*args, **kwargs):
                def execute():
                    calls.append(("extras", list(kwargs["sections"])))
                    self.assertFalse(kwargs["report_unselected"])
                    return RewardsReport(outcome="completed", returned_home=True,
                                         claim_confirmed=True,
                                         sections={s: "claimed" for s in kwargs["sections"]})
                made = Mock()
                made.run.side_effect = execute
                return made
            rewards.side_effect = make_rewards
            extras.side_effect = make_extras
            self.assertTrue(task.run())
        self.assertEqual(calls, [
            ("rewards", ["plan"]), "estate", ("extras", ["activity"]),
            ("rewards", ["roam"]), ("extras", ["mail"]), ("rewards", ["pass"]),
        ])
        report = self.saved_report(task)
        self.assertEqual(report["status"], "completed")
        self.assertEqual([item["module"] for item in report["modules"]],
                         ["daily_rewards", "city_estate", "daily_extras", "daily_rewards",
                          "daily_extras", "daily_rewards"])
        self.assertEqual(report["modules"][0]["outcome"], "plan=claimed")
        self.assertIn("Disabled daily steps: gifts, coffee_idle.", report["message"])
        task._run_training.assert_called_once_with()

    def test_disabled_step_is_skipped_without_calling_its_runner(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = self.make_task()
        task.config.update({VERSION_KEY: 1, "Read Only (No Claim)": False,
                            "Claim Pass Rewards": False, "Claim Roam Rewards": False})
        calls = []
        report = RewardsReport(outcome="completed", returned_home=True,
                               claim_confirmed=True, sections={"plan": "claimed"})
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task, calls)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            rewards.return_value.run.side_effect = lambda: (calls.append(
                ("rewards", list(rewards.call_args.kwargs["sections"])))) or report
            self.assertTrue(task.run())
        self.assertEqual(calls, ["estate", ("rewards", ["plan"])])
        saved = self.saved_report(task)
        self.assertIn("Disabled daily steps: roam, pass, activity, mail, training, gifts, coffee_idle.",
                      saved["message"])

    def test_failed_group_does_not_stop_later_groups_and_message_lists_each_step(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = self.make_task()
        task.config.update({ORDER_KEY: ["mail", "pass", "signin", "estate", "roam", "plan", "training"],
                            VERSION_KEY: 1, "Read Only (No Claim)": False,
                            "Claim Mail Rewards": True, "Claim Sign-in Rewards": True})
        calls = []
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task, calls)) as estate, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras, \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            def make_extras(*args, **kwargs):
                sections = list(kwargs["sections"])
                def execute():
                    calls.append(("extras", sections))
                    return RewardsReport(outcome="failed", returned_home=True,
                                         claim_confirmed=False,
                                         sections={name: "failed" for name in sections})
                made = Mock()
                made.run.side_effect = execute
                return made
            extras.side_effect = make_extras
            def make_rewards(*args, **kwargs):
                sections = list(kwargs["sections"])
                def execute():
                    calls.append(("rewards", sections))
                    states = {
                        name: ("claimed" if name == "plan" else "failed")
                        for name in sections
                    }
                    claimed = any(value == "claimed" for value in states.values())
                    return RewardsReport(
                        outcome="completed" if claimed and all(
                            value == "claimed" for value in states.values()) else "failed",
                        returned_home=True, claim_confirmed=claimed, sections=states,
                    )
                made = Mock()
                made.run.side_effect = execute
                return made
            rewards.side_effect = make_rewards
            self.assertFalse(task.run())
        self.assertEqual(calls, [
            ("extras", ["mail"]), ("rewards", ["pass"]), ("extras", ["activity"]),
            "estate", ("rewards", ["roam"]), ("rewards", ["plan"]),
        ])
        extras.assert_called()
        rewards.assert_called()
        estate.assert_called_once()
        saved = self.saved_report(task)
        self.assertEqual(saved["status"], "failed")
        self.assertFalse(saved["success"])
        self.assertEqual(len(saved["modules"]), 6)
        self.assertEqual([item["module"] for item in saved["modules"]],
                         ["daily_extras", "daily_rewards", "daily_extras",
                          "city_estate", "daily_rewards", "daily_rewards"])
        self.assertIn(
            "Step results: Mail claim-all=failed; Detective Pass rewards=failed; "
            "Activity page claims=failed; City Estate income=completed; Roam rewards=failed; "
            "Stage Plan rewards=completed; Auto Training=skipped; Partner gifts=skipped; "
            "Clean up Coffee with idle itinerary=skipped.",
            saved["message"],
        )
        self.assertNotIn("Skipped remaining daily steps", saved["message"])
        # Each step's final state is published to the daily plan page as well.
        published = {
            args[0][0]: args[0][1]
            for args in task.info_set.call_args_list
            if isinstance(args[0][0], str) and args[0][0].startswith("Daily Plan State: ")
        }
        self.assertEqual(published["Daily Plan State: mail"], "failed")
        self.assertEqual(published["Daily Plan State: activity"], "failed")
        self.assertEqual(published["Daily Plan State: estate"], "completed")
        self.assertEqual(published["Daily Plan State: plan"], "completed")
        self.assertEqual(published["Daily Plan State: training"], "off")

    def test_read_only_runs_only_enabled_estate_and_names_skipped_steps(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = self.make_task()
        task.config.update({ORDER_KEY: ["mail", "pass", "estate", "signin", "roam", "plan", "training"],
                            VERSION_KEY: 1, "Claim Mail Rewards": True,
                            "Claim Sign-in Rewards": True, "Claim Roam Rewards": False,
                            "Claim Pass Rewards": False, "Claim Stage Plan Rewards": False})
        calls = []
        with patch.object(AutoDailyTask.__mro__[1], "run",
                          side_effect=lambda: self.fake_estate(task, calls)), \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            self.assertTrue(task.run())
        self.assertEqual(calls, ["estate"])
        rewards.assert_not_called()
        extras.assert_not_called()
        saved = self.saved_report(task)
        self.assertEqual(len(saved["modules"]), 1)
        self.assertIn("Read Only (No Claim) is on. Skipped steps: mail, activity.",
                      saved["message"])

    def test_all_steps_off_is_a_failed_noop_with_a_clear_reason(self):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = self.make_task()
        task.config.update({VERSION_KEY: 1, "Read Only (No Claim)": False,
                            "Run City Estate Income": False,
                            **{key: False for key in STEP_CONFIG_KEYS if key != "Run City Estate Income"}})
        with patch.object(AutoDailyTask.__mro__[1], "run") as estate, \
                patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as rewards, \
                patch("src.tasks.AutoDailyTask.DailyExtrasRunner") as extras, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"):
            self.assertFalse(task.run())
        estate.assert_not_called()
        rewards.assert_not_called()
        extras.assert_not_called()
        saved = self.saved_report(task)
        self.assertEqual(saved["status"], "failed")
        self.assertEqual(saved["modules"], [])
        self.assertIn("All daily steps are disabled in the daily plan.", saved["message"])


class TestDailyPlanPanel(unittest.TestCase):
    def _run_script(self, script):
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run([sys.executable, "-c", textwrap.dedent(script)],
                                cwd=ROOT, env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=90)
        self.assertEqual(result.returncode, 0, msg=result.stdout + "\n" + result.stderr)
        return result.stdout

    def test_plan_control_supports_switches_arrows_drag_and_keyboard(self):
        script = r'''
            from PySide6.QtWidgets import QApplication
            from ok.ui.qt.common.config import Language, cfg

            app = QApplication.instance() or QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            from src.daily_plan import DAILY_STEPS, DEFAULT_PLAN_ORDER, ORDER_KEY, VERSION_KEY
            from src.daily_plan_panel import DailyPlanPanel
            config = {step.config_key: step.default_enabled for step in DAILY_STEPS}
            config.update({ORDER_KEY: [step.id for step in DAILY_STEPS], VERSION_KEY: 1})
            panel = DailyPlanPanel(config)
            panel.resize(860, 680)
            panel.show()
            app.processEvents()
            assert [r.step.id for r in panel.rows.values()] == ['estate','roam','pass','plan','activity','mail','training','gifts','coffee_idle']
            assert panel.rows['mail'].switch.isChecked() is False
            assert panel.count_label.text() == '已启用 4 / 9'

            panel.rows['mail'].switch.click()
            app.processEvents()
            assert config['Claim Mail Rewards'] is True
            assert panel.count_label.text() == '已启用 5 / 9'
            assert panel.rows['mail'].switch.accessibleName().endswith('切换此步骤。')
            assert all(row.switch.toolTip() == '' for row in panel.rows.values())

            # The six-dot grip moves rows inline, with no native drag pixmap.
            from PySide6.QtCore import QPoint, Qt
            original = ['estate','roam','pass','plan','activity','mail','training','gifts','coffee_idle']
            handle = panel.rows['activity'].handle
            press = handle.mapToGlobal(QPoint(handle.width() // 2, handle.height() // 2))
            assert panel.start_drag('activity', press)
            assert panel._drag_proxy is not None
            assert panel.rows['activity'].graphicsEffect() is not None
            target_y = (panel.rows['plan'].y() + 12
                        - panel.rows['activity'].height() // 2 + panel._drag_offset)
            panel.move_drag('activity', panel.mapToGlobal(QPoint(20, target_y)))
            assert [panel._ordered_rows()[i].step.id for i in range(6)] == [
                'estate','roam','pass','activity','plan','mail']
            panel.finish_drag(commit=True)
            assert config[ORDER_KEY] == ['estate','roam','pass','activity','plan','mail','training','gifts','coffee_idle']
            assert panel._drag_proxy is None and panel.rows['activity'].graphicsEffect() is None

            # Cancelling a drag restores the previous order without saving.
            config[ORDER_KEY] = list(original)
            panel.reload()
            mail_handle = panel.rows['mail'].handle
            mail_press = mail_handle.mapToGlobal(QPoint(12, 15))
            assert panel.start_drag('mail', mail_press)
            panel.move_drag('mail', panel.mapToGlobal(QPoint(20, 2)))
            assert panel._ordered_rows()[0].step.id == 'mail'
            panel.finish_drag(commit=False)
            assert panel.order() == original
            assert [panel._rows_layout.itemAt(i).widget().step.id for i in range(9)] == original

            # Keyboard reordering works on the focused grip, in both directions.
            from PySide6.QtCore import QEvent
            from PySide6.QtGui import QKeyEvent
            panel.rows['estate'].handle.setFocus()
            app.processEvents()
            for key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                key_event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
                QApplication.sendEvent(panel.rows['estate'].handle, key_event)
                app.processEvents()
                if key == Qt.Key.Key_Down:
                    assert panel.order()[:2] == ['roam','estate']
                else:
                    assert panel.order()[:2] == ['estate','roam']
            assert panel.rows['estate'].handle.toolTip() == ''
            assert panel.rows['estate'].handle.accessibleName().startswith('拖动排序：')

            # Every row paints and stays within the control without overflowing.
            assert panel.width() >= 560
            for row in panel.rows.values():
                assert row.switch.isVisible() and row.handle.isVisible()
                assert row.switch.width() <= 50 and row.handle.width() == 24
                assert row.switch.geometry().right() <= row.width()
                assert row.handle.geometry().left() >= 0
                assert row.height() >= 50
                assert not hasattr(row, 'up_button') and not hasattr(row, 'badge')
                assert not row.grab().isNull()
            assert not hasattr(panel.rows['estate'], 'state_label')
            assert not hasattr(panel.rows['estate'], 'update_run_state')
            print('DAILY_PLAN_UI_OK')
            '''
        out = self._run_script(script)
        self.assertIn("DAILY_PLAN_UI_OK", out)

    def test_task_settings_keep_task_controls_without_plan_or_legacy_master(self):
        script = r'''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication
            from ok import og
            from ok.ui.qt.common.config import Language, cfg

            app = QApplication.instance() or QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            import src.ui_polish as polish
            polish.install_ui_polish()
            og.executor = SimpleNamespace(
                waiting_for_task=lambda task: None,
                global_config=SimpleNamespace(get_all_visible_configs=lambda: []),
            )
            from ok.ui.qt.tasks import tasks_page
            from src.daily_plan import LEGACY_MASTER_KEY, ORDER_KEY, VERSION_KEY
            from src.tasks.AutoDailyTask import AutoDailyTask

            class Config(dict):
                def __init__(self, defaults):
                    super().__init__(defaults)
                    self.defaults = dict(defaults)
                def has_user_config(self):
                    return True
                def get_default(self, key):
                    return self.defaults[key]
                def reset_to_default(self):
                    self.clear()
                    self.update(self.defaults)

            task = AutoDailyTask(Mock(), None)
            task._enabled = True  # executor enables a task before run()
            task.config = Config(task.default_config)
            original_values = {
                'Claim Daily Rewards': True,
                'Claim Roam Rewards': True,
                'Claim Pass Rewards': True,
                'Claim Stage Plan Rewards': True,
                'Claim Activity Rewards': False,
                'Claim Mail Rewards': False,
            }
            assert {key: task.default_config[key] for key in original_values} == original_values
            plan_keys = {
                LEGACY_MASTER_KEY, 'Run City Estate Income', ORDER_KEY, VERSION_KEY,
            }
            assert plan_keys.issubset(task.config_type)
            # Scheduled tasks can embed training too; those controls belong to
            # the standalone training task and stay out of the manual settings.
            training_keys = set(task.config_type) - plan_keys
            assert 'Run Auto Training' in training_keys
            assert 'Training Dungeon Category' in training_keys
            assert all(task.config_type[key].get('hidden') for key in training_keys)
            assert all(entry.get('hidden') for entry in task.config_type.values())
            assert 'independent switch for every step' in task.description
            legacy_help = task.config_description['Claim Daily Rewards']
            assert 'migration' in legacy_help and 'then ignored' in legacy_help
            for key in original_values:
                if key != 'Claim Daily Rewards':
                    help_text = task.config_description[key]
                    assert 'Claim Daily Rewards to be on' not in help_text
                    if key in {
                        'Claim Roam Rewards', 'Claim Pass Rewards',
                        'Claim Stage Plan Rewards',
                    }:
                        assert 'Read Only (No Claim)' in help_text

            detail = tasks_page.TaskDetail()
            detail.resize(900, 1020)
            detail.show_task(task, False)
            detail.show()
            app.processEvents()
            assert not hasattr(detail, 'daily_plan_panel')
            assert not detail.form.is_empty
            assert detail.tabs.current_key() == 'settings'
            keys = set(detail.form.config_widget_by_key)
            visible_controls = set(original_values) - {LEGACY_MASTER_KEY}
            assert visible_controls.issubset(keys)
            assert {
                'Read Only (No Claim)', 'Accept One Extra Column', 'OCR Threshold',
                'Navigation Timeout (s)', 'Step Timeout (s)',
            }.issubset(keys)
            assert not keys.intersection({
                LEGACY_MASTER_KEY, 'Run City Estate Income', ORDER_KEY, VERSION_KEY,
            })
            for key in visible_controls:
                assert detail.form.config_widget_by_key[key].isVisible()
            assert detail.reset_button.isHidden()
            assert not detail.grab().isNull()
            print('CLEAN_TASK_SETTINGS_OK')
            '''
        out = self._run_script(script)
        self.assertIn("CLEAN_TASK_SETTINGS_OK", out)

    def test_panel_follows_english_locale_and_update_value_refreshes_external_edits(self):
        script = r'''
            from PySide6.QtWidgets import QApplication
            from ok.ui.qt.common.config import Language, cfg
            app = QApplication.instance() or QApplication([])
            cfg.language = Language.ENGLISH
            from src.daily_plan_panel import DailyPlanPanel
            from src.daily_plan import ORDER_KEY, VERSION_KEY
            config = {VERSION_KEY: 1, ORDER_KEY: ['estate','roam','pass','plan','signin','mail'],
                      'Run City Estate Income': True, 'Claim Roam Rewards': False,
                      'Claim Pass Rewards': True, 'Claim Stage Plan Rewards': True,
                      'Claim Sign-in Rewards': False, 'Claim Mail Rewards': False}
            panel = DailyPlanPanel(config)
            assert panel.heading.isHidden()
            assert panel.count_label.text() == '3 of 9 on'
            assert panel.rows['estate'].title_label.text() == 'City Estate income'
            assert panel.rows['roam'].switch.accessibleName().startswith('Roam rewards: off')
            config['Claim Roam Rewards'] = True
            config[ORDER_KEY] = ['training','estate','plan','pass','roam','signin','mail']
            changed = []
            panel.value_changed.connect(changed.append)
            panel.update_value()
            assert panel.count_label.text() == '4 of 9 on'
            assert panel.rows['roam'].switch.isChecked()
            assert panel.order()[2:5] == ['plan','pass','roam']
            assert [panel._rows_layout.itemAt(i).widget().step.id for i in range(9)] == panel.order()
            assert changed == []
            assert not panel.grab().isNull()
            print('DAILY_PLAN_EN_OK')
            '''
        self.assertIn("DAILY_PLAN_EN_OK", self._run_script(script))


class TestDailyTasksPage(unittest.TestCase):
    """Page-level contracts for the free-form queue (replaces the old fixed-plan page)."""

    def _run_script(self, script):
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run([sys.executable, "-c", textwrap.dedent(script)],
                                cwd=ROOT, env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=90)
        self.assertEqual(result.returncode, 0, msg=result.stdout + "\n" + result.stderr)
        return result.stdout

    def test_queue_page_renders_every_default_row_and_extra_task_options(self):
        script = r'''
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from ok import og
            from ok.ui.qt.common.config import Language, cfg
            app = QApplication.instance() or QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            from ok.ui.qt.kit.theme import theme, Theme
            theme.set_theme(Theme.LIGHT)
            theme.install(app)
            from src import daily_queue
            from src.daily_plan import DAILY_STEPS, DEFAULT_PLAN_ORDER, ORDER_KEY, VERSION_KEY
            from src.game_close import CLOSE_AFTER_DAILY_KEY
            from src.daily_tasks_page import DailyTasksPage
            daily_queue.TASK_OPTIONS = tuple(
                daily_queue.TaskOption(task_id, title_zh, title_en)
                for task_id, title_zh, title_en in (
                    ("AutoCoffeeTask", "咖啡工坊", "Coffee Workshop"),
                    ("CustomFutureTask", "未来的自定义任务", "A future custom task"),
                )
            )
            class Config(dict):
                def __init__(self, defaults):
                    super().__init__(defaults)
                    self.defaults = dict(defaults)
                def get_default(self, key):
                    return self.defaults[key]
                def reset_to_default(self):
                    self.clear()
                    self.update(self.defaults)
            defaults = {step.config_key: step.default_enabled for step in DAILY_STEPS}
            defaults.update({
                ORDER_KEY: list(DEFAULT_PLAN_ORDER), VERSION_KEY: 1,
                'Read Only (No Claim)': True, CLOSE_AFTER_DAILY_KEY: False,
            })
            task = SimpleNamespace(
                config=Config(defaults), default_config=Config(defaults), info={},
                enabled=False, running=False, paused=False, first_run_alert=None,
            )
            executor = SimpleNamespace(get_task_by_class=lambda cls: task, exclusive_owner=None)
            og.executor = executor
            page = DailyTasksPage()
            page.executor = executor
            page.resize(1100, 1000)
            page.show()
            app.processEvents()
            try:
                assert page.name == 'Daily Tasks'
                assert page.detail_title.text() == '日常任务'
                assert not hasattr(page, '_plan')
                expected = [daily_queue.builtin_row(step_id)['key'] for step_id in DEFAULT_PLAN_ORDER]
                assert list(page._row_widgets) == expected
                assert [row['key'] for row in page._rows] == expected
                assert page.count_label.text() == '已启用 4 / 9'
                assert page.add_button.isEnabled() is False
                assert '选单' in page.add_button.toolTip()
                combo = [
                    (page.add_combo.itemData(i), page.add_combo.itemText(i))
                    for i in range(1, page.add_combo.count())
                ]
                assert combo == [
                    (('task', 'AutoCoffeeTask'), '咖啡工坊'),
                    (('task', 'CustomFutureTask'), '未来的自定义任务'),
                ], combo
                assert all(not page.add_combo.itemText(i).startswith('内置') for i in range(page.add_combo.count()))
                assert page.run_button.isEnabled()
                assert '只读预览只核对城市地产' in page.run_button.toolTip()
                assert not page.stop_button.isEnabled()
                assert page.close_game_checkbox.isEnabled()
                assert not page.close_game_checkbox.isChecked()
                assert not page.grab().isNull()
            finally:
                page.dispose()
        '''
        self._run_script(script)

    def test_queue_page_shows_only_canonical_results_badges_and_hover_reasons(self):
        script = r'''
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from ok import og
            from ok.ui.qt.common.config import Language, cfg
            app = QApplication.instance() or QApplication([])
            cfg.language = Language.CHINESE_SIMPLIFIED
            from ok.ui.qt.kit.theme import theme, Theme
            theme.set_theme(Theme.LIGHT)
            theme.install(app)
            from src import daily_queue
            from src.daily_plan import step_reason_key, step_state_key
            from src.daily_tasks_page import DailyTasksPage, _default_display_config
            defaults = dict(_default_display_config())
            defaults.update({
                'Read Only (No Claim)': True,
                daily_queue.QUEUE_VERSION_KEY: daily_queue.QUEUE_VERSION,
                daily_queue.QUEUE_KEY: [
                    daily_queue.builtin_row('estate', True),
                    daily_queue.builtin_row('mail', True),
                    daily_queue.builtin_row('roam', False),
                    daily_queue.task_row('AutoCoffeeTask', True),
                ],
            })
            task = SimpleNamespace(
                config=dict(defaults), default_config=dict(defaults), info={},
                enabled=False, running=False, paused=False,
            )
            task.info = {
                step_state_key('estate'): 'completed',
                step_reason_key('estate'): '地产收益已核对',
                'estate': 'failed',
                step_state_key('mail'): 'failed',
                step_reason_key('mail'): '未能确认邮件领取',
                step_state_key('task:AutoCoffeeTask'): 'completed',
                step_reason_key('task:AutoCoffeeTask'): '咖啡工序完成，已正常离开报告页',
                'Daily Plan State: missing': 'completed',
            }
            executor = SimpleNamespace(get_task_by_class=lambda cls: task, exclusive_owner=None)
            og.executor = executor
            page = DailyTasksPage()
            page.executor = executor
            page.show()
            app.processEvents()
            try:
                rows = {row['key']: row for row in page._rows}
                assert list(rows) == [
                    'builtin:estate', 'builtin:mail', 'builtin:roam', 'task:AutoCoffeeTask',
                ]
                estate = page._row_widgets['builtin:estate']
                mail = page._row_widgets['builtin:mail']
                roam = page._row_widgets['builtin:roam']
                coffee = page._row_widgets['task:AutoCoffeeTask']
                assert estate.result_label.isVisible()
                assert mail.result_label.isVisible()
                assert coffee.result_label.isVisible()
                assert not roam.result_label.isVisible()
                assert '地产收益已核对' in estate.result_label.toolTip()
                assert '未能确认邮件领取' in mail.result_label.toolTip()
                assert '咖啡工序完成' in coffee.result_label.toolTip()
                assert mail.result_label.text() != estate.result_label.text()
                assert estate.result_label.text() == coffee.result_label.text()
                assert coffee.title_label.text() == '咖啡工坊'
                assert page._row_progress(task.info, rows['builtin:estate']) == ('completed', '地产收益已核对')
                assert page._row_progress(task.info, rows['builtin:roam']) == ('', '')
                assert page._row_progress(task.info, rows['task:AutoCoffeeTask']) == (
                    'completed', '咖啡工序完成，已正常离开报告页')
                # Re-rendering the same result must be a no-op; changed reason updates in place.
                before = estate.result_label.toolTip()
                page._refresh()
                assert estate.result_label.toolTip() == before
                task.info[step_reason_key('estate')] = '第二轮地产核对完成'
                page._refresh()
                assert '第二轮地产核对完成' in estate.result_label.toolTip()
                assert estate.result_label.isVisible()
            finally:
                page.dispose()
        '''
        self._run_script(script)

    def test_queue_page_english_copy_and_live_switch_gating(self):
        script = r'''
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from ok import og
            from ok.ui.qt.common.config import Language, cfg
            app = QApplication.instance() or QApplication([])
            cfg.language = Language.ENGLISH
            from ok.ui.qt.kit.theme import theme, Theme
            theme.set_theme(Theme.LIGHT)
            theme.install(app)
            from src import daily_queue
            from src.daily_plan import DAILY_STEPS
            from src.daily_tasks_page import DailyTasksPage, _default_display_config
            defaults = dict(_default_display_config())
            defaults.update({'Read Only (No Claim)': False})
            task = SimpleNamespace(
                config=dict(defaults), default_config=dict(defaults), info={},
                enabled=False, running=False, paused=False,
            )
            executor = SimpleNamespace(get_task_by_class=lambda cls: task, exclusive_owner=None)
            og.executor = executor
            page = DailyTasksPage()
            page.executor = executor
            try:
                assert page.detail_title.text() == 'Daily Tasks'
                assert page.run_button.text() == 'Start'
                assert 'City Estate' not in page.detail_description.text()
                assert page.count_label.text() == '4 of 9 on'
                combo_texts = [page.add_combo.itemText(i) for i in range(page.add_combo.count())]
                assert combo_texts == ['Choose a step or task to add…', 'Coffee Workshop', 'Auto Training', 'City Estate Income'], combo_texts
                page._row_widgets['builtin:training'].switch.click()
                app.processEvents()
                assert task.config[DAILY_STEPS[0].config_key] is True
                assert not page.run_button.isEnabled()
                assert 'no dungeon is ready' in page.run_button.toolTip()
                page._row_widgets['builtin:training'].switch.click()
                app.processEvents()
                assert page.run_button.isEnabled()
                task.running = True
                page._refresh()
                assert page.run_button.text() == 'Start'
                assert not page.run_button.isEnabled()
                assert page.stop_button.isEnabled()
                assert not page._row_widgets['builtin:estate'].switch.isEnabled()
                assert not page.add_combo.isEnabled()
                task.running = False
                task.paused = True
                page._refresh()
                assert page.run_button.text() == 'Resume'
                assert page.run_button.isEnabled()
            finally:
                page.dispose()
        '''
        self._run_script(script)
