"""Offline tests for the Hilbert Hotel custom party picker and its engine gate."""
from __future__ import annotations

from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from src.gift_rules import NAMES
from src.hotel.custom_team import (
    CustomTeamDriver,
    CustomTeamError,
    ROSTER_SLOT_BOXES,
    RosterWord,
    preview_name,
    roster_stage,
    slot_occupied,
    slots_ready,
)
from src.hotel.engine import HotelEngine, HotelResult
from src.hotel.vision import HotelAction, roster_register_action


GRID = tuple(NAMES[3:])
COLS = (106, 250, 394, 538)
ROWS = (250, 415, 580, 745)
TARGETS = (GRID[4], GRID[7], GRID[10], GRID[15])


def _frame(*, main=False, supports=()):
    image = np.full((1080, 1920, 3), 20, dtype=np.uint8)
    image[960:1020, 1500:1780] = (240, 220, 170)
    if main:
        image[834:935, 694:792] = (180, 70, 30)
    for index in supports:
        left, top, right, bottom = ROSTER_SLOT_BOXES[index]
        image[top:bottom, left:right] = (190, 90, 40)
    return image


def _state_words(stage: str, preview: str | None = None, selected=()):
    words = []
    if stage == "other":
        return tuple(words)
    words.extend([
        RosterWord("选择角色", 136, 52, 92, 27),
        RosterWord("需上阵1名主控角色和至少1名协战角色", 718, 794, 386, 26),
        RosterWord("登记入住", 1660, 973, 100, 34),
    ])
    if stage == "initial":
        words.append(RosterWord("选择主控角色·I", 1704, 123, 164, 28))
        if preview:
            words.append(RosterWord(preview, 1148, 538, 144, 44))
    elif stage == "choosing":
        role = "主控角色" if len(selected) <= 1 else "协战角色"
        words.append(RosterWord(role, 712, 121, 98, 34))
        words.append(RosterWord("选择协战角色·III", 1684, 121, 182, 28))
        if preview:
            if len(selected) <= 1:
                words.append(RosterWord(preview, 1148, 538, 144, 44))
            else:
                words.append(RosterWord(preview, 835, 610, 120, 35))
    elif stage == "complete":
        words.append(RosterWord("协战角色", 710, 121, 100, 34))
        if preview:
            words.append(RosterWord(preview, 834, 611, 118, 34))
    return tuple(words)


class FakeView:
    def __init__(self, words, frame=None, *, ready=False):
        self.words = tuple(words)
        if frame is None:
            frame = _frame(
                main=ready, supports=(1, 2, 3) if ready else (),
            ) if ready else _frame()
        self.frame = frame

    def locate(self, box, *, scale=None, threshold=None):
        left, top, right, bottom = box
        return tuple(
            word for word in self.words
            if left <= word.center[0] <= right and top <= word.center[1] <= bottom
        )


class FakeSession:
    def __init__(self, *, ignore_click=False):
        self.time = 0.0
        self.hovered = None
        self.selected = []
        self.moves = []
        self.clicks = []
        self.ignore_click = ignore_click
        self.logs = []
        self.task = Mock()
        self.frame = _frame()

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.time += max(0.0, float(seconds))

    def screen(self):
        return self.frame

    def _paint(self):
        self.frame = _frame(
            main=bool(self.selected),
            supports=tuple(range(1, len(self.selected))),
        )

    def move(self, x, y):
        self.moves.append((x, y))
        self.hovered = (x, y)

    def click(self, x, y):
        self.clicks.append((x, y))
        if self.ignore_click:
            return
        row, col = divmod(self.moves.index((x, y)), 4)
        self.selected.append(GRID[row * 4 + col])
        self._paint()

    def log(self, message):
        self.logs.append(message)


def _reader(session):
    def read():
        preview = None
        if session.hovered is not None:
            preview = GRID[session.moves.index(session.hovered)]
        count = len(session.selected)
        if count == 0:
            stage = "initial"
        elif count < 4:
            stage = "choosing"
        else:
            stage = "complete"
        return _state_words(stage, preview, tuple(session.selected))
    return read


class FakeDriver:
    def __init__(self):
        self.calls = 0

    def run(self):
        self.calls += 1
        return TARGETS


class TestRosterParsing(TestCase):
    def test_stages(self):
        self.assertEqual(roster_stage(_state_words("initial")), "initial")
        self.assertEqual(roster_stage(_state_words("choosing")), "choosing")
        self.assertEqual(roster_stage(_state_words("other")), "other")
        self.assertEqual(roster_stage(()), "other")

    def test_complete_requires_all_four_avatar_slots(self):
        words = _state_words("complete")
        self.assertNotEqual(roster_stage(words), "complete")
        self.assertEqual(roster_stage(words, frame=_frame(main=True)), "choosing")
        self.assertEqual(
            roster_stage(
                words, frame=_frame(main=True, supports=(1, 2)),
            ),
            "choosing",
        )
        self.assertEqual(
            roster_stage(
                words, frame=_frame(main=True, supports=(1, 2, 3)),
            ),
            "complete",
        )

    def test_slot_occupancy_matches_measured_real_state_thresholds(self):
        empty = _frame()
        for index in range(4):
            self.assertFalse(slot_occupied(empty, index))
        self.assertFalse(slots_ready(empty))
        self.assertFalse(slots_ready(_frame(main=True)))
        for count in (1, 2):
            self.assertFalse(slots_ready(_frame(main=True, supports=tuple(range(1, count + 1)))))
        self.assertTrue(slots_ready(_frame(main=True, supports=(1, 2, 3))))
        self.assertFalse(slot_occupied(np.zeros((1080, 1920, 3), dtype=np.uint8), 1))
        self.assertFalse(slot_occupied(Mock(), 1))

    def test_preview_accepts_real_initial_right_panel_and_overlay_boxes(self):
        ws = (RosterWord("蓝舌", 1154, 544, 90, 34),)
        self.assertEqual(preview_name(ws), "蓝舌")
        ws = (RosterWord("长库拉蒂", 834, 611, 118, 34),)
        self.assertEqual(preview_name(ws), "库拉蒂")
        ws = (RosterWord("馨西亚二世", 848, 608, 156, 41),)
        self.assertEqual(preview_name(ws), "馨西亚二世")
        ws = (RosterWord("流动之盾", 1184, 306, 132, 39),)
        self.assertIsNone(preview_name(ws))

    def test_register_action_requires_complete_page_and_gold_wings(self):
        action = roster_register_action(
            FakeView(_state_words("complete"), ready=True), tier="I",
        )
        self.assertEqual(action, HotelAction(
            "click", "登记入住难度I", (1640, 989), tier="I",
        ))
        self.assertIsNone(
            roster_register_action(FakeView(_state_words("choosing")), tier="I")
        )
        dark = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertIsNone(
            roster_register_action(
                FakeView(_state_words("complete"), frame=dark), tier="I",
            )
        )


class TestCustomTeamDriver(TestCase):
    def _driver(self, targets=TARGETS, session=None, **kwargs):
        session = session or FakeSession()
        return session, CustomTeamDriver(
            session, targets, reader=_reader(session), **kwargs,
        )

    def test_requires_exactly_four_partners(self):
        session = FakeSession()
        for targets in ((), (GRID[4],), TARGETS[:3]):
            with self.subTest(targets=targets), self.assertRaises(ValueError):
                CustomTeamDriver(session, targets, reader=_reader(session))
        self.assertEqual(session.moves, [])

    def test_scans_all_cards_then_clicks_requested_order_and_confirms_slots(self):
        session, driver = self._driver(TARGETS)
        self.assertEqual(driver.run(), TARGETS)
        self.assertEqual(len(session.moves), 16 + 4)
        for index in range(16):
            self.assertEqual(session.moves[index], (
                COLS[index % 4], ROWS[index // 4],
            ))
        self.assertEqual(tuple(session.selected), TARGETS)
        self.assertEqual(session.clicks, [
            (COLS[GRID.index(name) % 4], ROWS[GRID.index(name) // 4])
            for name in TARGETS
        ])
        self.assertTrue(slots_ready(session.frame))

    def test_missing_partner_raises_without_clicking(self):
        session, driver = self._driver((GRID[4], "不存在", GRID[7], GRID[8]))
        with self.assertRaisesRegex(CustomTeamError, "不存在"):
            driver.run()
        self.assertEqual(len(session.moves), 16)
        self.assertEqual(session.clicks, [])
        self.assertEqual(session.selected, [])

    def test_not_on_initial_page_sends_no_input(self):
        session = FakeSession()
        driver = CustomTeamDriver(
            session, TARGETS,
            reader=lambda: _state_words("choosing", GRID[4], (GRID[4],)),
        )
        with self.assertRaisesRegex(CustomTeamError, "空白"):
            driver.run()
        self.assertEqual(session.moves, [])
        self.assertEqual(session.clicks, [])

    def test_click_not_confirmed_raises_without_more_clicks(self):
        session, driver = self._driver(
            session=FakeSession(ignore_click=True), confirm_seconds=.5,
        )
        with self.assertRaisesRegex(CustomTeamError, "未确认"):
            driver.run()
        self.assertEqual(len(session.clicks), 1)

    def test_support_click_must_fill_its_avatar_slot(self):
        class Stuck(FakeSession):
            def click(self, x, y):
                self.clicks.append((x, y))
                if len(self.clicks) == 2:
                    return
                row, col = divmod(self.moves.index((x, y)), 4)
                self.selected.append(GRID[row * 4 + col])
                self._paint()

        session, driver = self._driver(session=Stuck(), confirm_seconds=.5)
        with self.assertRaisesRegex(CustomTeamError, "未确认"):
            driver.run()
        self.assertEqual(len(session.clicks), 2)

    def test_accepts_roster_names_outside_the_gift_name_list(self):
        targets = ("怵霞", "阿紫", "小八", "蓝舌")
        cells = {}
        for index, name in enumerate(targets):
            cells[(COLS[index], ROWS[index])] = name

        class NamedSession(FakeSession):
            def click(self, x, y):
                self.clicks.append((x, y))
                self.selected.append(cells[(x, y)])
                self._paint()

        def read():
            preview = None
            if self_hovered := getattr(session, "hovered", None):
                preview = cells.get(self_hovered)
            count = len(session.selected)
            stage = "initial" if count == 0 else "choosing" if count < 4 else "complete"
            return _state_words(stage, preview, tuple(session.selected))

        session = NamedSession()
        driver = CustomTeamDriver(session, targets, reader=read)
        self.assertEqual(driver.run(), targets)
        self.assertEqual(tuple(session.selected), targets)
        self.assertEqual(len(session.moves), 16 + 4)


class EngineSession:
    def __init__(self):
        self.time = 0.0
        self.task = Mock()
        self.logs = []
        self.actions = []

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.time += seconds

    def log(self, message):
        self.logs.append(message)

    def click(self, x, y, **kwargs):
        self.actions.append(("click", x, y))

    def _ensure_running(self):
        pass


class TestEngineCustomTeam(TestCase):
    def _engine(self, **kwargs):
        session = EngineSession()
        driver = kwargs.pop("custom_team_driver", FakeDriver())
        engine = HotelEngine(
            session, team=5, custom_team=TARGETS,
            custom_team_driver=driver, **kwargs,
        )
        return session, engine, driver

    def test_validation_requires_four_distinct_nonempty_names_for_custom(self):
        session = EngineSession()
        invalid = (
            (), (TARGETS[0],), TARGETS[:3], TARGETS + (GRID[0],),
            (GRID[4], GRID[4], GRID[7], GRID[8]), ("",) + TARGETS[1:],
            "法索",
        )
        for names in invalid:
            with self.subTest(names=names), self.assertRaises(ValueError):
                HotelEngine(session, team=5, custom_team=names)
        self.assertEqual(
            HotelEngine(session, team=4, custom_team=(GRID[4],)).custom_team, ()
        )
        self.assertEqual(
            HotelEngine(session, team=5, custom_team=("未知",) + TARGETS[1:]).custom_team,
            ("未知",) + TARGETS[1:],
        )

    def test_requires_the_page_to_be_opened_by_this_run(self):
        _, engine, _ = self._engine()
        action = engine._custom_team_step(FakeView(_state_words("initial")), 0.0)
        self.assertEqual(action.kind, "stop")
        self.assertIn("并非由本任务打开", action.label)

    def test_non_custom_run_never_touches_roster_page(self):
        engine = HotelEngine(EngineSession(), team=4)
        action = engine._custom_team_step(FakeView(_state_words("initial")), 0.0)
        self.assertEqual(action.kind, "stop")
        self.assertIn("不是自定义编队", action.label)

    def test_driver_then_register_click_and_retry_backoff(self):
        _, engine, driver = self._engine()
        engine._custom_team_entered_at = 0.0
        engine._custom_team_tier = "I"
        action = engine._next_action(FakeView(_state_words("initial")), None)
        self.assertEqual(action.kind, "custom_team")
        self.assertIsNone(engine._execute(action))
        self.assertEqual(driver.calls, 1)
        self.assertTrue(engine._custom_team_ready)
        complete = FakeView(_state_words("complete"), ready=True)
        click = engine._custom_team_step(complete, 1.0)
        self.assertEqual(click.label, "登记入住难度I")
        engine.register_sent = True
        engine._register_clicked_at = 1.0
        self.assertIsNone(engine._custom_team_step(complete, 2.0))
        self.assertTrue(engine._known_wait)
        self.assertEqual(engine._custom_team_step(complete, 4.1), click)
        self.assertFalse(engine.register_sent)

    def test_timeouts_and_driver_error_stop(self):
        class Broken:
            def run(self):
                raise CustomTeamError("自定义编队：测试失败")

        _, engine, _ = self._engine(custom_team_driver=Broken())
        engine._custom_team_entered_at = 0.0
        timed = engine._custom_team_step(FakeView(_state_words("initial")), 151.0)
        self.assertEqual(timed.kind, "stop")
        engine._custom_team_entered_at = 0.0
        engine._custom_team_tier = "I"
        result = engine._execute(HotelAction("custom_team", "自定义编队：选择角色"))
        self.assertIsNotNone(result)
        self.assertFalse(result.ok)
        self.assertIn("测试失败", result.message)


class TestTaskCustomTeam(TestCase):
    def _task(self):
        from src.tasks.AutoHotelTask import AutoHotelTask

        task = AutoHotelTask(Mock(), None)
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        return task

    def test_config_exposes_custom_options_and_validates_names(self):
        task = self._task()
        self.assertIn("Custom", task.config_type["Team"]["options"])
        self.assertNotIn("Custom Team", task.config_type)
        self.assertIsNone(task.validate_config("Team", "Custom"))
        self.assertIsNone(task.validate_config("Custom Team", []))
        self.assertIsNone(task.validate_config("Custom Team", list(TARGETS)))
        for partial in (["未知"], ["怵霞", "阿紫", "小八"], list(TARGETS)):
            with self.subTest(partial=partial):
                self.assertIsNone(task.validate_config("Custom Team", partial))
        for value in (
            "法索", [""], ["法索", "  "], ["法索", "法索"], ["法索"] * 5, None,
        ):
            with self.subTest(value=value):
                self.assertIsNotNone(task.validate_config("Custom Team", value))

    def test_run_passes_configured_partners_in_order(self):
        task = self._task()
        task.config.update({"Team": "Custom", "Custom Team": list(TARGETS)})
        result = HotelResult(True, "完成。", (), 0)
        with patch("src.tasks.AutoHotelTask.HotelSession") as session_cls, \
                patch("src.tasks.AutoHotelTask.HotelEngine") as engine_cls, \
                patch("src.tasks.AutoHotelTask.record_diagnostic") as diagnostic:
            engine_cls.return_value.run.return_value = result
            self.assertTrue(task.run())
        kwargs = engine_cls.call_args.kwargs
        self.assertEqual(kwargs["team"], 5)
        self.assertEqual(kwargs["custom_team"], TARGETS)
        self.assertEqual(diagnostic.call_args.kwargs["custom_team"], list(TARGETS))

    def test_custom_mode_requires_exactly_four_partners(self):
        for value in ([], [TARGETS[0]], TARGETS[:3]):
            task = self._task()
            task.config.update({"Team": "Custom", "Custom Team": list(value)})
            with patch("src.tasks.AutoHotelTask.HotelSession") as session_cls, \
                    patch("src.tasks.AutoHotelTask.record_diagnostic"):
                self.assertFalse(task.run())
            session_cls.assert_not_called()
