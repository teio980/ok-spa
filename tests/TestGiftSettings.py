"""Partner-gift settings wiring: schema, one-time migration, dialog commits."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import Mock, patch

from ok.ui.qt.common.config import Language, cfg
from ok.util.config import Config

from src import gift_rules as rules
from src.daily_plan_panel import _gift_summary
from src.daily_gift_panel import commit_gift_config
from src.tasks.AutoDailyTask import AutoDailyTask


ROOT = Path(__file__).resolve().parents[1]


def _new_task():
    return AutoDailyTask(Mock(), None)


class _WriteLog(dict):
    """Plain dict with ok-script Config's silent validation-failure behavior."""

    def __init__(self, *args, reject=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.reject = reject
        self.writes = []

    def __setitem__(self, key, value):
        self.writes.append((key, value))
        if key == self.reject:
            return
        super().__setitem__(key, value)


class GiftSettingsSchemaTests(unittest.TestCase):
    def test_defaults_keep_hidden_legacy_inboxes_and_new_fields(self):
        task = _new_task()
        defaults = task.default_config
        self.assertEqual(defaults[rules.LEGACY_PLAN_KEY],
                         {"rows": [], "restock": False, "budget": 0})
        self.assertEqual(defaults[rules.LEGACY_PROGRESS_KEY], {})
        self.assertEqual(defaults[rules.GIFT_RULES_VERSION_KEY], 0)
        self.assertEqual(defaults[rules.GIFT_BACKUP_KEY], {})
        for key, value in rules.default_gift_config().items():
            self.assertEqual(defaults[key], value)
        hidden = [
            *rules.FIELD_KEYS.values(), rules.LEGACY_PLAN_KEY, rules.LEGACY_PROGRESS_KEY,
            rules.GIFT_RULES_VERSION_KEY, rules.GIFT_BACKUP_KEY, rules.LEGACY_SWITCH_KEY,
        ]
        for key in hidden:
            self.assertTrue(task.config_type[key].get("hidden"), key)
            self.assertTrue(task.config_description[key].strip(), key)

    def test_every_gift_field_has_help_and_validates_through_task(self):
        task = _new_task()
        valid = rules.default_gift_config()
        for key in rules.FIELD_KEYS.values():
            self.assertTrue(rules.DESCRIPTIONS[key].strip())
            self.assertIsNone(task.validate_config(key, valid[key]), key)
        self.assertIsNotNone(task.validate_config("Gift Recipients Per Day", 9))
        self.assertIsNotNone(task.validate_config("Gift Recipient Order", "阿芙"))
        self.assertIsNotNone(task.validate_config(rules.LEGACY_PLAN_KEY, []))
        for bad in (True, -1, "1", 1.5):
            self.assertIsNotNone(task.validate_config(rules.GIFT_RULES_VERSION_KEY, bad))
        self.assertIsNone(task.validate_config(rules.GIFT_RULES_VERSION_KEY, 1))
        self.assertIsNone(task.validate_config(rules.LEGACY_SWITCH_KEY, False))


class GiftSettingsMigrationTests(unittest.TestCase):
    def _load(self, task, folder):
        config = Config(task.__class__.__name__, task.default_config, folder=folder,
                        validator=task.validate)
        task.config = config
        return config

    def test_on_create_archives_legacy_once_and_persists_version(self):
        with tempfile.TemporaryDirectory() as folder:
            legacy_plan = {
                "rows": [
                    {"name": "汀思黎", "quality": "blue", "count": 2},
                    {"name": "阿芙", "allow": ["gold"], "count": 3},
                ],
                "restock": True,
                "budget": 30000,
            }
            legacy_progress = {"汀思黎": 2, "阿芙": "running"}
            path = Path(folder) / "AutoDailyTask.json"
            path.write_text(json.dumps({
                rules.LEGACY_SWITCH_KEY: True,
                rules.LEGACY_PLAN_KEY: legacy_plan,
                rules.LEGACY_PROGRESS_KEY: legacy_progress,
            }, ensure_ascii=False), encoding="utf-8")
            task = _new_task()
            config = self._load(task, folder)
            self.assertIs(config[rules.LEGACY_SWITCH_KEY], True)

            task.on_create()

            self.assertEqual(config[rules.GIFT_RULES_VERSION_KEY], rules.GIFT_RULES_VERSION)
            self.assertIs(config[rules.LEGACY_SWITCH_KEY], False)
            self.assertNotIn(rules.LEGACY_PLAN_KEY, config)
            self.assertNotIn(rules.LEGACY_PROGRESS_KEY, config)
            self.assertIs(config[rules.CONFIG_KEY_ENABLED], False)
            for key, value in rules.default_gift_config().items():
                self.assertEqual(config[key], value, key)
            backup = config[rules.GIFT_BACKUP_KEY]
            self.assertIs(backup["archived"], True)
            self.assertIs(backup["read_only"], True)
            self.assertEqual(backup["plan"], legacy_plan)
            self.assertEqual(backup["progress"], legacy_progress)
            self.assertIs(backup["switch"], True)
            self.assertEqual(backup["quality_tokens"], ["blue", "gold"])

            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved[rules.GIFT_RULES_VERSION_KEY], 1)
            self.assertIs(saved[rules.LEGACY_SWITCH_KEY], False)
            self.assertNotIn(rules.LEGACY_PLAN_KEY, saved)
            self.assertNotIn(rules.LEGACY_PROGRESS_KEY, saved)
            self.assertEqual(saved[rules.GIFT_BACKUP_KEY], backup)
            self.assertIs(saved[rules.CONFIG_KEY_ENABLED], False)

            # A second on_create with the marker must not touch the archive or
            # legacy-shaped defaults, and must not even call the rule engine.
            original_backup = deepcopy(backup)
            config[rules.LEGACY_SWITCH_KEY] = True
            config[rules.CONFIG_KEY_ENABLED] = True
            with patch("src.tasks.AutoDailyTask.gift_rules.migrate_gift_config",
                       side_effect=AssertionError("migration reran")) as migrate:
                self.assertFalse(task._migrate_gift_settings())
            self.assertFalse(migrate.called)
            self.assertEqual(config[rules.GIFT_BACKUP_KEY], original_backup)
            self.assertIs(config[rules.LEGACY_SWITCH_KEY], True)
            self.assertIs(config[rules.CONFIG_KEY_ENABLED], True)
            self.assertEqual(config[rules.GIFT_RULES_VERSION_KEY], 1)

            # Reopen: empty inbox defaults may be filled, but the archive,
            # marker, and the user's manual re-enable both survive untouched.
            reopened = _new_task()
            reloaded = self._load(reopened, folder)
            # The explicit True values above were persisted by Config.
            self.assertIs(reloaded[rules.LEGACY_SWITCH_KEY], True)
            self.assertIs(reloaded[rules.CONFIG_KEY_ENABLED], True)
            self.assertEqual(reloaded[rules.LEGACY_PLAN_KEY],
                             {"rows": [], "restock": False, "budget": 0})
            self.assertEqual(reloaded[rules.LEGACY_PROGRESS_KEY], {})
            self.assertEqual(reloaded[rules.GIFT_BACKUP_KEY], original_backup)
            self.assertEqual(reloaded[rules.GIFT_RULES_VERSION_KEY], 1)
            with patch("src.tasks.AutoDailyTask.gift_rules.migrate_gift_config",
                       side_effect=AssertionError("migration reran")):
                reopened.on_create()
            self.assertIs(reloaded[rules.LEGACY_SWITCH_KEY], True)
            self.assertIs(reloaded[rules.CONFIG_KEY_ENABLED], True)
            self.assertEqual(reloaded[rules.GIFT_BACKUP_KEY], original_backup)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))
                             [rules.GIFT_BACKUP_KEY], original_backup)

    def test_user_reenabled_step_stays_on_after_reload(self):
        with tempfile.TemporaryDirectory() as folder:
            task = _new_task()
            config = self._load(task, folder)
            task.on_create()
            self.assertEqual(config[rules.GIFT_RULES_VERSION_KEY], 1)
            self.assertIs(config[rules.LEGACY_SWITCH_KEY], False)
            # The Daily Tasks page flips the step switch; the user also opens
            # the gift dialog and enables spending there.
            config[rules.LEGACY_SWITCH_KEY] = True
            config[rules.CONFIG_KEY_ENABLED] = True
            config["Gift Recipients Per Day"] = 2
            config[rules.CONFIG_KEY_ONLY] = ["阿芙", "库拉蒂"]
            config[rules.CONFIG_KEY_SKIP] = ["边沁"]
            config[rules.CONFIG_KEY_ORDER] = ["库拉蒂"]
            config[rules.CONFIG_KEY_LIKE_ONLY] = False
            config[rules.CONFIG_KEY_BUY] = True
            config[rules.CONFIG_KEY_PREFERENCE] = rules.PREFER_CHEAP
            config[rules.CONFIG_KEY_RESERVE] = 5000
            config[rules.CONFIG_KEY_LIMIT] = 12000

            reopened = _new_task()
            reloaded = self._load(reopened, folder)
            self.assertIs(reloaded[rules.LEGACY_SWITCH_KEY], True)
            value = rules.normalize_config(reloaded)
            self.assertTrue(value.enabled)
            self.assertEqual(value.people_per_day, 2)
            self.assertEqual(value.only, ("阿芙", "库拉蒂"))
            self.assertEqual(value.skip, ("边沁",))
            self.assertEqual(value.order, ("库拉蒂",))
            self.assertFalse(value.like_only)
            self.assertTrue(value.buy_missing)
            self.assertEqual(value.preference, rules.PREFER_CHEAP)
            self.assertEqual(value.coin_reserve, 5000)
            self.assertEqual(value.coin_limit, 12000)
            self.assertFalse(reopened._migrate_gift_settings())
            self.assertIs(reloaded[rules.LEGACY_SWITCH_KEY], True)
            self.assertIs(reloaded[rules.CONFIG_KEY_ENABLED], True)

    def test_version_marker_skips_legacy_shaped_inbox_even_when_switch_on(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "AutoDailyTask.json"
            legacy_plan = {"rows": [{"name": "旧档", "quality": "purple"}]}
            path.write_text(json.dumps({
                rules.GIFT_RULES_VERSION_KEY: 1,
                rules.LEGACY_SWITCH_KEY: True,
                rules.LEGACY_PLAN_KEY: legacy_plan,
                rules.LEGACY_PROGRESS_KEY: {"旧档": 1},
                rules.GIFT_BACKUP_KEY: {},
                rules.CONFIG_KEY_ENABLED: True,
                rules.CONFIG_KEY_PEOPLE: 2,
            }, ensure_ascii=False), encoding="utf-8")
            task = _new_task()
            config = self._load(task, folder)
            with patch("src.tasks.AutoDailyTask.gift_rules.migrate_gift_config",
                       side_effect=AssertionError("migration reran")) as migrate:
                self.assertFalse(task._migrate_gift_settings())
                task.on_create()
            self.assertFalse(migrate.called)
            self.assertEqual(config[rules.GIFT_RULES_VERSION_KEY], 1)
            self.assertIs(config[rules.LEGACY_SWITCH_KEY], True)
            self.assertIs(config[rules.CONFIG_KEY_ENABLED], True)
            self.assertEqual(config[rules.CONFIG_KEY_PEOPLE], 2)
            self.assertEqual(config[rules.LEGACY_PLAN_KEY], legacy_plan)
            self.assertEqual(config[rules.LEGACY_PROGRESS_KEY], {"旧档": 1})
            self.assertEqual(config[rules.GIFT_BACKUP_KEY], {})
            # update_results must ignore that dormant inbox too.
            self.assertNotIn("旧档", _gift_summary(config))

    def test_malformed_marker_migrates_but_bool_true_marker_does_not(self):
        task = _new_task()
        config = _WriteLog(deepcopy(task.default_config))
        config[rules.GIFT_RULES_VERSION_KEY] = "not-a-version"
        config[rules.LEGACY_PLAN_KEY] = {"rows": [{"name": "阿芙", "quality": "blue"}]}
        config[rules.LEGACY_SWITCH_KEY] = True
        task.config = config
        self.assertTrue(task._migrate_gift_settings())
        self.assertEqual(config[rules.GIFT_RULES_VERSION_KEY], 1)
        self.assertIs(config[rules.LEGACY_SWITCH_KEY], False)
        self.assertIs(config[rules.GIFT_BACKUP_KEY]["archived"], True)
        # True coerces to int 1 and is therefore treated as already migrated;
        # this matches the old marker's fail-safe "do not rerun" policy.
        marker_true = _WriteLog(deepcopy(task.default_config))
        marker_true[rules.GIFT_RULES_VERSION_KEY] = True
        task.config = marker_true
        self.assertFalse(task._migrate_gift_settings())

    def test_interrupted_first_migration_does_not_write_version(self):
        task = _new_task()
        config = _WriteLog(deepcopy(task.default_config),
                           reject=rules.GIFT_BACKUP_KEY)
        config[rules.LEGACY_PLAN_KEY] = {"rows": [{"name": "汀思黎", "quality": "blue"}]}
        config[rules.LEGACY_PROGRESS_KEY] = {"汀思黎": 1}
        config[rules.LEGACY_SWITCH_KEY] = True
        task.config = config
        self.assertFalse(task._migrate_gift_settings())
        self.assertEqual(config[rules.GIFT_RULES_VERSION_KEY], 0)
        self.assertIs(config[rules.CONFIG_KEY_ENABLED], False)
        self.assertIs(config[rules.LEGACY_SWITCH_KEY], False)
        self.assertEqual(config[rules.GIFT_BACKUP_KEY], {})  # rejected write
        # The source is still present, so the retry below can archive it.
        self.assertIn(rules.LEGACY_PLAN_KEY, config)
        self.assertIn(rules.LEGACY_PROGRESS_KEY, config)

        # Retrying after the config store recovers writes the archive and only
        # then stamps the version.
        config.reject = None
        self.assertTrue(task._migrate_gift_settings())
        self.assertEqual(config[rules.GIFT_RULES_VERSION_KEY], 1)
        self.assertEqual(config[rules.CONFIG_KEY_PEOPLE], 1)
        self.assertIs(config[rules.GIFT_BACKUP_KEY]["archived"], True)
        self.assertNotIn(rules.LEGACY_PLAN_KEY, config)
        self.assertNotIn(rules.LEGACY_PROGRESS_KEY, config)


class GiftDialogCommitTests(unittest.TestCase):
    def test_enable_writes_other_fields_before_authority_switch(self):
        task = _new_task()
        config = _WriteLog(deepcopy(task.default_config))
        value = rules.GiftConfig(
            enabled=True, people_per_day=2, items_per_person=3,
            only=("阿芙", "库拉蒂"), skip=("边沁",),
            like_only=False, buy_missing=True, preference=rules.PREFER_CHEAP,
            coin_reserve=5000, coin_limit=12000, order=("库拉蒂",),
        )
        self.assertTrue(commit_gift_config(config, value))
        keys = [key for key, _ in config.writes]
        self.assertEqual(keys[-1], rules.CONFIG_KEY_ENABLED)
        self.assertEqual(set(keys), set(rules.FIELD_KEYS.values()))
        self.assertEqual(len(keys), len(rules.FIELD_KEYS))
        self.assertEqual(rules.normalize_config(config), value)
        self.assertEqual(config[rules.CONFIG_KEY_ONLY], ["阿芙", "库拉蒂"])
        self.assertEqual(config[rules.CONFIG_KEY_ORDER], ["库拉蒂"])
        # Every gift write is validated by the task, including the lists.
        for key in rules.FIELD_KEYS.values():
            self.assertIsNone(task.validate_config(key, config[key]), key)

    def test_disable_writes_authority_switch_first_and_rejects_raw_dict(self):
        task = _new_task()
        config = _WriteLog(deepcopy(task.default_config))
        dict.__setitem__(config, rules.CONFIG_KEY_ENABLED, True)
        value = rules.GiftConfig(enabled=False)
        self.assertTrue(commit_gift_config(config, value))
        keys = [key for key, _ in config.writes]
        self.assertEqual(keys[0], rules.CONFIG_KEY_ENABLED)
        self.assertEqual(set(keys), set(rules.FIELD_KEYS.values()))
        self.assertIs(config[rules.CONFIG_KEY_ENABLED], False)
        with self.assertRaises(TypeError):
            commit_gift_config(config, {"Enable Partner Gifts": True})

    def test_dialog_value_uses_normalized_tuples_and_safe_defaults(self):
        script = """
from PySide6.QtWidgets import QApplication
from src import gift_rules as rules
from src.daily_gift_panel import GiftDialog
app = QApplication([])
bad = GiftDialog({"Gift Recipients Per Day": 99})
assert bad.value.enabled is False
assert bad.value.people_per_day == 1
assert bad.preview_label.text().startswith("赠礼：") is False
good = GiftDialog({"Gift Recipients Per Day": 2, "Gifts Per Recipient": 3,
                   "Enable Partner Gifts": True, "Gift Only For": ["阿芙"]})
assert good.value.people_per_day == 2 and good.value.items_per_person == 3
assert good.value.only == ("阿芙",)
good.only_choice.setCurrentText("新同谋")
good.only_editor.add_current()
assert good.value.only == ("阿芙", "新同谋")
assert "阿芙" in good.preview_label.text()
print("OK")
"""
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run([sys.executable, "-c", textwrap.dedent(script)],
                                cwd=ROOT, env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(result.returncode, 0, msg=result.stdout + "\n" + result.stderr)
        self.assertIn("OK", result.stdout)


class GiftSummaryTests(unittest.TestCase):
    def setUp(self):
        self._language = cfg.language
        cfg.language = Language.CHINESE_SIMPLIFIED

    def tearDown(self):
        cfg.language = self._language

    def test_summary_reports_new_rules_without_legacy_progress(self):
        enabled = _gift_summary(rules.GiftConfig(
            enabled=True, people_per_day=2, items_per_person=3, skip=("边沁",),
        ))
        self.assertIn("已开启", enabled)
        self.assertIn("每日最多 2 位", enabled)
        self.assertIn("每人最多 3 份", enabled)
        self.assertNotIn("已赠礼", enabled)
        self.assertNotIn("进行中", enabled)
        only = _gift_summary(rules.GiftConfig(
            enabled=True, people_per_day=4, items_per_person=2,
            only=("阿芙", "库拉蒂", "边沁"),
        ))
        self.assertIn("仅送名单内 3 位", only)
        self.assertIn("每人最多 2 份", only)
        self.assertNotIn("每日最多", only)
        self.assertNotIn("阿芙", only)
        self.assertIn("已关闭", _gift_summary(rules.GiftConfig()))

    def test_summary_handles_invalid_values_without_guessing(self):
        for bad in ({"Gift Recipients Per Day": 99}, {"Gift Coin Reserve": -1},
                    {"Gift Only For": "阿芙"}, None, []):
            text = _gift_summary(bad)
            self.assertIn("配置无效", text, bad)
            self.assertNotIn("每日最多", text)

    def test_plan_panel_shows_summary_in_gift_row(self):
        script = """
from PySide6.QtWidgets import QApplication
from ok.ui.qt.common.config import Language, cfg
from ok.ui.qt.kit.theme import theme
from src.daily_plan_panel import DailyPlanPanel, _gift_summary
from src.tasks.AutoDailyTask import AutoDailyTask
from unittest.mock import Mock
app = QApplication([])
cfg.language = Language.CHINESE_SIMPLIFIED
theme.install(app)
task = AutoDailyTask(Mock(), None)
config = dict(task.default_config)
config["Enable Partner Gifts"] = True
config["Gift Recipients Per Day"] = 2
config["Gifts Per Recipient"] = 3
panel = DailyPlanPanel(config, task=task, show_heading=False)
panel.update_results({"Daily Plan State: gifts": "running",
                      "Daily Plan Reason: gifts": "进行中"})
label = panel.rows["gifts"].gift_progress
assert label.text() == _gift_summary(config), label.text()
assert "每日最多 2 位" in label.text()
assert "已赠礼" not in label.text() and "进行中" not in label.text()
assert not label.isHidden()
assert panel.rows["gifts"].result_label.text() == "…"
assert "正在执行此步骤" in panel.rows["gifts"].result_label.toolTip()
assert "进行中" not in panel.rows["gifts"].result_label.toolTip()
config["Enable Partner Gifts"] = False
panel.update_results()
assert label.text() == "赠礼：已关闭", label.text()
assert panel.rows["gifts"].result_label.text() == ""
print("OK")
"""
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        result = subprocess.run([sys.executable, "-c", textwrap.dedent(script)],
                                cwd=ROOT, env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(result.returncode, 0, msg=result.stdout + "\n" + result.stderr)
        self.assertIn("OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
