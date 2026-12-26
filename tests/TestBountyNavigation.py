"""Offline page-navigation tests for BountyNavigator (no game or real input)."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from src.bounty.model import BountyObservation, OcrWord, Page
from src.bounty.navigation import (
    CASE_BUTTON,
    MENU_NEXT,
    BountyNavigator,
    BountySession,
    NavigationError,
)
from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, CLICK_HOVER_SECONDS

ENTRY_WORD = OcrWord("悬赏缉录", 300, 500, 160, 36)
ENTRY_LABEL = "主菜单第二页没找到「悬赏缉录」"


class ScriptedSession:
    """Pages react to the navigator's actions the way the real menus do."""

    def __init__(self, page, *, after_escape=None, after_next=None):
        self.page = page
        self.after_escape = after_escape
        self.after_next = after_next
        self._now = 100.0
        self.keys = []
        self.clicks = []
        self.reports = []

    def now(self):
        return self._now

    def sleep(self, seconds):
        self._now += max(0.0, float(seconds))

    def _ensure_running(self):
        pass

    def report(self, key, text):
        self.reports.append((key, text))

    def screen(self):
        if self.page == Page.MENU_ENTRY:
            return BountyObservation(page=self.page, words=(ENTRY_WORD,))
        return BountyObservation(page=self.page)

    def press_key(self, name, down_time=None, after_sleep=None):
        self.keys.append(name)
        self._now += float(after_sleep or 0.0)
        if name == "esc" and self.page in (Page.DETAIL, Page.PANEL):
            self.page = Page.CASE
        if name == "esc" and self.page == Page.WORLD and self.after_escape is not None:
            self.page = self.after_escape

    def click(self, x, y, delay=None):
        point = (float(x), float(y))
        self.clicks.append(point)
        self._now += float(delay or 0.0)
        if point == MENU_NEXT and self.page == Page.MENU and self.after_next is not None:
            self.page = self.after_next
        elif point == CASE_BUTTON and self.page == Page.BOARD:
            self.page = Page.CASE
        elif self.page == Page.MENU_ENTRY and point == ENTRY_WORD.center:
            self.page = Page.CASE


class FrameVision:
    def observe(self, frame):
        return frame


def make_navigator(session):
    return BountyNavigator(session, FrameVision(), clock=session.now)


class OpenCaseTests(unittest.TestCase):
    def test_world_through_first_menu_page_opens_case(self):
        session = ScriptedSession(
            Page.WORLD, after_escape=Page.MENU, after_next=Page.MENU_ENTRY
        )
        make_navigator(session).open_case()
        self.assertEqual(session.page, Page.CASE)
        self.assertEqual(session.keys, ["esc"])
        self.assertEqual(
            session.clicks[:2], [MENU_NEXT, ENTRY_WORD.center]
        )

    def test_menu_first_page_opens_case(self):
        session = ScriptedSession(Page.MENU, after_next=Page.MENU_ENTRY)
        make_navigator(session).open_case()
        self.assertEqual(session.page, Page.CASE)
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks[0], MENU_NEXT)

    def test_world_whose_menu_opens_on_entry_page_opens_case(self):
        session = ScriptedSession(Page.WORLD, after_escape=Page.MENU_ENTRY)
        make_navigator(session).open_case()
        self.assertEqual(session.page, Page.CASE)
        self.assertEqual(session.keys, ["esc"])
        self.assertEqual(session.clicks, [ENTRY_WORD.center])

    def test_case_page_needs_no_action(self):
        session = ScriptedSession(Page.CASE)
        make_navigator(session).open_case()
        self.assertEqual(session.page, Page.CASE)
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.keys, [])

    def test_board_button_opens_case(self):
        session = ScriptedSession(Page.BOARD)
        make_navigator(session).open_case()
        self.assertEqual(session.page, Page.CASE)
        self.assertEqual(session.clicks, [CASE_BUTTON])

    def test_missing_entry_page_still_reports_the_original_reason(self):
        session = ScriptedSession(Page.MENU)
        with self.assertRaises(NavigationError) as raised:
            make_navigator(session).open_case()
        self.assertEqual(str(raised.exception), ENTRY_LABEL)
        self.assertGreaterEqual(len(session.clicks), 1)
        self.assertEqual(session.page, Page.MENU)


class SequenceVision:
    def __init__(self, frames):
        self._frames = list(frames)
        self.calls = 0

    def observe(self, _frame):
        self.calls += 1
        return self._frames[min(self.calls - 1, len(self._frames) - 1)]


class WaitStabilityTests(unittest.TestCase):
    def test_wait_accepts_fresh_observation_objects_for_the_same_screen(self):
        # Real OCR returns a new observation/word each frame: confidences move
        # and an extra box can appear.  Both frames still show the same page.
        session = ScriptedSession(Page.CASE)
        first = BountyObservation(
            page=Page.CASE,
            words=(OcrWord("悬赏缉录", 100, 40, 120, 30, 0.92),),
        )
        second = BountyObservation(
            page=Page.CASE,
            words=(
                OcrWord("悬赏缉录", 101, 40, 120, 30, 0.87),
                OcrWord("47ms", 230, 1050, 80, 22, 0.71),
            ),
        )
        self.assertNotEqual(first, second)
        vision = SequenceVision([first, second])
        navigator = BountyNavigator(session, vision, clock=session.now)

        result = navigator.wait(
            lambda obs: obs if obs.page == Page.CASE else None,
            1.0,
            "missing",
        )

        self.assertIs(result, second)
        self.assertEqual(vision.calls, 2)

    def test_falsy_frame_resets_the_consecutive_count(self):
        session = ScriptedSession(Page.CASE)
        case_frame = BountyObservation(page=Page.CASE)
        world_frame = BountyObservation(page=Page.WORLD)
        vision = SequenceVision([case_frame, world_frame, case_frame, case_frame])
        navigator = BountyNavigator(session, vision, clock=session.now)

        result = navigator.wait(
            lambda obs: obs if obs.page == Page.CASE else None,
            2.0,
            "missing",
        )

        self.assertEqual(result.page, Page.CASE)
        self.assertEqual(vision.calls, 4)


class OpenCaseOverlayTests(unittest.TestCase):
    def test_open_case_closes_poster_detail_with_escape(self):
        session = ScriptedSession(Page.DETAIL)
        make_navigator(session).open_case()
        self.assertEqual(session.page, Page.CASE)
        self.assertEqual(session.keys, ["esc"])
        self.assertEqual(session.clicks, [])

    def test_open_case_closes_target_panel_with_escape(self):
        session = ScriptedSession(Page.PANEL)
        make_navigator(session).open_case()
        self.assertEqual(session.page, Page.CASE)
        self.assertEqual(session.keys, ["esc"])
        self.assertEqual(session.clicks, [])


class ClickTask:
    """Foreground task double recording pointer and wait calls only."""

    def __init__(self, blocked_after_hover=False):
        self.events = []
        self.blocked_after_hover = blocked_after_hover
        self.guard_calls = 0

    def exit_is_set(self):
        return False

    def _is_foreground(self):
        return True

    def _input_guard_check(self):
        self.guard_calls += 1
        if self.blocked_after_hover and self.guard_calls >= 2:
            return SimpleNamespace(ok=False, detail="用户在操作")
        return SimpleNamespace(ok=True)

    def move_relative(self, rx, ry):
        self.events.append(("move", rx, ry))

    def click_relative(self, rx, ry, *, down_time, after_sleep):
        self.events.append(("click", rx, ry, down_time, after_sleep))

    def sleep(self, seconds):
        self.events.append(("sleep", seconds))


class BountySessionClickTests(unittest.TestCase):
    def test_click_hovers_before_pressing_and_holds_like_training_clicks(self):
        task = ClickTask()
        BountySession(task).click(960, 540, delay=0.16)
        self.assertEqual(
            task.events,
            [
                ("move", 0.5, 0.5),
                ("sleep", CLICK_HOVER_SECONDS),
                ("click", 0.5, 0.5, CLICK_HOLD_SECONDS, CLICK_AFTER_SLEEP),
                ("sleep", 0.16),
            ],
        )

    def test_click_rechecks_user_input_after_hover_before_pressing(self):
        task = ClickTask(blocked_after_hover=True)
        with self.assertRaisesRegex(NavigationError, "用户在操作"):
            BountySession(task).click(960, 540)
        self.assertEqual(task.events, [("move", 0.5, 0.5),
                                       ("sleep", CLICK_HOVER_SECONDS)])
        self.assertEqual(task.guard_calls, 2)


if __name__ == "__main__":
    unittest.main()
