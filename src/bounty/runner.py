"""Bounded orchestration for the manual bounty task.

The runner only decides from observed pages. Navigation, combat, dialogue and
observation are injected collaborators so the flow can be regression-tested
without a game window or real input.
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Callable, Optional, Sequence

from .approach import BountyApproach
from .combat import BountyCombatSession
from .model import Page, ResultKind, TargetPanel
from .navigation import NavigationError, POSTER_POINTS, GROUND
from .observation import BountyObservationDriver, ObservationOutcome
from .rules import (
    STAGES,
    TALK_TIMEOUT,
    CLUE_CLICKS,
    BountyPlan,
    is_bounty_caught,
    settings,
)

FIGHT_LOST_SECONDS = 8.0
RESULT_TIMEOUT = 25.0
REVIVE_TIMEOUT = 60.0
CASE_TIMEOUT = 20.0
DEFAULT_FIGHT_TIMEOUT = 600


@dataclass(frozen=True)
class BountyRunResult:
    reason: str
    completed: tuple[str, ...]
    caught_current: bool = False


class BountyRunner:
    """Run manual bounty investigations until the board or limit is exhausted."""

    def __init__(
        self,
        navigator,
        *,
        plan: Optional[BountyPlan] = None,
        observation_driver_factory: Optional[Callable[[], Any]] = None,
        combat_session_factory: Optional[Callable[[], Any]] = None,
        approach_factory: Optional[Callable[[], Any]] = None,
        clock: Optional[Callable[[], float]] = None,
    ):
        self.nav = navigator
        self.clock = clock or navigator.now or time.monotonic
        if plan is None:
            config = getattr(getattr(navigator.session, "task", None), "config", {}) or {}
            plan = settings(config)
        self.plan = plan
        self._observation_driver_factory = observation_driver_factory
        self._combat_session_factory = combat_session_factory
        self._approach_factory = approach_factory
        self.done: list[str] = []
        self._current: Optional[str] = None

    # ------------------------------------------------------------ collaborators
    def _say(self, text: str):
        say = getattr(self.nav, "say", None)
        if callable(say):
            say(text)

    def _driver(self):
        if self._observation_driver_factory is not None:
            return self._observation_driver_factory()
        session = self.nav.session
        return BountyObservationDriver(
            session.task,
            vision=self.nav.vision,
            frame_source=session.screen,
        )

    def _combat_session(self):
        if self._combat_session_factory is not None:
            return self._combat_session_factory()
        session = self.nav.session
        return BountyCombatSession(session.task, frame_source=session.screen)

    def _approach(self):
        if self._approach_factory is not None:
            return self._approach_factory()
        return BountyApproach(self.nav, clock=self.clock)

    def _fight_timeout(self) -> int:
        config = getattr(getattr(self.nav.session, "task", None), "config", {}) or {}
        raw = config.get("Combat Timeout (seconds)", DEFAULT_FIGHT_TIMEOUT)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = DEFAULT_FIGHT_TIMEOUT
        return max(10, min(900, value))

    # --------------------------------------------------------------- reading
    @staticmethod
    def _is_held(obs) -> bool:
        return obs.page in (Page.CASE, Page.PANEL) and bool(
            obs.target_name or obs.leads or obs.panel is not None
        )

    @staticmethod
    def _is_empty_case(obs) -> bool:
        return obs.page == Page.CASE and obs.find("前往万事公契栏") is not None

    def _case_state(self):
        def check(obs):
            if self._is_held(obs):
                return "held"
            if self._is_empty_case(obs):
                return "empty"
            return None

        # BountyNavigator.wait returns the truthy value produced by its check,
        # not the frame observation itself. This check already normalizes that
        # value to the case state, so do not feed it back as an observation.
        return self.nav.wait(check, 6.0, "没读出现在的悬赏")

    @staticmethod
    def _unique_word(obs, token: str):
        matches = [w for w in obs.words if token in w.compact]
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def _action_word(obs):
        if obs.page != Page.RESULT or obs.result is None:
            return None
        labels = (
            ("复苏",) if obs.result == ResultKind.FAILURE
            else ("查看其他悬赏", "前往")
        )
        for label in labels:
            matches = [w for w in obs.words if label in w.compact and w.center_y > 900]
            if len(matches) == 1:
                return matches[0]
        return None

    # --------------------------------------------------------------- actions
    def _take(self, index: int, name: str) -> None:
        self._say(f"正在接取悬赏：{name}")
        def accept_button(obs):
            matches = [
                w for w in obs.words
                if "接取悬赏令" in w.compact and w.center_y > 600
            ]
            return matches[0] if len(matches) == 1 else None

        # The booth may still be finishing its opening animation right after
        # Page.BOARD is recognized; a single click can be ignored.  Keep
        # clicking the poster only while the board is still showing without
        # the accept button, and stop as soon as the detail panel opens.
        accept = self.nav.act(
            lambda: self.nav.click(*POSTER_POINTS[index], delay=0.25),
            still=lambda obs: obs.page == Page.BOARD and accept_button(obs) is None,
            check=accept_button,
            missing=f"没有打开「{name}」的悬赏令",
        )
        def accepted(obs):
            if obs.page in (Page.CASE, Page.PANEL):
                return Page.CASE
            if obs.page == Page.BOARD and len(obs.slots) > index:
                slot = obs.slots[index]
                if slot.name != name or slot.wait_seconds is not None or slot.vacant:
                    return Page.BOARD
            return None

        # The accept button can likewise ignore a click while the detail panel
        # is still settling. Retry it only while the accept button remains on
        # screen and the board still has not confirmed the new case.
        self.nav.act(
            lambda: self.nav.click(*accept.center, delay=0.3),
            still=lambda obs: accept_button(obs) is not None,
            check=accepted,
            missing=f"没有确认接到「{name}」",
            seconds=CASE_TIMEOUT,
        )

    def _reach(self, panel: TargetPanel) -> bool:
        title = panel.title or ""
        still = lambda obs: (
            obs.page in (Page.CASE, Page.PANEL)
            and obs.panel is not None
            and (panel.title is None or obs.panel.title == panel.title)
        )
        for attempt in range(2):
            self.nav.travel("track", still)
            result = self._approach().approach(panel)
            if result.arrived:
                return True
            self._say(f"还没走到「{title}」：{result.reason}")
            if attempt == 0:
                self.nav.open_case()
                again = self.nav.choose()
                if again.title != panel.title:
                    panel = again
                self._say(f"重新追踪「{panel.title or title}」")
        raise NavigationError(f"没走到「{title}」跟前：{result.reason}")

    def _settle(self) -> bool:
        obs = self.nav.wait(
            lambda seen: seen if self._action_word(seen) is not None else None,
            RESULT_TIMEOUT,
            "打完后没看到结算",
        )
        word = self._action_word(obs)
        caught = obs.result == ResultKind.SUCCESS and is_bounty_caught(
            [item.text for item in obs.words]
        )
        self.nav.click(*word.center, delay=0.3)
        if obs.result == ResultKind.FAILURE:
            self.nav.wait(
                lambda seen: seen if seen.page == Page.WORLD else None,
                REVIVE_TIMEOUT,
                "战斗失败后点了「复苏」没有反应",
            )
            raise NavigationError(
                f"战斗失败，悬赏「{self._current or '目标'}」还留着，需要重新挑战"
            )
        self.nav.wait(
            lambda seen: seen if seen.page in (Page.CASE, Page.PANEL) else None,
            CASE_TIMEOUT,
            "没有从结算回到悬赏缉录",
        )
        return caught

    def _fight(self) -> bool:
        obs = self.nav.observe()
        if obs.combat is None and obs.page != Page.COMBAT:
            self.nav.click(*GROUND, delay=0.08)
            self.nav.wait(
                lambda seen: seen if seen.combat is not None or seen.page == Page.COMBAT else None,
                12.0,
                f"点了宣战没有进入「{self._current or '目标'}」的战斗",
            )
        session = self._combat_session()
        deadline = self.clock() + self._fight_timeout()
        try:
            run = session.run(deadline=deadline, lost_after=FIGHT_LOST_SECONDS)
        except TimeoutError as error:
            raise NavigationError(str(error)) from error
        if not getattr(run, "ended", False):
            raise NavigationError(getattr(run, "reason", None) or "悬赏战斗已停止")
        return self._settle()

    def _ask(self) -> bool:
        obs = self.nav.observe()
        if obs.has_talk and obs.combat is None and obs.result is None:
            self.nav.press("f", down_time=0.06, after_sleep=0.3)
        driver = self._driver()
        talk = driver.run_dialogue(max_seconds=TALK_TIMEOUT)
        if talk.outcome == ObservationOutcome.STOPPED:
            raise NavigationError(talk.reason or "悬赏任务已停止")
        if talk.outcome != ObservationOutcome.DONE:
            raise NavigationError(f"对话没有结束：{talk.reason}")

        ready = self.nav.wait(
            lambda seen: seen
            if self._action_word(seen) is not None
            or seen.page == Page.CLUE
            or seen.clue_progress is not None
            or seen.end_observation
            else None,
            15.0,
            "说完话后没看到结果",
        )
        if ready.page == Page.RESULT:
            return self._settle()

        observed = driver.run_observation(
            max_clicks=CLUE_CLICKS,
            max_view_steps=15,
            max_seconds=180.0,
            click_finish=False,
        )
        if observed.outcome == ObservationOutcome.STOPPED:
            raise NavigationError(observed.reason or "悬赏任务已停止")
        if observed.outcome != ObservationOutcome.DONE:
            raise NavigationError(f"线索没找齐：{observed.reason}")
        current = self.nav.observe()
        finish = self._unique_word(current, "结束观察")
        if finish is None:
            raise NavigationError("没找到「结束观察」")
        self.nav.click(*finish.center, delay=0.3)
        return self._settle()

    def _solve(self) -> bool:
        for _ in range(STAGES):
            self.nav.open_case()
            panel = self.nav.choose()
            self._current = panel.title
            self._reach(panel)
            if panel.fight:
                caught = self._fight()
            else:
                caught = self._ask()
            if caught:
                self.done.append(panel.title or "悬赏")
                self._say(f"悬赏完成：{panel.title or '目标'}")
                return True
            self._say(f"已推进「{panel.title or '悬赏'}」，继续追踪")
        raise NavigationError("连续六个追踪阶段都未完成，已停下")

    # ------------------------------------------------------------------- run
    def run(self) -> BountyRunResult:
        self.done.clear()
        self._current = None
        self.nav.leave()
        while True:
            # The board stays open after accepting a poster, so return to the
            # case file before reading held/empty state on every iteration.
            self.nav.open_case()
            state = self._case_state()
            if state == "empty":
                if self.plan.max_bounties and len(self.done) >= self.plan.max_bounties:
                    return self._finish(f"已做到设定的 {self.plan.max_bounties} 个悬赏")
                # An empty case file is not the board: use its
                # "前往万事公契栏" shortcut, teleport, then open the booth.
                self.nav.travel("board", lambda obs: obs.page == Page.CASE)
                self.nav.open_board()
                picked = self.nav.pick_slot(
                    self.plan,
                    say=lambda left: self._say(f"等告示板刷新，约 {int(left)} 秒"),
                )
                if picked is None:
                    return self._finish("告示板没有可接的悬赏")
                index, name, _ = picked
                self._take(index, name)
                continue
            self._solve()
            # A caught target consumes one slot; read the case again in case the
            # reward panel is still open or another held target remains.
            if self.plan.max_bounties and len(self.done) >= self.plan.max_bounties:
                return self._finish(f"已做到设定的 {self.plan.max_bounties} 个悬赏")

    def _finish(self, reason: str) -> BountyRunResult:
        self.nav.leave()
        return BountyRunResult(reason, tuple(self.done), self._current in self.done)


__all__ = ["BountyRunResult", "BountyRunner"]
