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
                assert page.count_label.text() == '已启用 5 / 9'
                assert page.reset_button.isEnabled()
                assert '已添加' not in page.queue_error_label.text()
                assert page.queue_error_label.isHidden()
                offered = [page.add_combo.itemData(i) for i in range(1, page.add_combo.count())]
                assert ('task', 'AutoCoffeeTask') not in offered
                assert ('task', 'AutoTrainingTask') in offered
                assert ('task', 'AutoEstateTask') in offered

                # Only the six-dot handle reorders: press, move and release over a target.
                from PySide6.QtCore import QEvent, QPointF, Qt
                from PySide6.QtGui import QMouseEvent
                coffee_row = page._row_widgets[coffee_key]
                mail_row = page._row_widgets['builtin:mail']
                handle = coffee_row.drag_handle
                assert not hasattr(coffee_row, 'up_button')
                assert not hasattr(coffee_row, 'down_button')
                local = QPointF(handle.rect().center())
                global_start = QPointF(handle.mapToGlobal(handle.rect().center()))
                app.sendEvent(handle, QMouseEvent(
                    QEvent.Type.MouseButtonPress, local, global_start,
                    Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                ))
                app.processEvents()
                assert page._drag_key == coffee_key
                assert page._drag_proxy is not None
                global_target = QPointF(mail_row.mapToGlobal(
                    QPointF(mail_row.width() / 2, 2).toPoint()))
                move = QMouseEvent(
                    QEvent.Type.MouseMove,
                    QPointF(handle.mapFromGlobal(global_target.toPoint())), global_target,
                    Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                )
                app.sendEvent(handle, move)
                app.processEvents()
                app.sendEvent(handle, QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    QPointF(handle.mapFromGlobal(global_target.toPoint())), global_target,
                    Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                ))
                app.processEvents()
                keys = [row['key'] for row in page._rows]
                assert keys.index(coffee_key) == keys.index('builtin:mail') - 1, keys
                assert page._drag_key is None
                assert task.config[daily_queue.QUEUE_KEY] == page._rows
                reordered_keys = default_keys[:-1] + [coffee_key, default_keys[-1]]

                # The switch only changes enabled; it never removes or reorders a row.
                page._row_widgets[coffee_key].switch.click()
                app.processEvents()
                assert [row['key'] for row in page._rows] == reordered_keys
                assert next(row for row in task.config[daily_queue.QUEUE_KEY]
                            if row['key'] == coffee_key)['enabled'] is False
                assert page.count_label.text() == '已启用 4 / 9'
                page._row_widgets[coffee_key].switch.click()
                app.processEvents()
                assert next(row for row in task.config[daily_queue.QUEUE_KEY]
                            if row['key'] == coffee_key)['enabled'] is True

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

    def test_drag_cancel_and_locked_grip_do_not_reorder(self):
        self._run_body(r'''
            from PySide6.QtCore import QEvent, QPointF, Qt
            from PySide6.QtGui import QKeyEvent, QMouseEvent

            task, executor = make_task()
            page = open_page(executor)
            try:
                original = [dict(row) for row in page._rows]
                source = page._row_widgets['builtin:mail']
                handle = source.drag_handle
                target = page._row_widgets['builtin:training']

                def mouse_event(kind, global_point, buttons, button):
                    return QMouseEvent(
                        kind, QPointF(handle.mapFromGlobal(global_point)),
                        QPointF(global_point), button, buttons,
                        Qt.KeyboardModifier.NoModifier,
                    )

                press_global = handle.mapToGlobal(handle.rect().center())
                app.sendEvent(handle, mouse_event(
                    QEvent.Type.MouseButtonPress, press_global,
                    Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                ))
                app.processEvents()
                assert page._drag_key == 'builtin:mail'
                dest = target.mapToGlobal(QPointF(target.width() / 2, target.height() / 2).toPoint())
                app.sendEvent(handle, mouse_event(
                    QEvent.Type.MouseMove, dest,
                    Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                ))
                app.processEvents()
                assert page._drag_target_index == 0
                app.sendEvent(handle, QKeyEvent(
                    QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier,
                ))
                app.processEvents()
                assert page._drag_key is None
                assert page._drag_proxy is None
                assert page._rows == original
                assert [row['key'] for row in page._rows] == [
                    'builtin:training', 'builtin:estate', 'builtin:gifts',
                    'builtin:roam', 'builtin:pass', 'builtin:plan',
                    'builtin:activity', 'builtin:mail',
                ]

                # A running task locks the grip before any drag can start.
                task.running = True
                page._refresh()
                app.processEvents()
                handle = page._row_widgets['builtin:mail'].drag_handle
                assert not handle.isEnabled()
                press_global = handle.mapToGlobal(handle.rect().center())
                app.sendEvent(handle, mouse_event(
                    QEvent.Type.MouseButtonPress, press_global,
                    Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                ))
                app.processEvents()
                assert page._drag_key is None
                assert page._rows == original
                task.running = False
                page._refresh()
                app.processEvents()
                assert handle.isEnabled()
            finally:
                page.dispose()
        ''')

    def test_add_panel_hover_tip_uses_theme_palette_not_native_black_tooltip(self):
        self._run_body(r'''
            from PySide6.QtCore import QPointF, Qt
            from PySide6.QtGui import QEnterEvent
            from ok.ui.qt.kit.theme import theme, Theme

            task, executor = make_task()
            page = open_page(executor)
            try:
                page.add_open_button.click()
                app.processEvents()
                page.add_panel.search.setText('咖啡')
                app.processEvents()
                assert len(page.add_panel._rows) == 1
                row = page.add_panel._rows[0]
                tip = page.add_panel.hover_tip
                # No native QToolTip may appear as a black system bubble.
                assert row.toolTip() == ''
                assert row.desc_label.toolTip() == ''

                pos = QPointF(10, 10)
                row.enterEvent(QEnterEvent(pos, pos, QPointF(row.mapToGlobal(pos.toPoint()))))
                app.processEvents()
                assert tip.isVisible()
                assert '咖啡' in tip.text()
                light = tip.styleSheet()
                assert '#FFFFFF' in light and '#172B44' in light

                theme.set_theme(Theme.DARK)
                page._apply_theme()
                app.processEvents()
                row.leaveEvent(QEnterEvent(pos, pos, QPointF(row.mapToGlobal(pos.toPoint()))))
                app.processEvents()
                assert tip.isHidden()
                row.enterEvent(QEnterEvent(pos, pos, QPointF(row.mapToGlobal(pos.toPoint()))))
                app.processEvents()
                dark = tip.styleSheet()
                assert tip.isVisible()
                assert '#14263D' in dark and '#F3F8FF' in dark
                row.leaveEvent(QEnterEvent(pos, pos, QPointF(row.mapToGlobal(pos.toPoint()))))
                app.processEvents()
                assert tip.isHidden()
            finally:
                theme.set_theme(Theme.LIGHT)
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
                        page._row_widgets['builtin:estate'].drag_handle,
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
                    assert page.count_label.text() == '已启用 9 / 9'
                    assert not page.run_button.isEnabled()
                    assert '还没选好副本' in page.run_button.toolTip()
                    page.select_all_checkbox.click()
                    app.processEvents()
                    assert not any(row['enabled'] for row in task.config[daily_queue.QUEUE_KEY])
                    assert page.count_label.text() == '已启用 0 / 9'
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
                page._row_widgets['builtin:gifts'].remove_button.click()
                app.processEvents()
                assert page.queue_error_label.isHidden()
                assert all(row['key'] != 'builtin:gifts'
                           for row in task.config[daily_queue.QUEUE_KEY])
                assert task.config[daily_queue.QUEUE_VERSION_KEY] == daily_queue.QUEUE_VERSION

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
                assert page.count_label.text() == '已启用 5 / 9'
                assert page.reset_button.isEnabled()
                # A still-present selected row stays selected across the rebuild.
                assert page._selected_key == 'builtin:estate'
                assert page.detail_title.text() == page._row_widgets['builtin:estate'].title_label.text()
                assert page.detail_title.text() != '日常任务'
                assert not page.grab().isNull()
            finally:
                page.dispose()
        ''')

    def test_inline_add_panel_search_add_close_and_locked_state(self):
        self._run_body(r'''
            task, executor = make_task()
            page = open_page(executor)
            try:
                page._on_row_picked('builtin:estate')
                app.processEvents()
                estate = page._row_widgets['builtin:estate']
                assert bool(estate.property('selected'))
                assert page.right_stack.currentWidget() is page.detail_card
                assert page.detail_description.isVisible()
                assert page.detail_description.text()
                assert page.add_open_button.isEnabled()

                # The + button opens an inline Add Task panel, clears the visual
                # row selection while browsing, and focuses the search field.
                page.add_open_button.click()
                app.processEvents()
                assert page._add_panel_open
                assert page.right_stack.currentWidget() is page.add_panel
                assert not bool(estate.property('selected'))
                assert not hasattr(estate, 'up_button')
                assert not bool(page.overview_button.property('selected'))
                assert page.add_panel.search.hasFocus()
                assert all(not bool(row.property('selected')) for row in page._row_widgets.values())

                # Search filters across title/description, and an unmatched query
                # shows a real empty state instead of a blank panel.
                page.add_panel.search.setText('咖啡')
                app.processEvents()
                matches = [(row.kind, row.target) for row in page.add_panel._rows]
                assert matches == [('task', 'AutoCoffeeTask')], matches
                coffee_row = page.add_panel._rows[0]
                assert coffee_row.desc_label.fullText().startswith('清理咖啡营业')
                page.add_panel.search.setText('完全没有这个任务')
                app.processEvents()
                assert page.add_panel._rows == []
                empty = page.add_panel.items_layout.itemAt(0).widget()
                assert '没有找到匹配的任务' in empty.text()

                # Adding from the result row still persists through daily_queue,
                # stays in the inline panel, and reveals the new row on Done.
                page.add_panel.search.setText('AutoCoffeeTask')
                app.processEvents()
                assert [(row.kind, row.target) for row in page.add_panel._rows] == [
                    ('task', 'AutoCoffeeTask')]
                page.add_panel._rows[0].add_button.click()
                app.processEvents()
                key = 'task:AutoCoffeeTask'
                assert key in page._row_widgets
                assert task.config[daily_queue.QUEUE_KEY][-1]['key'] == key
                assert task.config[daily_queue.QUEUE_KEY][-1]['enabled'] is True
                assert page._selected_key == key
                assert page._add_panel_open
                assert page.right_stack.currentWidget() is page.add_panel
                assert not bool(page._row_widgets[key].property('selected'))
                # The added task is no longer offered; the panel shows its empty state.
                assert all(row.target != 'AutoCoffeeTask' for row in page.add_panel._rows)
                page.add_panel.done_button.click()
                app.processEvents()
                assert not page._add_panel_open
                assert page.right_stack.currentWidget() is page.detail_card
                assert bool(page._row_widgets[key].property('selected'))
                assert page.detail_title.text() == '咖啡工坊'
                assert page.detail_description.text().startswith('清理咖啡营业')
                assert page._row_widgets[key].drag_handle.isVisible()
                assert page.detail_card.isVisible()
                assert page.detail_description.text().startswith('清理咖啡营业')

                # A busy task locks the + action and refuses to open the panel.
                task.running = True
                page._refresh()
                app.processEvents()
                assert not page.add_open_button.isEnabled()
                page._open_add_panel()
                assert not page._add_panel_open
                assert page.right_stack.currentWidget() is page.detail_card
                task.running = False
                page._refresh()
                app.processEvents()
                assert page.add_open_button.isEnabled()
            finally:
                page.dispose()
        ''')

    def test_visual_states_ellipsis_detail_panels_and_theme_switch(self):
        self._run_body(r'''
            from PySide6.QtCore import Qt
            from ok.ui.qt.kit.theme import theme, Theme

            task, executor = make_task()
            page = open_page(executor)
            try:
                # Remove is transient; the dedicated grip is always present.
                for key, widget in page._row_widgets.items():
                    assert not hasattr(widget, 'up_button'), key
                    assert not hasattr(widget, 'down_button'), key
                    assert widget.drag_handle.isVisible(), key
                    assert widget.drag_handle.isEnabled(), key
                    assert widget.remove_button.isHidden(), key
                assert page.detail_card.isVisible()
                assert page.detail_description.text()
                assert page.training_panel.isHidden() and page.gift_panel.isHidden()

                # The caption is always elided cleanly, including when the hover
                # actions appear and shrink its available width.
                estate = page._row_widgets['builtin:training']
                before_text = estate.description_label.text()
                assert before_text.endswith('…'), before_text
                estate.set_selected(True)
                app.processEvents()
                after_text = estate.description_label.text()
                assert after_text.endswith('…'), after_text
                assert len(after_text) < len(before_text)
                assert estate.description_label.fontMetrics().horizontalAdvance(after_text) <= estate.description_label.width() + 1
                assert estate.drag_handle.isVisible()
                assert estate.remove_button.isVisible()
                estate.set_selected(False)
                app.processEvents()
                assert estate.description_label.text() == before_text
                assert estate.drag_handle.isVisible()
                assert estate.remove_button.isHidden()

                # The tri-state master switch reports 4/9 as partial, then all
                # on / all off; the partial state is distinct from checked.
                checkbox = page.select_all_checkbox
                assert checkbox.checkState() == Qt.CheckState.PartiallyChecked
                assert page.count_label.text() == '已启用 4 / 8'
                checkbox.click()
                app.processEvents()
                assert checkbox.checkState() == Qt.CheckState.Checked
                checkbox.click()
                app.processEvents()
                assert checkbox.checkState() == Qt.CheckState.Unchecked

                # Each detail variant swaps the right-hand content without
                # leaving two option panels visible at once.
                page._on_row_picked('builtin:training')
                app.processEvents()
                assert page.training_panel.isVisible()
                assert not page.gift_panel.isVisible()
                assert page.detail_card.isVisible()
                page._on_row_picked('builtin:gifts')
                app.processEvents()
                assert page.gift_panel.isVisible()
                assert not page.training_panel.isVisible()
                assert page.detail_card.isVisible()
                page._on_row_picked('builtin:roam')
                app.processEvents()
                assert page.detail_card.isVisible()
                assert page.detail_title.text()
                assert page.detail_description.text()
                assert not page.training_panel.isVisible() and not page.gift_panel.isVisible()
                page._on_overview_picked()
                app.processEvents()
                assert page._selected_key is None
                assert page.detail_title.text() == '日常任务'
                assert bool(page.overview_button.property('selected'))

                # Both palettes paint without errors and the page remains usable.
                assert not page.grab().isNull()
                theme.set_theme(Theme.DARK)
                page._apply_theme()
                app.processEvents()
                assert not page.grab().isNull()
                assert page.detail_card.isVisible()
                assert page.detail_description.isVisible()
                theme.set_theme(Theme.LIGHT)
                page._apply_theme()
                app.processEvents()
                assert not page.grab().isNull()
            finally:
                page.dispose()
        ''')

    def test_page_uses_native_queue_controls_instead_of_custom_glass_widgets(self):
        self._run_body(r'''
            from PySide6.QtWidgets import QCheckBox, QPushButton

            task, executor = make_task()
            page = open_page(executor)
            try:
                from ok.ui.qt.kit import Button as KitButton
                # Queue chrome is plain Qt again: no custom-drawn check marks,
                # switches, glass cards or emoji guide panel. The two queue
                # icon actions use the framework's own Button subclass.
                assert isinstance(page.add_open_button, QPushButton)
                assert isinstance(page.add_open_button, KitButton)
                assert isinstance(page.overview_button, QPushButton)
                assert isinstance(page.overview_button, KitButton)
                assert type(page.select_all_checkbox) is QCheckBox
                assert page.select_all_checkbox.isTristate()
                assert type(page.read_only_checkbox) is QCheckBox
                assert type(page.close_game_checkbox) is QCheckBox
                assert not hasattr(page, 'guide_panel')
                assert not hasattr(page, 'detail_icon')
                for key, widget in page._row_widgets.items():
                    assert type(widget.switch) is QCheckBox, key
                    assert widget.switch.objectName() == 'dailyRoutineCheck'
                    assert widget.title_label.objectName() == 'dailyRoutineTitle'
                    assert widget.description_label.objectName() == 'dailyRoutineSubtitle'
                    assert type(widget.drag_handle).__name__ == '_DragHandle'
                    # The grip has its own layout slot left of the checkbox:
                    # their hit areas never intersect, so the check stays clickable.
                    grip = widget.drag_handle.geometry()
                    switch = widget.switch.geometry()
                    assert grip.right() < switch.left(), (key, grip, switch)
                    assert not grip.intersects(switch), (key, grip, switch)
                    center = widget.switch.rect().center()
                    hit = widget.childAt(widget.switch.mapTo(widget, center))
                    assert hit is widget.switch, (key, type(hit).__name__)
                # Toggling a row's native checkbox still persists through daily_queue.
                estate = page._row_widgets['builtin:estate']
                assert estate.switch.isChecked() is True
                estate.switch.click()
                app.processEvents()
                entry = next(
                    e for e in task.config[daily_queue.QUEUE_KEY]
                    if e['key'] == 'builtin:estate'
                )
                assert entry['enabled'] is False
                assert estate.switch.isChecked() is False
                # Selecting the row shows its description in the plain detail card.
                page._on_row_picked('builtin:estate')
                app.processEvents()
                assert page.detail_card.isVisible()
                assert page.detail_description.isVisible()
                assert page.detail_title.text()
                assert len(page.detail_description.text()) > 10
            finally:
                page.dispose()
        ''')


if __name__ == "__main__":
    unittest.main()
