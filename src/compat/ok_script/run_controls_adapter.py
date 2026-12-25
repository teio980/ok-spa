"""Compatibility adapters behind the facade's ``install_run_controls`` hook.

Why this adapter exists (ok-script 3.0.31)
------------------------------------------
The run bar, executors and start controller do not expose the controls ok-spa
needs while the game window is in the background:

* A second, explicit *stop* hotkey (Ctrl+Alt+F8) that disables the enabled
  one-time tasks and keeps the run paused.  ok-script's ``RunBar`` owns only
  its configurable start/pause hotkey through its own ``RegisterHotKey``; there
  is no public "register another global hotkey" API and ``TaskExecutor.stop()``
  would exit the whole application.
* Run-control polling for window availability (auto start), capture recovery
  (``DeviceManager.refresh`` backoff after a restart) and focus pause
  (``RunCoordinator.tick``).  The framework only refreshes the run bar on its
  own timer and publishes no events for these transitions.
* A tray notification carrying the resulting run state for the start/pause
  hotkey.  ``NotificationManager.notify_system`` is public, but nothing tells
  it what the hotkey toggle settled on.

So the monitors stay in ``src.connection`` / ``src.auto_start`` /
``src.focus_pause`` / ``src.run_controls``, but their *installation and
registration* (Qt timers, ``RegisterHotKey``/native event filter, run-toggle
hook) live here behind ``src.compat.ok_script.install_run_controls(owner)``.
``owner`` is the application's ``Globals`` QObject, so timers follow the same
window lifecycle as before.

Contract guards
---------------
Before installing anything the helpers below check the installed ok-script
version and the framework surface the monitors touch (``run_bar_contract_issues``
and ``run_controls_contract_issues``).  On mismatch nothing is registered and a
logged reason is returned, instead of an ``AttributeError`` in a timer tick or
a silently missing hotkey.  ``tests/TestRunControlContract`` pins the same
surface; run it first after an ok-script upgrade.

Impact and removal conditions
-----------------------------
Only ok-spa's own run controls are affected; gameplay tasks, the framework's
own run bar hotkey and the F9 start/pause behavior are untouched.  When
ok-script offers a public extension point for extra hotkeys / run-control
monitors and publishes run-state notifications, delete ``StopHotkey`` and
``install_run_monitors`` here and call those APIs instead.  The per-executor
collaborator registry (``src.compat.ok_script.run_registry``) becomes
unnecessary once ``TaskExecutor`` exposes public registration hooks.
"""
from __future__ import annotations

import ctypes
import inspect
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QTimer

from ok import Logger
from src.compat.ok_script.executor_contract import (
    EXPECTED_OK_SCRIPT_VERSION,
    installed_ok_script_version,
)

logger = Logger.get_logger(__name__)

# ---------------------------------------------------------------------------
# Contract checks
# ---------------------------------------------------------------------------


def _version_issue():
    installed = installed_ok_script_version()
    if installed != EXPECTED_OK_SCRIPT_VERSION:
        return f"installed ok-script {installed!r} != pinned {EXPECTED_OK_SCRIPT_VERSION!r}"
    return None


def run_bar_contract_issues(run_bar):
    """Return why ``run_bar`` cannot be hooked for hotkey notifications."""
    issues = []
    version_issue = _version_issue()
    if version_issue:
        issues.append(version_issue)
        return issues
    if not callable(getattr(run_bar, "toggle_executor", None)):
        issues.append("run_bar.toggle_executor() is missing")
    signal = getattr(run_bar, "toggle_requested", None)
    if signal is None:
        issues.append("run_bar.toggle_requested is missing")
    else:
        for name in ("connect", "disconnect"):
            if not callable(getattr(signal, name, None)):
                issues.append(f"run_bar.toggle_requested.{name}() is missing")
    return issues


def run_controls_contract_issues():
    """Return the ok-script 3.0.31 surfaces the run monitors rely on, if missing."""
    issues = []
    version_issue = _version_issue()
    if version_issue:
        issues.append(version_issue)
        return issues

    from ok.core.start_controller import StartController
    from ok.device.DeviceManager import DeviceManager
    from ok.task.TaskExecutor import TaskExecutor

    for name in ("start", "pause"):
        if not callable(getattr(TaskExecutor, name, None)):
            issues.append(f"TaskExecutor.{name}() is missing")
    if not isinstance(getattr(TaskExecutor, "exclusive_owner", None), property):
        issues.append("TaskExecutor.exclusive_owner property is missing")
    for name in ("start", "cancel_start"):
        if not callable(getattr(StartController, name, None)):
            issues.append(f"StartController.{name}() is missing")
    try:
        source = inspect.getsource(StartController.__init__)
    except (OSError, TypeError):
        source = ""
    if "self.starting" not in source:
        issues.append("StartController.starting state is missing")
    for name in ("refresh", "get_preferred_device"):
        if not callable(getattr(DeviceManager, name, None)):
            issues.append(f"DeviceManager.{name}() is missing")
    return issues


# ---------------------------------------------------------------------------
# Global stop and F10 pause hotkeys
# ---------------------------------------------------------------------------


def _register_hotkey(hotkey_id, modifiers, vk):
    return bool(ctypes.windll.user32.RegisterHotKey(None, hotkey_id, modifiers, vk))


def _unregister_hotkey(hotkey_id):
    ctypes.windll.user32.UnregisterHotKey(None, hotkey_id)


class StopHotkey(QAbstractNativeEventFilter):
    """Application-wide Ctrl+Alt+F8 handler, active even without window focus."""

    HOTKEY_ID = 0x5341
    WM_HOTKEY = 0x0312
    MODIFIERS = 0x4000 | 0x0002 | 0x0001  # MOD_NOREPEAT | MOD_CONTROL | MOD_ALT
    VK_F8 = 0x77

    def install(self):
        app = QCoreApplication.instance()
        if app is None:
            return False
        if not _register_hotkey(self.HOTKEY_ID, self.MODIFIERS, self.VK_F8):
            return False
        app.installNativeEventFilter(self)
        app.aboutToQuit.connect(self.release)
        return True

    def release(self):
        app = QCoreApplication.instance()
        if app is not None:
            app.removeNativeEventFilter(self)
        _unregister_hotkey(self.HOTKEY_ID)

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in (b'windows_generic_MSG', b'windows_dispatcher_MSG'):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == self.WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                from ok import og
                from src.run_controls import stop_tasks

                stop_tasks(og.executor, og.app.start_controller)
                return True, 0
        return False, 0


# One native registration per process: repeated Globals instances (window
# recreation, tests) reuse the same event filter instead of stacking handlers.
_stop_hotkey: StopHotkey | None = None


def install_stop_hotkey():
    """Register the global stop hotkey once; return the handler or ``None``."""
    global _stop_hotkey
    if _stop_hotkey is not None:
        return _stop_hotkey
    hotkey = StopHotkey()
    if not hotkey.install():
        return None
    _stop_hotkey = hotkey
    return hotkey


def release_stop_hotkey():
    """Release the global stop hotkey (used by tests and application shutdown)."""
    global _stop_hotkey
    hotkey, _stop_hotkey = _stop_hotkey, None
    if hotkey is not None:
        hotkey.release()


class PauseHotkey(QAbstractNativeEventFilter):
    """Independent application-wide F10 pause/resume handler.

    It has its own ``RegisterHotKey`` id so an occupied F10 or a failed F10
    registration can never disturb the Ctrl+Alt+F8 stop key (and vice versa).
    No keyboard hook is installed: only Windows' registered-hotkey message is
    observed.
    """

    HOTKEY_ID = 0x5342
    WM_HOTKEY = 0x0312
    MODIFIERS = 0x4000  # MOD_NOREPEAT, no modifiers on plain F10
    VK_F10 = 0x79

    def install(self):
        app = QCoreApplication.instance()
        if app is None:
            return False
        if not _register_hotkey(self.HOTKEY_ID, self.MODIFIERS, self.VK_F10):
            return False
        app.installNativeEventFilter(self)
        app.aboutToQuit.connect(self.release)
        return True

    def release(self):
        app = QCoreApplication.instance()
        if app is not None:
            app.removeNativeEventFilter(self)
        _unregister_hotkey(self.HOTKEY_ID)

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in (b'windows_generic_MSG', b'windows_dispatcher_MSG'):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == self.WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                from ok import og
                from src.run_controls import toggle_pause

                try:
                    toggle_pause(og.executor)
                except Exception:
                    logger.exception("F10 pause handler failed")
                return True, 0
        return False, 0


_pause_hotkey: PauseHotkey | None = None


def install_pause_hotkey():
    """Register the global F10 pause hotkey once; return handler or ``None``.

    Failure is logged visibly and is isolated from the stop hotkey: the
    caller may continue installing/using Ctrl+Alt+F8.
    """
    global _pause_hotkey
    if _pause_hotkey is not None:
        return _pause_hotkey
    hotkey = PauseHotkey()
    try:
        installed = hotkey.install()
    except Exception as exc:
        logger.error(f"Could not register F10 pause hotkey: {exc}")
        return None
    if not installed:
        logger.error(
            "Could not register F10 pause hotkey; it may be occupied by another application."
        )
        return None
    _pause_hotkey = hotkey
    return hotkey


def release_pause_hotkey():
    """Release the global F10 pause hotkey (tests and application shutdown)."""
    global _pause_hotkey
    hotkey, _pause_hotkey = _pause_hotkey, None
    if hotkey is not None:
        hotkey.release()


class OverlayHotkey(QAbstractNativeEventFilter):
    """Application-wide F8 toggle for the optional read-only log panel."""

    HOTKEY_ID = 0x5343
    WM_HOTKEY = 0x0312
    MODIFIERS = 0x4000  # MOD_NOREPEAT, no modifiers on plain F8
    VK_F8 = 0x77

    def install(self):
        app = QCoreApplication.instance()
        if app is None:
            return False
        if not _register_hotkey(self.HOTKEY_ID, self.MODIFIERS, self.VK_F8):
            return False
        app.installNativeEventFilter(self)
        app.aboutToQuit.connect(self.release)
        return True

    def release(self):
        app = QCoreApplication.instance()
        if app is not None:
            app.removeNativeEventFilter(self)
        _unregister_hotkey(self.HOTKEY_ID)

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in (b'windows_generic_MSG', b'windows_dispatcher_MSG'):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == self.WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                try:
                    from src.log_overlay import toggle_log_overlay

                    toggle_log_overlay()
                except Exception:
                    logger.exception("F8 log overlay toggle failed")
                return True, 0
        return False, 0


_overlay_hotkey: OverlayHotkey | None = None


def install_overlay_hotkey():
    """Register the F8 overlay toggle once; failure leaves other hotkeys intact."""
    global _overlay_hotkey
    if _overlay_hotkey is not None:
        return _overlay_hotkey
    hotkey = OverlayHotkey()
    try:
        installed = hotkey.install()
    except Exception as exc:
        logger.error(f"Could not register F8 log overlay hotkey: {exc}")
        return None
    if not installed:
        logger.error(
            "Could not register F8 log overlay hotkey; it may be occupied by another application."
        )
        return None
    _overlay_hotkey = hotkey
    return hotkey


def release_overlay_hotkey():
    """Release the F8 overlay toggle (tests and application shutdown)."""
    global _overlay_hotkey
    hotkey, _overlay_hotkey = _overlay_hotkey, None
    if hotkey is not None:
        hotkey.release()


# ---------------------------------------------------------------------------
# Monitor installation
# ---------------------------------------------------------------------------


def install_run_monitors(owner):
    """Attach the run-control timers, monitors and stop hotkey to ``owner``.

    ``owner`` is the application's ``Globals`` QObject.  Idempotent per owner;
    returns ``True`` when the monitors are installed and ``False`` when the
    ok-script contract check fails (nothing is registered in that case).
    """
    if getattr(owner, "_run_monitors_installed", False):
        return True
    issues = run_controls_contract_issues()
    if issues:
        logger.error(
            "run controls not installed: ok-script 3.0.31 contract mismatch: "
            + "; ".join(issues)
        )
        return False

    from ok import og
    from src.auto_start import AutoStartMonitor
    from src.connection import ConnectionMonitor
    from src.focus_pause import FocusPauseController

    executor = getattr(og, "executor", None)
    controller = getattr(getattr(og, "app", None), "start_controller", None)
    if executor is not None:
        owner.connection = ConnectionMonitor(executor, controller)
        owner.connection_timer = QTimer(owner)
        owner.connection_timer.timeout.connect(owner.connection.tick)
        owner.connection_timer.start(2000)
        owner.auto_start = AutoStartMonitor(executor, controller)
        owner.auto_start_timer = QTimer(owner)
        owner.auto_start_timer.timeout.connect(owner.auto_start.tick)
        owner.auto_start_timer.start(1000)
        owner.focus_pause = FocusPauseController(executor, controller)
        owner.focus_pause_timer = QTimer(owner)
        owner.focus_pause_timer.timeout.connect(owner.focus_pause.tick)
        owner.focus_pause_timer.start(100)
    hotkey = install_stop_hotkey()
    if hotkey is None:
        logger.error('Could not register Ctrl+Alt+F8; check for a global hotkey conflict.')
    else:
        owner.stop_hotkey = hotkey
    # F10 is installed independently after the stop key and never changes the
    # stop registration's outcome.  A conflict is already logged by
    # install_pause_hotkey and leaves the stop key working.
    pause_hotkey = install_pause_hotkey()
    if pause_hotkey is not None:
        owner.pause_hotkey = pause_hotkey
    # The optional log panel is independent from the hotkey: even if F8 is
    # occupied, the configured panel still follows the game window.
    try:
        from src.log_overlay import install_log_overlay

        owner.log_overlay = install_log_overlay()
    except Exception:
        logger.exception("Could not install the read-only log overlay")
    overlay_hotkey = install_overlay_hotkey()
    if overlay_hotkey is not None:
        owner.overlay_hotkey = overlay_hotkey
    owner._run_monitors_installed = True
    return True
