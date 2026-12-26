import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok.device.interaction_methods import (
    PostMessageInteraction as FrameworkPostMessageInteraction,
)

from src import game_focus
from src.tasks.AutoBattleTask import AutoBattleTask
from src.tasks.AutoLoginTask import AutoLoginTask
from src.tasks.AutoSkipStoryTask import AutoSkipStoryTask
from src.tasks.GameTriggerTask import GameTriggerTask


class PostMessageInteraction(FrameworkPostMessageInteraction):
    def __init__(self):
        self.on_run = Mock()


class TestGameFocus(unittest.TestCase):
    def test_focus_calls_interaction_on_run(self):
        interaction = Mock()
        executor = SimpleNamespace(interaction=interaction)
        self.assertTrue(game_focus.focus_game_window(executor))
        interaction.on_run.assert_called_once_with()

    def test_focus_skips_without_interaction(self):
        self.assertFalse(game_focus.focus_game_window(SimpleNamespace(interaction=None)))
        self.assertFalse(game_focus.focus_game_window(SimpleNamespace()))

    def test_focus_swallows_interaction_errors(self):
        interaction = Mock()
        interaction.on_run.side_effect = RuntimeError('focus failed')
        self.assertFalse(game_focus.focus_game_window(SimpleNamespace(interaction=interaction)))

    def test_background_interaction_never_steals_foreground(self):
        interaction = PostMessageInteraction()
        executor = SimpleNamespace(interaction=interaction)
        self.assertFalse(game_focus.focus_game_window(executor))
        interaction.on_run.assert_not_called()

    def test_installed_start_focuses_after_success(self):
        interaction = Mock()
        executor = SimpleNamespace(interaction=interaction)
        controller = SimpleNamespace(do_start=Mock(return_value=True))
        game_focus.install_task_focus(controller)
        with patch.object(game_focus, 'og', SimpleNamespace(executor=executor)):
            self.assertTrue(controller.do_start(task='task', from_queue=True))
        interaction.on_run.assert_called_once_with()

    def test_installed_start_does_not_focus_on_failure(self):
        interaction = Mock()
        executor = SimpleNamespace(interaction=interaction)
        controller = SimpleNamespace(do_start=Mock(return_value=False))
        game_focus.install_task_focus(controller)
        with patch.object(game_focus, 'og', SimpleNamespace(executor=executor)):
            self.assertFalse(controller.do_start(task='task'))
        interaction.on_run.assert_not_called()

    def test_installed_start_without_task_does_not_focus(self):
        interaction = Mock()
        executor = SimpleNamespace(interaction=interaction)
        original = Mock(return_value=True)
        controller = SimpleNamespace(do_start=original)
        game_focus.install_task_focus(controller)
        with patch.object(game_focus, 'og', SimpleNamespace(executor=executor)):
            self.assertTrue(controller.do_start())
        original.assert_called_once_with(None, exit_after=False, from_queue=False)
        interaction.on_run.assert_not_called()

    def test_installed_start_focuses_for_zero_task_index(self):
        interaction = Mock()
        executor = SimpleNamespace(interaction=interaction)
        controller = SimpleNamespace(do_start=Mock(return_value=True))
        game_focus.install_task_focus(controller)
        with patch.object(game_focus, 'og', SimpleNamespace(executor=executor)):
            self.assertTrue(controller.do_start(task=0))
        interaction.on_run.assert_called_once_with()

    def test_wrapped_start_forwards_arguments_and_result(self):
        original = Mock(return_value='ok')
        controller = SimpleNamespace(do_start=original)
        game_focus.install_task_focus(controller)
        with patch.object(game_focus, 'focus_game_window') as focus:
            self.assertEqual(controller.do_start('task', exit_after=True, from_queue=True), 'ok')
        original.assert_called_once_with('task', exit_after=True, from_queue=True)
        focus.assert_called_once_with()

    def test_only_explicit_task_start_restores_and_focuses_game(self):
        from src import quick_launch

        controller = SimpleNamespace(starting=False, _active_task=None)
        controller.start_device = Mock(return_value=True)

        def do_start(task=None, exit_after=False, from_queue=False):
            controller.starting = True
            controller._active_task = task
            try:
                return controller.start_device(initial_refresh_done=True)
            finally:
                controller._active_task = None
                controller.starting = False

        controller.do_start = do_start
        interaction = Mock()
        executor = SimpleNamespace(interaction=interaction)
        manager = SimpleNamespace(
            get_preferred_device=lambda: {'device': 'windows', 'connected': True},
            uses_child_session=lambda: False,
        )
        quick_launch.install_game_launch(controller)
        game_focus.install_task_focus(controller)
        with (
            patch.object(game_focus, 'og', SimpleNamespace(executor=executor)),
            patch.object(__import__('ok').og, 'device_manager', manager),
            patch.object(quick_launch, 'restore_game_window') as restore,
            patch.object(quick_launch, 'is_game_running', return_value=True),
        ):
            self.assertTrue(controller.do_start())
            restore.assert_not_called()
            interaction.on_run.assert_not_called()

            self.assertTrue(controller.do_start(task='task'))
            restore.assert_called_once_with()
            interaction.on_run.assert_called_once_with()


class TestTriggerSwitchFocus(unittest.TestCase):
    def make_trigger(self, enabled=False):
        task = object.__new__(GameTriggerTask)
        task._enabled = enabled
        task.config = {'_enabled': enabled}
        task.capture_config = None
        task.info = {}
        task._executor = Mock()
        return task

    def test_enabling_trigger_does_not_focus_but_keeps_enable_behavior(self):
        task = self.make_trigger()
        with (
            patch('src.compat.ok_script.trigger_contract.communicate') as communicate,
            patch('src.compat.ok_script.trigger_contract.logger') as logger,
        ):
            task.enable()
        task.executor.interaction.on_run.assert_not_called()
        task.executor.enqueue_onetime_task.assert_called_once_with(task)
        self.assertTrue(task.enabled)
        self.assertTrue(task.config['_enabled'])
        communicate.task.emit.assert_called_once_with(task)
        logger.info.assert_called_once_with(f'enabled task {task}')

    def test_enabling_trigger_twice_does_not_enqueue_again_or_focus(self):
        task = self.make_trigger(enabled=True)
        with patch('src.compat.ok_script.trigger_contract.communicate') as communicate:
            task.enable()
        task.executor.interaction.on_run.assert_not_called()
        task.executor.enqueue_onetime_task.assert_not_called()
        self.assertTrue(task.config['_enabled'])
        communicate.task.emit.assert_called_once_with(task)

    def test_disabling_trigger_does_not_focus(self):
        task = self.make_trigger(enabled=True)
        with patch('ok.task.task.communicate'):
            task.disable()
        task.executor.interaction.on_run.assert_not_called()
        self.assertFalse(task.enabled)
        self.assertFalse(task.config['_enabled'])

    def test_all_registered_triggers_use_non_focusing_base(self):
        for task_class in (
            AutoBattleTask,
            AutoLoginTask,
            AutoSkipStoryTask,
        ):
            with self.subTest(task=task_class.__name__):
                self.assertTrue(issubclass(task_class, GameTriggerTask))


if __name__ == '__main__':
    unittest.main()
