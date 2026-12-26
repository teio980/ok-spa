"""Foreground-only ok-script session for the card-game runner.

The driver in :mod:`src.cardgame.runner` is ported from silverpalace-auto
(MIT).  It is deliberately unaware of screenshots, input backends or ok-script;
this adapter supplies those through the runner's small session protocol.
"""
from __future__ import annotations

import re
import time  # Re-exported for existing tests that patch ``adapter.time.sleep``.
from pathlib import Path

import cv2

from .runner import CardGameExit
from src.foreground_session import ForegroundSession, redact_uid
from src.frame_geometry import (
    FrameGeometryError,
    REF_HEIGHT,
    REF_WIDTH,
    client_area,
    resize_reference,
)

_CJK_SPACE_RE = re.compile(r"(?<=[^\x00-\x7f]) (?=[^\x00-\x7f])")


def reference_frame(frame):
    """Return the BGR 1920x1080 frame the reference driver was calibrated for."""
    try:
        client = client_area(frame)
    except FrameGeometryError as error:
        if error.reason == "aspect":
            raise CardGameExit(
                "请将游戏客户区设为 16:9（竞秘按 1920×1080 标定），已停止"
            ) from None
        raise CardGameExit("未捕获到游戏画面，已停止") from None
    return resize_reference(client, interpolation=cv2.INTER_LINEAR)


def clean_ocr_text(text: str) -> str:
    """Match the reference's whitespace between CJK characters (UIDs excluded)."""
    return _CJK_SPACE_RE.sub("", " ".join(str(text).splitlines())).strip()


class CardSession(ForegroundSession):
    """Connect :class:`CardGameRunner` to one running ok-script task."""

    EXIT_ERROR = CardGameExit
    NOT_FOREGROUND_MESSAGE = "游戏不在前台（失去焦点或被暂停），稍后重试"
    SCREENSHOT_PREFIX = "cardgame"
    _normalize_frame = staticmethod(reference_frame)

    def __init__(self, task, state_dir=None):
        super().__init__(task)
        self.state_dir = (
            Path(state_dir) if state_dir is not None else Path("configs") / "cardgame"
        )

    def click(self, x, y, delay=0.7):
        # The upstream clicker moves, waits, holds the left button for 0.06 s,
        # releases it and pauses briefly.  click_relative uses the task's real
        # foreground input backend; callers pass the post-click settle delay.
        super().click(x, y, delay=delay)

    def key_down(self, name):
        self._ensure_running()
        self.task.send_key_down(name)

    def key_up(self, name):
        self.task.send_key_up(name)

    def ocr(self, frame):
        """Return the reference look() line shape for ``frame`` (BGR ndarray)."""
        self._ensure_running()
        if frame is None or getattr(frame, "shape", None) is None or len(frame.shape) < 2:
            return []
        boxes = self.task.ocr(frame=frame) or ()
        lines = []
        for box in boxes:
            name = clean_ocr_text(getattr(box, "name", "") or "")
            if not name or "UID" in name.upper():
                continue
            x = int(round(float(getattr(box, "x", 0))))
            y = int(round(float(getattr(box, "y", 0))))
            width = float(getattr(box, "width", 0) or 0)
            height = float(getattr(box, "height", 0) or 0)
            cx = int(round(x + width / 2))
            cy = int(round(y + height / 2))
            # The reference removes the bottom-left account corner from OCR
            # entirely: its digits must never be copied into state or logs.
            if cx < 420 and cy > 1035:
                continue
            lines.append({"t": name, "x": x, "y": y, "cx": cx, "cy": cy})
        return lines
