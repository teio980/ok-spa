"""Hilbert Hotel custom party selection on the 1920x1080 reference screen.

The party page is driven deliberately: hover each visible card, read the
partner preview, and click only cards whose preview matches a requested name.
Nothing is clicked until every requested partner has been located.
"""
from __future__ import annotations

from dataclasses import dataclass
import time

import numpy as np

from src.gift_rules import NAMES, plain, who


ROSTER_TITLE_BOX = (80, 20, 360, 110)
ROSTER_NOTE_BOX = (600, 760, 1220, 845)
ROSTER_PROMPT_BOX = (1620, 90, 1920, 180)
ROSTER_TOP_ROLE_BOX = (680, 105, 830, 170)
ROSTER_CAPTION_BOX = (1539, 953, 1742, 1026)
ROSTER_PREVIEW_BOX = (820, 590, 1050, 660)
ROSTER_RIGHT_NAME_BOX = (1090, 500, 1460, 600)
# Occupied avatar slots on the bottom strip, measured on real 1920x1080 frames.
# Index 0 is the controller; indices 1..3 are the three support slots.
ROSTER_SLOT_BOXES = (
    (694, 834, 792, 935),
    (822, 834, 886, 935),
    (927, 834, 998, 935),
    (1035, 834, 1106, 935),
)
GRID_COLUMN_CENTERS = (106, 250, 394, 538)
GRID_ROW_CENTERS = (250, 415, 580, 745)


@dataclass(frozen=True)
class RosterWord:
    text: str
    x: float
    y: float
    width: float
    height: float

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2, self.y + self.height / 2)


def clean_words(raw) -> tuple[RosterWord, ...]:
    """Normalize ok-script/FrameView OCR words into the reference frame."""
    words: list[RosterWord] = []
    for word in raw or ():
        name = getattr(word, "name", None) or getattr(word, "text", "")
        text = plain(name)
        if not text:
            continue
        try:
            x = float(getattr(word, "x"))
            y = float(getattr(word, "y"))
            width = float(getattr(word, "width"))
            height = float(getattr(word, "height"))
        except (TypeError, ValueError):
            continue
        if width <= 0 or height <= 0:
            continue
        words.append(RosterWord(text, x, y, width, height))
    return tuple(words)


def _box_text(words, box) -> str:
    left, top, right, bottom = box
    selected = [
        word for word in words
        if left <= word.center[0] <= right and top <= word.center[1] <= bottom
    ]
    return "".join(word.text for word in sorted(selected, key=lambda w: (w.y, w.x)))


def prompt_text(words) -> str:
    return _box_text(clean_words(words), ROSTER_PROMPT_BOX)


def _slot_stats(frame, index: int) -> tuple[float, float]:
    """Return mean saturation and brightness (0..255) of one selected slot."""
    if frame is None or index < 0 or index >= len(ROSTER_SLOT_BOXES):
        return (0.0, 0.0)
    pixels = np.asarray(frame)
    if pixels.ndim != 3 or pixels.shape[0] < 1080 or pixels.shape[1] < 1920:
        return (0.0, 0.0)
    left, top, right, bottom = ROSTER_SLOT_BOXES[index]
    patch = pixels[top:bottom, left:right, :3].astype(np.float32)
    if patch.size == 0:
        return (0.0, 0.0)
    high = patch.max(axis=2)
    low = patch.min(axis=2)
    saturation = float(np.divide(
        high - low, high, out=np.zeros_like(high), where=high > 0,
    ).mean() * 255.0)
    return (saturation, float(high.mean()))


def slot_occupied(frame, index: int) -> bool:
    """Whether a support slot is filled, or the controller slot is confirmed.

    Empty support slots are grey circular placeholders (mean saturation about
    7 and brightness about 40); a filled slot is a colourful portrait (mean
    saturation >= 33, brightness >= 69 on real frames). The controller slot
    already shows a preview before selection, so it is recognised by the
    brighter confirmed state. Thresholds deliberately sit between the two
    measured populations.
    """
    saturation, brightness = _slot_stats(frame, index)
    if index == 0:
        return brightness >= 90.0 and saturation >= 25.0
    return saturation >= 20.0 and brightness >= 60.0


def slots_ready(frame) -> bool:
    """The full party is confirmed: one controller and all three supports."""
    return all(
        slot_occupied(frame, index) for index in range(len(ROSTER_SLOT_BOXES))
    )


def roster_stage(words, frame=None) -> str:
    """Classify the party page as ``other``, ``initial``, ``choosing`` or ``complete``."""
    ws = clean_words(words)
    if "选择角色" not in _box_text(ws, ROSTER_TITLE_BOX):
        return "other"
    note = _box_text(ws, ROSTER_NOTE_BOX)
    if "需上阵" not in note or "主控角色" not in note or "协战角色" not in note:
        return "other"
    caption = _box_text(ws, ROSTER_CAPTION_BOX)
    if "登记入住" not in caption:
        return "other"
    if frame is not None and slots_ready(frame):
        return "complete"
    prompt = _box_text(ws, ROSTER_PROMPT_BOX)
    if "选择主控角色" in prompt:
        return "initial"
    if "选择协战角色" in prompt:
        return "choosing"
    role = _box_text(ws, ROSTER_TOP_ROLE_BOX)
    if "选择主控角色" in role:
        return "initial"
    if "协战角色" in role:
        return "choosing"
    return "other"


def preview_name(words, known=NAMES) -> str | None:
    """Resolve the currently hovered card's preview name."""
    ws = clean_words(words)
    name = who(_box_text(ws, ROSTER_PREVIEW_BOX), known)
    if name is not None:
        return name
    return who(_box_text(ws, ROSTER_RIGHT_NAME_BOX), known)


class CustomTeamError(RuntimeError):
    """The party page was not in a state where the requested picks are safe."""


class CustomTeamDriver:
    """Hover-scan a 4x4 party grid, then pick the requested partners in order."""

    def __init__(
        self,
        session,
        names,
        *,
        clock=None,
        sleep=None,
        screen=None,
        move=None,
        click=None,
        reader=None,
        hover_seconds: float = 0.8,
        confirm_seconds: float = 3.0,
        max_seconds: float = 120.0,
    ):
        self.session = session
        self.names = tuple(names)
        if len(self.names) != 4:
            raise ValueError(
                "自定义编队需要按顺序提供 4 名角色：一名主控角色和三名协战角色"
            )
        self._clock = clock or getattr(session, "now", time.monotonic)
        self._sleep_call = sleep or getattr(session, "sleep", time.sleep)
        self._screen = screen
        self._move_call = move
        self._click_call = click
        self._reader = reader
        self.hover_seconds = float(hover_seconds)
        self.confirm_seconds = float(confirm_seconds)
        self.max_seconds = float(max_seconds)

    def _now(self) -> float:
        return float(self._clock())

    def _sleep(self, seconds: float):
        if seconds > 0:
            self._sleep_call(seconds)

    def _read(self) -> tuple[RosterWord, ...]:
        if self._reader is not None:
            return clean_words(self._reader())
        frame = self._screen() if self._screen is not None else self.session.screen()
        try:
            raw = self.session.task.ocr(
                frame=frame, threshold=0.72, log=False, screenshot=False,
            ) or ()
        except Exception:
            return ()
        return clean_words(raw)

    def _frame(self):
        return self._screen() if self._screen is not None else self.session.screen()

    def _preview(self, words) -> str | None:
        """Resolve the preview against this run's names, including non-gift characters."""
        ws = clean_words(words)
        right = _box_text(ws, ROSTER_RIGHT_NAME_BOX) + _box_text(ws, ROSTER_PREVIEW_BOX)
        for name in self.names:
            if name and name in right:
                return name
        return preview_name(words)

    def _hover(self, x: int, y: int, deadline: float, accept) -> tuple[RosterWord, ...]:
        if self._move_call is not None:
            self._move_call(x, y)
        else:
            self.session.move(x, y)
        self._sleep(self.hover_seconds)
        until = min(deadline, self._now() + 2.0)
        while True:
            words = self._read()
            if accept(words):
                return words
            now = self._now()
            if now >= until:
                return words
            self._sleep(0.2)

    def _wait_clicked(self, index: int, name: str, deadline: float) -> bool:
        until = min(deadline, self._now() + self.confirm_seconds)
        while True:
            if index == 0:
                # After picking the controller the page switches from its
                # initial prompt to the support-selection phase. The top-role
                # caption alone is not proof: it reads 主控角色 during that
                # phase too, while the page can still be untouched.
                if roster_stage(self._read()) == "choosing":
                    return True
            elif slot_occupied(self._frame(), index):
                return True
            if self._now() >= until:
                return False
            self._sleep(0.2)

    def run(self) -> tuple[str, ...]:
        deadline = self._now() + self.max_seconds
        stage = roster_stage(self._read())
        if stage != "initial":
            raise CustomTeamError(
                "自定义编队：未确认处于空白的主控角色选择页面，已停止（未选择任何角色）。"
            )
        found: dict[str, tuple[int, int]] = {}
        for row, y in enumerate(GRID_ROW_CENTERS):
            for column, x in enumerate(GRID_COLUMN_CENTERS):
                if self._now() >= deadline:
                    raise CustomTeamError(
                        "自定义编队：识别角色超时，已停止（未选择任何角色）。"
                    )
                words = self._hover(
                    x, y, deadline, lambda ws: self._preview(ws) is not None,
                )
                name = self._preview(words)
                if name is not None:
                    found[name] = (row, column)
        missing = [name for name in self.names if name not in found]
        if missing:
            raise CustomTeamError(
                "自定义编队：在当前可见角色中未找到 "
                + "、".join(missing)
                + "，已停止（未选择任何角色）。"
            )
        for index, name in enumerate(self.names):
            if self._now() >= deadline:
                raise CustomTeamError(
                    f"自定义编队：选择 {name} 前超时，已停止（未继续点击）。"
                )
            row, column = found[name]
            x, y = GRID_COLUMN_CENTERS[column], GRID_ROW_CENTERS[row]
            words = self._hover(
                x, y, deadline, lambda ws: self._preview(ws) == name,
            )
            if self._preview(words) != name:
                raise CustomTeamError(
                    f"自定义编队：悬停预览不是 {name}，已停止（未点击该角色）。"
                )
            if self._click_call is not None:
                self._click_call(x, y)
            else:
                self.session.click(x, y)
            if not self._wait_clicked(index, name, deadline):
                raise CustomTeamError(
                    f"自定义编队：点击 {name} 后未确认其已入队，已停止（未登记入住）。"
                )
        return self.names
