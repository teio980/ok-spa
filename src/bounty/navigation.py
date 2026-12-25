"""Foreground session and page navigation for the manual bounty task.

Only this module talks to the running task for screenshots, keys and clicks.
All coordinates are pixels in the normalized 1920x1080 reference frame.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Optional, Tuple

from src.bounty.frames import normalize_frame
from src.bounty.model import BountyObservation, Lead, OcrWord, Page, TargetPanel
from src.click_timing import (
    CLICK_AFTER_SLEEP as AFTER_CLICK_SECONDS,
    CLICK_HOLD_SECONDS as HOLD_SECONDS,
    CLICK_HOVER_SECONDS as HOVER_SECONDS,
)
from src.foreground_session import ForegroundSession
from src.frame_geometry import REF_HEIGHT, REF_WIDTH, map_reference_point

BIG_TARGET = (966.0, 450.0)
MENU_NEXT = (1679.0, 516.0)
CASE_BUTTON = (163.0, 946.0)
PANEL_BACK = (1846.0, 61.0)
GROUND = (960.0, 540.0)
POSTER_POINTS = ((537.0, 500.0), (945.0, 500.0), (1397.0, 500.0))

BOARD_STEPS = 16
BOARD_WALK_SECONDS = 0.3
WALK_DOWN_TIME = 0.3
F_DOWN_TIME = 0.06
RETRY_SECONDS = 1.5
POLL_SECONDS = 0.1
BOARD_REFRESH_MARGIN_SECONDS = 2
MAX_REFRESH_WAIT_SECONDS = 360

KNOWN_PLACES = (Page.WORLD, Page.MENU, Page.MENU_ENTRY, Page.BOARD, Page.CASE)
PANEL_PAGES = (Page.PANEL, Page.CASE)


class NavigationError(RuntimeError):
    """A visible page or expected action did not reach the required state."""


def _panel_is_open(obs: BountyObservation) -> bool:
    return obs.page == Page.PANEL or (obs.page == Page.CASE and obs.panel is not None)


def _case_visible(obs: BountyObservation) -> bool:
    return obs.page in (Page.CASE, Page.PANEL)


def _board_prompt(obs: BountyObservation) -> bool:
    if obs.has_board_prompt:
        return True
    if obs.page != Page.WORLD:
        return False
    for word in obs.words:
        if "万事公契栏" in word.compact and word.center_y >= 450:
            return True
    return False


def _unique_word(obs: BountyObservation, text: str) -> Optional[OcrWord]:
    target = "".join(text.split())
    matches = [word for word in obs.words if target in word.compact]
    return matches[0] if len(matches) == 1 else None


def _word(obs: BountyObservation, text: str) -> Optional[OcrWord]:
    return obs.find(text)


def _confirm_word(obs: BountyObservation) -> Optional[OcrWord]:
    word = _word(obs, "确认")
    if word is None:
        return None
    if obs.page == Page.CONFIRM:
        return word
    words = [item.compact for item in obs.words]
    if any("追踪目标" in item for item in words) and any("快速移动" in item for item in words):
        return word
    return None


class BountySession(ForegroundSession):
    """Pause/stop/focus-checked adapter from the task to the normalized frame."""

    EXIT_ERROR = NavigationError
    STOPPED_MESSAGE = "悬赏任务已停止"
    NOT_FOREGROUND_MESSAGE = "自动悬赏需要游戏窗口保持在前台"
    CLICK_DOWN_TIME = HOLD_SECONDS
    CLICK_AFTER_SLEEP = AFTER_CLICK_SECONDS
    KEY_DOWN_TIME = 0.08

    def _normalize_frame(self, frame):
        try:
            return normalize_frame(frame)
        except Exception as error:
            raise NavigationError(str(error)) from error

    def _check_input(self):
        check = getattr(self.task, "_input_guard_check", None)
        if not callable(check):
            return
        decision = check()
        if not getattr(decision, "ok", False):
            detail = getattr(decision, "detail", None) or "当前不能发送键鼠输入"
            raise NavigationError(str(detail))

    def click(self, x, y, delay=None):
        """Hover, hold and settle before the next frame, as the other UI flows do.

        The cursor-sync background backend moves the real cursor to the target
        only after ``move_relative`` and posts the button messages shortly
        afterwards.  A bare ``click_relative`` therefore leaves heavy pages
        little time to register hover before the press, and the first click is
        swallowed.  Send the same public ``move`` → hover wait → ``click``
        sequence that the training flow uses; it works for both foreground
        pointer input and cursor-sync background input.
        """
        self._check_input()
        self._ensure_running()
        relative_x, relative_y = map_reference_point(
            x, y, (REF_WIDTH, REF_HEIGHT), self._frame_geometry
        )
        self.task.move_relative(relative_x, relative_y)
        self.sleep(HOVER_SECONDS)
        self._check_input()
        self._ensure_running()
        self.task.click_relative(
            relative_x,
            relative_y,
            down_time=self.CLICK_DOWN_TIME,
            after_sleep=self.CLICK_AFTER_SLEEP,
        )
        self._ensure_running()
        if delay is not None:
            self.sleep(max(0.0, float(delay)))

    def press_key(self, name, down_time=None, after_sleep=None):
        self._check_input()
        self._ensure_running()
        self.task.send_key(
            name,
            down_time=self.KEY_DOWN_TIME if down_time is None else float(down_time),
            after_sleep=0.08 if after_sleep is None else float(after_sleep),
        )
        self._ensure_running()

    def hold_key(self, name, seconds):
        self._check_input()
        self._ensure_running()
        self.task.send_key(name, down_time=float(seconds), after_sleep=float(seconds))
        self._ensure_running()

    def report(self, key, text):
        report = getattr(self.task, "info_set", None)
        if callable(report):
            report(key, text)

    def log(self, message):
        log = getattr(self.task, "log_info", None)
        if callable(log):
            log(message)


class BountyNavigator:
    """Observation-driven primitives and page navigation for a bounty run."""

    def __init__(self, session, vision, clock: Optional[Callable[[], float]] = None):
        self.session = session
        self.vision = vision
        self._clock = clock or getattr(session, "now", None) or time.monotonic

    # ------------------------------------------------------------- basics
    def now(self) -> float:
        return float(self._clock())

    def sleep(self, seconds: float):
        self.session.sleep(max(0.0, float(seconds)))

    def guard(self):
        self.session._ensure_running()

    def observe(self) -> BountyObservation:
        self.guard()
        return self.vision.observe(self.session.screen())

    def say(self, text: str):
        report = getattr(self.session, "report", None)
        if callable(report):
            report("悬赏进度", text)

    def click(self, x: float, y: float, *, delay: float = 0.16):
        self.session.click(x, y, delay=delay)

    def press(self, key: str, *, down_time: Optional[float] = None, after_sleep: float = 0.16):
        self.session.press_key(key, down_time=down_time, after_sleep=after_sleep)

    def press_f(self):
        self.press("f", down_time=F_DOWN_TIME, after_sleep=0.3)

    def press_escape(self):
        self.press("esc", down_time=0.08, after_sleep=0.35)

    def _wait_until(self, check, until: float):
        seen = 0
        while True:
            self.guard()
            value = check(self.observe())
            if value:
                seen += 1
                if seen >= 2:
                    return value
            else:
                seen = 0
            now = self.now()
            if now >= until:
                return None
            self.sleep(min(POLL_SECONDS, max(0.001, until - now)))

    def wait(self, check, seconds: float, missing: Optional[str] = None):
        """Wait for the check to be truthy on two consecutive frames.

        Even a zero-second wait reads two frames. A timeout returns None unless
        ``missing`` names the failure message. The checked value may be a fresh
        observation/word each frame, so stability counts consecutive truthy
        frames instead of comparing frame payloads (OCR confidences and extra
        boxes vary between two reads of the same screen).
        """
        deadline = self.now() + max(0.0, float(seconds))
        seen = 0
        samples = 0
        while True:
            self.guard()
            value = check(self.observe())
            samples += 1
            if value:
                seen += 1
                if seen >= 2:
                    return value
            else:
                seen = 0
            now = self.now()
            if samples >= 2 and now >= deadline:
                if missing is not None:
                    raise NavigationError(missing)
                return None
            self.sleep(min(POLL_SECONDS, max(0.001, deadline - now)))

    def act(self, action: Callable[[], Any], still, check, missing: str, *,
            seconds: float = 12.0, retry: float = RETRY_SECONDS):
        """Run an action, wait for its result and retry only while the page stays."""
        deadline = self.now() + float(seconds)
        while True:
            self.guard()
            action()
            slice_end = min(deadline, self.now() + float(retry))
            while True:
                value = self._wait_until(check, slice_end)
                if value is not None:
                    return value
                if self.now() >= slice_end:
                    break
            if self.now() >= deadline:
                raise NavigationError(missing)
            still_end = min(deadline, self.now() + 0.5)
            still_value = self._wait_until(still, still_end)
            if still_value is not None:
                continue
            value = self._wait_until(check, deadline)
            if value is not None:
                return value
            raise NavigationError(missing)

    # -------------------------------------------------------- page reading
    @staticmethod
    def place(obs: BountyObservation) -> Optional[Page]:
        if obs.page in (
            Page.BOARD, Page.CASE, Page.DETAIL, Page.PANEL, Page.WORLD,
            Page.MENU, Page.MENU_ENTRY,
        ):
            return obs.page
        return None

    def where(self, seconds: float = 15.0) -> Page:
        return self.wait(
            self.place,
            seconds,
            "没有认出大世界、主菜单、万事公契栏或悬赏缉录，请回到大世界再启动",
        )

    def _changed_place(self, here: Page):
        def check(obs):
            current = self.place(obs)
            if current is not None and current != here:
                return current
            return None
        return check

    def leave(self) -> Page:
        here = self.where()
        while here not in (Page.WORLD, Page.MENU):
            here = self.act(
                self.press_escape,
                still=lambda obs, expected=here: self.place(obs) == expected,
                check=self._changed_place(here),
                missing="没有退回大世界",
            )
        return here

    def open_case(self):
        here = self.where(15.0)
        if here == Page.CASE:
            return
        if here in (Page.DETAIL, Page.PANEL):
            # A poster detail or target panel can be left open after an
            # interrupted attempt; Escape closes it, then re-read below.
            self.act(
                self.press_escape,
                still=lambda obs, expected=here: self.place(obs) == expected,
                check=self._changed_place(here),
                missing="没有关闭当前悬赏页面",
            )
            return self.open_case()
        if here == Page.BOARD:
            self.act(
                lambda: self.click(*CASE_BUTTON, delay=0.2),
                still=lambda obs: self.place(obs) == Page.BOARD,
                check=lambda obs: _case_visible(obs),
                missing="没有从告示板打开悬赏缉录",
            )
            return
        if here == Page.WORLD:
            here = self.act(
                self.press_escape,
                still=lambda obs: self.place(obs) == Page.WORLD,
                check=lambda obs: next(
                    (p for p in (self.place(obs),) if p in (Page.MENU, Page.MENU_ENTRY)),
                    None,
                ),
                missing="没有打开主菜单",
            )
        if here == Page.MENU:
            here = self.act(
                lambda: self.click(*MENU_NEXT, delay=0.25),
                still=lambda obs: self.place(obs) == Page.MENU,
                check=lambda obs: (
                    Page.MENU_ENTRY if self.place(obs) == Page.MENU_ENTRY else None
                ),
                missing="主菜单第二页没找到「悬赏缉录」",
            )
        if here != Page.MENU_ENTRY:
            self.where(5.0)
            raise NavigationError("主菜单第二页没找到「悬赏缉录」")
        entry = self.wait(
            lambda obs: _unique_word(obs, "悬赏缉录") if self.place(obs) == Page.MENU_ENTRY else None,
            5.0,
            "主菜单第二页没找到「悬赏缉录」",
        )
        self.act(
            lambda: self.click(*entry.center, delay=0.25),
            still=lambda obs: self.place(obs) == Page.MENU_ENTRY and obs.find("悬赏缉录") is not None,
            check=_case_visible,
            missing="没有打开悬赏缉录",
        )

    # ------------------------------------------------------------- travel
    def _map_offer(self, obs: BountyObservation):
        if obs.page != Page.MAP:
            return None
        for label in ("快速移动", "前往"):
            word = _word(obs, label)
            if word is not None:
                return label, word.center
        return None

    def travel(self, name: str, still) -> BountyObservation:
        if name == "board":
            opener_error = "悬赏缉录里没有「前往万事公契栏」"
            opener_label = "前往万事公契栏"
        else:
            opener_error = "目标说明里没有「追踪调查」"
            opener_label = "追踪调查"

        def opener(obs):
            if not still(obs):
                return None
            word = _word(obs, opener_label)
            return word if word is not None else None

        opener_word = self.wait(opener, 5.0, opener_error)
        offer = self.act(
            lambda: self.click(*opener_word.center, delay=0.3),
            still=still,
            check=self._map_offer,
            missing="地图上没有「快速移动」或「前往」",
        )
        label, point = offer
        if label == "前往":
            confirm = self.act(
                lambda: self.click(*point, delay=0.3),
                still=self._map_offer,
                check=_confirm_word,
                missing="点了「前往」没有出现确认框",
            )
            self.act(
                lambda: self.click(*confirm.center, delay=0.3),
                still=_confirm_word,
                check=lambda obs: not _confirm_word(obs),
                missing="点了「确认」没有反应",
            )
        else:
            self.act(
                lambda: self.click(*point, delay=0.3),
                still=self._map_offer,
                check=lambda obs: not self._map_offer(obs),
                missing="点了「快速移动」没有反应",
            )
        return self.wait(
            lambda obs: obs if obs.page == Page.WORLD else None,
            60.0,
            "传送后没有回到大世界",
        )

    # -------------------------------------------------------------- board
    def open_board(self) -> BountyObservation:
        for _ in range(BOARD_STEPS):
            obs = self.observe()
            if _board_prompt(obs):
                self.act(
                    self.press_f,
                    still=_board_prompt,
                    check=lambda seen: seen if seen.page == Page.BOARD else None,
                    missing="按 F 没有打开万事公契栏",
                )
                return self.observe()
            self.session.hold_key("w", WALK_DOWN_TIME)
            self.sleep(WALK_DOWN_TIME)
        raise NavigationError("没走到万事公契栏跟前")

    @staticmethod
    def _dealt(obs: BountyObservation):
        if obs.page != Page.BOARD or len(obs.slots) != 3:
            return None
        for slot in obs.slots:
            if not slot.name and slot.wait_seconds is None:
                return None
        return tuple(slot.name for slot in obs.slots)

    @staticmethod
    def _any_name(obs: BountyObservation):
        if obs.page != Page.BOARD:
            return None
        names = tuple(slot.name for slot in obs.slots)
        return names if any(names) else None

    def _wanted(self, plan, name: Optional[str]) -> bool:
        if not name:
            return False
        return not any(word in name for word in getattr(plan, "skip_words", ()))

    def _rest(self, seconds: float, on_wait=None, say=None):
        end = self.now() + min(float(seconds), float(MAX_REFRESH_WAIT_SECONDS))
        while True:
            self.guard()
            left = end - self.now()
            if left <= 0:
                return
            if say is not None:
                say(left)
            self.sleep(min(1.0, left))

    def _dealt_obs(self, obs: BountyObservation):
        return obs if self._dealt(obs) is not None else None

    def _any_name_obs(self, obs: BountyObservation):
        return obs if self._any_name(obs) is not None else None

    def pick_slot(self, plan, *, on_wait=None, say=None):
        """Read the three posters, pick the first wanted one or wait for a refill."""
        while True:
            obs = self.wait(self._dealt_obs, 5.0, missing=None)
            if obs is None:
                obs = self.wait(self._any_name_obs, 3.0, "没有读出万事公契栏上的悬赏")
            ordered = sorted(obs.slots, key=lambda slot: slot.index)
            for slot in ordered:
                if slot.available and self._wanted(plan, slot.name):
                    return slot.index, slot.name, obs
            waits = [slot.wait_seconds for slot in ordered if slot.wait_seconds is not None]
            if not waits or not getattr(plan, "wait_for_refill", True):
                return None
            seconds = min(waits) + BOARD_REFRESH_MARGIN_SECONDS
            self._rest(seconds, on_wait=on_wait, say=say)

    def _wait_for_observation(self, predicate):
        seen = 0
        while True:
            self.guard()
            obs = self.observe()
            value = predicate(obs)
            if value:
                seen += 1
                if seen >= 2:
                    return obs
            else:
                seen = 0
            self.sleep(POLL_SECONDS)

    # --------------------------------------------------------------- case
    def close_panel(self) -> BountyObservation:
        obs = self.wait(
            lambda seen: seen if seen.page in PANEL_PAGES else None,
            6.0,
            "没有认出悬赏缉录页",
        )
        if not _panel_is_open(obs):
            return obs
        self.act(
            lambda: self.click(*PANEL_BACK, delay=0.2),
            still=_panel_is_open,
            check=lambda seen: seen.page == Page.CASE and seen.panel is None,
            missing="目标说明没有关闭",
        )
        return self.observe()

    def look_at(self, point: Tuple[float, float]) -> TargetPanel:
        def opened(obs: BountyObservation):
            if _panel_is_open(obs) and obs.panel is not None:
                return obs.panel
            return None

        self.act(
            lambda: self.click(point[0], point[1], delay=0.2),
            still=lambda obs: obs.page == Page.CASE and not _panel_is_open(obs),
            check=opened,
            missing="没有打开目标说明",
        )
        obs = self._wait_for_observation(lambda seen: opened(seen))
        return obs.panel

    def choose(self) -> TargetPanel:
        self.close_panel()
        found = self.wait(lambda obs: obs.leads or None, 4.0, missing=None) or ()
        known = self.wait(
            lambda obs: getattr(obs, "target_name", None) or None,
            1.5,
            missing=None,
        )

        if known:
            panel = self.look_at(BIG_TARGET)
            if panel.ready:
                return panel
            self.close_panel()

        left = [lead for lead in found if not lead.completed and not lead.big]
        talk: Optional[Lead] = None
        for position, lead in enumerate(left):
            panel = self.look_at((lead.center_x, lead.center_y))
            if panel.ready and not panel.fight:
                updated = self.wait(
                    lambda obs: obs.panel
                    if obs.panel is not None and obs.panel.ready and obs.panel.fight
                    else None,
                    1.5,
                    missing=None,
                )
                if updated is not None:
                    panel = updated
            is_last = position == len(left) - 1
            if panel.ready and (panel.fight or is_last):
                return panel
            if panel.ready:
                talk = lead
            self.close_panel()

        if talk is not None:
            return self.look_at((talk.center_x, talk.center_y))

        if left or known or not found:
            raise NavigationError("悬赏目标还没解锁，也没有能追踪的前置目标")

        def revealed(obs: BountyObservation):
            return getattr(obs, "target_name", None) or None

        self.act(
            lambda: self.click(*BIG_TARGET, delay=0.2),
            still=lambda obs: not getattr(obs, "target_name", None),
            check=revealed,
            missing="线索找齐了，但没有揭晓悬赏目标",
        )
        return self.choose()
