"""Offline tests for the shared input guard."""
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ok.device.interaction_methods import (
    PostMessageInteraction as FrameworkPostMessageInteraction,
    PyDirectInteraction as FrameworkPyDirectInteraction,
    PynputInteraction as FrameworkPynputInteraction,
)
from ok.device.interaction_methods.child_session import (
    ChildSessionInteraction as FrameworkChildSessionInteraction,
)

from src.estate import ESTATE, INCOME, EstateAction
from src.combat_input import send_lock_click
from src.input_guard import (
    GuardDecision,
    InputGuard,
    held_user_controls,
    is_background_interaction,
    is_child_session_interaction,
)
from src.tasks.foreground import ForegroundGuard

class TestInputGuard(unittest.TestCase):
    def guard(self, *, stopped=False, foreground=True, controls=()):
        return InputGuard(stopped=lambda: stopped, foreground=lambda: foreground,
                          user_controls=lambda: controls)

    def test_allows_when_running_in_foreground_and_user_idle(self):
        decision = self.guard().check()
        self.assertTrue(decision.ok)
        self.assertEqual((decision.code, decision.detail), ("", ""))

    def test_stopped_task_denies_input(self):
        decision = self.guard(stopped=True).check()
        self.assertFalse(decision.ok)
        self.assertEqual(decision.code, "stopped")
        self.assertIn("no further input", decision.detail)

    def test_background_window_denies_input(self):
        decision = self.guard(foreground=False).check()
        self.assertFalse(decision.ok)
        self.assertEqual(decision.code, "not_foreground")
        self.assertIn("no input", decision.detail)

    def test_held_modifier_or_mouse_button_denies_input(self):
        decision = self.guard(controls=("Shift", "Left mouse button")).check()
        self.assertFalse(decision.ok)
        self.assertEqual(decision.code, "user_busy")
        self.assertIn("Shift", decision.detail)
        self.assertIn("Left mouse button", decision.detail)

    def test_probe_failure_fails_closed(self):
        def boom():
            raise RuntimeError("probe failed")
        guard = InputGuard(stopped=lambda: False, foreground=lambda: True, user_controls=boom)
        decision = guard.check()
        self.assertFalse(decision.ok)
        self.assertEqual(decision.code, "guard_error")
        self.assertIn("no input", decision.detail)

    def test_held_user_controls_returns_names(self):
        self.assertIsInstance(held_user_controls(), tuple)


class TestStationaryClickSupport(unittest.TestCase):
    def test_only_real_foreground_backends_click_at_the_current_cursor(self):
        from src.combat_input import supports_stationary_click

        class DerivedPynput(FrameworkPynputInteraction):
            pass

        # Borrowing a framework class name/module must not qualify a stand-in.
        impostor = type("PynputInteraction", (), {
            "__module__": "ok.device.interaction_methods.pynput",
        })

        self.assertTrue(supports_stationary_click(
            object.__new__(FrameworkPynputInteraction)))
        self.assertTrue(supports_stationary_click(
            object.__new__(FrameworkPyDirectInteraction)))
        self.assertTrue(supports_stationary_click(object.__new__(DerivedPynput)))
        self.assertFalse(supports_stationary_click(impostor()))
        self.assertFalse(supports_stationary_click(None))
        self.assertFalse(supports_stationary_click(Mock()))
        self.assertFalse(supports_stationary_click(
            object.__new__(FrameworkPostMessageInteraction)))
        self.assertFalse(supports_stationary_click(
            object.__new__(FrameworkChildSessionInteraction)))


class TestInteractionBackendContract(unittest.TestCase):
    """Pins the ok-script 3.0.31 classes the compatibility classifier relies on."""

    def test_pinned_ok_script_exports_are_interaction_classes(self):
        from importlib.metadata import version

        from ok.device.interaction_methods.base import BaseInteraction
        from src.compat.ok_script.interactions import _backend_classes

        self.assertEqual(version("ok-script"), "3.0.31")
        classes = _backend_classes()
        self.assertIsNotNone(classes)
        for key in ("pynput", "pydirect", "post_message", "child_session"):
            self.assertTrue(issubclass(classes[key], BaseInteraction), key)

    def test_missing_framework_classes_fail_closed(self):
        from src.compat.ok_script import interactions

        with patch.object(interactions, "_backend_classes", return_value=None):
            self.assertFalse(interactions.is_foreground_interaction(object()))
            self.assertFalse(interactions.is_pydirect_interaction(object()))
            self.assertFalse(interactions.is_background_interaction(object()))
            self.assertFalse(interactions.is_child_session_interaction(object()))


class ForegroundClickDouble:
    """Records ok-script-style click calls; subclasses set the backend path."""

    def __init__(self, clickable=True, error=None):
        self._clickable = clickable
        self.error = error
        self.clicks = []

    def clickable(self):
        return self._clickable

    def click(self, x=-1, y=-1, key="left", down_time=0.01, **kwargs):
        self.clicks.append((x, y, key, down_time))
        if self.error is not None:
            raise self.error


class PynputInteraction(ForegroundClickDouble, FrameworkPynputInteraction):

    def __init__(self, clickable=True, error=None, controller=None):
        super().__init__(clickable, error)
        self.controller = controller or Mock()

    def _key_controller(self, key):
        return self.controller, ("parsed", key)


class PyDirectInteraction(ForegroundClickDouble, FrameworkPyDirectInteraction):
    """PyDirect double: records clicks; failure release is patched separately."""


class TestForegroundLockClick(unittest.TestCase):
    """Target-lock / prompt clicks go through ok-script's public click API."""

    def send(self, button="middle", interaction=None, **kwargs):
        with patch("src.input_guard.held_user_controls", return_value=()):
            return send_lock_click(button, interaction=interaction, **kwargs)

    def test_pynput_lock_click_uses_framework_click_at_the_current_cursor(self):
        interaction = PynputInteraction()
        self.assertTrue(self.send(
            "middle", interaction=interaction, hold_seconds=0.07, stopped=lambda: False))
        self.assertEqual(interaction.clicks, [(-1, -1, "middle", 0.07)])

    def test_pydirect_lock_click_uses_framework_click_for_the_middle_button(self):
        interaction = PyDirectInteraction()
        self.assertTrue(self.send(
            "middle", interaction=interaction, hold_seconds=0.07, stopped=lambda: False))
        self.assertEqual(interaction.clicks, [(-1, -1, "middle", 0.07)])
        self.assertTrue(self.send(
            "right", interaction=interaction, stopped=lambda: False))
        self.assertEqual(interaction.clicks[-1], (-1, -1, "right", 0.045))

    def test_lock_click_is_refused_once_the_task_is_stopped_or_disabled(self):
        from src.task_control import task_stopped

        tasks = (
            SimpleNamespace(exit_is_set=lambda: True, enabled=True),
            SimpleNamespace(exit_is_set=lambda: False, enabled=False),
        )
        for task in tasks:
            with self.subTest(task=task):
                interaction = PynputInteraction()
                self.assertFalse(self.send(
                    interaction=interaction, stopped=lambda: task_stopped(task)))
                self.assertEqual(interaction.clicks, [])

    def test_lock_click_is_refused_when_the_game_lost_focus(self):
        interaction = PynputInteraction(clickable=False)
        self.assertFalse(self.send(interaction=interaction, stopped=lambda: False))
        self.assertEqual(interaction.clicks, [])

    def test_lock_click_is_refused_while_the_user_holds_a_control(self):
        interaction = PyDirectInteraction()
        with patch("src.input_guard.held_user_controls", return_value=("Left mouse button",)):
            self.assertFalse(send_lock_click(
                "middle", interaction=interaction, stopped=lambda: False))
        self.assertEqual(interaction.clicks, [])

    def test_lock_click_requires_a_foreground_backend_and_a_stop_check(self):
        for interaction in (None, object(), Mock()):
            with self.subTest(interaction=interaction):
                self.assertFalse(self.send(interaction=interaction, stopped=lambda: False))
        interaction = PynputInteraction()
        self.assertFalse(self.send(interaction=interaction))
        self.assertEqual(interaction.clicks, [])

    def test_failed_pynput_click_is_logged_and_releases_the_button(self):
        controller = Mock()
        interaction = PynputInteraction(error=RuntimeError("focus changed"), controller=controller)
        with patch("src.input_guard.held_user_controls", return_value=()), \
                patch("src.combat_input.logger") as logger:
            sent = send_lock_click(
                "middle", interaction=interaction, hold_seconds=0.07, stopped=lambda: False)
        self.assertFalse(sent)
        self.assertEqual(interaction.clicks, [(-1, -1, "middle", 0.07)])
        controller.release.assert_called_once_with(("parsed", "middle"))
        logger.exception.assert_called_once()

    def test_failed_pydirect_click_releases_the_same_mouse_button_primitive(self):
        import mouse

        interaction = PyDirectInteraction(error=RuntimeError("focus changed"))
        with patch("src.input_guard.held_user_controls", return_value=()), \
                patch.object(mouse, "release") as release, \
                patch("src.combat_input.logger"):
            sent = send_lock_click(
                "middle", interaction=interaction, stopped=lambda: False)
        self.assertFalse(sent)
        release.assert_called_once_with("middle")


class _Window:
    hwnd = 0x1234

    def __init__(self, foreground=True):
        self._foreground = foreground

    def is_foreground(self):
        return self._foreground


class _Task(ForegroundGuard):
    def __init__(self, window=None, interaction=None):
        self.hwnd = window or _Window()
        self.executor = SimpleNamespace(paused=False, interaction=interaction)
        self.stopped = False

    def exit_is_set(self):
        return self.stopped


class TestForegroundGuardWiring(unittest.TestCase):
    def test_foreground_task_checks_real_window_and_user_controls(self):
        task = _Task()
        with patch("src.input_guard.held_user_controls", return_value=()):
            self.assertTrue(task._input_guard_check().ok)
        with patch("src.input_guard.held_user_controls", return_value=("Alt",)):
            decision = task._input_guard_check()
        self.assertFalse(decision.ok)
        self.assertEqual(decision.code, "user_busy")

    def test_failed_probe_or_missing_window_handling(self):
        task = _Task()
        with patch("src.input_guard.held_user_controls", side_effect=RuntimeError("no win32")):
            decision = task._input_guard_check()
        self.assertFalse(decision.ok)
        self.assertEqual(decision.code, "user_busy")  # ("unknown",) is reported as held

        mock_window = SimpleNamespace(hwnd=Mock(), is_foreground=lambda: True)
        self.assertEqual(_Task(mock_window)._user_controls_probe(), ())

    def test_paused_or_hidden_window_denies(self):
        task = _Task()
        task.executor.paused = True
        self.assertEqual(task._input_guard_check().code, "not_foreground")
        task = _Task(_Window(foreground=False))
        self.assertEqual(task._input_guard_check().code, "not_foreground")
        task = _Task()
        task.stopped = True
        self.assertEqual(task._input_guard_check().code, "stopped")
        task = _Task()
        task.enabled = False
        self.assertEqual(task._input_guard_check().code, "stopped")

    def test_post_message_allows_background_window_but_not_paused_task(self):
        interaction = PostMessageInteraction()
        self.assertTrue(is_background_interaction(interaction))
        self.assertFalse(is_background_interaction(object()))
        task = _Task(_Window(foreground=False), interaction=interaction)
        with patch("src.input_guard.held_user_controls", return_value=("Shift",)):
            # 用户在其他窗口按住键不会影响发给后台游戏的窗口消息。
            self.assertTrue(task._input_guard_check().ok)
        task.executor.paused = True
        self.assertEqual(task._input_guard_check().code, "not_foreground")

    def test_post_message_still_respects_user_input_when_game_is_foreground(self):
        task = _Task(_Window(foreground=True), interaction=PostMessageInteraction())
        with patch("src.input_guard.held_user_controls", return_value=("Alt",)):
            self.assertEqual(task._input_guard_check().code, "user_busy")

    def test_send_lock_click_posts_move_and_middle_button_hold(self):
        interaction = PostMessageInteraction()
        send_lock_click("middle", hold_seconds=0, interaction=interaction)
        self.assertEqual(interaction.events, [
            ("move", 960, 540), ("mouse_down", "middle"), ("mouse_up", "middle"),
        ])

    def test_send_lock_click_reads_real_capture_size(self):
        interaction = PostMessageInteraction()
        del PostMessageInteraction.width
        try:
            interaction.capture = SimpleNamespace(width=2304, height=1296)
            send_lock_click("middle", hold_seconds=0, interaction=interaction)
        finally:
            PostMessageInteraction.width = 1920
        self.assertEqual(interaction.events[0], ("move", 1152, 648))

    def test_background_training_turn_posts_mouse_moves(self):
        from src.training_flow import TrainingFlow
        interaction = PostMessageInteraction()
        interaction.capture = SimpleNamespace(width=1920, height=1080)
        task = SimpleNamespace(executor=SimpleNamespace(interaction=interaction))
        flow = TrainingFlow(task, SimpleNamespace(foreground=Mock(side_effect=AssertionError), sleep=Mock()),
                            "实战锻炼", Mock())
        flow._turn("right_small")
        self.assertEqual(interaction.events, [("move", 960, 540), ("move", 1560, 540)])
        flow._turn("left")
        self.assertEqual(interaction.events[-2:], [("move", 1808, 540), ("move", 8, 540)])


class PostMessageInteraction(FrameworkPostMessageInteraction):
    """Minimal double for ok-script's background backend (no Win32 calls)."""
    width = 1920
    height = 1080

    def __init__(self):
        self.events = []

    def move(self, x, y):
        self.events.append(("move", x, y))

    def mouse_down(self, key="left"):
        self.events.append(("mouse_down", key))

    def mouse_up(self, key="left"):
        self.events.append(("mouse_up", key))


class TestChildSessionSupport(unittest.TestCase):
    """ok-script's ChildSession backend acts inside the child session, not on the host."""

    def test_child_session_interaction_is_matched_by_class_path(self):
        self.assertTrue(is_child_session_interaction(ChildSessionInteraction()))
        self.assertFalse(is_child_session_interaction(PostMessageInteraction()))
        self.assertFalse(is_child_session_interaction(object()))
        self.assertFalse(is_child_session_interaction(None))

    def test_send_lock_click_uses_agent_instead_of_host_pynput(self):
        interaction = ChildSessionInteraction()
        interaction.capture = SimpleNamespace(width=2304, height=1296)
        # Any attempt to import pynput would fail: the host mouse must not be used.
        with patch.dict(sys.modules, {"pynput": None, "pynput.mouse": None}):
            send_lock_click("middle", hold_seconds=0, interaction=interaction)
            send_lock_click("right", hold_seconds=0, interaction=interaction)
        self.assertEqual(interaction.events, [
            ("move", 1152, 648), ("mouse_down", "middle"), ("mouse_up", "middle"),
            ("move", 1152, 648), ("mouse_down", "right"), ("mouse_up", "right"),
        ])

    def test_child_session_training_turn_moves_the_cursor_inside_the_child_session(self):
        from src.training_flow import TrainingFlow

        interaction = ChildSessionInteraction()
        interaction.capture = SimpleNamespace(width=1920, height=1080)
        guard = Mock()
        task = SimpleNamespace(executor=SimpleNamespace(interaction=interaction))
        flow = TrainingFlow(
            task,
            SimpleNamespace(foreground=Mock(side_effect=AssertionError), sleep=Mock()),
            "实战锻炼", guard,
        )
        flow._turn("right_small")
        self.assertEqual(interaction.events, [("move", 960, 540), ("move_relative", 600, 0)])
        flow._turn("left")
        self.assertEqual(interaction.events[-2:], [("move", 1808, 540), ("move_relative", -1800, 0)])
        # Guarded before and after each turn, exactly like the host foreground path.
        self.assertEqual(guard.call_count, 4)

    def test_child_session_training_turn_refuses_a_non_16_9_capture(self):
        from src.training_flow import TrainingFlow

        interaction = ChildSessionInteraction()
        interaction.capture = SimpleNamespace(width=1920, height=1200)
        task = SimpleNamespace(executor=SimpleNamespace(interaction=interaction))
        flow = TrainingFlow(
            task,
            SimpleNamespace(foreground=Mock(side_effect=AssertionError), sleep=Mock()),
            "实战锻炼", Mock(),
        )
        with self.assertRaisesRegex(RuntimeError, "16:9"):
            flow._turn("right")
        self.assertEqual(interaction.events, [])


class ChildSessionInteraction(FrameworkChildSessionInteraction):
    """Minimal double for ok-script's child-session backend (no agent calls)."""

    def __init__(self):
        self.events = []
        self.capture = SimpleNamespace(width=1920, height=1080)

    def move(self, x, y):
        self.events.append(("move", x, y))

    def move_relative(self, dx, dy):
        self.events.append(("move_relative", dx, dy))

    def mouse_down(self, key="left"):
        self.events.append(("mouse_down", key))

    def mouse_up(self, key="left"):
        self.events.append(("mouse_up", key))


class TestAutoEstateUserBusy(unittest.TestCase):
    def make_task(self):
        from tests.TestAutoEstateTask import READY
        from src.tasks.AutoEstateTask import AutoEstateTask
        task = AutoEstateTask(Mock(), None)
        task._enabled = True  # executor enables a task before run()
        task.config = dict(task.default_config)
        task.sleep = Mock()
        task.send_key = Mock()
        task.click_relative = Mock()
        task._is_foreground = lambda: True
        task.exit_is_set = Mock(return_value=False)
        return task, READY

    def test_user_holding_keys_aborts_before_clicking(self):
        from src.estate import EstateRun
        task, ready = self.make_task()
        run = EstateRun(0, step_timeout=10)
        run.before = ready
        run.pending = INCOME
        task._observe = lambda: SimpleNamespace(view=ready, buttons={INCOME: (371, 120)}, reason="")
        task._input_guard_check = lambda: GuardDecision.deny("user_busy", "The user is holding Shift; no synthetic input was sent.")
        action = EstateAction("click", INCOME, (370, 116), ESTATE)
        self.assertFalse(task._execute(action, run))
        self.assertEqual(run.outcome, "input_guard")
        self.assertIn("Shift", " ".join(run.notes))
        task.click_relative.assert_not_called()

    def test_stopped_or_background_maps_to_its_own_outcome(self):
        from tests.TestAutoEstateTask import reading
        from src.estate import EstateRun
        for code in ("stopped", "not_foreground"):
            task, ready = self.make_task()
            run = EstateRun(0, step_timeout=10)
            run.before = ready
            run.pending = INCOME
            task._observe = lambda: reading(ready, {INCOME: (371, 120)})
            task._input_guard_check = lambda code=code: GuardDecision.deny(code, "denied")
            action = EstateAction("click", INCOME, (370, 116), ESTATE)
            self.assertFalse(task._execute(action, run))
            self.assertEqual(run.outcome, code)
            task.click_relative.assert_not_called()


class TestHostButtonProbes(unittest.TestCase):
    """The Win32 state probes AutoBattle uses to notice an interrupted hold."""

    def _with_states(self, states):
        import ctypes
        reads = []

        def get_async_key_state(vk):
            reads.append(vk)
            return states.get(vk, 0)

        user32 = SimpleNamespace(GetAsyncKeyState=get_async_key_state)
        return patch.object(ctypes, "windll", SimpleNamespace(user32=user32), create=True), reads

    def test_left_button_down_uses_the_high_bit(self):
        from src.combat_input import host_left_button_down

        patcher, reads = self._with_states({0x01: 0x8000})
        with patcher:
            self.assertTrue(host_left_button_down())
        self.assertEqual(reads, [0x01])
        patcher, _ = self._with_states({0x01: 0x0001})
        with patcher:
            self.assertFalse(host_left_button_down())
        patcher, _ = self._with_states({0x01: 0xFF80})
        with patcher:
            self.assertTrue(host_left_button_down())

    def test_left_button_down_is_none_without_win32_state(self):
        import ctypes
        from src.combat_input import host_left_button_down

        def boom(vk):
            raise OSError("no desktop")

        with patch.object(ctypes, "windll", SimpleNamespace(
                user32=SimpleNamespace(GetAsyncKeyState=boom)), create=True):
            self.assertIsNone(host_left_button_down())

    def test_drain_reports_only_controls_pressed_since_the_last_read(self):
        from src.combat_input import drain_interrupt_presses

        patcher, reads = self._with_states(
            {0x02: 0x0001, 0x10: 0x0001, 0x20: 0x0001})
        with patcher:
            self.assertEqual(
                drain_interrupt_presses(), ("right_button", "shift", "space"))
        self.assertEqual(reads, [0x02, 0x10, 0x20])
        # The down bit alone (key still held, already read) is not a new press.
        patcher, _ = self._with_states({0x02: 0x8000, 0x10: 0x8001, 0x20: 0x8000})
        with patcher:
            self.assertEqual(drain_interrupt_presses(), ("shift",))
        patcher, _ = self._with_states({})
        with patcher:
            self.assertEqual(drain_interrupt_presses(), ())

    def test_drain_is_none_when_state_cannot_be_read(self):
        import ctypes
        from src.combat_input import drain_interrupt_presses

        def boom(vk):
            raise OSError("no desktop")

        with patch.object(ctypes, "windll", SimpleNamespace(
                user32=SimpleNamespace(GetAsyncKeyState=boom)), create=True):
            self.assertIsNone(drain_interrupt_presses())

    def test_clear_consumes_pending_presses(self):
        from src.combat_input import clear_interrupt_presses

        patcher, reads = self._with_states({0x02: 0x0001})
        with patcher:
            clear_interrupt_presses()
        self.assertEqual(reads, [0x02, 0x10, 0x20])


class TestWindowProbeContract(unittest.TestCase):
    """Pins the ok-script 3.0.31 window API and the read-only probe behaviour.

    ``src/compat/ok_script/window_probe.py`` exists only because ok-script 3.0.31
    has no public hit-test / live-visibility API.  If these pin tests fail after
    a framework upgrade, re-check the framework first and remove the probe when
    it offers a public way to reject covered targets.
    """

    def test_pinned_ok_script_window_surface_is_present(self):
        from importlib.metadata import version
        from ok.device.capture_methods.hwnd_window import HwndWindow
        from src.compat.ok_script import window_probe

        self.assertEqual(version("ok-script"), "3.0.31")
        self.assertTrue(callable(getattr(HwndWindow, "bring_to_front", None)))
        self.assertTrue(callable(getattr(HwndWindow, "is_foreground", None)))
        self.assertTrue(callable(window_probe.window_root))
        self.assertTrue(callable(window_probe.is_window_shown))
        self.assertTrue(callable(window_probe.point_hits_window))

    def test_probe_fails_closed_without_win32gui(self):
        from src.compat.ok_script import window_probe

        with patch.dict(sys.modules, {"win32gui": None}):
            self.assertFalse(window_probe.is_window_shown(100))
            self.assertFalse(window_probe.point_hits_window(100, 10, 10))
            self.assertEqual(window_probe.window_root(100), 100)
            self.assertEqual(window_probe.window_root(0), 0)

    def test_probe_reports_covered_minimised_and_owned_targets(self):
        from src.compat.ok_script import window_probe

        gui = Mock()
        gui.IsWindow.return_value = True
        gui.IsWindowVisible.return_value = True
        gui.IsIconic.return_value = False
        gui.GetAncestor.side_effect = lambda handle, flag: {
            101: 100, 200: 200, 100: 100}.get(handle, handle)
        gui.WindowFromPoint.return_value = 100
        with patch.dict(sys.modules, {"win32gui": gui}):
            self.assertEqual(window_probe.window_root(101), 100)
            self.assertTrue(window_probe.is_window_shown(100))
            self.assertTrue(window_probe.point_hits_window(100, 10, 20))
            gui.WindowFromPoint.assert_called_with((10, 20))

            gui.WindowFromPoint.return_value = 200
            self.assertFalse(window_probe.point_hits_window(100, 10, 20))

            # A child of the game window (rendered by the game) still counts.
            gui.WindowFromPoint.return_value = 101
            self.assertTrue(window_probe.point_hits_window(100, 10, 20))

            gui.IsIconic.return_value = True
            self.assertFalse(window_probe.is_window_shown(100))
            gui.IsIconic.return_value = False
            gui.IsWindowVisible.return_value = False
            self.assertFalse(window_probe.is_window_shown(100))


class TestLauncherClickContract(unittest.TestCase):
    """Pins the ok-script 3.0.31 ``PynputInteraction`` surface used by launcher clicks.

    ``src/compat/ok_script/launcher_click.py`` builds a public ``PynputInteraction``
    around a screen-point capture and a launcher-window stand-in because no
    executor or task interaction exists while the official launcher is running.
    If these pin tests fail after a framework upgrade, adapt the adapter (or drop
    it when ok-script ships a standalone foreground click helper) instead of
    letting an AttributeError surface in the middle of a launch.
    """

    def test_pinned_ok_script_interaction_surface_is_present(self):
        import inspect
        from importlib.metadata import version
        from ok.device.interaction_methods.base import BaseInteraction
        from ok.device.interaction_methods.pynput import PynputInteraction
        from src.compat.ok_script import launcher_click

        self.assertEqual(version("ok-script"), "3.0.31")
        self.assertTrue(issubclass(PynputInteraction, BaseInteraction))
        self.assertEqual(
            list(inspect.signature(PynputInteraction.__init__).parameters)[:3],
            ["self", "capture", "hwnd_window"],
        )
        click_params = inspect.signature(PynputInteraction.click).parameters
        for name in ("x", "y", "move_back", "name", "down_time", "move", "key"):
            self.assertIn(name, click_params)
        self.assertEqual(click_params["down_time"].default, 0.01)
        self.assertTrue(callable(getattr(PynputInteraction, "clickable", None)))
        self.assertEqual(
            inspect.signature(BaseInteraction.__init__).parameters["capture"].kind,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
        self.assertTrue(callable(getattr(launcher_click, "click_launcher_point", None)))

    def test_launcher_stand_ins_satisfy_the_pynput_interaction_gate(self):
        from ok.device.interaction_methods.pynput import PynputInteraction
        from src.compat.ok_script import launcher_click

        with patch.object(launcher_click, "is_launcher_clickable", return_value=True):
            interaction = PynputInteraction(
                launcher_click._ScreenPointCapture(123),
                launcher_click._LauncherWindow(123),
            )
            self.assertIsInstance(interaction, PynputInteraction)
            self.assertEqual(interaction.capture.get_abs_cords(1619, 918), (1619, 918))
            self.assertTrue(interaction.clickable())
        with patch.object(launcher_click, "is_launcher_clickable", return_value=False):
            self.assertFalse(interaction.clickable())


if __name__ == "__main__":
    unittest.main()
