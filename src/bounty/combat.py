"""Bounded simplified-combat session used by the manual bounty task.

It borrows the project's existing combat HUD/prompt recognition and input
ownership coordinator.  Only the session lifecycle is bounty-specific: lock
once, hold the basic attack, answer resolve/dodge prompts, and stop after the
HUD has been absent for the configured grace period.  All held input is
released on every exit path.
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Callable, Optional

from src.combat_input import combat_input


@dataclass(frozen=True)
class CombatRunResult:
    ended: bool
    reason: str
    seen_hud: bool = False
    frames: int = 0


class BountyCombatSession:
    """Own combat input for one bounty fight.

    Parameters are injectable for tests; production callers normally pass only
    ``task``.  A task double needs ``next_frame()``, ``sleep(s)``,
    ``mouse_down(key=...)``/``mouse_up(key=...)`` and optionally
    ``is_task_stopped()``.  Input is sent through the shared coordinator so a
    running auto-battle trigger yields while the manual task fights.
    """

    def __init__(
        self,
        task: Any,
        *,
        vision_module: Any = None,
        coordinator: Any = None,
        clock: Optional[Callable[[], float]] = None,
        lock_click: Optional[Callable[..., Any]] = None,
        frame_source: Optional[Callable[[], Any]] = None,
    ):
        self.task = task
        self._vision = vision_module
        self.coordinator = coordinator or combat_input
        self.clock = clock or time.monotonic
        self._lock_click = lock_click
        self._frame_source = frame_source
        self._held = False
        self._locked = False
        self._last_input = "-"
        self._last_prompt_at = 0.0

    # ------------------------------------------------------------ helpers
    @property
    def vision(self):
        if self._vision is None:
            import src.battle_vision as module

            self._vision = module
        return self._vision

    def _sleep(self, seconds: float):
        self.task.sleep(seconds)

    def _stopped(self) -> bool:
        checker = getattr(self.task, "is_task_stopped", None)
        if callable(checker):
            try:
                return bool(checker())
            except Exception:
                return False
        return False

    def frame(self):
        if self._frame_source is not None:
            return self._frame_source()
        getter = getattr(self.task, "next_frame", None)
        if getter is None:
            raise RuntimeError("悬赏战斗缺少取帧接口")
        return getter()

    def _lock_once(self):
        if self._locked:
            return
        self._locked = True
        if self._lock_click is not None:
            self._lock_click(coordinator=self.coordinator, stopped=self._stopped)
            return
        if getattr(self.coordinator, "can_drive", None) and not self.coordinator.can_drive(self):
            raise RuntimeError("另一个战斗流程正在使用自动战斗输入")
        from src.combat_input import send_lock_click

        interaction = getattr(getattr(self.task, "executor", None), "interaction", None)
        if interaction is None:
            interaction = getattr(self.task, "interaction", None)
        send_lock_click(button="middle", interaction=interaction, stopped=self._stopped)

    def _mouse_down(self):
        if self._held:
            return
        down = getattr(self.task, "mouse_down", None)
        if not callable(down):
            return
        down(key="left")
        self._held = True

    def _mouse_up(self):
        if not self._held:
            return
        try:
            up = getattr(self.task, "mouse_up", None)
            if callable(up):
                up(key="left")
        finally:
            self._held = False

    def _prompt(self, kind: str, button: str):
        """Release attack around a single prompt response, then re-hold."""
        was_held = self._held
        self._mouse_up()
        try:
            with self.coordinator.prompt_response():
                if kind == "resolve":
                    right = getattr(self.task, "right_click", None)
                    if callable(right):
                        right(-1, -1, after_sleep=0.05)
                    else:
                        mouse = getattr(self.task, "mouse", None)
                        if mouse is not None and hasattr(mouse, "click"):
                            mouse.click("right")
                else:
                    send = getattr(self.task, "send_key", None)
                    if callable(send):
                        send("shift", down_time=0.045, after_sleep=0.05)
                    else:
                        mouse = getattr(self.task, "keyboard", None)
                        if mouse is not None and hasattr(mouse, "press"):
                            mouse.press("shift")
        finally:
            if was_held and not self._stopped():
                try:
                    self._mouse_down()
                except Exception:
                    self._held = False

    # --------------------------------------------------------------- session
    def run(self, *, deadline: Optional[float] = None, lost_after: float = 8.0) -> CombatRunResult:
        """Drive simplified combat until the HUD disappears or the deadline passes.

        Raises ``TimeoutError`` with the user-facing message
        ``限时战斗任务达到总超时`` when ``deadline`` is reached while the HUD is
        still present.  The runner supplies ``monotonic()+900`` to match the
        bounty fight budget; the value is intentionally not read from shared
        auto-battle settings here.
        """
        started = self.clock()
        if deadline is None:
            seconds = 600
            try:
                config = getattr(self.task, "config", {}) or {}
                raw = config.get(
                    "Combat Timeout (seconds)",
                    config.get("总超时（秒）", 600),
                )
                configured = int(raw)
                seconds = max(10, min(900, configured))
            except (TypeError, ValueError):
                seconds = 600
            deadline = started + seconds
        frames = 0
        seen = False
        missing_since: Optional[float] = None
        prompt_armed = {"resolve": True, "dodge": True}
        try:
            with self.coordinator.exclusive_input(self):
                self._lock_once()
                while True:
                    if self._stopped() or getattr(self.coordinator, "is_prompt_response_active", lambda: False)():
                        return CombatRunResult(False, "已停止", seen, frames)
                    now = self.clock()
                    if now >= deadline:
                        raise TimeoutError("限时战斗任务达到总超时")
                    frame = self.frame()
                    frames += 1
                    with self.coordinator.guard():
                        hud = None
                        try:
                            hud = self.vision.find_combat_hud(frame)
                        except Exception:
                            hud = None
                        if hud is None:
                            self._mouse_up()
                            if missing_since is None:
                                missing_since = now
                            if now - missing_since >= lost_after and (seen or now - started >= lost_after):
                                return CombatRunResult(True, "战斗画面已消失", seen, frames)
                            self._sleep(0.05)
                            continue
                        seen = True
                        missing_since = None
                        # Prompt recognition can raise if optional templates are
                        # unavailable; a missing prompt must never stop the
                        # basic attack loop.
                        resolve = dodge = None
                        try:
                            resolve = self.vision.find_resolve_prompt(frame)
                        except Exception:
                            resolve = None
                        try:
                            dodge = self.vision.find_dodge_prompt(frame)
                        except Exception:
                            dodge = None
                        if resolve is not None and dodge is None:
                            if prompt_armed["resolve"]:
                                prompt_armed["resolve"] = False
                                self._prompt("resolve", "right")
                            dodge = None
                        else:
                            prompt_armed["resolve"] = True
                        if dodge is not None and resolve is None:
                            if prompt_armed["dodge"]:
                                prompt_armed["dodge"] = False
                                self._prompt("dodge", "shift")
                        else:
                            prompt_armed["dodge"] = True
                        if resolve is None and dodge is None:
                            self._mouse_down()
                        self._sleep(0.03)
        finally:
            self._mouse_up()


def run_combat(task: Any, *, session: Optional[BountyCombatSession] = None, **kwargs) -> CombatRunResult:
    """Convenience entry point for callers that prefer a function."""
    return (session or BountyCombatSession(task)).run(**kwargs)


__all__ = ["BountyCombatSession", "CombatRunResult", "run_combat"]
