"""Recognise the two blocking game dialogs that hide the pages we automate.

The readers only return a click target when the dialog's own wording and its
buttons/anchors agree; an unrecognised or ambiguous frame never authorises a
click.  Coordinates in :class:`DialogPrompt` are normalised to the OCR frame.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
import unicodedata

import cv2
import numpy as np


LOGIN_REWARD = "login_reward"
MODE_SWITCH = "mode_switch"

_OCR_SIZE = (1280, 720)
_CLICK_LABELS = {"取消"}
_CONFIRM_LABELS = {"确认", "确定"}


@dataclass(frozen=True)
class DialogPrompt:
    """A verified dialog and the centre of the safe button to press."""

    kind: str
    x: float
    y: float
    label: str


@dataclass(frozen=True)
class _Token:
    text: str
    x: float
    y: float


def _clean(value):
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", "", text).strip("[]【】·.,，。!！:：;；\"'“”")


def _tokens(raw_boxes, width, height):
    tokens = []
    for box in raw_boxes or ():
        raw = getattr(box, "name", None) or getattr(box, "text", None) or ""
        text = _clean(raw)
        if not text:
            continue
        try:
            x = float(getattr(box, "x"))
            y = float(getattr(box, "y"))
            w = float(getattr(box, "width"))
            h = float(getattr(box, "height"))
        except (AttributeError, TypeError, ValueError):
            continue
        if not all(math.isfinite(n) for n in (x, y, w, h)) or w <= 0 or h <= 0:
            continue
        tokens.append(_Token(text, (x + w / 2) / width, (y + h / 2) / height))
    return tokens


def _rows(tokens, tolerance=.018):
    rows = []
    for token in sorted(tokens, key=lambda item: item.y):
        if rows and abs(token.y - rows[-1][0].y) <= tolerance:
            rows[-1].append(token)
        else:
            rows.append([token])
    return [sorted(row, key=lambda item: item.x) for row in rows]


def _row_text(row):
    return "".join(token.text for token in row)


def _mode_switch(tokens):
    cancels = [token for token in tokens if token.text in _CLICK_LABELS]
    confirms = [token for token in tokens if token.text in _CONFIRM_LABELS]
    pairs = []
    for cancel in cancels:
        for confirm in confirms:
            if abs(cancel.y - confirm.y) <= .035 and abs(cancel.x - confirm.x) >= .035:
                pairs.append((cancel, confirm))
    if len(pairs) != 1:
        return None
    cancel, confirm = pairs[0]
    titled_above = any(
        "模式切换" in _row_text(row)
        and all(token not in (cancel, confirm) for token in row)
        and row[0].y < cancel.y - .035
        for row in _rows(tokens)
    )
    if not titled_above:
        return None
    return DialogPrompt(MODE_SWITCH, cancel.x, cancel.y, "取消")


def _claim_target(tokens):
    direct = [token for token in tokens if token.text == "点击领取"]
    if len(direct) == 1:
        return direct[0]
    if direct:
        return None
    # OCR may emit the four-character prompt as two adjacent boxes.
    pairs = []
    for row in _rows(tokens):
        for left, right in zip(row, row[1:]):
            if left.text == "点击" and right.text == "领取":
                pairs.append(_Token("点击领取", (left.x + right.x) / 2, (left.y + right.y) / 2))
    return pairs[0] if len(pairs) == 1 else None


def _login_reward(tokens):
    claim = _claim_target(tokens)
    if claim is None:
        return None
    dated_above = any(
        "剩余天数" in _row_text(row) and row[0].y < claim.y - .05
        for row in _rows(tokens)
    )
    if not dated_above:
        return None
    return DialogPrompt(LOGIN_REWARD, claim.x, claim.y, "点击领取")


def parse_blocking_dialog(raw_boxes, width, height):
    """Return a safe prompt, or ``None`` if anchors/buttons are absent or ambiguous."""
    if width <= 0 or height <= 0:
        return None
    tokens = _tokens(raw_boxes, width, height)
    if not tokens:
        return None
    return _mode_switch(tokens) or _login_reward(tokens)


def detect_blocking_dialog(task, frame, *, threshold=.80):
    """OCR a game frame and recognise one of the blocking dialogs.

    Training frames are 1920x1080 while the daily readers OCR 1280x720; both
    are normalised to the calibrated 1280x720 OCR input before recognition.
    """
    if task is None or not callable(getattr(task, "ocr", None)):
        return None
    if not isinstance(frame, np.ndarray) or frame.ndim < 2:
        return None
    image = frame[:, :, :3]
    height, width = image.shape[:2]
    if width <= 0 or height <= 0:
        return None
    if (width, height) != _OCR_SIZE:
        shrink = width > _OCR_SIZE[0] or height > _OCR_SIZE[1]
        interpolation = cv2.INTER_AREA if shrink else cv2.INTER_CUBIC
        image = cv2.resize(image, _OCR_SIZE, interpolation=interpolation)
    boxes = task.ocr(frame=np.ascontiguousarray(image), threshold=threshold) or ()
    return parse_blocking_dialog(boxes, _OCR_SIZE[0], _OCR_SIZE[1])
