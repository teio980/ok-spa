"""Find the four-point bounty marker, its edge direction and nearby distance.

Recognition is geometric and reads only the frame.  It does not know which
bounty is tracked; callers must get exactly one confident hit or receive None.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from math import atan2, ceil, degrees, hypot
import re

import cv2
import numpy as np

STAR, STAR_MAP = 0.5, 0.335
RING = (960, 497, 701, 324)
MAP_AT = (190, 141, 66)
FOCAL = 975
PITCH = 0.25
BADGE = (124, 88, 76)
DIAMOND, GLYPH, TINT = 60, 0.8, 25


@dataclass(frozen=True)
class Marker:
    x: int
    y: int
    edge: bool
    bearing: float
    rough: bool
    metres: int | None
    score: float


@lru_cache(maxsize=8)
def _outline(scale):
    n, fine = ceil(17 * scale) + 1, 4
    axis = (np.arange((2 * n + 1) * fine) + 0.5) / fine - n - 0.5
    x, y = np.meshgrid(axis / scale, axis / scale)
    far = abs(x) + abs(y)

    def kernel(mask):
        area = mask.astype("float32").reshape(2 * n + 1, fine, 2 * n + 1, fine).mean((1, 3))
        return area / area.sum()

    line = (far >= 13.4) & (far <= 15.2)
    sides = [kernel(line & (x * a > 1.2) & (y * b > 1.2)) for a in (-1, 1) for b in (-1, 1)]
    return n, sides, kernel((far >= 8.8) & (far <= 10.6) & (y <= 0)), kernel(line)


def _peaks(rise):
    found = []
    while True:
        _, best, _, (x, y) = cv2.minMaxLoc(rise)
        if best < DIAMOND:
            return found
        found.append((x, y))
        rise[max(0, y - 14):y + 15, max(0, x - 14):x + 15] = 0


@lru_cache(maxsize=8)
def _star(scale):
    turns, fine = np.array([1, 1j, -1, -1j]), 8
    spike = np.array([-22.2j, 4.7 - 10.1j, 2.4 - 9.6j, -13.9j, -2.4 - 9.6j, -4.7 - 10.1j])
    core = [p * k for k in turns for p in (-12.3 - 12.3j, -5.8j)]
    hole = [p * k for k in turns for p in (-4.4 - 4.4j, -2.5j)]
    right = [1.9 - 25.5j, 1.9 - 22.2j, 10.8 - 13.7j, 13.7 - 13.7j, 13.7 - 10.2j,
             23.9 - 0.5j, 25.7 - 0.5j, 25.7 + 10j, 3.6 + 32.2j]
    badge = right + [-p.conjugate() for p in reversed(right)]
    paint = [(badge, BADGE[2]), ([22.9j, 4.2 + 30.3j, -4.2 + 30.3j], 132),
             *((spike * k, 255) for k in turns), (core, 255), (hole, BADGE[2])]
    up, down, half = ceil(27 * scale), ceil(34 * scale), ceil(27 * scale)
    size = (up + down + 1, 2 * half + 1)
    looks = []
    for dx, dy in ((0, 0), (0.5, 0), (0, 0.5), (0.5, 0.5)):
        def fill(canvas, points, value):
            at = np.array([(p.real, p.imag) for p in points]) * scale + (half + dx + 0.5, up + dy + 0.5)
            cv2.fillPoly(canvas, [np.round((at * fine - 0.5) * 16).astype(np.int32)], value, shift=4)
            return canvas

        def shrink(canvas):
            return canvas.reshape(size[0], fine, size[1], fine).mean((1, 3))

        big = np.zeros((size[0] * fine, size[1] * fine), np.float32)
        mask = (shrink(fill(big.copy(), badge, 1)) > 0.99).astype("float32")
        for points, value in paint:
            fill(big, points, value)
        looks.append((cv2.GaussianBlur(shrink(big), (0, 0), 0.65 * scale), mask))
    return looks, (half, up)


@lru_cache(maxsize=4)
def _star_parts(scale):
    (image, mask), at = _star(scale)[0][0], _star(scale)[1]
    line = (image > 215).astype("float32")
    blank = ((image < BADGE[2] + 8) & (mask > 0)).astype("float32")
    return line / line.sum(), blank / blank.sum(), at


def _similar(frame, box, glyph):
    looks, (cx, cy) = glyph
    x, y, r, b = box
    gray = frame[max(0, y):b, max(0, x):r, :3].min(axis=2).astype("float32")
    high, wide = looks[0][0].shape
    if gray.shape[0] < high or gray.shape[1] < wide:
        return 0.0, 0.0, (0, 0)
    score = np.maximum.reduce([
        np.nan_to_num(cv2.matchTemplate(gray, image, cv2.TM_CCOEFF_NORMED, mask=mask),
                      posinf=0.0, neginf=0.0)
        for image, mask in looks
    ])
    _, best, _, (px, py) = cv2.minMaxLoc(score)
    gap = wide // 2
    score[max(0, py - gap):py + gap + 1, max(0, px - gap):px + gap + 1] = 0
    return best, float(score.max()), (max(0, x) + px + cx, max(0, y) + py + cy)


def _stars(frame, box, scale):
    line, blank, (cx, cy) = _star_parts(scale)
    x, y, r, b = box
    area = frame[y:b, x:r, :3]
    rise = cv2.matchTemplate(area.min(axis=2).astype("float32"), line - blank, cv2.TM_CCORR)
    high, wide = line.shape
    hits = []
    for px, py in _peaks(rise):
        if abs(np.tensordot(blank, area[py:py + high, px:px + wide], 2) - BADGE).max() > TINT:
            continue
        near = x + px - 5, y + py - 5, x + px + wide + 5, y + py + high + 5
        score, _, at = _similar(frame, near, _star(scale))
        if score >= GLYPH and score > _similar(frame, near, _star(scale * 1.12))[0]:
            hits.append((score, at))
    return hits


def screen_bearing(x, y, edge):
    return degrees(atan2(x - RING[0], (RING[1] - y) / PITCH) if edge else atan2(x - 960, FOCAL))


def _on_map(frame, glyph):
    cx, cy, rim = MAP_AT
    reach = rim + 20
    best, other, (x, y) = _similar(frame, (cx - reach, cy - reach, cx + reach + 1, cy + reach + 1), glyph)
    if best < 0.7 or best - other < 0.1 or not 6 <= hypot(x - cx, y - cy) <= rim + 5:
        return None
    return degrees(atan2(x - cx, cy - y))


def _metres(task, frame, box):
    if task is None:
        return None
    x0, y0, x1, y1 = box
    crop = cv2.resize(frame[y0:y1, x0:x1, :3], None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    try:
        boxes = task.ocr(frame=crop, threshold=0.8, log=False, screenshot=False) or ()
    except Exception:
        return None
    found = []
    for b in boxes:
        text = re.sub(r"\s", "", str(getattr(b, "name", getattr(b, "text", ""))))
        match = re.fullmatch(r"(\d{1,4})m", text)
        if match:
            found.append(int(match.group(1)))
    return found[0] if len(found) == 1 else None


def find_marker(frame, task=None) -> Marker | None:
    if frame is None or getattr(frame, "shape", None) is None or frame.shape[:2] != (1080, 1920):
        return None
    cx, cy, rx, ry = RING
    box = (cx - rx - 20, cy - ry - 20, cx + rx + 21, cy + ry + 30)
    hits = _stars(frame, box, STAR)
    if len(hits) != 1:
        return None
    score, (x, y) = hits[0]
    around, edge = None, hypot((x - cx) / rx, (y - cy) / ry) >= 0.985
    if edge:
        around = _on_map(frame, _star(STAR_MAP))
    text = (x - 48, y + 20, x + 49, y + 50)
    return Marker(int(x), int(y), edge,
                  screen_bearing(x, y, edge) if around is None else around,
                  edge and around is None,
                  _metres(task, frame, text) if task else None, round(score, 3))


class Stillness:
    """True when the textured central region barely changed since the last frame."""

    def __init__(self):
        self.last = None

    def __call__(self, frame):
        try:
            gray = cv2.cvtColor(frame[160:800, 480:1680, :3], cv2.COLOR_BGR2GRAY)
            gray = cv2.resize(gray, (150, 80), interpolation=cv2.INTER_AREA).astype("float32")
            tiles = gray.reshape(8, 10, 15, 10).transpose(0, 2, 1, 3).reshape(120, 100)
            before, self.last = self.last, tiles
            if before is None:
                return False
            rich = np.minimum(before.std(axis=1), tiles.std(axis=1)) >= 4
            return bool(rich.sum() >= 30 and
                        np.median(abs(tiles - before).mean(axis=1)[rich]) <= 3)
        except Exception:
            return False


__all__ = ["Marker", "Stillness", "find_marker"]
