"""Normalize captured game frames to the 1920x1080 bounty reference space."""
from __future__ import annotations

import cv2
import numpy as np

from src.frame_geometry import (
    FrameGeometryError,
    attach_geometry,
    client_area,
    geometry_of,
    resize_reference,
)


def normalize_frame(frame):
    """Return a 1920x1080 BGR frame, rejecting frames without a 16:9 client area."""
    try:
        client = client_area(frame)
    except FrameGeometryError as error:
        if error.reason == "aspect":
            raise RuntimeError(
                "请将游戏客户区设为 16:9（悬赏按 1920×1080 标定），已停止"
            ) from None
        raise RuntimeError("未捕获到游戏画面，已停止") from None
    geometry = geometry_of(client)
    frame = resize_reference(client, interpolation=cv2.INTER_LINEAR)
    if frame.ndim == 2:
        frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    return attach_geometry(np.ascontiguousarray(frame[:, :, :3]), geometry)
