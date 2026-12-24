"""Walk from the fast-travel point to the tracked bounty target.

The loop is deliberately discrete: turn towards the star marker, walk a short
bounded step, then take a fresh frame.  Arrival is decided by the game's own
challenge/dialogue prompt, not merely by a small distance reading.
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Callable, Optional

from .marker import find_marker

NEAR_METRES = 6.0
APPROACH_SECONDS = 240.0
MAX_NUDGES = 8
FRONT_DEGREES = 10.0
SPEED = 7.0


@dataclass(frozen=True)
class ApproachResult:
    arrived: bool
    reason: str
    marker_distance: Optional[int] = None


class BountyApproach:
    def __init__(self, navigator, *, marker_finder: Callable = find_marker,
                 turn: Optional[Callable] = None, clock: Optional[Callable[[], float]] = None,
                 total_seconds: float = APPROACH_SECONDS):
        self.nav = navigator
        self.marker_finder = marker_finder
        self._turn = turn
        self.clock = clock or time.monotonic
        self.total_seconds = float(total_seconds)

    def _turn_by(self, step: float):
        step = int(max(-1600, min(1600, round(step))))
        if step == 0:
            return
        direction = "right" if step > 0 else "left"
        if self._turn is not None:
            self._turn(direction, abs(step))
            return
        from src.camera_control import turn_view

        session = self.nav.session
        turn_view(
            session.task,
            session,
            self.nav.guard,
            direction,
            feature="悬赏",
            step=step,
        )

    def _walk(self, seconds: float):
        seconds = max(0.05, min(0.8, float(seconds)))
        session = self.nav.session
        if hasattr(session, "hold_key"):
            session.hold_key("w", seconds)
        else:
            session.task.send_key("w", down_time=seconds, after_sleep=seconds)

    def arrive_now(self, obs, panel, marker) -> bool:
        if panel.fight:
            return bool(getattr(obs, "has_challenge", False) or getattr(obs, "combat", None) is not None)
        return bool(getattr(obs, "has_talk", False))

    def approach(self, panel) -> ApproachResult:
        started = self.clock()
        blind_since = None
        blind_turns = 0
        nudges = 0
        last_bearing = 1.0
        while True:
            self.nav.guard()
            now = self.clock()
            if now - started >= self.total_seconds:
                return ApproachResult(False, f"走向目标超过 {self.total_seconds:g} 秒，已停下")
            frame = self.nav.session.screen()
            obs = self.nav.vision.observe(frame)
            marker = self.marker_finder(frame, self.nav.session.task)
            if self.arrive_now(obs, panel, marker):
                return ApproachResult(True, "到达提示已出现", getattr(marker, "metres", None))
            if getattr(obs, "combat", None) is not None:
                return ApproachResult(True, "目标已进入战斗", getattr(marker, "metres", None))

            if marker is None:
                if blind_since is None:
                    blind_since = now
                    blind_turns = 0
                if now - blind_since >= 4.0 and blind_turns >= 3:
                    return ApproachResult(False, "看不到目标标记超过 4 秒，已松键停下", None)
                # A star outside the view is normally pinned to the screen edge;
                # when it is absent, sweep in the last known direction.
                self._turn_by(300 if last_bearing >= 0 else -300)
                blind_turns += 1
                self.nav.sleep(0.25)
                continue

            blind_since = None
            last_bearing = float(marker.bearing)
            metres = marker.metres
            if metres is not None and metres <= NEAR_METRES:
                if abs(marker.bearing) > FRONT_DEGREES:
                    self._turn_by(max(40, min(1200, marker.bearing / 0.0175 * 0.8)))
                    self.nav.sleep(0.25)
                    continue
                nudges += 1
                if nudges > MAX_NUDGES:
                    return ApproachResult(False, f"离目标只剩 {metres} 米，但一直没有出现到达提示，已停下", metres)
                self._walk(0.18)
                self.nav.sleep(0.25)
                continue
            nudges = 0
            if abs(marker.bearing) > FRONT_DEGREES:
                self._turn_by(max(40, min(1600, marker.bearing / 0.0175 * 0.8)))
                self.nav.sleep(0.25)
                continue
            seconds = 0.75 if metres is None else (metres - 3.0) / SPEED
            self._walk(seconds)
            self.nav.sleep(0.2)


__all__ = ["ApproachResult", "BountyApproach"]
