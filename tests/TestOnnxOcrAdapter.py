"""Regression tests for polygon-aware OnnxOCR boxes used by bounty vision."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

import numpy as np

from src.bounty.model import Page
from src.bounty.vision import BountyVision
from src.compat.ok_script.onnx_ocr import parse_onnx_ocr_boxes, read_onnx_ocr_boxes


def _row(text, x, y, width, height, score=0.95):
    polygon = [[x, y], [x + width, y], [x + width, y + height], [x, y + height]]
    return polygon, [text, score]


class _FakeEngine:
    def __init__(self, raw=None, error=None):
        self.raw = raw
        self.error = error
        self.calls = []

    def ocr(self, frame):
        self.calls.append(frame)
        if self.error is not None:
            raise self.error
        return self.raw


class _OnnxTask:
    def __init__(self, raw, *, threshold_error=None):
        self.engine = _FakeEngine(raw, threshold_error)
        self.executor = SimpleNamespace(
            config={"ocr": {"default": {"lib": "onnxocr"}}},
            ocr_lib=lambda lib: self.engine,
        )
        self.fixed = []
        self.ocr_calls = 0

    def fix_texts(self, boxes):
        self.fixed.append(list(boxes))
        for box in boxes:
            box.name = box.name.strip()

    def ocr(self, **_kwargs):
        self.ocr_calls += 1
        raise AssertionError("the upstream two-corner OCR geometry must be bypassed")


class OnnxOcrGeometryTests(unittest.TestCase):
    def test_tilted_title_uses_extent_of_all_polygon_corners(self):
        # Polygon seen on template 67: pos[2][1] - pos[0][1] is -6, while the
        # complete line occupies x=431..627 and y=635..719.
        raw = [[
            ([[431, 680], [617, 635], [627, 674], [441, 719]], ["非法债主“狼来了”", 0.988]),
        ]]
        boxes = parse_onnx_ocr_boxes(raw)
        self.assertEqual(len(boxes), 1)
        box = boxes[0]
        self.assertEqual(box.name, "非法债主“狼来了”")
        self.assertEqual((box.x, box.y, box.width, box.height), (431, 635, 196, 84))
        self.assertAlmostEqual(box.confidence, 0.988)
        self.assertEqual(parse_onnx_ocr_boxes(raw, threshold=0.99), [])

    def test_adapter_reads_engine_once_and_preserves_framework_text_fixes(self):
        raw = [[
            _row(" 万事公契栏 ", 110, 52, 160, 30, 0.97),
            ([[431, 680], [617, 635], [627, 674], [441, 719]], ["非法债主“狼来了”", 0.988]),
        ]]
        task = _OnnxTask(raw)
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        boxes = read_onnx_ocr_boxes(task, frame, threshold=0.8)
        self.assertEqual(len(task.engine.calls), 1)
        self.assertEqual(len(task.fixed), 1)
        self.assertIs(task.fixed[0][0], boxes[0])
        self.assertEqual([box.name for box in boxes], ["万事公契栏", "非法债主“狼来了”"])
        self.assertEqual(task.ocr_calls, 0)

    def test_engine_failure_is_not_hidden_by_a_fallback(self):
        task = _OnnxTask([], threshold_error=RuntimeError("model failed"))
        with self.assertRaisesRegex(RuntimeError, "model failed"):
            read_onnx_ocr_boxes(task, object(), threshold=0.8)

    def test_malformed_results_raise_instead_of_inventing_text(self):
        invalid = (
            [[_row("a", 0, 0, 10, 10)], [_row("b", 0, 0, 10, 10)]],
            [[([[1, 2], [3, 4]], ["text", 0.9])]],
            [[([[1, 2], [3, 4], [5, float("nan")]], ["text", 0.9])]],
            [[([[1, 2], [3, 4], [5, 6]], ["", 0.9])]],
            [[([[1, 2], [3, 4], [5, 6]], ["text", float("inf")])]],
            [[("not-a-polygon", ["text", 0.9])]],
            [[("bad-row", 0.9)]],
            None,
        )
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises((ValueError, TypeError)):
                parse_onnx_ocr_boxes(raw)
        self.assertEqual(parse_onnx_ocr_boxes([]), [])
        self.assertEqual(parse_onnx_ocr_boxes([[]]), [])


class BountyVisionOnnxTests(unittest.TestCase):
    def test_template67_left_poster_is_available_board_slot(self):
        raw = [[
            _row("万事公契栏", 110, 52, 160, 30, 0.97),
            ([[431, 680], [617, 635], [627, 674], [441, 719]], ["非法债主“狼来了”", 0.988]),
            _row("刷新时间：00:01:05", 780, 790, 230, 28, 0.96),
            _row("刷新时间：00:02:58", 1250, 790, 230, 28, 0.96),
        ]]
        task = _OnnxTask(raw)
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        obs = BountyVision(task=task).observe(frame)
        self.assertEqual(obs.page, Page.BOARD)
        self.assertEqual([slot.name for slot in obs.slots],
                         ["非法债主“狼来了”", None, None])
        self.assertEqual([slot.wait_seconds for slot in obs.slots], [None, 65, 178])
        self.assertEqual([slot.vacant for slot in obs.slots], [False, True, True])
        self.assertTrue(obs.slots[0].available)
        self.assertEqual(obs.countdown_seconds, 65)
        self.assertEqual(len(task.engine.calls), 1)
        self.assertEqual(task.ocr_calls, 0)

    def test_non_onnx_ocr_engine_keeps_public_task_ocr_path(self):
        boxes = [{
            "name": "万事公契栏",
            "x": 110,
            "y": 52,
            "width": 160,
            "height": 30,
            "score": 0.95,
        }]

        class LegacyTask:
            def __init__(self):
                engine = _FakeEngine(error=AssertionError("raw path must not run"))
                self.executor = SimpleNamespace(
                    config={"ocr": {"default": {"lib": "paddleocr"}}},
                    ocr_lib=lambda lib: engine,
                )
                self.calls = []

            def ocr(self, **kwargs):
                self.calls.append(kwargs)
                return boxes

        task = LegacyTask()
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        obs = BountyVision(task=task).observe(frame)
        self.assertEqual(obs.page, Page.BOARD)
        self.assertEqual(len(task.calls), 1)
        self.assertEqual(task.calls[0]["threshold"], 0.8)
        self.assertEqual(task.calls[0]["frame"].shape, frame.shape)


if __name__ == "__main__":
    unittest.main()
