import unittest
from unittest.mock import Mock, patch

from src.run_controls import stop_tasks, toggle_pause
from src.run_coordinator import (
    TOGGLE_PAUSED,
    TOGGLE_UNAVAILABLE,
)


class TestRunControls(unittest.TestCase):
    def setUp(self):
        self.run = Mock(exclusive_owner=None)
        self.run.exit_event.is_set.return_value = False
        self.current, self.queued, self.idle = Mock(enabled=True), Mock(enabled=True), Mock(enabled=False)
        self.run.onetime_tasks = [self.current, self.queued, self.idle]
        self.controller = Mock(starting=False)

    def test_stop_pauses_and_cancels_only_enabled_one_time_tasks(self):
        stop_tasks(self.run, self.controller)
        self.controller.cancel_start.assert_not_called()
        # Once before cancelling, and again after task.unpause() calls
        # executor.start(), so the explicit stop leaves the run paused.
        self.assertEqual(self.run.pause.call_count, 2)
        self.assertEqual(self.run.method_calls[-1][0], "pause")
        self.run.stop.assert_not_called()
        self.run.stop_current_task.assert_not_called()
        for task in (self.current, self.queued):
            task.disable.assert_called_once()
            task.unpause.assert_called_once()
        self.idle.disable.assert_not_called()

    def test_cancel_launch(self):
        self.controller.starting = True
        stop_tasks(self.run, self.controller)
        self.controller.cancel_start.assert_called_once()
        self.assertEqual(self.run.pause.call_count, 2)

    def test_leave_exclusive_runs_and_shutdown_alone(self):
        self.controller.starting = True
        self.run.exclusive_owner = 'MCP'
        stop_tasks(self.run, self.controller)
        self.run.exclusive_owner = None
        self.run.exit_event.is_set.return_value = True
        stop_tasks(self.run, self.controller)
        self.run.pause.assert_not_called()
        self.controller.cancel_start.assert_not_called()
        self.current.disable.assert_not_called()

    def test_toggle_pause_delegates_to_coordinator_without_stopping(self):
        coordinator = Mock()
        coordinator.toggle_pause.return_value = TOGGLE_PAUSED
        with patch(
            "src.run_controls.run_coordinator_for", return_value=coordinator
        ) as lookup:
            self.assertEqual(toggle_pause(self.run), TOGGLE_PAUSED)
        lookup.assert_called_once_with(self.run)
        coordinator.toggle_pause.assert_called_once_with()
        self.run.pause.assert_not_called()
        self.run.start.assert_not_called()
        self.run.stop.assert_not_called()
        self.current.disable.assert_not_called()

    def test_toggle_pause_without_executor_or_coordinator_is_visible_and_inert(self):
        with patch("src.run_controls.logger") as log:
            self.assertEqual(toggle_pause(None), TOGGLE_UNAVAILABLE)
            self.assertTrue(log.info.called)
        with patch(
            "src.run_controls.run_coordinator_for", return_value=None
        ), patch("src.run_controls.logger") as log:
            self.assertEqual(toggle_pause(self.run), TOGGLE_UNAVAILABLE)
            self.assertTrue(any("F10" in str(c.args[0]) for c in log.info.call_args_list))
        self.run.pause.assert_not_called()
