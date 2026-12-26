"""Offline fail-closed tests for blocking login-reward / mode-switch dialogs."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from src.blocking_dialogs import (
    LOGIN_REWARD, MODE_SWITCH, detect_blocking_dialog, parse_blocking_dialog,
)
from src.daily_extras import DailyExtrasRunner
from src.daily_extras_reader import DailyExtrasReader
from src.training_flow import Scene, TrainingFlow
from tests.TestDailyExtras import StateOcr, activity_boxes
from tests.TestDailyRewards import FakeClock, FakeOcrTask, FakeSession, blank, world


W, H = 1280, 720


def box(name, cx, cy, width=120, height=28):
    return SimpleNamespace(name=name, x=cx - width / 2, y=cy - height / 2,
                           width=width, height=height)


def mode_boxes(*, cancel=(480, 400), confirm=(800, 400), title=(640, 250)):
    boxes = [box("模式切换", *title)]
    if cancel is not None:
        boxes.append(box("取消", *cancel))
    if confirm is not None:
        boxes.append(box("确认", *confirm))
    return boxes


def login_boxes(*, claim=(640, 360), days=(640, 200)):
    boxes = []
    if days is not None:
        boxes.append(box("剩余天数：21", *days))
    if claim is not None:
        boxes.append(box("点击领取", *claim))
    return boxes


class TestBlockingDialogParser(unittest.TestCase):
    def test_mode_switch_returns_cancel_never_confirm(self):
        for cancel, confirm in (((480, 400), (800, 400)), ((800, 400), (480, 400))):
            prompt = parse_blocking_dialog(mode_boxes(cancel=cancel, confirm=confirm), W, H)
            self.assertEqual((prompt.kind, prompt.x, prompt.y, prompt.label),
                             (MODE_SWITCH, cancel[0] / W, cancel[1] / H, "取消"))

    def test_mode_switch_requires_title_above_and_unique_same_row_pair(self):
        self.assertIsNone(parse_blocking_dialog(mode_boxes(confirm=None), W, H))
        self.assertIsNone(parse_blocking_dialog(mode_boxes(cancel=None), W, H))
        self.assertIsNone(parse_blocking_dialog(mode_boxes(title=(640, 500)), W, H))
        self.assertIsNone(parse_blocking_dialog(mode_boxes(confirm=(800, 470)), W, H))
        boxes = mode_boxes() + [box("取消", 1000, 400)]
        self.assertIsNone(parse_blocking_dialog(boxes, W, H))
        boxes = mode_boxes() + [box("确认", 1050, 400)]
        self.assertIsNone(parse_blocking_dialog(boxes, W, H))

    def test_mode_switch_plain_confirm_dialog_is_not_touched(self):
        boxes = [box("是否确认退出", 640, 250), box("取消", 480, 400), box("确认", 800, 400)]
        self.assertIsNone(parse_blocking_dialog(boxes, W, H))

    def test_login_reward_returns_claim_center_only_with_day_anchor_above(self):
        prompt = parse_blocking_dialog(login_boxes(), W, H)
        self.assertEqual((prompt.kind, prompt.x, prompt.y, prompt.label),
                         (LOGIN_REWARD, 640 / W, 360 / H, "点击领取"))
        self.assertIsNone(parse_blocking_dialog(login_boxes(days=None), W, H))
        self.assertIsNone(parse_blocking_dialog(login_boxes(days=(640, 500)), W, H))
        self.assertIsNone(parse_blocking_dialog(login_boxes(claim=None), W, H))

    def test_login_reward_split_ocr_boxes_and_ambiguity_fail_closed(self):
        boxes = [box("剩余天数：21", 640, 200), box("点击", 600, 360, width=52),
                 box("领取", 660, 360, width=52)]
        prompt = parse_blocking_dialog(boxes, W, H)
        self.assertIsNotNone(prompt)
        self.assertAlmostEqual(prompt.x, 630 / W)
        boxes = login_boxes() + [box("点击领取", 900, 360)]
        self.assertIsNone(parse_blocking_dialog(boxes, W, H))

    def test_empty_or_malformed_ocr_rows_never_recognise(self):
        self.assertIsNone(parse_blocking_dialog([], W, H))
        self.assertIsNone(parse_blocking_dialog([SimpleNamespace(name="取消")], W, H))
        self.assertIsNone(parse_blocking_dialog(None, W, H))
        self.assertIsNone(parse_blocking_dialog(mode_boxes(), 0, H))


class _RecordingOcr:
    def __init__(self, boxes, shapes=None, error=None):
        self.boxes, self.shapes, self.error = boxes, shapes, error
        self.calls = []

    def ocr(self, frame=None, threshold=None):
        self.calls.append((frame.shape, threshold))
        if self.shapes is not None:
            self.shapes.append(frame.shape)
        if self.error is not None:
            raise self.error
        return list(self.boxes)


class TestBlockingDialogDetectionAndRunners(unittest.TestCase):
    def test_detection_downscales_1080p_to_calibrated_ocr_input(self):
        shapes = []
        task = _RecordingOcr(mode_boxes(), shapes=shapes)
        prompt = detect_blocking_dialog(task, np.zeros((1080, 1920, 3), np.uint8))
        self.assertIsNotNone(prompt)
        self.assertEqual(shapes, [(720, 1280, 3)])
        self.assertEqual(task.calls[0][1], .80)

    def test_activity_open_dismisses_verified_login_reward_then_presses_activity(self):
        from src.pending_charges import PendingChargeLedger
        with tempfile.TemporaryDirectory() as tmp, patch(
            "src.daily_rewards.default_ledger",
            return_value=PendingChargeLedger(Path(tmp) / "ledger.json"),
        ):
            session, ocr, state = self._activity_harness()
            runner = DailyExtrasRunner(session, reader=DailyExtrasReader(task=ocr),
                                       stability_timeout=1, poll=.25, sections=["activity"],
                                       report_unselected=False, clock=FakeClock(),
                                       navigation_timeout=4.0)
            runner._open_extra("activity")
        self.assertEqual(session.clicks[0], (640.0, 360.0))
        self.assertEqual(session.clicks.count((640.0, 360.0)), 1)
        self.assertEqual(session.keys.count("f1"), 1)
        self.assertTrue(any("login_reward" in note for note in session.notes))

    def _activity_harness(self):
        # Start on the login-reward screen; clicking its claim prompt reveals world.
        state = {"screen": "login", "boxes": login_boxes()}
        ocr = StateOcr(state)
        session = FakeSession(np.zeros((720, 1280, 3), np.uint8), task=ocr)
        clock = FakeClock()
        session.sleep = clock.sleep

        def show(screen):
            state["screen"] = screen
            if screen == "login":
                state["boxes"] = login_boxes()
                session.frame = np.zeros((720, 1280, 3), np.uint8)
            elif screen == "world":
                state["boxes"] = []
                session.frame = world()
            elif screen == "activity_ready":
                state["boxes"] = activity_boxes()
                session.frame = blank()

        def on_click(s, x, y):
            if state["screen"] == "login" and (x, y) == (640.0, 360.0):
                show("world")

        def on_press(s, key):
            if key == "f1" and state["screen"] == "world":
                show("activity_ready")

        session.on_click, session.on_press = on_click, on_press
        return session, ocr, state


class TestTrainingFlowBlockingDialog(unittest.TestCase):
    def test_entry_popup_click_is_bounded_and_uses_scaled_coordinates(self):
        clock = FakeClock()
        ocr = _RecordingOcr(login_boxes())
        task = SimpleNamespace(ocr=ocr.ocr, log_info=lambda *a, **k: None)
        session = FakeSession(np.zeros((720, 1280, 3), np.uint8), task=task)
        session.sleep = clock.sleep
        flow = object.__new__(TrainingFlow)
        flow.task, flow.session, flow.clock = task, session, clock
        flow._sleep, flow._raw_shape = clock.sleep, (720, 1280, 3)
        flow._entry_popup_clicks, flow._next_entry_popup_check = 0, 0.0
        self.assertTrue(flow._handle_entry_popup())
        clock.sleep(.30)  # let the bounded post-click settle window elapse
        self.assertTrue(flow._handle_entry_popup())
        self.assertFalse(flow._handle_entry_popup())
        self.assertEqual(len(session.clicks), 2)
        self.assertAlmostEqual(session.clicks[0][0], 640)
        self.assertAlmostEqual(session.clicks[0][1], 360)

    def test_fight_dismisses_mode_switch_and_returns_to_reward(self):
        flow, session, state, clock = self._fight_flow(always_popup=False)
        calls = {"recognize": 0}

        def recognize(*args, **kwargs):
            calls["recognize"] += 1
            return Scene("battle" if calls["recognize"] <= 4 else "reward_walk")

        with patch("src.training_flow.recognize", side_effect=recognize), patch(
            "src.training_flow.make_hit", return_value=lambda *_: None
        ), patch("src.training_flow.combat_state", return_value=None):
            result = flow._fight()
        self.assertEqual(result.page, "reward_walk")
        self.assertEqual(len(session.clicks), 1)
        self.assertAlmostEqual(session.clicks[0][0], 480)
        self.assertAlmostEqual(session.clicks[0][1], 400)
        self.assertEqual(state["ocr_calls"], 1)
        self.assertTrue(any("模式切换确认框" in line and "取消" in line
                            for line in state["logs"]))
        self.assertFalse(flow._holding)

    def test_unclosable_mode_switch_fails_early_after_two_cancels(self):
        flow, session, state, clock = self._fight_flow(always_popup=True)
        with patch("src.training_flow.recognize", return_value=Scene("battle")), patch(
            "src.training_flow.make_hit", return_value=lambda *_: None
        ), patch("src.training_flow.combat_state", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "模式切换.*取消.*仍未关闭"):
                flow._fight()
        self.assertEqual(len(session.clicks), 2)
        self.assertLess(clock(), flow.combat_timeout)
        self.assertFalse(flow._holding)

    def _fight_flow(self, *, always_popup):
        clock = FakeClock()
        state = {"ocr_calls": 0}

        class Task:
            def ocr(self, frame=None, threshold=None):
                state["ocr_calls"] += 1
                if always_popup or state["ocr_calls"] == 1:
                    return mode_boxes()
                return []

            def log_info(self, message, **kwargs):
                state.setdefault("logs", []).append(message)

        session = FakeSession(np.zeros((1080, 1920, 3), np.uint8), task=Task())
        session.sleep = clock.sleep
        flow = object.__new__(TrainingFlow)
        flow.task, flow.session, flow.clock = session.task, session, clock
        flow.target, flow.combat_timeout, flow._sleep = "重案回顾", 4.0, clock.sleep
        flow.guard, flow._holding, flow._raw_shape = lambda: None, False, (1080, 1920, 3)
        return flow, session, state, clock


if __name__ == "__main__":
    unittest.main()
