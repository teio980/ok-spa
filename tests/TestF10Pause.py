"""F10 global pause/resume behaviour (pause is not stop)."""
from __future__ import annotations

import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.compat.ok_script.run_registry import unregister_run_hooks
from src.held_inputs import held_controls, mark_held, register_pause_listener
from src.run_controls import stop_tasks
from src.run_coordinator import (
    PAUSE_DEBUG,
    PAUSE_EXCLUSIVE,
    PAUSE_FOCUS,
    PAUSE_HOTKEY,
    PAUSE_MANUAL,
    PAUSE_STARTING,
    PAUSE_TASK,
    TOGGLE_FAILED,
    TOGGLE_HELD,
    TOGGLE_IDLE,
    TOGGLE_PAUSED,
    TOGGLE_RESUMED,
    TOGGLE_UNAVAILABLE,
    RunCoordinator,
)
from src.runtime_clock import ActiveClock, timing_paused, wait_while_paused
from tests.TestFocusPause import FakeExecutor
from tests.TestRunCoordinator import StoppableTask


class F10PauseTests(unittest.TestCase):
    def make(self, focus=True, start_controller=None, clock=True):
        executor = FakeExecutor()
        task = StoppableTask(executor)
        executor.current_task = task
        executor.onetime_tasks = [task]
        state = {"focus": focus}
        coordinator = RunCoordinator(
            executor,
            start_controller,
            window_getter=lambda _executor: state["focus"],
            clock=ActiveClock(executor.time) if clock else None,
        )
        self.addCleanup(unregister_run_hooks, executor)
        executor.controller = coordinator
        return executor, task, coordinator, state

    def test_first_f10_pauses_second_resumes_without_stopping_or_replaying(self):
        executor, task, coordinator, _state = self.make()
        with patch("src.run_coordinator.release_held_inputs") as release, patch(
            "src.run_coordinator.invalidate_foreground_tickets"
        ) as invalidate:
            self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)

        self.assertTrue(executor.paused)
        self.assertTrue(coordinator.hotkey_paused)
        self.assertFalse(coordinator.auto_paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset({PAUSE_HOTKEY}))
        self.assertTrue(coordinator.clock.paused)
        self.assertTrue(timing_paused(executor=executor))
        self.assertTrue(executor.blocked_by_pause())
        self.assertEqual(executor.pause_calls, [True])
        self.assertEqual(executor.start_calls, [])
        self.assertTrue(task.enabled)
        self.assertIs(executor.current_task, task)
        self.assertIs(executor.onetime_tasks[0], task)
        invalidate.assert_called_once_with("pause")
        release.assert_called_once_with(executor)

        frozen = coordinator.clock.now()
        executor.time.value += 60.0
        self.assertEqual(coordinator.clock.now(), frozen)

        invalidate.reset_mock()
        release.reset_mock()
        with patch("src.run_coordinator.release_held_inputs") as release2, patch(
            "src.run_coordinator.invalidate_foreground_tickets"
        ) as invalidate2:
            self.assertEqual(coordinator.toggle_pause(), TOGGLE_RESUMED)
        self.assertFalse(executor.paused)
        self.assertFalse(coordinator.hotkey_paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset())
        self.assertEqual(coordinator.clock.now(), frozen)
        self.assertEqual(executor.start_calls, [True])
        self.assertEqual(executor.pause_calls, [True])
        release2.assert_not_called()
        invalidate2.assert_not_called()

        executor.time.value += 5.0
        self.assertEqual(coordinator.clock.now(), frozen + 5.0)
        self.assertFalse(coordinator.clock.paused)
        for _ in range(3):
            self.assertFalse(coordinator.tick())
        self.assertEqual(executor.start_calls, [True])
        self.assertEqual(executor.pause_calls, [True])
        self.assertIs(executor.current_task, task)

    def test_focus_and_f10_are_independent_reasons(self):
        executor, task, coordinator, state = self.make(focus=True)
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)
        self.assertEqual(coordinator.pause_reasons(), frozenset({PAUSE_HOTKEY}))

        state["focus"] = False
        self.assertTrue(coordinator.tick())
        self.assertEqual(
            coordinator.pause_reasons(), frozenset({PAUSE_HOTKEY, PAUSE_FOCUS})
        )
        self.assertIs(coordinator.owned_task, task)

        # Clearing F10 while focus is still away clears only F10.
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_HELD)
        self.assertFalse(coordinator.hotkey_paused)
        self.assertTrue(coordinator.auto_paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset({PAUSE_FOCUS}))
        self.assertTrue(executor.paused)
        self.assertTrue(coordinator.clock.paused)
        self.assertEqual(executor.start_calls, [])

        # Focus returning releases the remaining owned reason.
        state["focus"] = True
        self.assertTrue(coordinator.tick())
        self.assertFalse(executor.paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset())
        self.assertEqual(executor.start_calls, [True])
        self.assertFalse(coordinator.clock.paused)

    def test_f10_does_not_remove_an_existing_focus_pause(self):
        executor, _task, coordinator, state = self.make(focus=True)
        self.assertFalse(coordinator.tick())
        state["focus"] = False
        self.assertTrue(coordinator.tick())
        self.assertEqual(coordinator.pause_reasons(), frozenset({PAUSE_FOCUS}))

        self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)
        self.assertEqual(
            coordinator.pause_reasons(), frozenset({PAUSE_FOCUS, PAUSE_HOTKEY})
        )
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_HELD)
        self.assertEqual(coordinator.pause_reasons(), frozenset({PAUSE_FOCUS}))
        self.assertTrue(executor.paused)
        self.assertEqual(executor.start_calls, [])

        state["focus"] = True
        self.assertTrue(coordinator.tick())
        self.assertFalse(executor.paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset())
        self.assertEqual(executor.start_calls, [True])

    def test_manual_pause_is_preserved_when_f10_is_cleared(self):
        executor, _task, coordinator, _state = self.make()
        executor.paused = True  # UI/manual pause, not owned by coordinator
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)
        self.assertEqual(
            coordinator.pause_reasons(), frozenset({PAUSE_MANUAL, PAUSE_HOTKEY})
        )
        self.assertTrue(coordinator.clock.paused)

        self.assertEqual(coordinator.toggle_pause(), TOGGLE_HELD)
        self.assertFalse(coordinator.hotkey_paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset({PAUSE_MANUAL}))
        self.assertTrue(executor.paused)
        self.assertTrue(coordinator.clock.paused)
        self.assertEqual(executor.start_calls, [])
        for _ in range(3):
            executor.time.value += 30.0
            self.assertFalse(coordinator.tick())
        self.assertTrue(executor.paused)
        self.assertEqual(executor.start_calls, [])

    def test_task_pause_blocks_resume_after_f10_cleared(self):
        executor, task, coordinator, _state = self.make()
        task.paused = True
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)
        self.assertEqual(
            coordinator.pause_reasons(), frozenset({PAUSE_HOTKEY, PAUSE_TASK})
        )
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_HELD)
        self.assertFalse(coordinator.hotkey_paused)
        self.assertIn(PAUSE_TASK, coordinator.pause_reasons())
        self.assertTrue(executor.paused)
        self.assertTrue(coordinator.clock.paused)
        self.assertEqual(executor.start_calls, [])

        # A later explicit user resume is ordinary external/manual resume.
        task.paused = False
        executor.paused = False
        self.assertFalse(coordinator.tick())
        self.assertFalse(coordinator.clock.paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset())
        self.assertEqual(executor.start_calls, [])

    def test_exclusive_starting_and_debug_block_f10_resume(self):
        cases = (
            ("exclusive", lambda ex, ctl: setattr(ex, "exclusive_owner", "mcp"), PAUSE_EXCLUSIVE),
            ("starting", lambda ex, ctl: setattr(ctl, "starting", True), PAUSE_STARTING),
            ("debug", lambda ex, ctl: setattr(ex, "debug_mode", True), PAUSE_DEBUG),
        )
        for label, prepare, reason in cases:
            with self.subTest(label=label):
                holder = SimpleNamespace(starting=False)
                executor, _task, coordinator, _state = self.make(
                    start_controller=holder
                )
                self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)
                prepare(executor, holder)
                self.assertEqual(coordinator.toggle_pause(), TOGGLE_HELD)
                self.assertFalse(coordinator.hotkey_paused)
                self.assertIn(reason, coordinator.pause_reasons())
                self.assertTrue(executor.paused)
                self.assertTrue(coordinator.clock.paused)
                self.assertEqual(executor.start_calls, [])

    def test_exit_clears_f10_without_calling_start(self):
        executor, _task, coordinator, _state = self.make()
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)
        executor.exit_event.set()
        self.assertFalse(coordinator.tick())
        self.assertFalse(coordinator.hotkey_paused)
        self.assertNotIn(PAUSE_HOTKEY, coordinator.pause_reasons())
        self.assertTrue(executor.paused)
        self.assertTrue(coordinator.clock.paused)
        self.assertEqual(executor.start_calls, [])
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_UNAVAILABLE)
        self.assertEqual(executor.start_calls, [])
        self.assertEqual(executor.pause_calls, [True])

    def test_stop_hotkey_clears_f10_and_keeps_manual_stop_pause(self):
        executor, task, coordinator, state = self.make(focus=False)
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)
        frozen = coordinator.clock.now()
        self.assertTrue(stop_tasks(executor, None))

        self.assertFalse(task.enabled)
        self.assertFalse(coordinator.hotkey_paused)
        self.assertFalse(coordinator.auto_paused)
        self.assertNotIn(PAUSE_HOTKEY, coordinator.pause_reasons())
        self.assertIn(PAUSE_MANUAL, coordinator.pause_reasons())
        self.assertTrue(executor.paused)
        self.assertTrue(coordinator.clock.paused)
        # The one start call is Task.unpause() during stop, then stop re-pauses.
        self.assertEqual(executor.start_calls, [True])
        self.assertEqual(coordinator.clock.now(), frozen)

        state["focus"] = True
        for _ in range(3):
            executor.time.value += 10.0
            self.assertFalse(coordinator.tick())
        self.assertEqual(executor.start_calls, [True])
        self.assertTrue(executor.paused)
        self.assertEqual(coordinator.clock.now(), frozen)

    def test_f10_releases_held_keys_and_listeners_once(self):
        executor, task, coordinator, _state = self.make()
        calls = []
        register_pause_listener(task, lambda: calls.append("pause"))
        mark_held(task, "key", "space")
        mark_held(task, "mouse", "left")
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)
        self.assertEqual(executor.interaction.key_releases, ["left", "space"])
        self.assertEqual(held_controls(executor), frozenset())
        self.assertEqual(calls, ["pause"])

        executor.interaction.key_releases.clear()
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_RESUMED)
        self.assertEqual(executor.interaction.key_releases, [])
        self.assertEqual(calls, ["pause"])

    def test_f10_ignored_with_no_active_task_without_side_effects(self):
        executor, task, coordinator, _state = self.make()
        task.enabled = False
        executor.current_task = None
        with patch("src.run_coordinator.release_held_inputs") as release, patch(
            "src.run_coordinator.invalidate_foreground_tickets"
        ) as invalidate, patch("src.run_coordinator.logger") as log:
            self.assertEqual(coordinator.toggle_pause(), TOGGLE_IDLE)
        self.assertEqual(executor.pause_calls, [])
        self.assertEqual(executor.start_calls, [])
        self.assertFalse(executor.paused)
        self.assertFalse(coordinator.clock.paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset())
        release.assert_not_called()
        invalidate.assert_not_called()
        self.assertTrue(
            any("no active task" in str(call.args[0]) for call in log.info.call_args_list)
        )

    def test_single_task_disabled_keeps_f10_until_no_active_task_remains(self):
        executor, task, coordinator, _state = self.make()
        trigger = SimpleNamespace(enabled=True, should_trigger=lambda: True)
        queued = SimpleNamespace(enabled=True)
        executor.trigger_tasks = [trigger]
        executor.onetime_task_queue = [queued]
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)

        task.enabled = False
        executor.current_task = None
        executor.onetime_tasks = [task]
        self.assertFalse(coordinator.tick())
        self.assertTrue(coordinator.hotkey_paused)
        self.assertTrue(executor.paused)
        self.assertEqual(executor.start_calls, [])

        trigger.enabled = False
        self.assertFalse(coordinator.tick())
        self.assertTrue(coordinator.hotkey_paused, "queued task is still active")

        queued.enabled = False
        self.assertTrue(coordinator.tick())
        self.assertFalse(coordinator.hotkey_paused)
        self.assertFalse(executor.paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset())
        self.assertEqual(executor.start_calls, [True])
        self.assertFalse(coordinator.clock.paused)

    def test_waiting_action_runs_once_after_resume_and_is_not_replayed(self):
        executor, task, coordinator, _state = self.make()
        calls = []
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)
        worker = threading.Thread(
            target=lambda: (wait_while_paused(task, poll=0.005), calls.append("click")),
            daemon=True,
        )
        worker.start()
        try:
            time.sleep(0.05)
            self.assertEqual(calls, [])
            self.assertEqual(coordinator.toggle_pause(), TOGGLE_RESUMED)
            worker.join(1.0)
            self.assertFalse(worker.is_alive())
        finally:
            if worker.is_alive():
                executor.paused = False
                worker.join(1.0)
        self.assertEqual(calls, ["click"])
        for _ in range(3):
            executor.time.value += 1.0
            coordinator.tick()
        self.assertEqual(calls, ["click"])
        self.assertEqual(executor.start_calls, [True])

    def test_pause_failure_rolls_back_f10_reason_and_clock(self):
        executor, _task, coordinator, _state = self.make()

        def fail():
            raise RuntimeError("pause unavailable")

        executor.pause = fail
        with patch("src.run_coordinator.release_held_inputs") as release, patch(
            "src.run_coordinator.invalidate_foreground_tickets"
        ) as invalidate, patch("src.run_coordinator.logger") as log:
            self.assertEqual(coordinator.toggle_pause(), TOGGLE_FAILED)
        self.assertFalse(coordinator.hotkey_paused)
        self.assertFalse(executor.paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset())
        self.assertFalse(coordinator.clock.paused)
        self.assertEqual(executor.start_calls, [])
        release.assert_not_called()
        invalidate.assert_not_called()
        self.assertTrue(log.error.called)

    def test_pause_that_does_not_take_effect_is_a_visible_failure(self):
        executor, _task, coordinator, _state = self.make()
        executor.pause = lambda: executor.pause_calls.append(True)
        with patch("src.run_coordinator.release_held_inputs") as release, patch(
            "src.run_coordinator.invalidate_foreground_tickets"
        ) as invalidate, patch("src.run_coordinator.logger") as log:
            self.assertEqual(coordinator.toggle_pause(), TOGGLE_FAILED)
        self.assertFalse(executor.paused)
        self.assertFalse(coordinator.hotkey_paused)
        self.assertFalse(coordinator.clock.paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset())
        release.assert_not_called()
        invalidate.assert_not_called()
        self.assertTrue(log.error.called)

    def test_external_resume_clears_f10_ownership_without_fighting_it(self):
        executor, _task, coordinator, _state = self.make()
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)
        executor.start()  # user pressed F9 / the run-bar resume
        self.assertEqual(executor.start_calls, [True])
        self.assertFalse(coordinator.tick())
        self.assertFalse(coordinator.hotkey_paused)
        self.assertEqual(coordinator.pause_reasons(), frozenset())
        self.assertFalse(executor.paused)
        self.assertFalse(coordinator.clock.paused)
        self.assertEqual(executor.start_calls, [True])
        self.assertEqual(executor.pause_calls, [True])

        # A later F10 is a fresh pause, not a stale resume of the old one.
        self.assertEqual(coordinator.toggle_pause(), TOGGLE_PAUSED)
        self.assertEqual(executor.pause_calls, [True, True])


if __name__ == "__main__":
    unittest.main()
