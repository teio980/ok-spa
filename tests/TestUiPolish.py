import os
import subprocess
import sys
import textwrap
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.task_icons import TASK_ICON_DIR, TASK_ICON_KEYS, task_icon
from src.ui_polish import (
    config_has_changes,
    is_credential_setting,
    notification_grouped_option,
    task_visual_state,
    trigger_status_is_transient,
    visible_config,
)


ROOT = Path(__file__).resolve().parents[1]


class TestUiPolishHelpers(unittest.TestCase):
    def test_only_public_config_keys_count(self):
        self.assertEqual(visible_config({'a': 1, '_runtime': 2, '_enabled': True}), {'a': 1})
        self.assertFalse(config_has_changes({'a': 1, '_runtime': 2}, {'a': 1}))

    def test_changed_value_and_extra_public_key_are_changes(self):
        self.assertTrue(config_has_changes({'a': 2}, {'a': 1}))
        self.assertTrue(config_has_changes({'a': 1, 'extra': True}, {'a': 1}))
        self.assertFalse(config_has_changes({'a': 1}, {'a': 1}))
        self.assertFalse(config_has_changes({}, {}))

    def test_group_scope_ignores_changes_owned_by_other_groups(self):
        defaults = {'a': 1, 'b': 2}
        current = {'a': 1, 'b': 99}
        self.assertFalse(config_has_changes(current, defaults, keys=['a']))
        self.assertTrue(config_has_changes(current, defaults, keys=['b']))
        # A key without a default is not something this group's Reset can own.
        self.assertTrue(config_has_changes(current, defaults, keys=['b', 'missing']))

    def test_task_tile_states_cover_disabled_idle_running_and_paused(self):
        task = SimpleNamespace(enabled=False, running=False, paused=False)
        self.assertEqual(task_visual_state(None), 'disabled')
        self.assertEqual(task_visual_state(task), 'disabled')
        task.enabled = True
        self.assertEqual(task_visual_state(task, False), 'queued')
        self.assertEqual(task_visual_state(task, True), 'armed')
        task.running = True
        # An enabled trigger is doing its normal polling work while the
        # executor temporarily marks it as running.
        self.assertEqual(task_visual_state(task, True), 'armed')
        self.assertEqual(task_visual_state(task, False), 'running')
        task.paused = True
        self.assertEqual(task_visual_state(task, True), 'paused')
        self.assertEqual(task_visual_state(task, False), 'paused')
        task.enabled = False
        self.assertEqual(task_visual_state(task, True), 'disabled')

    def test_trigger_pill_ignores_ordinary_polling(self):
        self.assertFalse(trigger_status_is_transient(None))
        self.assertFalse(trigger_status_is_transient(('Running', 'success', '')))
        self.assertFalse(trigger_status_is_transient(('Queued', 'accent', '')))
        self.assertTrue(trigger_status_is_transient(('Paused', 'warning', '')))
        self.assertTrue(trigger_status_is_transient((
            'Queued', 'accent', 'Waiting for Auto Login task to be completed',
        )))

    def test_every_notification_provider_gets_a_display_only_group(self):
        from ok.util.GlobalConfig import create_notification_options

        option = create_notification_options()
        grouped = notification_grouped_option(option)
        self.assertIsNot(grouped, option)
        self.assertIsNot(grouped.config_type, option.config_type)
        self.assertFalse(
            any('group' in entry for entry in option.config_type.values())
        )
        self.assertEqual(grouped.default_config, option.default_config)
        self.assertEqual(
            grouped.config_type['Bark Notification']['sub_configs'],
            option.config_type['Bark Notification']['sub_configs'],
        )
        expected_groups = [
            'System Tray', 'Bark', 'Discord', 'Telegram', 'WeCom', 'QQ Bot',
            'PushPlus', 'ntfy', 'SMTP Email', 'Desktop Clients (Unstable)',
        ]
        self.assertEqual(
            {entry.get('group') for entry in grouped.config_type.values()},
            set(expected_groups),
        )
        self.assertEqual(set(grouped.config_type), set(option.default_config))
        self.assertEqual(option.config_type['Bark Notification'].get('group'), None)

        # Unknown keys stay visible under the framework's Other heading.
        option.default_config['Future Provider Notification'] = False
        future = notification_grouped_option(option)
        self.assertNotIn('Future Provider Notification', future.config_type)
        plain = SimpleNamespace(name='Game Launch', config_type={})
        self.assertIs(notification_grouped_option(plain), plain)

    def test_app_translator_is_scoped_to_simplified_chinese_and_known_copy(self):
        from src.app_ui_i18n import _AppUiTranslator
        from src.screenshot_privacy import MASK_ENABLED_KEY, privacy_mask_option

        translator = _AppUiTranslator()
        with patch('src.app_ui_i18n.uses_simplified_chinese_ui', return_value=True):
            self.assertEqual(translator.translate('SettingTab', 'Application Theme'), '应用主题')
            self.assertEqual(translator.translate('ConfigCard', 'Reset Config'), '恢复默认')
            self.assertEqual(translator.translate('app', 'WeCom'), '企业微信')
            self.assertEqual(translator.translate('app', 'SMTP Email'), 'SMTP 邮件')
            self.assertEqual(translator.translate('app', 'Bark'), 'Bark 推送')
            self.assertEqual(translator.translate('app', 'Discord'), 'Discord 推送')
            self.assertEqual(translator.translate('app', 'Telegram'), 'Telegram 推送')
            self.assertEqual(translator.translate('app', 'PushPlus'), 'PushPlus 推送')
            self.assertEqual(translator.translate('app', 'ntfy'), 'ntfy 推送')
            for source, expected in {
                'Screenshot Privacy': '截图隐私',
                'Mask Private Info in Screenshots': '在截图中遮挡隐私信息',
            }.items():
                with self.subTest(source=source):
                    self.assertEqual(translator.translate('app', source), expected)
            # Translate the exact copy rendered under the row, so a future
            # description edit cannot silently fall back to English.
            privacy_detail = privacy_mask_option.config_description[MASK_ENABLED_KEY]
            translated_detail = translator.translate('app', privacy_detail)
            self.assertIsNotNone(translated_detail)
            self.assertNotEqual(translated_detail, privacy_detail)
            self.assertIn('UID 会用黑色纯色遮挡', translated_detail)
            self.assertIn('16:9', translated_detail)
            self.assertIn('空白占位图', translated_detail)
            self.assertTrue(translated_detail.endswith('请勿公开未打码的模板采集图片。'))
            self.assertIsNone(translator.translate('app', 'Screenshot Privacy Regions'))
            self.assertEqual(translator.translate('app', 'Unknown copy'), None)
            self.assertEqual(translator.translate('OtherContext', 'WeCom'), None)
        with patch('src.app_ui_i18n.uses_simplified_chinese_ui', return_value=False):
            self.assertIsNone(translator.translate('SettingTab', 'Application Theme'))
            self.assertIsNone(translator.translate('app', 'WeCom'))

    def test_only_secret_like_text_settings_start_masked(self):
        for key in (
            'Telegram Bot Token', 'SMTP Password', 'Discord Webhook URL',
            'QQ Bot API Token', 'Bark Device Key', 'botAppSecret',
            'custom_value API key',
        ):
            with self.subTest(key=key):
                self.assertTrue(is_credential_setting(key))
        for key in (
            'SMTP Host', 'Chat ID', 'hotkey', 'monkey_mode',
            'max_tokens', 'API endpoint', 'Bark Server URL',
        ):
            with self.subTest(key=key):
                self.assertFalse(is_credential_setting(key))

    def test_every_builtin_task_has_its_own_valid_svg(self):
        self.assertEqual(len(set(TASK_ICON_KEYS.values())), len(TASK_ICON_KEYS))
        for class_name, key in TASK_ICON_KEYS.items():
            with self.subTest(task=class_name):
                path = Path(task_icon(key))
                self.assertEqual(path.parent, TASK_ICON_DIR)
                self.assertEqual(path.suffix, '.svg')
                self.assertEqual(ET.parse(path).getroot().tag, '{http://www.w3.org/2000/svg}svg')
        with self.assertRaises(KeyError):
            task_icon('not-an-artwork')

    def test_every_builtin_task_uses_its_own_icon(self):
        import importlib
        from unittest.mock import Mock

        for class_name, key in TASK_ICON_KEYS.items():
            with self.subTest(task=class_name):
                task_class = getattr(importlib.import_module('src.tasks.' + class_name), class_name)
                task = task_class(Mock(), None)
                self.assertEqual(task.icon, task_icon(key))


class TestUiPolishWidgets(unittest.TestCase):
    def test_install_binds_pages_and_reset_is_dirty_gated_and_confirmed(self):
        script = textwrap.dedent(
            """
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication, QLabel

            app = QApplication.instance() or QApplication([])
            from ok.ui.qt.common.config import Language, cfg
            cfg.language = Language.CHINESE_SIMPLIFIED
            import src.ui_polish as polish
            from src.ui_polish import install_ui_polish

            first = install_ui_polish()
            second = install_ui_polish()
            assert first == second, 'install must be idempotent'
            from ok.ui.qt.tasks import tasks_page
            from ok.ui.qt.settings import config_section, settings_page
            from ok.ui.qt.tasks import config_editors
            from ok import og
            og.executor = SimpleNamespace(
                waiting_for_task=lambda task: None,
                global_config=SimpleNamespace(
                    get_all_visible_configs=lambda: [],
                ),
            )
            assert tasks_page.TaskRow is first[0]
            assert tasks_page.TaskDetail is first[1]
            assert config_section.ConfigSection is first[2]
            assert settings_page.ConfigSection is first[2]
            assert settings_page.SettingsPage is polish._settings_page_class()[0]
            assert config_editors.LineEditEditor is polish._credential_editor_classes()[0]
            assert tasks_page.ROW_HEIGHT == 68
            assert tasks_page.TRIGGER_LIST_MAX_HEIGHT == 4 * 68
            from src.task_icons import task_icon

            settings = settings_page.SettingsPage()
            settings.resize(1000, 720)
            settings.show()
            app.processEvents()
            heading = settings.findChild(QLabel, 'settingsHeading')
            assert heading is not None and heading.property('role') == 'display'
            assert heading.contentsMargins().left() == 12
            assert heading.contentsMargins().top() == 0
            assert heading.contentsMargins().bottom() == 0
            assert settings.search_box.placeholderText() == '搜索设置…'
            assert settings.search_box.minimumWidth() == 160
            assert settings.search_box.maximumWidth() == 360
            all_anchors = len(settings.anchors)
            assert all_anchors > 0
            assert settings.search_empty_label.isHidden()
            settings.search_box.setText('应用 主题')
            app.processEvents()
            assert any(not anchor.isHidden() for anchor in settings.anchors)
            assert all(
                (not anchor.isHidden()) == (not anchor.target.isHidden())
                for anchor in settings.anchors
            )
            assert settings.search_empty_label.isHidden()
            settings.search_box.setText('no-such-setting-xyz')
            app.processEvents()
            assert all(anchor.isHidden() for anchor in settings.anchors)
            assert all(anchor.target.isHidden() for anchor in settings.anchors)
            assert not settings.search_empty_label.isHidden()
            assert '没有找到匹配的设置' in settings.search_empty_label.text()
            settings.search_box.setText('')
            app.processEvents()
            assert all(not anchor.isHidden() for anchor in settings.anchors)
            assert all(not anchor.target.isHidden() for anchor in settings.anchors)
            assert settings.search_empty_label.isHidden()
            assert settings.anchors[0].isChecked()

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

            secret_config = Config({'Telegram Bot Token': 's3cr3t'})
            secret_editor = config_editors.LineEditEditor(
                {}, secret_config, 'Telegram Bot Token',
            )
            secret_editor.resize(716, 64)
            secret_editor.show()
            app.processEvents()
            assert secret_editor.line_edit.parent() is secret_editor.reveal_button.parent(), (
                'the reveal button must share a container with the visible line edit'
            )
            assert not secret_editor.line_edit.isHidden(), (
                'wrapping a credential must not hide its line edit'
            )
            assert secret_editor.line_edit.width() > 0
            assert (
                secret_editor.line_edit.geometry().right()
                < secret_editor.reveal_button.geometry().left()
            ), 'the reveal eye must sit after the line edit, not float in its place'
            assert (
                secret_editor.reveal_button.geometry().right()
                <= secret_editor.control.width()
            )
            masked = config_editors.QLineEdit.EchoMode.Password
            visible = config_editors.QLineEdit.EchoMode.Normal
            assert secret_editor.line_edit.echoMode() == masked
            assert secret_editor.line_edit.text() == 's3cr3t'
            assert secret_editor.reveal_button.isCheckable()
            assert secret_editor.reveal_button.width() == 30
            assert secret_editor.reveal_button.toolTip() == '显示凭据'
            assert secret_editor.reveal_button.accessibleName() == '显示凭据'
            secret_editor.reveal_button.click()
            assert secret_editor.line_edit.echoMode() == visible
            assert secret_editor.reveal_button.isChecked()
            assert secret_editor.reveal_button.toolTip() == '隐藏凭据'
            secret_editor.line_edit.setText('updated-secret')
            assert secret_config['Telegram Bot Token'] == 'updated-secret'
            secret_editor.reveal_button.click()
            assert secret_editor.line_edit.echoMode() == masked
            assert secret_editor.line_edit.text() == 'updated-secret'
            assert secret_editor.reveal_button.toolTip() == '显示凭据'
            assert not secret_editor.grab().isNull()

            host_config = Config({'SMTP Host': 'mail.example.test'})
            host_editor = config_editors.LineEditEditor(
                {}, host_config, 'SMTP Host',
            )
            assert not hasattr(host_editor, 'reveal_button')
            assert host_editor.line_edit.echoMode() == visible
            assert host_editor.line_edit.text() == 'mail.example.test'

            defaults = {'count': 1, 'enabled': False}
            config = Config(defaults)
            task = SimpleNamespace(
                name='Demo', description='Demo description', config=config,
                default_config=defaults, config_type={}, config_description={},
                enabled=False, running=False, paused=False, info={},
                is_custom=False, show_create_shortcut=False,
            )
            row = tasks_page.TaskRow(task, False)
            assert type(row) is first[0]
            assert row.metaObject().className() == 'TaskRow'
            assert row.height() == 68
            assert row.tile.width() == row.tile.height() == 40
            assert row.tile._source is None and row.tile._symbol == 'DE'
            assert not row.description_label.isHidden(), (
                'task introductions stay visible beneath the task name'
            )
            # The manual row shows its labels inline with no native hover tips,
            # including after its native resize pass fills elided labels.
            row.resize(600, 68)
            row.show()
            app.processEvents()
            assert row.description_label.toolTip() == ''
            assert row.name_label.toolTip() == ''
            assert row.tile.toolTip() == ''
            controller = app._ok_spa_hover_help
            assert controller._resolve(row.tile) is None
            assert controller._resolve(row) is None
            assert controller._resolve(row.name_label) is None
            assert controller._resolve(row.description_label) is None

            # Sidebar entries keep the kit's native tooltips, not settings cards.
            from ok.ui.qt.kit.navigation import NavItem
            nav = NavItem('tasks', '任务')
            nav.show()
            app.processEvents()
            assert nav.toolTip() == '任务'
            assert controller._resolve(nav) is None
            assert controller._resolve(nav.text_label) is None
            nav.hide()

            detail = tasks_page.TaskDetail()
            detail.show_task(task, False)
            assert detail.tabs.current_key() == 'settings'
            assert detail.reset_button.isHidden()
            assert not detail.task_icon_tile.isHidden()
            assert detail.task_icon_tile.width() == 50
            assert detail.task_icon_tile._symbol == 'DE', 'custom tasks keep the initial fallback'
            assert detail.task_icon_tile.toolTip() == '', 'manual header icons have no hover tip'
            assert detail.task_icon_tile.accessibleName() == '任务状态：已停用'

            task.icon = task_icon('coffee')
            detail.show_task(task, False)
            assert detail.task_icon_tile._tone == 'coffee'
            assert detail.task_icon_tile._source is not None and detail.task_icon_tile._symbol == ''
            painted = detail.task_icon_tile.grab().toImage()
            assert painted.width() == painted.height() == 50
            assert any(
                painted.pixelColor(x, y).alpha() > 0
                for x in range(painted.width()) for y in range(painted.height())
            ), 'the themed tile must actually paint artwork'

            def tile_alpha(tile):
                image = tile.grab().toImage()
                return sum(
                    image.pixelColor(x, y).alpha()
                    for x in range(image.width()) for y in range(image.height())
                )

            row.refresh()
            disabled_alpha = tile_alpha(row.tile)
            assert row.tile._visual_state == 'disabled'
            assert '_paint_state_dot' not in dir(type(row.tile)), 'state must not use a floating circle badge'
            task.enabled = True
            task.paused = True
            row.refresh()
            assert row.tile._visual_state == 'paused'
            paused_alpha = tile_alpha(row.tile)
            task.paused = False
            task.running = True
            row.refresh()
            assert row.tile._visual_state == 'running'
            running_alpha = tile_alpha(row.tile)
            assert row.tile._visual_state == 'running'
            assert row.tile.toolTip() == '', 'manual task state changes must not add a hover tip'
            assert row.tile.accessibleName() == '任务状态：运行中'
            row.resize(320, 68)
            app.processEvents()
            assert row.name_label.toolTip() == '' and row.description_label.toolTip() == ''
            assert row.tile.toolTip() == ''
            detail.refresh()
            assert detail.task_icon_tile._visual_state == 'running'
            task.running = False
            row.refresh()
            assert row.tile._visual_state == 'queued'
            queued_alpha = tile_alpha(row.tile)
            assert disabled_alpha == queued_alpha == paused_alpha == running_alpha, (
                'task state must not recolor, fade, or resize the identity tile'
            )
            assert row.tile._paint_style()[0].name() == row.tile._ink().name()
            assert row.tile._paint_style()[-1] == 1.0, 'idle artwork must keep full contrast'
            task.enabled = False
            row.refresh()
            assert row.tile._visual_state == 'disabled'

            trigger = SimpleNamespace(
                name='Polling trigger', description='Polls every second',
                config=Config({'_enabled': True}), default_config={'_enabled': False},
                config_type={}, config_description={}, enabled=True, running=True,
                paused=False, info={}, is_custom=False, show_create_shortcut=False,
            )
            trigger_row = tasks_page.TaskRow(trigger, True)
            trigger_row.refresh()
            assert trigger_row.tile._visual_state == 'armed'
            assert trigger_row.status_pill.isHidden(), (
                'normal trigger polling must not produce a Running pill'
            )
            assert '等待触发' in trigger_row.tile.toolTip()
            trigger.running = False
            trigger_row.refresh()
            assert trigger_row.tile._visual_state == 'armed'
            assert trigger_row.status_pill.isHidden()

            detail.show_task(None, False)
            assert detail.task_icon_tile.isHidden()
            detail.show_task(task, False)
            assert not detail.task_icon_tile.isHidden()

            calls = []
            answer = False
            def confirm(*args, **kwargs):
                calls.append((args, kwargs))
                return answer
            polish._confirm_dialog = confirm

            config['_runtime'] = 123
            detail.form.config_widgets[0].value_changed.emit(None)
            assert detail.reset_button.isHidden(), 'runtime keys must not expose Reset'

            config['count'] = 5
            detail.form.config_widgets[0].value_changed.emit(None)
            assert not detail.reset_button.isHidden(), 'dirty config must expose Reset'
            detail.reset_config()
            assert config['count'] == 5 and len(calls) == 1

            answer = True
            detail.reset_config()
            assert config['count'] == defaults['count']
            assert detail.reset_button.isHidden()

            config['count'] = 7
            option = SimpleNamespace(
                name='Demo', description='Demo description',
                default_config=dict(defaults), config_type={}, config_description={},
            )
            section = config_section.ConfigSection(config, option)
            assert not section.reset_button.isHidden()
            section.forms[0].config_widgets[0].value_changed.emit(None)
            assert not section.reset_button.isHidden()

            answer = False
            calls.clear()
            section.reset_clicked()
            assert config['count'] == 7 and len(calls) == 1

            answer = True
            section.reset_clicked()
            assert config['count'] == defaults['count']
            assert section.reset_button.isHidden()

            from PySide6.QtCore import QCoreApplication
            from PySide6.QtWidgets import QLabel
            from ok import og
            from ok.ui.qt.settings.GlobalConfigTab import GlobalConfigTab
            from ok.util.GlobalConfig import create_notification_options

            og.app = SimpleNamespace(
                tr=lambda text: QCoreApplication.translate('app', text)
            )
            notification = create_notification_options()
            notification_config = Config(notification.default_config)
            tab = GlobalConfigTab(notification_config, notification)
            assert isinstance(tab.section, first[2])
            assert tab.section.title_label.text() == '通知'
            expected_groups = [
                'System Tray', 'Bark', 'Discord', 'Telegram', 'WeCom',
                'QQ Bot', 'PushPlus', 'ntfy', 'SMTP Email', 'Desktop Clients (Unstable)',
            ]
            assert list(tab.section.group_widgets) == expected_groups
            assert len(tab.section.forms) == len(expected_groups)
            assert [group.findChildren(QLabel)[0].text() for group in tab.section.group_widgets.values()] == [
                '系统托盘', 'BARK 推送', 'DISCORD 推送', 'TELEGRAM 推送', '企业微信',
                'QQ 机器人', 'PUSHPLUS 推送', 'NTFY 推送', 'SMTP 邮件', '桌面客户端（不稳定）',
            ]
            rendered_keys = {
                widget.key for form in tab.section.forms for widget in form.config_widgets
            }
            assert rendered_keys == set(notification.default_config)
            described_rows = [
                widget for form in tab.section.forms for widget in form.config_widgets
                if widget.description_label.text().strip()
            ]
            assert described_rows, 'notification settings have explanatory copy'
            from src.hover_help import HelpCue
            controller = app._ok_spa_hover_help
            for described in described_rows:
                assert described.description_label.isHidden()
                cue = getattr(described, '_ok_spa_help_cue', None)
                assert isinstance(cue, HelpCue), described.title_label.text()
                assert described.description_label.text() in cue.toolTip()
                assert described.title_label.toolTip() == ''
                assert described.control.toolTip() == ''
                assert controller._resolve(cue)[0] is cue
            assert notification.config_type['Bark Notification'].get('group') is None
            tab.section.reset_button.hide()
            widget = tab.section.config_widget_by_key['Bark Notification']
            widget.switch_button.setChecked(True)
            assert not tab.section.reset_button.isHidden(), 'provider change must expose Reset'
            assert not tab.section.config_widget_by_key['Bark Server URL'].isHidden()
            assert tab.section.config_widget_by_key['Discord Webhook'].isHidden()

            from PySide6.QtCore import Qt
            from src.trigger_branches import TriggerBranch
            branch = TriggerBranch('辅助战斗')
            header = branch.header
            assert header.objectName() == 'triggerBranchHeader'
            assert header.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            assert header.arrowType() == Qt.ArrowType.NoArrow, 'native menu-style arrow must not be used'
            assert not header.icon().isNull(), 'collapsible branch needs a real chevron icon'
            assert header.property('expanded') is True
            down_key = header.icon().cacheKey()
            header.setChecked(False)
            assert branch._expanded is False and branch.body.isHidden()
            assert header.property('expanded') is False
            assert header.icon().cacheKey() != down_key, 'collapsed branch must show a right-pointing chevron'
            right_key = header.icon().cacheKey()
            branch.set_expanded(True)
            assert header.isChecked() and not branch.body.isHidden()
            assert header.icon().cacheKey() != right_key, 'expanded branch must show a down-pointing chevron'
            print('UI_POLISH_OK')
            """
        )
        env = os.environ.copy()
        env['QT_QPA_PLATFORM'] = 'offscreen'
        env['PYTHONIOENCODING'] = 'utf-8'
        result = subprocess.run(
            [sys.executable, '-c', script],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=90,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + '\n' + result.stderr)
        self.assertIn('UI_POLISH_OK', result.stdout)


if __name__ == '__main__':
    unittest.main()
