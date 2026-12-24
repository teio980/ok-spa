"""Project actions for the global stop and F10 pause hotkeys.

ok-script's run bar owns the configurable start/pause hotkey; ok-spa adds a
separate stop key (Ctrl+Alt+F8) and an independent global F10 pause/resume
toggle.  The native registrations (``RegisterHotKey`` with ``hwnd=None`` so
they also fire while the game or ok-spa is unfocused) live in
``src.compat.ok_script.run_controls_adapter.StopHotkey`` and
``PauseHotkey`` behind the compatibility facade (``install_run_controls``).
This module keeps the project-level policy: look up the run coordinator
registered for the executor and route both actions through it so manual
pauses, focus, MCP exclusivity and shutdown keep their existing rules.
"""
from __future__ import annotations

from ok import Logger

from src.compat.ok_script.run_registry import (
    focus_pause_controller_for,
    run_coordinator_for,
)
from src.run_coordinator import TOGGLE_UNAVAILABLE, stop_executor

logger = Logger.get_logger(__name__)


def stop_tasks(executor, controller):
    """Explicit stop hotkey action; delegates to the run coordinator."""
    if executor is None:
        return False
    coordinator = run_coordinator_for(executor)
    if coordinator is not None:
        return coordinator.stop(controller)
    # Executors not yet attached to a coordinator (unit tests, early startup):
    # keep the same ownership rules and stop sequence.
    focus_controller = focus_pause_controller_for(executor)
    if focus_controller is not None:
        focus_controller.cancel_auto_resume()
    return stop_executor(executor, controller)


def toggle_pause(executor):
    """Global F10 pause/resume toggle; delegates to the run coordinator.

    Returns the coordinator's ``TOGGLE_*`` result string.  F10 is a pause, not
    a stop: no task or thread is cancelled, and the second press only clears
    the F10 reason and resumes when no other pause reason holds the run.
    """
    if executor is None:
        logger.info("F10 pause ignored: no running executor")
        return TOGGLE_UNAVAILABLE
    coordinator = run_coordinator_for(executor)
    if coordinator is None:
        logger.info("F10 pause ignored: run coordinator unavailable")
        return TOGGLE_UNAVAILABLE
    return coordinator.toggle_pause()
