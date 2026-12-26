"""Offline tests for letterbox detection and coordinate mapping."""
from __future__ import annotations

import unittest
from unittest.mock import Mock

import numpy as np

from src.frame_geometry import (
    ClientFrame,
    FrameGeometry,
    client_area,
    detect_letterbox,
    geometry_of,
    map_reference_point,
    resize_reference,
)
from src.daily_rewards import TaskRewardsSession
from src.foreground_session import ForegroundSession


def frame_with_bars(width=1280, height=800, top=40, bottom=40, left=0, right=0, value=80):
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[top:height - bottom, left:width - right] = value
    return frame


class TestLetterbox(unittest.TestCase):
    def test_detect_and_crop_top_bottom_bars(self):
        frame = frame_with_bars()
        self.assertEqual(detect_letterbox(frame), (0, 40, 1280, 760))
        cropped = client_area(frame)
        self.assertEqual(cropped.shape, (720, 1280, 3))
        geometry = geometry_of(cropped)
        self.assertEqual(geometry, FrameGeometry((1280, 800), (0, 40, 1280, 760)))

    def test_detect_side_and_combined_bars(self):
        side = frame_with_bars(1600, 720, top=0, bottom=0, left=160, right=160)
        self.assertEqual(detect_letterbox(side), (160, 0, 1440, 720))
        self.assertEqual(client_area(side).shape, (720, 1280, 3))
        both = frame_with_bars(1440, 840, top=60, bottom=60, left=80, right=80)
        self.assertEqual(client_area(both).shape, (720, 1280, 3))
        self.assertEqual(geometry_of(client_area(both)).content_rect, (80, 60, 1360, 780))

    def test_rejects_all_dark_or_non_16_9_content(self):
        for frame in (
            np.zeros((800, 1280, 3), dtype=np.uint8),
            frame_with_bars(1280, 800, top=0, bottom=0),
            frame_with_bars(1280, 800, top=40, bottom=40, left=100, right=100),
        ):
            with self.subTest(shape=frame.shape):
                with self.assertRaises(ValueError):
                    client_area(frame)

    def test_resize_reference_preserves_geometry(self):
        cropped = client_area(frame_with_bars())
        resized = resize_reference(cropped, (1920, 1080))
        self.assertIsInstance(resized, ClientFrame)
        self.assertEqual(geometry_of(resized), geometry_of(cropped))

    def test_map_reference_point(self):
        self.assertEqual(map_reference_point(960, 540, (1920, 1080), None), (0.5, 0.5))
        geometry = FrameGeometry((1280, 800), (0, 40, 1280, 760))
        rx, ry = map_reference_point(640, 0, (1280, 720), geometry)
        self.assertAlmostEqual(rx, 0.5)
        self.assertAlmostEqual(ry, 0.05)
        rx, ry = map_reference_point(640, 720, (1280, 720), geometry)
        self.assertAlmostEqual(ry, 0.95)


class TestGeometryAwareClicks(unittest.TestCase):
    def test_foreground_session_maps_click_into_letterbox_content(self):
        class Session(ForegroundSession):
            EXIT_ERROR = RuntimeError

            def _normalize_frame(self, frame):
                return resize_reference(client_area(frame), (1920, 1080))

        task = Mock()
        task.exit_is_set.return_value = False
        task._is_foreground.return_value = True
        task.next_frame.return_value = frame_with_bars()
        session = Session(task)
        session.screen()
        session.click(960, 0)
        rx, ry = task.click_relative.call_args.args
        self.assertAlmostEqual(rx, 0.5)
        self.assertAlmostEqual(ry, 40 / 800)

    def test_task_rewards_session_maps_click_and_scroll(self):
        task = Mock()
        task.exit_is_set.return_value = False
        task._is_foreground.return_value = True
        session = TaskRewardsSession(task)
        session.set_frame_geometry(FrameGeometry((1280, 800), (0, 40, 1280, 760)))
        session.click(640, 0)
        task.move_relative.assert_called_once()
        rx, ry = task.move_relative.call_args.args
        self.assertAlmostEqual(rx, 0.5)
        self.assertAlmostEqual(ry, 0.05)
        task.click_relative.assert_called_once()
        self.assertAlmostEqual(task.click_relative.call_args.args[1], 0.05)
        session.scroll(640, 720, 3)
        sx, sy = task.scroll_relative.call_args.args[:2]
        self.assertAlmostEqual(sy, 0.95)

    def test_training_raw_point_respects_letterbox_geometry(self):
        from src.foreground_click import normalized_to_raw_point
        geometry = FrameGeometry((1280, 800), (0, 40, 1280, 760))
        x, y = normalized_to_raw_point((960, 0), (800, 1280), geometry)
        self.assertAlmostEqual(x, 640)
        self.assertAlmostEqual(y, 40)
        x, y = normalized_to_raw_point((960, 1080), (800, 1280), geometry)
        self.assertAlmostEqual(y, 760)


if __name__ == "__main__":
    unittest.main()
