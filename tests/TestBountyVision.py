"""Offline BountyVision page-classification regressions (no game/OCR engine)."""
from __future__ import annotations

import unittest

import numpy as np

from src.bounty.model import Page
from src.bounty.vision import BountyVision


class _StubTask:
    def __init__(self, boxes):
        self._boxes = boxes

    def ocr(self, **_kwargs):
        return list(self._boxes)


def _word(text, x, y, width=80, height=28):
    return {"name": text, "x": x, "y": y, "width": width, "height": height, "score": 0.95}


def _observe(boxes):
    vision = BountyVision(task=_StubTask(boxes))
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    return vision.observe(frame)


class BountyVisionMenuTests(unittest.TestCase):
    def test_main_menu_with_clue_board_and_four_digit_ratio_is_not_clue_screen(self):
        # Shape taken from the real 1920x1080 main-menu frame: the menu labels
        # include "线索板", and the reputation counter is a large ratio.  The
        # numeric substring used to be mistaken for a one-digit clue counter.
        boxes = [
            _word("声望", 934, 264, 50, 28),
            _word("1245/3850", 914, 296, 96, 26),
            _word("城中大事", 408, 467, 80, 27),
            _word("待办事项", 516, 467, 80, 27),
            _word("角色", 646, 471, 42, 21),
            _word("商城", 1226, 471, 44, 21),
            _word("地图", 1556, 469, 42, 23),
            _word("线索板", 1544, 586, 64, 27),
        ]
        obs = _observe(boxes)
        self.assertEqual(obs.page, Page.MENU)
        self.assertIsNone(obs.clue_progress)

    def test_clue_screen_with_small_progress_ratio_still_classifies_as_clue(self):
        boxes = [
            _word("线索", 1500, 160, 60, 28),
            _word("2/3", 1700, 160, 40, 28),
        ]
        obs = _observe(boxes)
        self.assertEqual(obs.page, Page.CLUE)
        self.assertEqual(obs.clue_progress, "2/3")

    def test_large_ratio_inside_clue_area_is_not_a_clue_counter(self):
        boxes = [
            _word("线索", 1450, 160, 60, 28),
            _word("1245/3850", 1650, 160, 120, 28),
        ]
        obs = _observe(boxes)
        self.assertIsNone(obs.clue_progress)
        self.assertNotEqual(obs.page, Page.CLUE)

    def test_traditional_locked_button_still_parses_target_panel(self):
        boxes = [
            _word("悬赏缉录", 103, 43, 106, 29),
            _word("公司经理马克", 1364, 40, 190, 39),
            _word("公司经理马克", 870, 588, 180, 35),
            _word("追踪进度", 44, 131, 78, 28),
            _word("悬赏目标", 144, 357, 76, 22),
            _word("未发现悬賞目标", 1542, 975, 160, 26),
        ]
        obs = _observe(boxes)
        self.assertEqual(obs.page, Page.PANEL)
        self.assertIsNotNone(obs.panel)
        self.assertTrue(obs.panel.locked)
        self.assertFalse(obs.panel.ready)
        self.assertEqual(obs.panel.title, "公司经理马克")


if __name__ == "__main__":
    unittest.main()
