"""Interaction contracts for the freely arranged Daily Tasks queue page.

These tests are intentionally offline and focus on the page's own boundary:
widget actions go through ``daily_queue`` into the shared task config, and
runtime progress is projected back from canonical ``task.info`` keys.
"""
import os
import subprocess
import sys
import textwrap
import unittest


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_SETUP = r'''
from types import SimpleNamespace
from unittest.mock import patch
from PySide6.QtWidgets import QApplication
from ok import og
from ok.ui.qt.common.config import Language, cfg

app = QApplication.instance() or QApplication([])
cfg.language = Language.CHINESE_SIMPLIFIED
from ok.ui.qt.kit.theme import theme, Theme
theme.set_theme(Theme.LIGHT)
theme.install(app)

from src import daily_queue
from src.daily_plan import DAILY_STEPS, DEFAULT_PLAN_ORDER
from src.daily_tasks_page import DailyTasksPage, _default_display_config
from src.game_close import CLOSE_AFTER_DAILY_KEY
import src.daily_tasks_page as page_module


def make_task():
    defaults = dict(_default_display_config())
    defaults.update({'Read Only (No Claim)': True, CLOSE_AFTER_DAILY_KEY: False})
    task = SimpleNamespace(
        config=dict(defaults), default_config=dict(defaults), info={},
        enabled=False, running=False, paused=False, first_run_alert=None,
    )
    executor = SimpleNamespace(get_task_by_class=lambda cls: task, exclusive_owner=None)
    return task, executor


def open_page(executor):
    og.executor = executor
    page = DailyTasksPage()
    page.executor = executor
    page.resize(1100, 1000)
    page.show()
    app.processEvents()
    return page


def option_index(page, kind, target):
    wanted = (kind, target)
    return next(
        i for i in range(page.add_combo.count())
        if i > 0 and page.add_combo.itemData(i) == wanted
    )
'''


class TestDailyQueueUi(unittest.TestCase):
    def _run_body(self, body):
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        source = _SETUP + "\n" + textwrap.dedent(body)
        result = subprocess.run(
            [sys.executable, "-c", source], cwd=ROOT, env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=90,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + "\n" + result.stderr)
        return result.stdout

    def test_add_reorder_disable_remove_reload_and_reset(self):
        self._run_body(r'''
            task, executor = make_task()
            page = open_page(executor)
            try:
                default_keys = list(page._row_widgets)
                page.add_combo.setCurrentIndex(option_index(page, 'task', 'AutoCoffeeTask'))
                app.processEvents()
                assert page.add_button.isEnabled()
                page.add_button.click()
                app.processEvents()
                coffee_key = 'task:AutoCoffeeTask'
                assert list(page._row_widgets) == default_keys + [coffee_key]
                coffee = next(row for row in page._rows if row['key'] == coffee_key)
                assert coffee == {'key': coffee_key, 'kind': 'task',
                                  'target': 'AutoCoffeeTask', 'enabled': True}
                assert task.config[daily_queue.QUEUE_KEY] == page._rows
                assert task.config[daily_queue.QUEUE_VERSION_KEY] == daily_queue.QUEUE_VERSION
                assert page.count_label.text() == '已启用 5 / 10'
                assert page.reset_button.isEnabled()
                assert '已添加' not in page.queue_error_label.text()
                assert page.queue_error_label.isHidden()
                offered = [page.add_combo.itemData(i) for i in range(1, page.add_combo.count())]
                assert ('task', 'AutoCoffeeTask') not in offered
                assert ('task', 'AutoTrainingTask') in offered
                assert ('task', 'AutoEstateTask') in offered

                # Up moves only this row; down is bounded and keeps every other row intact.
                page._row_widgets[coffee_key].up_button.click()
                app.processEvents()
                keys = [row['key'] for row in page._rows]
                assert keys.index(coffee_key) == keys.index('builtin:mail') + 1
                assert page._row_widgets[coffee_key].down_button.isEnabled()
                page._row_widgets[coffee_key].down_button.click()
                app.processEvents()
                assert [row['key'] for row in page._rows] == default_keys + [coffee_key]
                assert not page._row_widgets[coffee_key].down_button.isEnabled()
                assert task.config[daily_queue.QUEUE_KEY] == page._rows

                # The switch only changes enabled; it never removes or reorders a row.
                page._row_widgets[coffee_key].switch.click()
                app.processEvents()
                assert [row['key'] for row in page._rows] == default_keys + [coffee_key]
                assert task.config[daily_queue.QUEUE_KEY][-1]['enabled'] is False
                assert page.count_label.text() == '已启用 4 / 10'
                page._row_widgets[coffee_key].switch.click()
                app.processEvents()
                assert task.config[daily_queue.QUEUE_KEY][-1]['enabled'] is True

                # Removing a task leaves it re-addable; removing a built-in keeps the slot available.
                page._row_widgets[coffee_key].remove_button.click()
                app.processEvents()
                assert coffee_key not in page._row_widgets
                assert all(row['key'] != coffee_key for row in task.config[daily_queue.QUEUE_KEY])
                page._row_widgets['builtin:estate'].remove_button.click()
                app.processEvents()
                assert 'builtin:estate' not in page._row_widgets
                offered = [page.add_combo.itemData(i) for i in range(1, page.add_combo.count())]
                assert ('task', 'AutoCoffeeTask') in offered
                assert ('builtin', 'estate') in offered
                page.add_combo.setCurrentIndex(option_index(page, 'builtin', 'estate'))
                app.processEvents()
                page.add_button.click()
                app.processEvents()
                assert list(page._row_widgets)[-1] == 'builtin:estate'
                assert page._rows[-1]['enabled'] is True
                assert page._rows != page._default_rows()

                # Reset is explicit, can be cancelled, restores only the queue, and keeps other settings.
                page.read_only_checkbox.click()
                page.close_game_checkbox.click()
                app.processEvents()
                assert task.config['Read Only (No Claim)'] is False
                assert task.config[CLOSE_AFTER_DAILY_KEY] is True
                calls = []
                with patch.object(page_module, '_confirm_dialog',
                                  side_effect=lambda *args: calls.append(args) or False):
                    page.reset_button.click()
                app.processEvents()
                assert len(calls) == 1
                assert list(page._row_widgets)[-1] == 'builtin:estate'
                assert page._rows != page._default_rows()
                with patch.object(page_module, '_confirm_dialog',
                                  side_effect=lambda *args: calls.append(args) or True):
                    page.reset_button.click()
                app.processEvents()
                assert len(calls) == 2 and calls[1][1] == '恢复默认日常计划'
                assert page._rows == page._default_rows()
                assert list(page._row_widgets) == [
                    daily_queue.builtin_row(step_id)['key'] for step_id in DEFAULT_PLAN_ORDER
                ]
                assert task.config['Read Only (No Claim)'] is False
                assert task.config[CLOSE_AFTER_DAILY_KEY] is True
                assert not page.reset_button.isEnabled()
                assert page.queue_error_label.isHidden()
            finally:
                page.dispose()
                page.dispose()
        ''')

    def test_run_gating_read_only_empty_training_busy_paused_and_exclusive(self):
        self._run_body(r'''
            task, executor = make_task()
            page = open_page(executor)
            calls = []
            try:
                with patch.object(page_module, 'start_task',
                                  side_effect=lambda item, owner: calls.append(('start', item, owner))), \
                     patch.object(page_module, 'stop_task',
                                  side_effect=lambda item: calls.append(('stop', item))):
                    assert page.run_button.isEnabled()
                    assert '只读预览只核对城市地产' in page.run_button.toolTip()
                    assert not page.stop_button.isEnabled()
                    page.run_button.click()
                    app.processEvents()
                    assert calls == [('start', task, page)]

                    task.running = True
                    page._refresh()
                    assert not page.run_button.isEnabled()
                    assert page.stop_button.isEnabled()
                    for widget in (
                        page._row_widgets['builtin:estate'].switch,
                        page._row_widgets['builtin:estate'].up_button,
                        page._row_widgets['builtin:estate'].remove_button,
                        page.add_combo, page.add_button, page.select_all_checkbox,
                        page.reset_button, page.read_only_checkbox, page.close_game_checkbox,
                    ):
                        assert not widget.isEnabled(), widget
                    assert '已锁定' in page._row_widgets['builtin:estate'].switch.toolTip()
                    page.stop_button.click()
                    app.processEvents()
                    assert calls[-1] == ('stop', task)

                    task.paused = True
                    page._refresh()
                    assert page.run_button.text() == '继续'
                    assert page.run_button.isEnabled()
                    page.run_button.click()
                    app.processEvents()
                    assert calls[-1] == ('start', task, page)
                    task.paused = False
                    task.running = False

                    executor.exclusive_owner = object()
                    page._refresh()
                    assert not page.run_button.isEnabled()
                    assert '独占任务' in page.run_button.toolTip()
                    executor.exclusive_owner = None
                    page._refresh()
                    assert page.run_button.isEnabled()

                    # Read Only ignores enabled claims and standalone tasks.
                    page.add_combo.setCurrentIndex(option_index(page, 'task', 'AutoCoffeeTask'))
                    app.processEvents()
                    page.add_button.click()
                    page._row_widgets['builtin:estate'].switch.click()
                    app.processEvents()
                    assert any(row['kind'] == 'task' and row['enabled'] for row in page._rows)
                    assert page._runnable_rows() == []
                    assert not page.run_button.isEnabled()
                    assert '只读模式只会核对内置的城市地产' in page.run_button.toolTip()

                    # With Read Only off, standalone tasks are runnable but missing training setup still gates Start.
                    page.read_only_checkbox.click()
                    app.processEvents()
                    assert task.config['Read Only (No Claim)'] is False
                    assert page.run_button.isEnabled()
                    assert any(row['kind'] == 'task' for row in page._runnable_rows())
                    page.select_all_checkbox.click()
                    app.processEvents()
                    assert all(row['enabled'] for row in task.config[daily_queue.QUEUE_KEY])
                    assert page.count_label.text() == '已启用 10 / 10'
                    assert not page.run_button.isEnabled()
                    assert '还没选好副本' in page.run_button.toolTip()
                    page.select_all_checkbox.click()
                    app.processEvents()
                    assert not any(row['enabled'] for row in task.config[daily_queue.QUEUE_KEY])
                    assert page.count_label.text() == '已启用 0 / 10'
                    assert not page.run_button.isEnabled()
                    assert '没有启用' in page.run_button.toolTip()

                    # A single enabled standalone task is enough in normal mode.
                    page._row_widgets['task:AutoCoffeeTask'].switch.click()
                    app.processEvents()
                    assert page.run_button.isEnabled()
                    # Enabling training without choosing a dungeon is an explicit, visible block.
                    page._row_widgets['builtin:training'].switch.click()
                    app.processEvents()
                    assert not page.run_button.isEnabled()
                    assert '还没选好副本' in page.run_button.toolTip()
                    # Back to Read Only: neither coffee nor training runs without enabled Estate.
                    page.read_only_checkbox.click()
                    app.processEvents()
                    assert not page.run_button.isEnabled()
                    assert '只读模式只会核对内置的城市地产' in page.run_button.toolTip()
                    page._row_widgets['builtin:estate'].switch.click()
                    app.processEvents()
                    assert page.run_button.isEnabled()
                    assert [row['target'] for row in page._runnable_rows()] == ['estate']
            finally:
                page.dispose()
        ''')

    def test_save_failure_and_corrupt_config_are_visible_and_non_destructive(self):
        self._run_body(r'''
            task, executor = make_task()
            page = open_page(executor)
            try:
                original_rows = [dict(row) for row in page._rows]
                assert daily_queue.QUEUE_KEY not in task.config
                with patch.object(daily_queue, 'save_rows', return_value='disk unavailable'):
                    page._row_widgets['builtin:estate'].remove_button.click()
                    app.processEvents()
                assert '无法保存任务队列' in page.queue_error_label.text()
                assert 'disk unavailable' in page.queue_error_label.text()
                assert not page.queue_error_label.isHidden()
                assert daily_queue.QUEUE_KEY not in task.config
                assert page._rows == original_rows
                assert list(page._row_widgets) == [row['key'] for row in original_rows]

                # A later successful save clears the stale error and persists through Config.
                page._row_widgets['builtin:coffee_idle'].remove_button.click()
                app.processEvents()
                assert page.queue_error_label.isHidden()
                assert all(row['key'] != 'builtin:coffee_idle'
                           for row in task.config[daily_queue.QUEUE_KEY])
                assert task.config[daily_queue.QUEUE_VERSION_KEY] == 1

                # Unknown/invalid saved data is reported, blocks running, and is never rewritten by the page.
                task.config[daily_queue.QUEUE_KEY] = 'not a queue'
                page._refresh()
                assert page._rows == []
                assert page._row_widgets == {}
                assert '任务队列配置无效' in page.queue_error_label.text()
                assert not page.queue_error_label.isHidden()
                assert not page.run_button.isEnabled()
                assert not page.stop_button.isEnabled()
                page.add_combo.setCurrentIndex(option_index(page, 'builtin', 'estate'))
                app.processEvents()
                page.add_button.click()
                app.processEvents()
                assert task.config[daily_queue.QUEUE_KEY] == 'not a queue'
                assert '任务队列配置无效' in page.queue_error_label.text()

                # External valid edits are picked up on refresh and clear the error without restarting.
                external = [daily_queue.builtin_row('estate', True),
                            daily_queue.task_row('AutoCoffeeTask', True)]
                assert daily_queue.save_rows(task.config, external) is None
                page._refresh()
                assert page._rows == external
                assert list(page._row_widgets) == ['builtin:estate', 'task:AutoCoffeeTask']
                assert page.queue_error_label.isHidden()
                assert page.run_button.isEnabled()
                assert page.count_label.text() == '已启用 2 / 2'
            finally:
                page.dispose()
        ''')

    def test_confirmed_reset_recovers_versioned_invalid_or_duplicate_queue_only(self):
        self._run_body(r'''
            import copy
            from src import gift_rules, training_options

            task, executor = make_task()
            page = open_page(executor)
            try:
                task.config['Read Only (No Claim)'] = False
                task.config[CLOSE_AFTER_DAILY_KEY] = True
                task.config['Training Runs'] = 7
                task.config[training_options.TRAINING_RESERVED_STAMINA] = 25
                task.config[gift_rules.CONFIG_KEY_ENABLED] = True
                task.config[gift_rules.CONFIG_KEY_PEOPLE] = 3
                task.config[gift_rules.CONFIG_KEY_EACH] = 2
                page._refresh()
                defaults = page._default_rows()
                assert defaults
                untouched = {
                    key: copy.deepcopy(value) for key, value in task.config.items()
                    if key not in (daily_queue.QUEUE_KEY, daily_queue.QUEUE_VERSION_KEY)
                }
                assert untouched['Read Only (No Claim)'] is False
                assert untouched[CLOSE_AFTER_DAILY_KEY] is True
                assert untouched['Training Runs'] == 7
                assert untouched[training_options.TRAINING_RESERVED_STAMINA] == 25
                assert untouched[gift_rules.CONFIG_KEY_ENABLED] is True
                assert untouched[gift_rules.CONFIG_KEY_PEOPLE] == 3
                assert untouched[gift_rules.CONFIG_KEY_EACH] == 2

                corrupt_cases = (
                    ('invalid rows', 'not a queue'),
                    ('duplicate rows', [
                        daily_queue.builtin_row('estate'),
                        daily_queue.builtin_row('estate'),
                    ]),
                )
                for label, corrupt in corrupt_cases:
                    task.config[daily_queue.QUEUE_VERSION_KEY] = daily_queue.QUEUE_VERSION
                    task.config[daily_queue.QUEUE_KEY] = copy.deepcopy(corrupt)
                    page._refresh()
                    app.processEvents()
                    assert page._rows == [] and page._row_widgets == {}, label
                    assert page._queue_error, label
                    assert '任务队列配置无效' in page.queue_error_label.text(), label
                    assert not page.queue_error_label.isHidden(), label
                    assert page.reset_button.isEnabled(), label

                    # Automatic editing still fails closed and never rewrites corrupt data.
                    page.add_combo.setCurrentIndex(option_index(page, 'builtin', 'estate'))
                    page.add_button.click()
                    app.processEvents()
                    assert task.config[daily_queue.QUEUE_KEY] == corrupt, label
                    assert task.config[daily_queue.QUEUE_VERSION_KEY] == daily_queue.QUEUE_VERSION
                    assert page._queue_error, label

                    calls = []
                    with patch.object(
                        page_module, '_confirm_dialog',
                        side_effect=lambda *args: calls.append(args) or True,
                    ):
                        page.reset_button.click()
                    app.processEvents()
                    assert len(calls) == 1, label
                    assert calls[0][1] == '恢复默认日常计划', label
                    assert task.config[daily_queue.QUEUE_KEY] == defaults, label
                    assert task.config[daily_queue.QUEUE_VERSION_KEY] == daily_queue.QUEUE_VERSION
                    assert page._rows == defaults, label
                    assert list(page._row_widgets) == [
                        daily_queue.builtin_row(step_id)['key'] for step_id in DEFAULT_PLAN_ORDER
                    ], label
                    assert page._queue_error == '', label
                    assert page._save_error == '', label
                    assert page.queue_error_label.isHidden(), label
                    assert not page.reset_button.isEnabled(), label
                    remaining = {
                        key: copy.deepcopy(value) for key, value in task.config.items()
                        if key not in (daily_queue.QUEUE_KEY, daily_queue.QUEUE_VERSION_KEY)
                    }
                    assert remaining == untouched, (label, remaining, untouched)
            finally:
                page.dispose()
        ''')

    def test_idle_refresh_keeps_widgets_and_external_reorder_rebuilds_them(self):
        self._run_body(r'''
            task, executor = make_task()
            page = open_page(executor)
            try:
                estate = page._row_widgets['builtin:estate']
                page._refresh()
                app.processEvents()
                assert page._row_widgets['builtin:estate'] is estate
                page._selected_key = 'builtin:estate'
                page._refresh()
                assert page.detail_title.text() == estate.title_label.text()
                assert page._row_widgets['builtin:estate'] is estate

                changed = daily_queue.add_task(page._rows, 'AutoCoffeeTask')
                changed = daily_queue.shift_row(changed, 'task:AutoCoffeeTask', -10)
                assert daily_queue.save_rows(task.config, changed) is None
                page._refresh()
                app.processEvents()
                assert page._rows == changed
                assert list(page._row_widgets)[0] == 'task:AutoCoffeeTask'
                assert page._row_widgets['task:AutoCoffeeTask'].title_label.text() == '咖啡工坊'
                assert page._row_widgets['builtin:estate'] is not estate
                assert page.count_label.text() == '已启用 5 / 10'
                assert page.reset_button.isEnabled()
                # A still-present selected row stays selected across the rebuild.
                assert page._selected_key == 'builtin:estate'
                assert page.detail_title.text() == page._row_widgets['builtin:estate'].title_label.text()
                assert page.detail_title.text() != '日常任务'
                assert not page.grab().isNull()
            finally:
                page.dispose()
        ''')


if __name__ == "__main__":
    unittest.main()
