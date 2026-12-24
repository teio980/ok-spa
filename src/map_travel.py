"""Fast-travel controls shown after a player opens a map location.

The recognisers read fixed regions of a 1920x1080 reference frame.  Only the
place details button and the one confirmation prompt that teleports to the
nearest quest pin are accepted; every other dialog leaves the state alone.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

REFERENCE_WIDTH = 1920
REFERENCE_HEIGHT = 1080

TRAVEL = "快速移动"
GOTO = "前往"
CONFIRM = "确认"

# Vertical gold edge of the place-details panel.
EDGE_COLUMNS = range(1318, 1327)
EDGE_ROWS = slice(100, 900)
EDGE_MIN = 25.0
TITLE_REGION = (1360, 30, 1800, 240)

# name -> (asset file, search box x0, y0, x1, y1)
MARKS = {
    TRAVEL: ("sp_auto_training_travel_1920x1080_1574_967.png", (1540, 955, 1702, 1022)),
    GOTO: ("sp_auto_training_nearby_1920x1080_1463_970.png", (1440, 955, 1540, 1022)),
    CONFIRM: ("sp_auto_training_indirect_1920x1080_879_510.png", (860, 495, 1240, 565)),
}
MARK_MIN = 0.70
CONFIRM_POINT = (1130, 640)

RETRY_SECONDS = 0.15
MAX_TRIES = 10
FADE_SECONDS = 1.0
GONE_SECONDS = 1.0

_ASSET_DIR = Path(__file__).resolve().parents[1] / "assets" / "navigation" / "templates"


class MapTravelTemplateError(RuntimeError):
    """A required recognition template could not be loaded."""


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


@lru_cache(maxsize=None)
def _mark(name):
    filename = MARKS[name][0]
    path = _ASSET_DIR / filename
    try:
        raw = np.fromfile(path, dtype=np.uint8)
        image = cv2.imdecode(raw, cv2.IMREAD_GRAYSCALE)
    except Exception as error:
        raise MapTravelTemplateError(f"Cannot read map button template: {filename}") from error
    if image is None:
        raise MapTravelTemplateError(f"Cannot decode map button template: {filename}")
    return image


def _panel_open(frame):
    rows = frame[EDGE_ROWS, EDGE_COLUMNS.start:EDGE_COLUMNS.stop + 5, :3].astype(np.int16)
    light = rows.sum(axis=2) // 3
    gold = rows[..., 2] - rows[..., 0]
    columns = len(EDGE_COLUMNS)
    contrast = light[:, :columns] - light[:, 5:5 + columns]
    return float(np.median(np.minimum(contrast, gold[:, :columns]), axis=0).max()) >= EDGE_MIN


def panel_open(frame):
    """Whether the right-hand place details panel is open."""
    bgr = normalize_frame(frame)
    return False if bgr is None else _panel_open(bgr)


def _title_mark(frame):
    x0, y0, x1, y1 = TITLE_REGION
    return frame[y0:y1, x0:x1, :3].max(axis=2) > 130


def title_mark(frame):
    """Bright-pixel mask of the place title, used to tell places apart."""
    bgr = normalize_frame(frame)
    return None if bgr is None else _title_mark(bgr)


def same_title(first, second):
    """True when two title masks belong to the same place.

    Place names may differ by only one or two glyphs, so compare the number of
    differing pixels rather than an average.
    """
    return (
        first is not None
        and second is not None
        and int((first != second).sum()) < 60
    )


def _find_mark(frame, name):
    x0, y0, x1, y1 = MARKS[name][1]
    reference = _mark(name)
    gray = cv2.cvtColor(frame[y0:y1, x0:x1, :3], cv2.COLOR_BGR2GRAY)
    scores = np.abs(cv2.matchTemplate(gray, reference, cv2.TM_CCOEFF_NORMED))
    y, x = np.unravel_index(int(scores.argmax()), scores.shape)
    center = (
        int(x0 + x + reference.shape[1] // 2),
        int(y0 + y + reference.shape[0] // 2),
    )
    return float(scores[y, x]), center


def find_mark(frame, name):
    """Return ``(score, centre)`` for a known label (light or dark glyphs)."""
    if name not in MARKS:
        raise KeyError(name)
    bgr = normalize_frame(frame)
    if bgr is None:
        return 0.0, (0, 0)
    return _find_mark(bgr, name)


def _panel_button(frame):
    for name in (TRAVEL, GOTO):
        score, point = _find_mark(frame, name)
        if score >= MARK_MIN:
            return name, point
    return None


def panel_button(frame):
    """The actionable details button (``快速移动`` or ``前往``) and its centre."""
    bgr = normalize_frame(frame)
    return None if bgr is None else _panel_button(bgr)


def _confirm_button(frame):
    score, _point = _find_mark(frame, CONFIRM)
    return (CONFIRM, CONFIRM_POINT) if score >= MARK_MIN else None


def confirm_button(frame):
    """The nearest-quest-pin teleport confirmation, never any other dialog."""
    bgr = normalize_frame(frame)
    return None if bgr is None else _confirm_button(bgr)


class MapTravelTracker:
    """Remember what was clicked for the currently open place.

    A place is handled once.  After the confirmation is dismissed the panel is
    left alone until the player opens another place or closes and reopens the
    map.  A button that produces no visible result is retried at most
    :data:`MAX_TRIES` times.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.title = None
        self.done = False
        self.tries = 0
        self.clicked_at = None
        self.gone_since = None
        self.dialog = False
        self.awaiting_confirm = False
        self.fade_until = 0.0

    def look(self, frame, now):
        """Decide what to click for this frame: ``(name, point)`` or ``None``."""
        bgr = normalize_frame(frame)
        if bgr is None:
            return None
        now = float(now)
        confirm = _confirm_button(bgr)
        if confirm:
            self.gone_since = None
            if not self.dialog:
                # A confirmation is only actionable after this task clicked
                # "前往" on a place panel.  A home/track/other dialog that
                # happens to share the button artwork is left untouched.
                if not self.awaiting_confirm:
                    return None
                self.dialog = True
                self.done = False
                self.tries = 0
                self.clicked_at = None
            return confirm if self._due(now) else None
        if _panel_open(bgr):
            self.gone_since = None
            title = _title_mark(bgr)
            if self.dialog:
                # Returned from the confirmation to the panel: dismissed.
                self.reset()
                self.done = True
                self.fade_until = now + FADE_SECONDS
            if now < self.fade_until:
                self.title = title
            elif not same_title(self.title, title):
                self.reset()
                self.title = title
            return _panel_button(bgr) if self._due(now) else None
        if self.gone_since is None:
            self.gone_since = now
        elif now - self.gone_since >= GONE_SECONDS:
            self.reset()
        return None

    def still(self, frame, name):
        """Check a fresh frame still shows the same target before clicking."""
        bgr = normalize_frame(frame)
        if bgr is None:
            return False
        confirm = _confirm_button(bgr)
        if name == CONFIRM:
            return confirm is not None and self.dialog and self.awaiting_confirm
        if confirm or not _panel_open(bgr):
            return False
        if not same_title(self.title, _title_mark(bgr)):
            return False
        button = _panel_button(bgr)
        return button is not None and button[0] == name

    def _due(self, now):
        return (
            not self.done
            and self.tries < MAX_TRIES
            and (self.clicked_at is None or now - self.clicked_at >= RETRY_SECONDS)
        )

    def clicked(self, now, name=None):
        """Record that a click was actually sent."""
        self.tries += 1
        self.clicked_at = float(now)
        if name == GOTO:
            self.awaiting_confirm = True
