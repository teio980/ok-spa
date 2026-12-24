"""Shared data contracts for the manual bounty feature.

All coordinates are pixels in the normalized 1920x1080 reference frame unless a
name explicitly says otherwise.  Vision produces observations only; rules and
the runner decide what to do next.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Tuple


REFERENCE_SIZE = (1920, 1080)


class Page(str, Enum):
    """The screen currently visible to the bounty runner."""

    BOARD = "board"
    DETAIL = "detail"
    CASE = "case"
    PANEL = "panel"
    MAP = "map"
    CONFIRM = "confirm"
    WORLD = "world"
    LOADING = "loading"
    COMBAT = "combat"
    RESULT = "result"
    CLUE = "clue"
    DIALOGUE = "dialogue"
    MENU = "menu"
    MENU_ENTRY = "menu_entry"
    UNKNOWN = "unknown"


class ResultKind(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"


@dataclass(frozen=True)
class OcrWord:
    """One OCR result mapped into the reference frame."""

    text: str
    left: float
    top: float
    width: float
    height: float
    confidence: float = 1.0

    @property
    def right(self) -> float:
        return self.left + self.width

    @property
    def bottom(self) -> float:
        return self.top + self.height

    @property
    def center_x(self) -> float:
        return self.left + self.width / 2.0

    @property
    def center_y(self) -> float:
        return self.top + self.height / 2.0

    @property
    def center(self) -> Tuple[float, float]:
        return (self.center_x, self.center_y)

    @property
    def compact(self) -> str:
        return "".join(self.text.split())


@dataclass(frozen=True)
class BoardSlot:
    """One of the three bounty posters on the board."""

    index: int
    name: Optional[str]
    vacant: bool = False
    wait_seconds: Optional[int] = None

    @property
    def available(self) -> bool:
        return bool(self.name) and not self.vacant and self.wait_seconds is None


@dataclass(frozen=True)
class TargetPanel:
    """The right-hand target detail panel."""

    title: Optional[str]
    ready: bool
    locked: bool
    action_text: Optional[str] = None
    fight: bool = False


@dataclass(frozen=True)
class Lead:
    """A tracking-investigation node or reward node on the case page."""

    index: int
    center_x: float
    center_y: float
    big: bool = False
    completed: bool = False
    label: Optional[str] = None


@dataclass(frozen=True)
class CombatState:
    """Current combat HUD facts.  The HUD itself is detected by templates."""

    hud_visible: bool
    remaining: Optional[int] = None
    total: Optional[int] = None

    @property
    def cleared(self) -> bool:
        return (
            self.remaining is not None
            and self.total is not None
            and self.remaining == 0
            and self.total > 0
        )


@dataclass(frozen=True)
class BountyObservation:
    """Everything the runner needs to decide one step from one frame."""

    page: Page
    words: Tuple[OcrWord, ...] = ()
    slots: Tuple[BoardSlot, ...] = ()
    target_name: Optional[str] = None
    selected_slot: Optional[int] = None
    panel: Optional[TargetPanel] = None
    leads: Tuple[Lead, ...] = ()
    result: Optional[ResultKind] = None
    combat: Optional[CombatState] = None
    has_challenge: bool = False
    has_board_prompt: bool = False
    has_talk: bool = False
    has_new_clue: bool = False
    end_observation: bool = False
    clue_progress: Optional[str] = None
    countdown_seconds: Optional[int] = None

    def find(self, text: str, *, exact: bool = False):
        for word in self.words:
            token = word.compact
            target = "".join(text.split())
            if (token == target) if exact else (target in token):
                return word
        return None
