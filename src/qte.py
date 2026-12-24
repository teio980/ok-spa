"""Central disc QTE recognition and bounded F-key response logic.

Only a disc with an F keycap in its centre is treated as a QTE.  The disc does
not have to be at one fixed position.  A prompt is first held; if it flashes
yellow the response switches to short, rapid taps.  The pure functions here
contain no scheduling, frame acquisition or device access.
"""
from __future__ import annotations

import ctypes
import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger(__name__)

REFERENCE_WIDTH = 1920
REFERENCE_HEIGHT = 1080

KEYCAP_MATCH = 0.78
COARSE_MATCH = 0.55
RING_EDGE_MIN = 12.0
YELLOW_BALANCE_MIN = 40.0

HOLD_SECONDS = 2.2
GONE_SECONDS = 0.4
LIMIT_SECONDS = 12.0
TAP_SECONDS = 0.06

# QTE discs appear around the middle of the screen.  An ordinary world F
# prompt near a screen edge must not be mistaken for one even if it happens
# to have a circular outline.
CENTRAL_X = (REFERENCE_WIDTH * 0.30, REFERENCE_WIDTH * 0.70)
CENTRAL_Y = (REFERENCE_HEIGHT * 0.25, REFERENCE_HEIGHT * 0.80)

STATUS_FINISHED = "finished"
STATUS_UNFINISHED = "unfinished"
STATUS_INTERRUPTED = "interrupted"

_KEYCAP_FILE = "sp_auto_training_interact_1920x1080_930_548.png"
_KEYCAP_RESIZE_SCALES = (0.94, 1.0, 1.06)
_COARSE_SIZE = 14
_COARSE_SUPPRESS = 8
_MAX_CANDIDATES = 4
_WINDOW_HALF = 21
_RADII = np.arange(58.0, 91.0, dtype=np.float32)
_ANGLES = np.linspace(0.0, 2.0 * np.pi, 96, endpoint=False, dtype=np.float32)
_COS = np.cos(_ANGLES)
_SIN = np.sin(_ANGLES)
_ASSET_DIR = Path(__file__).resolve().parents[1] / "assets" / "navigation" / "templates"


class QteTemplateError(RuntimeError):
    """The disc's F-keycap reference image could not be loaded."""


@dataclass(frozen=True)
class DiscHit:
    """A recognised central disc prompt."""

    center: tuple[int, int]
    flashing: bool


@dataclass(frozen=True)
class QteOutcome:
    """Result of one engagement with a QTE prompt."""

    status: str
    taps: int = 0
    flashing: bool = False
    reason: str = ""


def normalize_frame(frame):
    """Return a contiguous 1920x1080 BGR view of *frame*, or ``None``."""
    if frame is None:
        return None
    try:
        array = np.asarray(frame)
    except Exception:
        return None
    if array.ndim == 2:
        array = cv2.cvtColor(array, cv2.COLOR_GRAY2BGR)
    elif array.ndim == 3 and array.shape[2] == 4:
        array = cv2.cvtColor(array, cv2.COLOR_BGRA2BGR)
    elif not (array.ndim == 3 and array.shape[2] == 3):
        return None
    height, width = array.shape[:2]
    if width <= 0 or height <= 0:
        return None
    if (width, height) != (REFERENCE_WIDTH, REFERENCE_HEIGHT):
        interpolation = cv2.INTER_AREA if width >= REFERENCE_WIDTH else cv2.INTER_LINEAR
        array = cv2.resize(array, (REFERENCE_WIDTH, REFERENCE_HEIGHT), interpolation=interpolation)
    if not array.flags.c_contiguous:
        array = np.ascontiguousarray(array)
    return array


@lru_cache(maxsize=1)
def _keycap_templates():
    path = _ASSET_DIR / _KEYCAP_FILE
    try:
        raw = np.fromfile(path, dtype=np.uint8)
        image = cv2.imdecode(raw, cv2.IMREAD_GRAYSCALE)
    except Exception as error:
        raise QteTemplateError(f"Cannot read QTE keycap template: {_KEYCAP_FILE}") from error
    if image is None:
        raise QteTemplateError(f"Cannot decode QTE keycap template: {_KEYCAP_FILE}")
    keycap = image[2:30, 1:29]
    if keycap.shape != (28, 28):
        raise QteTemplateError(f"Unexpected QTE keycap template size: {keycap.shape}")
    small = cv2.resize(keycap, (_COARSE_SIZE, _COARSE_SIZE), interpolation=cv2.INTER_AREA)
    full = tuple(
        cv2.resize(keycap, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
        for scale in _KEYCAP_RESIZE_SCALES
    )
    return small, full


def _polar_maps(center):
    cx, cy = center
    mx = (float(cx) + _RADII[:, None] * _COS[None, :]).astype(np.float32)
    my = (float(cy) + _RADII[:, None] * _SIN[None, :]).astype(np.float32)
    return mx, my


def _ring_contrast(gray, cx, cy):
    """Strength of a circular radial edge around the keycap."""
    mx, my = _polar_maps((cx, cy))
    rings = cv2.remap(
        gray, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
    ).astype(np.float32)
    radial_kick = np.median(rings[4:] - rings[:-4], axis=1)
    return float(np.max(np.abs(radial_kick[2:24])))


def _flashing(bgr, center):
    mx, my = _polar_maps(center)
    rings = cv2.remap(
        bgr, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
    )
    ring = np.median(rings[2:10].reshape(-1, 3), axis=0)
    blue, green, red = (float(channel) for channel in ring)
    return (2.0 * green - blue - red) >= YELLOW_BALANCE_MIN


def _locate(gray):
    small, full = _keycap_templates()
    half = cv2.resize(gray, (REFERENCE_WIDTH // 2, REFERENCE_HEIGHT // 2), interpolation=cv2.INTER_AREA)
    scores = cv2.matchTemplate(half, small, cv2.TM_CCOEFF_NORMED)
    for _ in range(_MAX_CANDIDATES):
        _minimum, top, _min_location, location = cv2.minMaxLoc(scores)
        if top < COARSE_MATCH:
            return None
        x, y = location
        scores[
            max(0, y - _COARSE_SUPPRESS):y + _COARSE_SUPPRESS + 1,
            max(0, x - _COARSE_SUPPRESS):x + _COARSE_SUPPRESS + 1,
        ] = -1.0
        x0 = max(0, 2 * x - 6)
        y0 = max(0, 2 * y - 6)
        window = gray[y0:y0 + 2 * _WINDOW_HALF, x0:x0 + 2 * _WINDOW_HALF]
        if window.shape[0] < 32 or window.shape[1] < 32:
            continue
        best_score = -1.0
        best_center = None
        for template in full:
            if template.shape[0] > window.shape[0] or template.shape[1] > window.shape[1]:
                continue
            result = cv2.matchTemplate(window, template, cv2.TM_CCOEFF_NORMED)
            _min_value, score, _min_loc, point = cv2.minMaxLoc(result)
            if score > best_score:
                best_score = score
                best_center = (
                    x0 + point[0] + template.shape[1] / 2.0,
                    y0 + point[1] + template.shape[0] / 2.0,
                )
        if best_score < KEYCAP_MATCH or best_center is None:
            continue
        cx, cy = best_center
        if _ring_contrast(gray, cx, cy) >= RING_EDGE_MIN:
            if not (CENTRAL_X[0] <= cx <= CENTRAL_X[1] and CENTRAL_Y[0] <= cy <= CENTRAL_Y[1]):
                continue
            return int(round(cx)), int(round(cy))
    return None


def inspect(frame):
    """Return a :class:`DiscHit` for a central-disc F prompt, else ``None``."""
    bgr = normalize_frame(frame)
    if bgr is None:
        return None
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    center = _locate(gray)
    if center is None:
        return None
    return DiscHit(center=center, flashing=_flashing(bgr, center))


def find_disc(frame):
    """Return the centre of the central F disc, or ``None``."""
    hit = inspect(frame)
    return None if hit is None else hit.center


def disc_flashing(frame, center):
    """Whether the disc ring at *center* is flashing yellow."""
    bgr = normalize_frame(frame)
    if bgr is None or center is None:
        return False
    return _flashing(bgr, tuple(center))


# ---------------------------------------------------------------------------
# Read-only keyboard activity probe
# ---------------------------------------------------------------------------

_F_KEY_CODE = 0x46
_USER_KEY_CODES = tuple(code for code in range(0x08, 0xFF) if code != _F_KEY_CODE)
_SPECIAL_KEY_NAMES = {
    0x08: "Backspace",
    0x09: "Tab",
    0x0D: "Enter",
    0x10: "Shift",
    0x11: "Ctrl",
    0x12: "Alt",
    0x13: "Pause",
    0x14: "CapsLock",
    0x1B: "Escape",
    0x20: "Space",
    0x21: "PageUp",
    0x22: "PageDown",
    0x23: "End",
    0x24: "Home",
    0x25: "Left",
    0x26: "Up",
    0x27: "Right",
    0x28: "Down",
    0x2D: "Insert",
    0x2E: "Delete",
}


def _key_name(code):
    if 0x41 <= code <= 0x5A or 0x30 <= code <= 0x39:
        return chr(code)
    if 0x70 <= code <= 0x87:
        return f"F{code - 0x6F}"
    return _SPECIAL_KEY_NAMES.get(code, f"vk{code:#04x}")


def _default_async_key_state(vk):
    if os.name != "nt":
        raise OSError("Keyboard activity probing is only available on Windows")
    user32 = ctypes.windll.user32
    return int(user32.GetAsyncKeyState(int(vk)))


def pressed_user_keys(async_state=None):
    """Names of physical keyboard keys currently held down, excluding F.

    ``async_state`` is injectable for offline tests.  Probe errors propagate so
    the caller can fail closed without sending input.
    """
    probe = async_state or _default_async_key_state
    held = []
    for code in _USER_KEY_CODES:
        state = probe(code)
        if state is None:
            raise OSError(f"No keyboard state returned for virtual key {code}")
        if int(state) & 0x8000:
            held.append(_key_name(code))
    return tuple(held)


class QteTracker:
    """Remember an unfinished QTE until its disc has really disappeared."""

    def __init__(self, gone_seconds=GONE_SECONDS):
        self.gone_seconds = float(gone_seconds)
        self._abandoned_at = None

    @property
    def abandoned(self):
        return self._abandoned_at is not None

    def reset(self):
        self._abandoned_at = None

    def abandon(self, now):
        """Stop responding to this disc after the engagement timed out."""
        self._abandoned_at = float(now)

    def hold(self, hit, now):
        """Return ``True`` while a known unfinished disc must be ignored.

        Passing ``hit=None`` for a frame in which the disc is absent starts or
        advances the disappearance grace period.  Callers should not pass
        ``None`` when no frame was captured, so a capture outage cannot clear
        the latch.
        """
        if self._abandoned_at is None:
            return False
        now = float(now)
        if hit is not None:
            self._abandoned_at = now
            return True
        if now - self._abandoned_at > self.gone_seconds:
            self._abandoned_at = None
            return False
        return True


def play_qte(
    read_frame,
    now,
    *,
    press,
    release,
    tap,
    guard,
    inspect_fn=inspect,
    hold_seconds=HOLD_SECONDS,
    gone_seconds=GONE_SECONDS,
    limit_seconds=LIMIT_SECONDS,
    tap_seconds=TAP_SECONDS,
):
    """Hold, then rapidly tap F until the disc is gone or time runs out.

    ``read_frame`` returns the next frame (it may pace itself).  The response
    is always released before returning or propagating an exception.  The
    caller should abandon the tracker when the result status is
    :data:`STATUS_UNFINISHED`.
    """
    began = float(now())
    seen = began
    flashing = False
    taps = 0
    pressed = False

    def refresh():
        nonlocal seen, flashing
        frame = read_frame()
        if frame is None:
            return
        hit = inspect_fn(frame)
        if hit is not None:
            seen = float(now())
            if hit.flashing:
                flashing = True

    try:
        blocked = guard()
        if blocked:
            return QteOutcome(STATUS_INTERRUPTED, reason=str(blocked))
        press()
        pressed = True
        while True:
            current = float(now())
            if current - began >= hold_seconds:
                break
            if current - seen > gone_seconds:
                break
            if flashing:
                break
            blocked = guard()
            if blocked:
                return QteOutcome(STATUS_INTERRUPTED, taps, flashing, str(blocked))
            refresh()
        release()
        pressed = False
        while float(now()) - seen <= gone_seconds:
            blocked = guard()
            if blocked:
                return QteOutcome(STATUS_INTERRUPTED, taps, flashing, str(blocked))
            if float(now()) - began > limit_seconds:
                return QteOutcome(STATUS_UNFINISHED, taps, flashing)
            taps += 1
            tap(tap_seconds)
            refresh()
        return QteOutcome(STATUS_FINISHED, taps, flashing)
    except BaseException as active_error:
        failed_with = active_error
        raise
    finally:
        if pressed:
            try:
                release()
            except Exception:
                if failed_with is None:
                    raise
                logger.exception("QTE F-key release failed after an error")
