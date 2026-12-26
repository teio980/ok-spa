"""Read tilted OnnxOCR text lines without dropping them from frame OCR.

Why this adapter exists (ok-script 3.0.31)
------------------------------------------
``BaseTask._ocr_boxes`` derives a box's height from
``pos[2][1] - pos[0][1]`` and silently drops rows with a non-positive result.
OnnxOCR returns the four polygon corners of a text line; a slightly tilted
bounty poster title can have a negative height even though its full extent is
valid.  This adapter asks the configured OnnxOCR engine for the native rows
once, then builds ordinary framework ``Box`` objects from the minimum and
maximum coordinates of every polygon corner.  The public ``task.ocr`` path in
ok-script 3.0.31 has no option to use the polygon extent, so callers fall
back to it for other OCR engines or when this adapter's contract is absent.

The adapter only performs read-only recognition.  It delegates upstream text
normalisation to ``BaseTask.fix_texts`` and never changes the engine, task or
executor.  Delete it once ok-script derives bounding boxes from the complete
polygon in its public OCR path.
"""

from __future__ import annotations

import math

from ok.feature.Box import Box


def parse_onnx_ocr_boxes(raw, *, threshold: float = 0.0) -> list[Box]:
    """Map OnnxOCR's ``[[[polygon, (text, score)], ...]]`` output to boxes.

    The axis-aligned box spans all polygon corners instead of only two
    opposite corners.  Malformed geometry and recognition rows fail loudly;
    zero-extent lines are ignored, matching the framework's rejection of
    non-visible boxes.
    """
    if raw is None or not isinstance(raw, (list, tuple)) or len(raw) > 1:
        raise ValueError("Unexpected OnnxOCR result shape")
    if not raw:
        return []
    rows = raw[0]
    if rows is None or isinstance(rows, (str, bytes)):
        raise ValueError("Unexpected OnnxOCR result shape")
    boxes: list[Box] = []
    for row in rows:
        try:
            polygon, recognition = row
            text, confidence = recognition
            score = float(confidence)
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid OnnxOCR row") from exc
        if not isinstance(text, str) or not text or not math.isfinite(score):
            raise ValueError("Invalid OnnxOCR row")
        try:
            points = [(float(point[0]), float(point[1])) for point in polygon]
        except (TypeError, ValueError, IndexError) as exc:
            raise ValueError("Invalid OnnxOCR polygon") from exc
        if len(points) < 3 or not all(
            math.isfinite(value) for point in points for value in point
        ):
            raise ValueError("Invalid OnnxOCR polygon")
        if score < threshold:
            continue
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        left, right = min(xs), max(xs)
        top, bottom = min(ys), max(ys)
        width, height = right - left, bottom - top
        if width <= 0 or height <= 0:
            continue
        boxes.append(Box(left, top, width, height, score, text))
    return boxes


def read_onnx_ocr_boxes(task, frame, *, threshold: float = 0.0, lib: str = "default"):
    """Read frame words through the configured OnnxOCR engine.

    Return ``None`` when the task does not expose the pinned OnnxOCR path, so
    the caller can use its ordinary ``task.ocr`` route.  Engine and framework
    errors are deliberately not swallowed.
    """
    executor = getattr(task, "executor", None)
    if executor is None:
        return None
    config = getattr(executor, "config", None)
    ocr_config = config.get("ocr") if isinstance(config, dict) else None
    engine_config = ocr_config.get(lib) if isinstance(ocr_config, dict) else None
    if not isinstance(engine_config, dict) or engine_config.get("lib") != "onnxocr":
        return None
    get_lib = getattr(executor, "ocr_lib", None)
    fix_texts = getattr(task, "fix_texts", None)
    if not callable(get_lib) or not callable(fix_texts):
        return None
    engine = get_lib(lib)
    ocr = getattr(engine, "ocr", None)
    if not callable(ocr):
        return None
    boxes = parse_onnx_ocr_boxes(ocr(frame), threshold=threshold)
    fix_texts(boxes)
    return boxes


__all__ = ["parse_onnx_ocr_boxes", "read_onnx_ocr_boxes"]
