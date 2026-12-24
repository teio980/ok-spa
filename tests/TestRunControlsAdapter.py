"""Contract and behaviour tests for the run-control adapters behind the facade.

These cover the pieces that moved into ``src/compat/ok_script``: the
per-executor run registry, the global stop hotkey registration/native filter,
the contract guards and ``install_run_monitors`` / ``install_run_controls``.
"""
from __future__ import annotations

import ctypes
import os
import unittest
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QObject

from src.compat.ok_script import run_controls_adapter
from src.compat.ok_script.run_controls_adapter import (
    PauseHotkey,
    StopHotkey,
    install_pause_hotkey,
    install_run_monitors,
    release_pause_hotkey,
    run_bar_contract_issues,
    run_controls_contract_issues,
)
from src.compat.ok_script.run_registry import (
    focus_pause_controller_for,
    register_focus_pause_controller,
    register_run_coordinator,
    run_coordinator_for,
    run_state_notifier_for,
    set_run_state_notifier,
    unregister_run_hooks,
)


class _FakeSignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def disconnect(self, slot):
        self.slots.remove(slot)


class TestRunRegistry(unittest.TestCase):
    def test_lookup_requires_identity_and_unregister_clears(self):
        class Owner:
            pass

        executor = Owner()
        other = Owner()
        coordinator = object()
        focus = object()
        register_run_coordinator(executor, coordinator)
        register_focus_pause_controller(executor, focus)

        self.assertIs(run_coordinator_for(executor), coordinator)
        self.assertIs(focus_pause_controller_for(executor), focus)
        self.assertIsNone(run_coordinator_for(other))
        self.assertIsNone(focus_pause_controller_for(None))
        self.assertIsNone(run_coordinator_for(None))

        unregister_run_hooks(executor)
        self.assertIsNone(run_coordinator_for(executor))
        self.assertIsNone(focus_pause_controller_for(executor))

    def test_notifier_registry_round_trip(self):
        bar = object()
        notifier = object()
        set_run_state_notifier(bar, notifier)
        self.assertIs(run_state_notifier_for(bar), notifier)
        set_run_state_notifier(bar, None)
        self.assertIsNone(run_state_notifier_for(bar))
        self.assertIsNone(run_state_notifier_for(None))


class TestRunControlContract(unittest.TestCase):
    def test_pinned_ok_script_run_control_surface_is_present(self):
        import inspect
        from importlib.metadata import version

        from ok.core.start_controller import StartController
        from ok.device.DeviceManager import DeviceManager
        from ok.task.TaskExecutor import TaskExecutor
        from ok.ui.qt.shell.run_bar import RunBar

        self.assertEqual(version("ok-script"), "3.0.31")
        self.assertEqual(run_controls_contract_issues(), [])

        for name in ("start", "pause"):
            self.assertTrue(callable(getattr(TaskExecutor, name, None)), name)
        self.assertIsInstance(TaskExecutor.exclusive_owner, property)
        for name in ("start", "cancel_start"):
            self.assertTrue(callable(getattr(StartController, name, None)), name)
        self.assertIn("self.starting = False", inspect.getsource(StartController.__init__))
        for name in ("refresh", "get_preferred_device"):
            self.assertTrue(callable(getattr(DeviceManager, name, None)), name)

        # RunBar surfaces the notifier hooks: the toggle_requested signal and
        # the toggle_executor slot.  Its button state is private and no longer
        # read by ok-spa.
        self.assertTrue(callable(getattr(RunBar, "toggle_executor", None)))
        self.assertTrue(hasattr(RunBar, "toggle_requested"))

    def test_run_bar_contract_reports_missing_hooks(self):
        good = SimpleNamespace(toggle_executor=lambda: None, toggle_requested=_FakeSignal())
        self.assertEqual(run_bar_contract_issues(good), [])

        issues = run_bar_contract_issues(SimpleNamespace())
        self.assertTrue(any("toggle_executor" in issue for issue in issues), issues)
        self.assertTrue(any("toggle_requested" in issue for issue in issues), issues)

        issues = run_bar_contract_issues(
            SimpleNamespace(toggle_executor=lambda: None, toggle_requested=object())
        )
        self.assertTrue(any("connect" in issue for issue in issues), issues)

    def test_version_mismatch_fails_closed(self):
        with patch.object(
            run_controls_adapter, "installed_ok_script_version", lambda: "9.9.9"
        ):
            issues = run_controls_contract_issues()
            self.assertEqual(len(issues), 1)
            self.assertIn("9.9.9", issues[0])
            bar_issues = run_bar_contract_issues(
                SimpleNamespace(toggle_executor=lambda: None, toggle_requested=_FakeSignal())
            )
            self.assertEqual(len(bar_issues), 1)
            self.assertIn("9.9.9", bar_issues[0])

            owner = QObject()
            with patch.object(run_controls_adapter.logger, "error") as log:
                self.assertFalse(install_run_monitors(owner))
            self.assertIn("contract mismatch", log.call_args.args[0])
            self.assertFalse(getattr(owner, "_run_monitors_installed", False))
            self.assertFalse(hasattr(owner, "connection_timer"))


class TestStopHotkey(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def test_hotkey_constants_are_ctrl_alt_f8_system_wide(self):
        hotkey = StopHotkey()
        self.assertEqual(hotkey.HOTKEY_ID, 0x5341)
        self.assertEqual(hotkey.MODIFIERS, 0x4000 | 0x0002 | 0x0001)
        self.assertEqual(hotkey.VK_F8, 0x77)

    def test_install_registers_with_hwnd_none_and_release_unregisters(self):
        hotkey = StopHotkey()
        app = SimpleNamespace(
            installNativeEventFilter=Mock(),
            removeNativeEventFilter=Mock(),
            aboutToQuit=SimpleNamespace(connect=Mock()),
        )
        with patch.object(
            run_controls_adapter, "_register_hotkey", return_value=True
        ) as register, patch.object(
            run_controls_adapter, "_unregister_hotkey"
        ) as unregister, patch.object(
            run_controls_adapter.QCoreApplication, "instance", return_value=app
        ):
            self.assertTrue(hotkey.install())
            hotkey.release()

        register.assert_called_once_with(0x5341, 0x4003, 0x77)
        app.installNativeEventFilter.assert_called_once_with(hotkey)
        app.aboutToQuit.connect.assert_called_once_with(hotkey.release)
        app.removeNativeEventFilter.assert_called_once_with(hotkey)
        unregister.assert_called_once_with(0x5341)

    def test_registration_conflict_does_not_install_filter(self):
        hotkey = StopHotkey()
        app = SimpleNamespace(
            installNativeEventFilter=Mock(),
            aboutToQuit=SimpleNamespace(connect=Mock()),
        )
        with patch.object(
            run_controls_adapter, "_register_hotkey", return_value=False
        ), patch.object(
            run_controls_adapter.QCoreApplication, "instance", return_value=app
        ):
            self.assertFalse(hotkey.install())
        app.installNativeEventFilter.assert_not_called()
        app.aboutToQuit.connect.assert_not_called()

        with patch.object(
            run_controls_adapter, "_register_hotkey", return_value=True
        ) as register, patch.object(
            run_controls_adapter.QCoreApplication, "instance", return_value=None
        ):
            self.assertFalse(StopHotkey().install())
        register.assert_not_called()

    def test_native_filter_stops_tasks_for_matching_hotkey_only(self):
        hotkey = StopHotkey()
        executor = object()
        controller = object()
        fake_og = SimpleNamespace(
            executor=executor, app=SimpleNamespace(start_controller=controller)
        )
        msg = wintypes.MSG()
        msg.message = hotkey.WM_HOTKEY
        msg.wParam = hotkey.HOTKEY_ID
        address = ctypes.addressof(msg)

        with patch("ok.og", fake_og), patch("src.run_controls.stop_tasks") as stop:
            self.assertEqual(
                hotkey.nativeEventFilter(b"windows_generic_MSG", address), (True, 0)
            )
            stop.assert_called_once_with(executor, controller)

        with patch("ok.og", fake_og), patch("src.run_controls.stop_tasks") as stop:
            msg.message = 0x1234
            self.assertEqual(
                hotkey.nativeEventFilter(b"windows_generic_MSG", address), (False, 0)
            )
            self.assertEqual(
                hotkey.nativeEventFilter(b"xcb_generic_event_t", address), (False, 0)
            )
            stop.assert_not_called()


class TestPauseHotkey(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def test_hotkey_constants_are_plain_f10_system_wide_and_distinct_from_stop(self):
        hotkey = PauseHotkey()
        self.assertEqual(hotkey.HOTKEY_ID, 0x5342)
        self.assertNotEqual(hotkey.HOTKEY_ID, StopHotkey.HOTKEY_ID)
        self.assertEqual(hotkey.MODIFIERS, 0x4000)  # MOD_NOREPEAT only
        self.assertEqual(hotkey.VK_F10, 0x79)

    def test_install_registers_with_hwnd_none_and_release_unregisters(self):
        hotkey = PauseHotkey()
        app = SimpleNamespace(
            installNativeEventFilter=Mock(),
            removeNativeEventFilter=Mock(),
            aboutToQuit=SimpleNamespace(connect=Mock()),
        )
        with patch.object(
            run_controls_adapter, "_register_hotkey", return_value=True
        ) as register, patch.object(
            run_controls_adapter, "_unregister_hotkey"
        ) as unregister, patch.object(
            run_controls_adapter.QCoreApplication, "instance", return_value=app
        ):
            self.assertTrue(hotkey.install())
            hotkey.release()

        register.assert_called_once_with(0x5342, 0x4000, 0x79)
        app.installNativeEventFilter.assert_called_once_with(hotkey)
        app.aboutToQuit.connect.assert_called_once_with(hotkey.release)
        app.removeNativeEventFilter.assert_called_once_with(hotkey)
        unregister.assert_called_once_with(0x5342)

    def test_registration_conflict_does_not_install_filter(self):
        hotkey = PauseHotkey()
        app = SimpleNamespace(
            installNativeEventFilter=Mock(),
            aboutToQuit=SimpleNamespace(connect=Mock()),
        )
        with patch.object(
            run_controls_adapter, "_register_hotkey", return_value=False
        ), patch.object(
            run_controls_adapter.QCoreApplication, "instance", return_value=app
        ):
            self.assertFalse(hotkey.install())
        app.installNativeEventFilter.assert_not_called()
        app.aboutToQuit.connect.assert_not_called()

        with patch.object(
            run_controls_adapter, "_register_hotkey", return_value=True
        ) as register, patch.object(
            run_controls_adapter.QCoreApplication, "instance", return_value=None
        ):
            self.assertFalse(PauseHotkey().install())
        register.assert_not_called()

    def test_native_filter_toggles_f10_only_and_never_runs_stop(self):
        hotkey = PauseHotkey()
        executor = object()
        fake_og = SimpleNamespace(executor=executor)
        msg = wintypes.MSG()
        msg.message = hotkey.WM_HOTKEY
        msg.wParam = hotkey.HOTKEY_ID
        address = ctypes.addressof(msg)

        with patch("ok.og", fake_og), patch(
            "src.run_controls.toggle_pause"
        ) as toggle, patch("src.run_controls.stop_tasks") as stop:
            self.assertEqual(
                hotkey.nativeEventFilter(b"windows_generic_MSG", address), (True, 0)
            )
            toggle.assert_called_once_with(executor)
            stop.assert_not_called()

        with patch("ok.og", fake_og), patch(
            "src.run_controls.toggle_pause"
        ) as toggle, patch("src.run_controls.stop_tasks") as stop:
            # A different registered hotkey (including the stop key) is ignored.
            msg.wParam = StopHotkey.HOTKEY_ID
            self.assertEqual(
                hotkey.nativeEventFilter(b"windows_generic_MSG", address), (False, 0)
            )
            msg.message = 0x1234
            self.assertEqual(
                hotkey.nativeEventFilter(b"windows_generic_MSG", address), (False, 0)
            )
            toggle.assert_not_called()
            stop.assert_not_called()

        # The stop filter does not consume an F10 message either.
        msg.message = hotkey.WM_HOTKEY
        msg.wParam = hotkey.HOTKEY_ID
        with patch("ok.og", fake_og), patch("src.run_controls.stop_tasks") as stop:
            self.assertEqual(
                StopHotkey().nativeEventFilter(b"windows_generic_MSG", address),
                (False, 0),
            )
            stop.assert_not_called()

    def test_handler_exception_is_contained_and_message_is_consumed(self):
        hotkey = PauseHotkey()
        msg = wintypes.MSG()
        msg.message = hotkey.WM_HOTKEY
        msg.wParam = hotkey.HOTKEY_ID
        address = ctypes.addressof(msg)
        fake_og = SimpleNamespace(executor=object())
        with patch("ok.og", fake_og), patch(
            "src.run_controls.toggle_pause", side_effect=RuntimeError("boom")
        ), patch.object(run_controls_adapter.logger, "exception") as log:
            self.assertEqual(
                hotkey.nativeEventFilter(b"windows_generic_MSG", address), (True, 0)
            )
        self.assertTrue(log.called)


class TestInstallRunMonitors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def _stop_timers(self, owner):
        for name in ("connection_timer", "auto_start_timer", "focus_pause_timer"):
            timer = getattr(owner, name, None)
            if timer is not None:
                timer.stop()

    def test_installs_timers_monitors_and_hotkey_once(self):
        executor = SimpleNamespace()
        controller = SimpleNamespace()
        connection = SimpleNamespace(tick=Mock())
        auto = SimpleNamespace(tick=Mock())
        focus = SimpleNamespace(tick=Mock())
        hotkey = object()
        pause_hotkey = object()
        fake_og = SimpleNamespace(executor=executor, app=SimpleNamespace(start_controller=controller))
        owner = QObject()
        self.addCleanup(self._stop_timers, owner)

        with patch("ok.og", fake_og), patch(
            "src.connection.ConnectionMonitor", return_value=connection
        ) as conn_cls, patch(
            "src.auto_start.AutoStartMonitor", return_value=auto
        ) as auto_cls, patch(
            "src.focus_pause.FocusPauseController", return_value=focus
        ) as focus_cls, patch.object(
            run_controls_adapter, "install_stop_hotkey", return_value=hotkey
        ) as install_hotkey, patch.object(
            run_controls_adapter, "install_pause_hotkey", return_value=pause_hotkey
        ) as install_pause:
            self.assertTrue(install_run_monitors(owner))
            self.assertTrue(install_run_monitors(owner))

        conn_cls.assert_called_once_with(executor, controller)
        auto_cls.assert_called_once_with(executor, controller)
        focus_cls.assert_called_once_with(executor, controller)
        install_hotkey.assert_called_once_with()
        install_pause.assert_called_once_with()
        self.assertIs(owner.connection, connection)
        self.assertIs(owner.auto_start, auto)
        self.assertIs(owner.focus_pause, focus)
        self.assertIs(owner.stop_hotkey, hotkey)
        self.assertIs(owner.pause_hotkey, pause_hotkey)
        self.assertEqual(owner.connection_timer.interval(), 2000)
        self.assertEqual(owner.auto_start_timer.interval(), 1000)
        self.assertEqual(owner.focus_pause_timer.interval(), 100)
        self.assertTrue(owner.connection_timer.isActive())
        self.assertTrue(owner.auto_start_timer.isActive())
        self.assertTrue(owner.focus_pause_timer.isActive())
        self.assertEqual(owner.connection_timer.parent(), owner)

    def test_hotkey_conflict_is_logged_and_owner_still_marked_installed(self):
        executor = SimpleNamespace()
        controller = SimpleNamespace()
        fake_og = SimpleNamespace(executor=executor, app=SimpleNamespace(start_controller=controller))
        owner = QObject()
        pause_hotkey = object()
        self.addCleanup(self._stop_timers, owner)

        with patch("ok.og", fake_og), patch(
            "src.connection.ConnectionMonitor", return_value=SimpleNamespace(tick=Mock())
        ), patch(
            "src.auto_start.AutoStartMonitor", return_value=SimpleNamespace(tick=Mock())
        ), patch(
            "src.focus_pause.FocusPauseController", return_value=SimpleNamespace(tick=Mock())
        ), patch.object(
            run_controls_adapter, "install_stop_hotkey", return_value=None
        ), patch.object(
            run_controls_adapter, "install_pause_hotkey", return_value=pause_hotkey
        ), patch.object(run_controls_adapter.logger, "error") as log:
            self.assertTrue(install_run_monitors(owner))

        self.assertTrue(
            any("Ctrl+Alt+F8" in str(call.args[0]) for call in log.call_args_list)
        )
        self.assertFalse(hasattr(owner, "stop_hotkey"))
        self.assertIs(owner.pause_hotkey, pause_hotkey)
        self.assertTrue(owner._run_monitors_installed)

    def test_f10_conflict_is_logged_and_stop_hotkey_still_installed(self):
        executor = SimpleNamespace()
        controller = SimpleNamespace()
        fake_og = SimpleNamespace(executor=executor, app=SimpleNamespace(start_controller=controller))
        owner = QObject()
        stop_hotkey = object()
        self.addCleanup(self._stop_timers, owner)

        class OccupiedPauseHotkey:
            def install(self):
                return False

        with patch("ok.og", fake_og), patch(
            "src.connection.ConnectionMonitor", return_value=SimpleNamespace(tick=Mock())
        ), patch(
            "src.auto_start.AutoStartMonitor", return_value=SimpleNamespace(tick=Mock())
        ), patch(
            "src.focus_pause.FocusPauseController", return_value=SimpleNamespace(tick=Mock())
        ), patch.object(
            run_controls_adapter, "install_stop_hotkey", return_value=stop_hotkey
        ), patch.object(
            run_controls_adapter, "PauseHotkey", OccupiedPauseHotkey
        ), patch.object(
            run_controls_adapter, "_pause_hotkey", None
        ), patch.object(run_controls_adapter.logger, "error") as log:
            self.assertTrue(install_run_monitors(owner))

        self.assertTrue(any("F10" in str(call.args[0]) for call in log.call_args_list))
        self.assertIs(owner.stop_hotkey, stop_hotkey)
        self.assertFalse(hasattr(owner, "pause_hotkey"))
        self.assertTrue(owner._run_monitors_installed)
        self.assertTrue(owner.connection_timer.isActive())
        self.assertTrue(owner.focus_pause_timer.isActive())

    def test_contract_failure_registers_nothing(self):
        owner = QObject()
        with patch.object(
            run_controls_adapter,
            "run_controls_contract_issues",
            lambda: ["installed ok-script '9.9.9' != pinned '3.0.31'"],
        ), patch.object(run_controls_adapter.logger, "error") as log, patch.object(
            run_controls_adapter, "install_stop_hotkey"
        ) as install_hotkey, patch.object(
            run_controls_adapter, "install_pause_hotkey"
        ) as install_pause:
            self.assertFalse(install_run_monitors(owner))

        install_hotkey.assert_not_called()
        install_pause.assert_not_called()
        self.assertFalse(hasattr(owner, "connection_timer"))
        self.assertFalse(hasattr(owner, "auto_start_timer"))
        self.assertFalse(hasattr(owner, "focus_pause_timer"))
        self.assertFalse(hasattr(owner, "stop_hotkey"))
        self.assertFalse(hasattr(owner, "pause_hotkey"))
        self.assertFalse(getattr(owner, "_run_monitors_installed", False))
        self.assertIn("contract mismatch", log.call_args.args[0])

    def test_without_executor_both_hotkeys_are_installed(self):
        owner = QObject()
        fake_og = SimpleNamespace(executor=None, app=SimpleNamespace(start_controller=None))
        hotkey = object()
        pause_hotkey = object()
        with patch("ok.og", fake_og), patch.object(
            run_controls_adapter, "install_stop_hotkey", return_value=hotkey
        ) as install_hotkey, patch.object(
            run_controls_adapter, "install_pause_hotkey", return_value=pause_hotkey
        ) as install_pause:
            self.assertTrue(install_run_monitors(owner))

        install_hotkey.assert_called_once_with()
        install_pause.assert_called_once_with()
        self.assertIs(owner.stop_hotkey, hotkey)
        self.assertIs(owner.pause_hotkey, pause_hotkey)
        self.assertFalse(hasattr(owner, "connection_timer"))
        self.assertFalse(hasattr(owner, "auto_start_timer"))
        self.assertFalse(hasattr(owner, "focus_pause_timer"))

    def test_install_stop_hotkey_registers_once_until_released(self):
        calls = []

        class FakeHotkey:
            def __init__(self):
                self.released = 0

            def install(self):
                calls.append(self)
                return True

            def release(self):
                self.released += 1

        with patch.object(run_controls_adapter, "StopHotkey", FakeHotkey), patch.object(
            run_controls_adapter, "_stop_hotkey", None
        ):
            first = run_controls_adapter.install_stop_hotkey()
            second = run_controls_adapter.install_stop_hotkey()
            self.assertIsNotNone(first)
            self.assertIs(first, second)
            self.assertEqual(len(calls), 1)
            run_controls_adapter.release_stop_hotkey()
            self.assertEqual(first.released, 1)
            self.assertIsNone(run_controls_adapter._stop_hotkey)

    def test_install_pause_hotkey_registers_once_until_released(self):
        calls = []

        class FakeHotkey:
            def __init__(self):
                self.released = 0

            def install(self):
                calls.append(self)
                return True

            def release(self):
                self.released += 1

        with patch.object(run_controls_adapter, "PauseHotkey", FakeHotkey), patch.object(
            run_controls_adapter, "_pause_hotkey", None
        ):
            first = install_pause_hotkey()
            second = install_pause_hotkey()
            self.assertIsNotNone(first)
            self.assertIs(first, second)
            self.assertEqual(len(calls), 1)
            release_pause_hotkey()
            self.assertEqual(first.released, 1)
            self.assertIsNone(run_controls_adapter._pause_hotkey)

    def test_globals_routes_run_controls_through_the_facade(self):
        from src.globals import Globals

        window = SimpleNamespace(tasks_page=None)
        owner = Globals(None)
        with patch("src.app_icon.apply_icon") as icon, patch(
            "src.compat.ok_script.install_window"
        ) as install_window, patch(
            "src.compat.ok_script.install_run_controls"
        ) as install_run_controls:
            owner.on_show_main_window(window)

        icon.assert_called_once_with(window)
        install_window.assert_called_once_with(window)
        install_run_controls.assert_called_once_with(owner)


if __name__ == "__main__":
    unittest.main()
