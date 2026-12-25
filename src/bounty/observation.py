"""Bounded dialogue/observation stepping for a manual bounty investigation.

The persistent trigger loops own their own polling and input lifecycles.  This
module only borrows the pure story recognition routines and adapts them to a
short, stop-aware and injectable driver used by the bounty runner.  All click
points handled here are pixels in the 1920x1080 bounty reference frame.
"""
from __future__ import annotations

import inspect
import math
import re
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Iterable, Optional, Sequence, Tuple

import cv2
import numpy as np

from src.bounty.frames import normalize_frame
from src.click_timing import (
    CLICK_AFTER_SLEEP as AFTER_CLICK_SECONDS,
    CLICK_HOLD_SECONDS as HOLD_SECONDS,
    CLICK_HOVER_SECONDS,
)
from src.frame_geometry import geometry_of, map_reference_point
from src.input_timing import KEY_HOLD_SECONDS
from src.runtime_clock import active_monotonic, timing_paused
from src.task_control import is_task_cancel, task_stopped
from src.story_vision import (
    DIALOGUE_STATUS_TEXTS,
    STORY_OCR_TEXT_THRESHOLD,
    STORY_TEXT_BOTTOM_REGION,
    STORY_TEXT_MID_REGION,
    STORY_TEXT_PENDING_REGION,
    STORY_TEXT_TOP_REGIONS,
    TALK_ARROWS_THRESHOLD,
    TALK_PAUSE_THRESHOLD,
    TALK_TIP_THRESHOLD,
    UNSAFE_STORY_TEXT,
    StoryTarget,
    StoryText,
    StoryVision,
    classify_story_texts,
    clean_story_texts,
    normalize_story_frame,
    story_gray,
)

# ------------------------------------------------------------------ public tuning
TALK_TIMEOUT = 120.0
CLUE_CLICK_LIMIT = 30
VIEW_STEP_LIMIT = 15
VIEW_STEPS = ("s" * 6 + "w" * 9)
OBSERVE_TIMEOUT = 180.0

TALK_POLL_SECONDS = 0.5
UNKNOWN_FRAME_LIMIT = 6
DIALOGUE_EXIT_GRACE_SECONDS = 15.0
DIALOGUE_REOPEN_COOLDOWN = 1.0
CLUE_POLL_SECONDS = 0.4
EYE_FEEDBACK_POLLS = 4
EYE_REPEAT_RADIUS = 8.0
FULL_PROGRESS_WAIT_SECONDS = 5.0
FULL_PROGRESS_POLL_LIMIT = 14
END_BUTTON_ATTEMPTS = 3
END_BUTTON_COOLDOWN = 0.8
VIEW_KEY_HOLD_SECONDS = 0.4
PAUSE_POLL_SECONDS = 0.1
CLICK_DOWN_TIME = HOLD_SECONDS
CLICK_SETTLE_SECONDS = AFTER_CLICK_SECONDS
ADVANCE_KEY_DOWN_TIME = 0.05
DIALOGUE_REOPEN_HOLD_SECONDS = KEY_HOLD_SECONDS

# -------------------------------------------------------------------- config keys
STORY_CHOICE_MODE_KEY = "Story Choice Mode"
STORY_PREFERRED_OPTIONS_KEY = "Story Preferred Options"
CHOICE_FIRST = "first"
CHOICE_LAST = "last"
CHOICE_PREFER = "prefer"
DEFAULT_STORY_CHOICE_MODE = CHOICE_FIRST

# Rendering coordinates of story_vision use a 2560x1440 canvas.
_STORY_TO_REFERENCE = 0.75
OPTION_MIN_X = 1440
OPTION_ROW_TOLERANCE = 28

_END_TEXT = "结束观察"
_PROGRESS_RE = re.compile(r"(\d+)\s*[/／]\s*(\d+)")
_PREFERRED_SPLIT_RE = re.compile(r"[,，、;；\n]+")
_READY_PAGES = frozenset((
    "board", "result", "clue", "world", "map", "menu", "menu_entry", "case", "panel",
))
_OBSERVE_TRANSIENT_PAGES = frozenset(("unknown", "loading", "dialogue"))

Point = Tuple[float, float]


class BountyObservationError(RuntimeError):
    """A bounded dialogue/observation step could not confirm a safe outcome."""


class ObservationOutcome(str, Enum):
    DONE = "done"
    TIMEOUT = "timeout"
    CLUE_LIMIT = "clue_limit"
    STOPPED = "stopped"


@dataclass(frozen=True)
class ObservationResult:
    outcome: ObservationOutcome
    elapsed: float = 0.0
    reason: str = ""


@dataclass(frozen=True)
class StoryOption:
    """One OCR-derived dialogue choice, positioned in the 1920x1080 space."""

    text: str
    x: float
    y: float


@dataclass(frozen=True)
class DialogueView:
    """One frame's dialogue evidence consumed by the bounded driver.

    ``present`` means a dialogue or its transition is recognized.  An empty
    action set together with ``present=True`` is a wait state, not an unknown
    frame.  Coordinates are 1920x1080 reference pixels.
    """

    present: bool = False
    options: Tuple[StoryOption, ...] = ()
    skip: Optional[Point] = None
    confirm: Optional[Point] = None
    advance: Optional[Point] = None
    advance_key: bool = False
    ready: bool = False
    busy: bool = False
    note: str = ""


# ---------------------------------------------------------------- pure choice API
def parse_story_choice_mode(value: Any) -> str:
    """Normalize a configured choice mode, falling back safely to ``first``."""
    raw = str(value or "").strip().casefold()
    if raw in {"last", "最后一个", "最后", "最远", "farthest"}:
        return CHOICE_LAST
    if raw in {"prefer", "偏好", "优先", "优先选项", "closest"}:
        return CHOICE_PREFER
    # first / 第一个 / 最接近 / closest-like first entry is the conservative default.
    return CHOICE_FIRST


def parse_preferred_options(value: Any) -> Tuple[str, ...]:
    """Split configured preferred phrases in their user-specified order."""
    if value is None:
        return ()
    if isinstance(value, str):
        raw_parts: Iterable[Any] = _PREFERRED_SPLIT_RE.split(value)
    elif isinstance(value, (tuple, list, set, frozenset)):
        expanded = []
        for item in value:
            expanded.extend(parse_preferred_options(item))
        return tuple(dict.fromkeys(expanded))
    else:
        raw_parts = _PREFERRED_SPLIT_RE.split(str(value))
    result = []
    for part in raw_parts:
        text = str(part).strip()
        if text and text not in result:
            result.append(text)
    return tuple(result)


def _option_text(option: Any) -> str:
    if isinstance(option, str):
        return option
    text = getattr(option, "text", None)
    if text is not None:
        return str(text)
    if isinstance(option, (tuple, list)) and option:
        return str(option[0])
    return str(option)


def _option_point(option: Any) -> Point:
    x = getattr(option, "x", None)
    y = getattr(option, "y", None)
    if x is None or y is None:
        if isinstance(option, (tuple, list)):
            if len(option) >= 3:
                x, y = option[1], option[2]
            elif len(option) == 2:
                x, y = option
        else:
            center = getattr(option, "center", None)
            if center is not None:
                x, y = center[0], center[1]
    if x is None or y is None:
        raise BountyObservationError("选项缺少可点击坐标")
    return float(x), float(y)


def choose_story_option(
    options: Sequence[Any],
    mode: Any = DEFAULT_STORY_CHOICE_MODE,
    preferred: Any = (),
) -> Optional[Any]:
    """Choose one option by voice: first, last, or ordered contains-preference.

    A preference that matches no option falls back to the first option.  An
    empty option list returns ``None``.
    """
    opts = list(options or ())
    if not opts:
        return None
    normalized_mode = parse_story_choice_mode(mode)
    if normalized_mode == CHOICE_LAST:
        return opts[-1]
    if normalized_mode == CHOICE_PREFER:
        for phrase in parse_preferred_options(preferred):
            needle = phrase.casefold()
            for option in opts:
                if needle in _option_text(option).casefold():
                    return option
    return opts[0]


def _config_mapping(task: Any) -> Any:
    config = getattr(task, "config", None)
    return config if isinstance(config, dict) else {}


def story_choice_settings(task: Any) -> Tuple[str, Tuple[str, ...]]:
    """Read the final task-config keys used by the bounty runner."""
    config = _config_mapping(task)
    mode = parse_story_choice_mode(config.get(STORY_CHOICE_MODE_KEY, DEFAULT_STORY_CHOICE_MODE))
    preferred = parse_preferred_options(config.get(STORY_PREFERRED_OPTIONS_KEY, ""))
    return mode, preferred


def _progress_parts(value: Any) -> Optional[Tuple[int, int]]:
    match = _PROGRESS_RE.search(str(value or ""))
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def is_clue_progress_full(value: Any) -> bool:
    """Whether n/m is a valid, complete counter (n >= m > 0)."""
    parts = _progress_parts(value)
    return parts is not None and parts[1] > 0 and parts[0] >= parts[1]


def _clamp_reference(x: float, y: float) -> Point:
    return (
        min(1920.0, max(0.0, float(x))),
        min(1080.0, max(0.0, float(y))),
    )


# ----------------------------------------------------- default story OCR adapter
def _reading_frame_ocr(task: Any, normalized: np.ndarray, region) -> list[StoryText]:
    left, top, right, bottom, scale = region
    crop = normalized[top:bottom, left:right]
    if crop.size == 0:
        return []
    if scale != 1.0:
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    crop = np.ascontiguousarray(crop)
    ocr = getattr(task, "ocr", None)
    if not callable(ocr):
        raise BountyObservationError("任务未提供 OCR，无法识别对话界面")
    boxes = ocr(frame=crop, threshold=STORY_OCR_TEXT_THRESHOLD) or []
    words = []
    for item in boxes:
        raw_text = getattr(item, "name", None) or getattr(item, "text", "")
        try:
            confidence = float(getattr(item, "confidence", 1.0))
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < STORY_OCR_TEXT_THRESHOLD:
            continue
        box_x = float(getattr(item, "x", 0.0))
        box_y = float(getattr(item, "y", 0.0))
        box_width = float(getattr(item, "width", 0.0))
        box_height = float(getattr(item, "height", 0.0))
        center_x = left + (box_x + box_width / 2.0) / scale
        center_y = top + (box_y + box_height / 2.0) / scale
        words.append(StoryText(
            text=str(raw_text or ""),
            x=int(round(center_x)),
            y=int(round(center_y)),
            width=max(0, int(round(box_width / scale))),
            height=max(0, int(round(box_height / scale))),
            confidence=confidence,
        ))
    return words


def _story_target_point(target: StoryTarget) -> Point:
    return float(target.x) * _STORY_TO_REFERENCE, float(target.y) * _STORY_TO_REFERENCE


def _extract_story_options(mid: Sequence[StoryText]) -> Tuple[StoryOption, ...]:
    """Group right-hand OCR fragments into conservative, clickable choice rows.

    The shared classifier only decides whether a choice menu is likely present;
    it does not expose the individual choices.  This small adapter keeps words
    in the calibrated right-hand region, drops unsafe wording, groups fragments
    by vertical center, and returns top-to-bottom options.  Any row containing
    a restricted spending/unlock word is omitted entirely rather than guessed.
    """
    candidates = []
    for text, word in clean_story_texts(mid):
        if word.x <= OPTION_MIN_X:
            continue
        candidates.append((text, word))
    candidates.sort(key=lambda item: (item[1].y, item[1].x))
    rows: list[dict[str, Any]] = []
    for text, word in candidates:
        for row in rows:
            if abs(row["y"] - word.y) <= OPTION_ROW_TOLERANCE:
                row["words"].append((text, word))
                break
        else:
            rows.append({"y": word.y, "words": [(text, word)]})
    options = []
    seen: set[Tuple[str, int]] = set()
    for row in sorted(rows, key=lambda item: item["y"]):
        words = sorted(row["words"], key=lambda item: item[1].x)
        text = "".join(piece for piece, _ in words)
        if (
            not text
            or UNSAFE_STORY_TEXT.search(text)
            or any(UNSAFE_STORY_TEXT.search(piece) for piece, _ in words)
        ):
            continue
        key = (text, int(round(row["y"] / OPTION_ROW_TOLERANCE)))
        if key in seen:
            continue
        seen.add(key)
        left = min(word.x - word.width / 2.0 for _, word in words)
        right = max(word.x + word.width / 2.0 for _, word in words)
        center_x = ((left + right) / 2.0) * _STORY_TO_REFERENCE
        center_y = float(row["y"]) * _STORY_TO_REFERENCE
        options.append(StoryOption(text, *_clamp_reference(center_x, center_y)))
    return tuple(options)


class _StoryDialogueReader:
    """Default DialogueView producer reusing story_vision pure recognition.

    It deliberately holds no loop, timer or input; only a short-lived pending
    flag lets OCR inspect the skip-confirmation page after the driver clicked a
    skip control.
    """

    def __init__(self, task: Any, story_vision: Optional[StoryVision] = None):
        self.task = task
        self.vision = story_vision or StoryVision()
        self._skip_pending = False

    def on_action(self, kind: str):
        if kind == "skip":
            self._skip_pending = True
        elif kind in {"confirm", "option", "advance", "key"}:
            self._skip_pending = False
        elif kind == "ready":
            self._skip_pending = False

    def __call__(self, frame: Any) -> DialogueView:
        if not isinstance(frame, np.ndarray) or frame.size == 0:
            raise BountyObservationError("对话画面尚未归一化，无法识别对话界面")
        try:
            normalized = normalize_story_frame(frame)
        except Exception as error:
            raise BountyObservationError(f"对话画面无法归一化：{error}") from error
        visual = self.vision.scan(story_gray(normalized), skip_enabled=True)
        scores = visual.scores or {}
        if visual.exploration:
            self._skip_pending = False
            return DialogueView(ready=True, note="exploration_ready")

        if self._skip_pending:
            pending_words = _reading_frame_ocr(self.task, normalized, STORY_TEXT_PENDING_REGION)
            pending_decision = classify_story_texts(
                [], [], pending_words, skip_enabled=True, pending=True,
            )
            if pending_decision.target is not None and pending_decision.target.kind == "confirm":
                point = _story_target_point(pending_decision.target)
                return DialogueView(
                    present=True, confirm=point, note=pending_decision.label or "confirm_skip",
                )

        top: list[StoryText] = []
        for region in STORY_TEXT_TOP_REGIONS:
            top.extend(_reading_frame_ocr(self.task, normalized, region))
        first_decision = classify_story_texts(top, [], [], skip_enabled=True)
        cleaned_top = clean_story_texts(top)
        top_text = any(
            text in DIALOGUE_STATUS_TEXTS or "跳过" in text or "对话" in text
            for text, _ in cleaned_top
        )
        visual_dialogue = any(
            scores.get(key, -1.0) > threshold
            for key, threshold in (
                ("arrows", TALK_ARROWS_THRESHOLD),
                ("pause", TALK_PAUSE_THRESHOLD),
                ("tip", TALK_TIP_THRESHOLD),
            )
        )
        read_text_regions = top_text or visual.target is not None or visual_dialogue
        bottom: list[StoryText] = []
        mid: list[StoryText] = []
        if read_text_regions:
            bottom = _reading_frame_ocr(self.task, normalized, STORY_TEXT_BOTTOM_REGION)
            mid = _reading_frame_ocr(self.task, normalized, STORY_TEXT_MID_REGION)
        decision = classify_story_texts(
            top, bottom, mid, skip_enabled=True, pending=False,
        )
        options = _extract_story_options(mid) if read_text_regions else ()

        if visual.target is not None or read_text_regions:
            self._skip_pending = False

        confirm: Optional[Point] = None
        skip_point: Optional[Point] = None
        advance_point: Optional[Point] = None
        advance_key = False
        target = decision.target
        if target is not None:
            if target.kind == "confirm":
                confirm = _story_target_point(target)
            elif target.kind == "skip":
                skip_point = _story_target_point(target)
            elif target.kind == "next":
                advance_point = _story_target_point(target)
            elif target.kind == "space":
                advance_key = True
        visual_target = visual.target
        if visual_target is not None:
            if visual_target.kind == "skip" and skip_point is None:
                skip_point = _story_target_point(visual_target)
            elif visual_target.kind == "next":
                # A visible advance prompt is anchored more reliably than OCR
                # subtitles; clicking its center is equivalent to Space here.
                advance_point = _story_target_point(visual_target)
                advance_key = False

        actions_present = bool(options or confirm is not None or skip_point is not None or advance_point is not None or advance_key)
        present = actions_present or read_text_regions or visual_dialogue
        if present:
            return DialogueView(
                present=True,
                options=options,
                skip=skip_point,
                confirm=confirm,
                advance=advance_point,
                advance_key=advance_key,
                busy=not actions_present,
                note=decision.label,
            )
        if self._skip_pending:
            return DialogueView(
                present=True, busy=True, note="waiting_for_skip_confirmation",
            )
        _ = first_decision  # OCR top was still used by the full classification above.
        return DialogueView(note="no_story_controls")


# ------------------------------------------------------------- observation helpers
def _coerce_eye(point: Any) -> Optional[Point]:
    """Accept tuple/list, mapping, or object eyes in reference coordinates."""
    if point is None:
        return None
    x = y = None
    if isinstance(point, (tuple, list)):
        if len(point) >= 2:
            x, y = point[0], point[1]
    elif isinstance(point, dict):
        x, y = point.get("x"), point.get("y")
        if x is None or y is None:
            center = point.get("center")
            if center is not None and len(center) >= 2:
                x, y = center[0], center[1]
    else:
        x = getattr(point, "x", None)
        y = getattr(point, "y", None)
        if x is None or y is None:
            center = getattr(point, "center", None)
            if center is not None and len(center) >= 2:
                x, y = center[0], center[1]
        if x is None or y is None:
            x = getattr(point, "center_x", None)
            y = getattr(point, "center_y", None)
        if x is None or y is None:
            left = getattr(point, "left", None)
            top = getattr(point, "top", None)
            if left is not None and top is not None:
                width = float(getattr(point, "width", 0.0) or 0.0)
                height = float(getattr(point, "height", 0.0) or 0.0)
                x = float(left) + width / 2.0
                y = float(top) + height / 2.0
    if x is None or y is None:
        return None
    try:
        value = float(x), float(y)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in value):
        return None
    return value


class BountyObservationDriver:
    """Bounded, pause-aware and fully injectable dialogue/observation driver."""

    def __init__(
        self,
        task: Any,
        vision: Any = None,
        *,
        clock: Optional[Callable[[], float]] = None,
        sleep: Optional[Callable[[float], Any]] = None,
        frame_source: Optional[Callable[[], Any]] = None,
        normalize: Optional[Callable[[Any], Any]] = None,
        guard: Optional[Callable[[], Any]] = None,
        dialogue_reader: Optional[Callable[[Any], DialogueView]] = None,
        story_vision: Optional[StoryVision] = None,
        unknown_limit: int = UNKNOWN_FRAME_LIMIT,
    ):
        self.task = task
        self.vision = vision
        self._clock = clock
        self._custom_sleep = sleep
        self._custom_frame_source = frame_source is not None
        self._frame_source = frame_source
        self._normalize = normalize
        self._guard = guard
        self._dialogue_reader = dialogue_reader
        self._story_vision = story_vision
        self._unknown_limit = max(1, int(unknown_limit))
        self._frame_geometry = None

    # -------------------------------------------------------------- environment
    def _now(self) -> float:
        return float(self._clock()) if self._clock is not None else active_monotonic(self.task)

    def _sleep(self, seconds: float):
        delay = max(0.0, float(seconds))
        if self._custom_sleep is not None:
            self._custom_sleep(delay)
            return
        sleep = getattr(self.task, "sleep", None)
        if callable(sleep):
            sleep(delay)
        else:
            time.sleep(delay)

    def _wait_poll(self, seconds: float, deadline: float, cap: Optional[float] = None):
        """Sleep up to the next poll without crossing a deadline or cap."""
        remaining = deadline - self._now()
        if cap is not None:
            remaining = min(remaining, cap - self._now())
        if remaining > 0.0:
            self._sleep(min(float(seconds), remaining))

    def _stopped(self) -> bool:
        try:
            if task_stopped(self.task):
                return True
        except Exception:
            if getattr(self.task, "enabled", True) is False:
                return True
            stopper = getattr(self.task, "exit_is_set", None)
            if callable(stopper) and stopper():
                return True
        return False

    def _poll_guard(self) -> bool:
        """Return False for a stop, wait during pause, and run the caller guard."""
        if self._stopped():
            return False
        while timing_paused(self.task):
            if self._stopped():
                return False
            self._sleep(PAUSE_POLL_SECONDS)
        if self._guard is not None:
            decision = self._guard()
            if decision is False:
                return False
        return not self._stopped()

    def _ensure_vision(self) -> Any:
        if self.vision is None:
            from src.bounty.vision import BountyVision
            self.vision = BountyVision()
        return self.vision

    def _ensure_dialogue_reader(self) -> Callable[[Any], DialogueView]:
        if self._dialogue_reader is None:
            self._dialogue_reader = _StoryDialogueReader(self.task, self._story_vision)
        return self._dialogue_reader

    def _notify_dialogue_action(self, kind: str):
        reader = self._ensure_dialogue_reader()
        notify = getattr(reader, "on_action", None)
        if callable(notify):
            notify(kind)

    def _frame(self) -> Any:
        if self._frame_source is None:
            getter = getattr(self.task, "next_frame", None)
            if not callable(getter):
                raise BountyObservationError("任务未提供取帧接口，无法继续悬赏操作")
            self._frame_source = getter
        raw = self._frame_source()
        if raw is None:
            if self._stopped():
                raise _TaskStopped()
            raise BountyObservationError("未捕获到游戏画面，已停止悬赏操作")
        normalizer = self._normalize
        if normalizer is None and not self._custom_frame_source:
            normalizer = normalize_frame
        frame = normalizer(raw) if normalizer is not None else raw
        try:
            self._frame_geometry = geometry_of(frame)
        except Exception:
            self._frame_geometry = None
        return frame

    def _observe(self, frame: Any) -> Any:
        vision = self._ensure_vision()
        observer = getattr(vision, "observe", None)
        if not callable(observer):
            raise BountyObservationError("视觉对象未提供 observe(frame) 接口")
        return observer(frame)

    def _find_eyes(self, frame: Any) -> list[Point]:
        vision = self._ensure_vision()
        finder = getattr(vision, "find_eyes", None)
        if not callable(finder):
            raise BountyObservationError("视觉对象未提供 find_eyes(frame) 接口")
        raw = finder(frame)
        if raw is None:
            return []
        points = []
        for item in raw:
            point = _coerce_eye(item)
            if point is not None:
                points.append(point)
        return points

    # ------------------------------------------------------------------- inputs
    def _send_key(self, key: str, *, down_time: float, after_sleep: Optional[float] = None):
        sender = getattr(self.task, "send_key", None)
        if not callable(sender):
            raise BountyObservationError(f"任务不支持安全按键输入：{key}")
        payload = {"down_time": float(down_time), "after_sleep": 0.08 if after_sleep is None else float(after_sleep)}
        try:
            sender(key, **payload)
        except TypeError as error:
            # Some lightweight task adapters accept only the key name.  Fall
            # back only when the advertised signature really lacks the kwargs.
            try:
                signature = inspect.signature(sender)
                signature.bind(key, **payload)
            except (TypeError, ValueError):
                sender(key)
            else:
                raise error

    def _click_reference(self, x: float, y: float):
        rx, ry = map_reference_point(
            float(x), float(y), (1920, 1080), self._frame_geometry,
        )
        click_relative = getattr(self.task, "click_relative", None)
        if callable(click_relative):
            # Heavy dialogue/observation pages and the cursor-sync background
            # backend need a hover frame before the press; a bare click lands
            # before the control is ready and is swallowed on the first try.
            move_relative = getattr(self.task, "move_relative", None)
            if callable(move_relative):
                move_relative(rx, ry)
                self._sleep(CLICK_HOVER_SECONDS)
            click_relative(
                rx,
                ry,
                down_time=CLICK_DOWN_TIME,
                after_sleep=CLICK_SETTLE_SECONDS,
            )
            return
        click = getattr(self.task, "click", None)
        if callable(click):
            click(float(x), float(y))
            return
        raise BountyObservationError("任务未提供安全的点击接口")

    def _story_advance_key(self) -> str:
        from src import keybindings
        return keybindings.key_for("advance_story")

    def _interact_key(self) -> str:
        from src import keybindings
        return keybindings.key_for("interact")

    # --------------------------------------------------------- observation status
    @staticmethod
    def _page_value(obs: Any) -> str:
        page = getattr(obs, "page", None)
        value = getattr(page, "value", page)
        return str(value or "").strip().casefold()

    def _observation_ready(self, obs: Any) -> bool:
        if obs is None:
            return False
        if bool(getattr(obs, "end_observation", False)):
            return True
        if bool(getattr(obs, "has_new_clue", False)):
            return True
        if getattr(obs, "result", None) is not None:
            return True
        page = self._page_value(obs)
        if page in {"result", "clue"}:
            return True
        if bool(getattr(obs, "has_talk", False)):
            return False
        return page in _READY_PAGES

    # ---------------------------------------------------------------- dialogue
    def run_dialogue(self, *, max_seconds: float = TALK_TIMEOUT) -> ObservationResult:
        """Drive dialogue/choices with bounded time and safe, observable inputs."""
        started = self._now()
        budget = max(0.0, float(max_seconds))
        deadline = started + budget
        seen_dialogue = False
        hidden_since: Optional[float] = None
        unknown_streak = 0
        last_reopen: Optional[float] = None
        last_note = "尚未识别到对话界面"

        try:
            while True:
                if not self._poll_guard():
                    return self._result(ObservationOutcome.STOPPED, started, "任务已停止")
                now = self._now()
                if now >= deadline:
                    return self._result(
                        ObservationOutcome.TIMEOUT,
                        started,
                        f"超过最大对话时长 {budget:.1f} 秒：{last_note}",
                    )
                frame = self._frame()
                obs = self._observe(frame)
                if self._observation_ready(obs):
                    self._notify_dialogue_action("ready")
                    return self._result(ObservationOutcome.DONE, started, "已确认对话结束，进入可操作界面")

                view = self._ensure_dialogue_reader()(frame)
                if view is None:
                    view = DialogueView(note="dialogue_reader_returned_none")
                last_note = view.note or last_note
                if bool(getattr(view, "ready", False)):
                    self._notify_dialogue_action("ready")
                    return self._result(ObservationOutcome.DONE, started, "已确认对话结束，回到可操作界面")

                acted = False
                options = tuple(getattr(view, "options", ()) or ())
                confirm = _coerce_eye(getattr(view, "confirm", None))
                skip = _coerce_eye(getattr(view, "skip", None))
                advance = _coerce_eye(getattr(view, "advance", None))
                if confirm is not None:
                    self._click_reference(*confirm)
                    self._notify_dialogue_action("confirm")
                    last_note = "点击跳过确认"
                    acted = True
                elif options:
                    mode, preferred = story_choice_settings(self.task)
                    choice = choose_story_option(options, mode, preferred)
                    if choice is not None:
                        point = _option_point(choice)
                        self._click_reference(*point)
                        self._notify_dialogue_action("option")
                        last_note = f"选择对话选项：{_option_text(choice)}"
                        acted = True
                if not acted and skip is not None:
                    self._click_reference(*skip)
                    self._notify_dialogue_action("skip")
                    last_note = "点击跳过对话"
                    acted = True
                if not acted and advance is not None:
                    self._click_reference(*advance)
                    self._notify_dialogue_action("advance")
                    last_note = "点击推进对话"
                    acted = True
                if not acted and bool(getattr(view, "advance_key", False)):
                    self._send_key(
                        self._story_advance_key(),
                        down_time=ADVANCE_KEY_DOWN_TIME,
                    )
                    self._notify_dialogue_action("key")
                    last_note = "按键推进对话"
                    acted = True

                if acted:
                    seen_dialogue = True
                    hidden_since = None
                    unknown_streak = 0
                elif bool(getattr(view, "present", False)) or bool(getattr(view, "busy", False)):
                    # Recognized wait/transition (including the synopsis page):
                    # wait for controls; never send an unobserved blind input.
                    seen_dialogue = True
                    hidden_since = None
                    unknown_streak = 0
                elif bool(getattr(obs, "has_talk", False)):
                    seen_dialogue = True
                    hidden_since = None
                    unknown_streak = 0
                    now = self._now()
                    if last_reopen is None or now - last_reopen >= DIALOGUE_REOPEN_COOLDOWN:
                        # A skipped cutscene can return to the NPC prompt; resume
                        # the interaction through the configured dialogue key.
                        self._send_key(
                            self._interact_key(),
                            down_time=DIALOGUE_REOPEN_HOLD_SECONDS,
                        )
                        last_reopen = now
                    last_note = "对话被跳过但交互提示仍在，等待或重新进入对话"
                elif self._page_value(obs) in {"dialogue", "loading"}:
                    seen_dialogue = True
                    hidden_since = None
                    unknown_streak = 0
                    last_note = "对话界面加载中，等待控件"
                elif seen_dialogue:
                    hidden_since = self._now() if hidden_since is None else hidden_since
                    if self._now() - hidden_since >= DIALOGUE_EXIT_GRACE_SECONDS:
                        raise BountyObservationError(
                            f"对话交互已消失 {DIALOGUE_EXIT_GRACE_SECONDS:.0f} 秒，"
                            "但仍未确认到可操作画面"
                        )
                    last_note = "对话控件暂未出现，等待界面恢复"
                else:
                    unknown_streak += 1
                    if unknown_streak >= self._unknown_limit:
                        raise BountyObservationError(
                            f"连续 {unknown_streak} 次无法识别对话或可操作界面，已停止自动对话"
                        )
                    last_note = "无法识别对话界面"

                now = self._now()
                remaining = deadline - now
                if remaining <= 0.0:
                    continue
                self._sleep(min(TALK_POLL_SECONDS, remaining))
        except _TaskStopped:
            return self._result(ObservationOutcome.STOPPED, started, "任务已停止")
        except Exception as error:
            if is_task_cancel(error):
                return self._result(ObservationOutcome.STOPPED, started, "任务已停止")
            raise

    def skip_talk(self, max_seconds: float = TALK_TIMEOUT) -> ObservationResult:
        """Runner-facing alias for :meth:`run_dialogue`."""
        return self.run_dialogue(max_seconds=float(max_seconds))

    # ------------------------------------------------------------- observation
    def _advance_view(self, index: int, limit: int) -> bool:
        usable = min(len(VIEW_STEPS), max(0, int(limit)))
        if index >= usable:
            return False
        self._send_key(VIEW_STEPS[index], down_time=VIEW_KEY_HOLD_SECONDS)
        return True

    def _near_clicked(self, point: Point, clicked: Sequence[Point]) -> bool:
        x, y = point
        for old_x, old_y in clicked:
            if math.hypot(x - old_x, y - old_y) <= EYE_REPEAT_RADIUS:
                return True
        return False

    @staticmethod
    def _end_word(obs: Any, text: str = _END_TEXT) -> Optional[Any]:
        finder = getattr(obs, "find", None)
        if not callable(finder):
            return None
        try:
            word = finder(text)
        except Exception:
            return None
        if word is None:
            return None
        width = getattr(word, "width", None)
        height = getattr(word, "height", None)
        if width is None or height is None:
            return None
        try:
            if float(width) <= 0.0 or float(height) <= 0.0:
                return None
        except (TypeError, ValueError):
            return None
        return word

    def run_observation(
        self,
        *,
        max_clicks: int = CLUE_CLICK_LIMIT,
        max_view_steps: int = VIEW_STEP_LIMIT,
        max_seconds: float = OBSERVE_TIMEOUT,
        click_finish: bool = False,
    ) -> ObservationResult:
        """Click distinct detected eyes, bounded by clicks, view steps and time.

        By default this method never clicks the finish-observation control.  A
        full clue counter is only observed and awaited here; the caller decides
        how to finish after seeing ``end_observation`` or a full counter.
        """
        started = self._now()
        deadline = started + max(0.0, float(max_seconds))
        click_limit = max(0, int(max_clicks))
        clicked: list[Point] = []
        view_index = 0
        eye_clicks = 0
        stale_polls = 0
        unknown_streak = 0
        finish_started: Optional[float] = None
        finish_polls = 0
        finish_attempts = 0
        last_finish_click: Optional[float] = None
        last_note = "尚未识别到线索观察界面"

        try:
            while True:
                if not self._poll_guard():
                    return self._result(ObservationOutcome.STOPPED, started, "任务已停止")
                now = self._now()
                if now >= deadline:
                    return self._result(
                        ObservationOutcome.TIMEOUT,
                        started,
                        f"超过最大观察时长 {max(0.0, float(max_seconds)):.1f} 秒：{last_note}",
                    )
                frame = self._frame()
                obs = self._observe(frame)
                page = self._page_value(obs)
                if bool(getattr(obs, "end_observation", False)):
                    return self._result(ObservationOutcome.DONE, started, "已出现结束观察，线索观察完成")

                progress = getattr(obs, "clue_progress", None)
                on_clue = page == "clue" or progress is not None
                if not on_clue:
                    if page in _OBSERVE_TRANSIENT_PAGES:
                        unknown_streak += 1
                        if unknown_streak >= self._unknown_limit:
                            raise BountyObservationError(
                                f"连续 {unknown_streak} 次无法识别线索观察界面，已停止观察"
                            )
                        last_note = f"线索观察界面暂不可用（{page or 'unknown'}）"
                        self._wait_poll(CLUE_POLL_SECONDS, deadline)
                        continue
                    return self._result(
                        ObservationOutcome.CLUE_LIMIT,
                        started,
                        f"当前不在线索观察界面（{page or 'unknown'}），未确认结束观察",
                    )

                unknown_streak = 0
                progress_text = str(progress or "")
                if is_clue_progress_full(progress):
                    # The counter can become full just before the finish OCR is
                    # painted.  Wait briefly for the observation to report the
                    # end state.  By default do not send any finish input.
                    finish_polls += 1
                    now = self._now()
                    if finish_started is None:
                        finish_started = now
                    if click_finish:
                        word = self._end_word(obs)
                        can_click = (
                            word is not None
                            and finish_attempts < END_BUTTON_ATTEMPTS
                            and (last_finish_click is None or now - last_finish_click >= END_BUTTON_COOLDOWN)
                        )
                        if can_click:
                            center_x = getattr(word, "center_x", None)
                            center_y = getattr(word, "center_y", None)
                            if center_x is None:
                                center_x = float(word.x) + float(word.width) / 2.0
                            if center_y is None:
                                center_y = float(word.y) + float(word.height) / 2.0
                            self._click_reference(float(center_x), float(center_y))
                            finish_attempts += 1
                            last_finish_click = now
                            last_note = "线索进度已满，按结束观察文字框点击结束"
                        else:
                            last_note = "线索进度已满，等待结束观察出现"
                    else:
                        last_note = "线索进度已满，等待结束观察出现"
                    if finish_polls >= FULL_PROGRESS_POLL_LIMIT or (
                        now - finish_started >= FULL_PROGRESS_WAIT_SECONDS
                    ):
                        return self._result(
                            ObservationOutcome.CLUE_LIMIT,
                            started,
                            f"线索进度已满（{progress_text}），但未确认到结束观察",
                        )
                    self._wait_poll(
                        CLUE_POLL_SECONDS,
                        deadline,
                        cap=finish_started + FULL_PROGRESS_WAIT_SECONDS,
                    )
                    continue

                if eye_clicks >= click_limit:
                    return self._result(
                        ObservationOutcome.CLUE_LIMIT,
                        started,
                        f"已点击 {eye_clicks} 次眼睛线索，仍未确认结束观察",
                    )

                eyes = self._find_eyes(frame)

                unclicked: Optional[Point] = None
                for point in eyes:
                    if not self._near_clicked(point, clicked):
                        unclicked = point
                        break
                if unclicked is not None:
                    self._click_reference(*unclicked)
                    clicked.append(unclicked)
                    eye_clicks += 1
                    stale_polls = 0
                    last_note = f"点击眼睛线索（第 {eye_clicks} 次）"
                    self._wait_poll(CLUE_POLL_SECONDS, deadline)
                    continue

                if eyes:
                    # Only previously clicked eyes are visible: give the UI time
                    # to clear its feedback before turning the view.
                    stale_polls += 1
                    if stale_polls < EYE_FEEDBACK_POLLS:
                        last_note = "已点击的眼睛仍在画面中，等待反馈"
                        self._wait_poll(CLUE_POLL_SECONDS, deadline)
                        continue

                # No fresh eye: turn the view in the calibrated bounded order.
                if self._advance_view(view_index, max_view_steps):
                    view_index += 1
                    stale_polls = 0
                    last_note = f"未发现新眼睛，切换观察视角（第 {view_index} 步）"
                    self._wait_poll(CLUE_POLL_SECONDS, deadline)
                    continue
                return self._result(
                    ObservationOutcome.CLUE_LIMIT,
                    started,
                    f"未发现可点击的新眼睛，且观察视角已用尽（{view_index} 步）",
                )
        except _TaskStopped:
            return self._result(ObservationOutcome.STOPPED, started, "任务已停止")
        except Exception as error:
            if is_task_cancel(error):
                return self._result(ObservationOutcome.STOPPED, started, "任务已停止")
            raise

    def observe(
        self,
        name: Optional[str] = None,
        max_clicks: int = CLUE_CLICK_LIMIT,
        click_finish: bool = False,
        **kwargs: Any,
    ) -> ObservationResult:
        """Runner-facing alias for :meth:`run_observation`.

        ``name`` is accepted for call-site readability but is not used as
        recognition evidence; all decisions come from vision observations.
        ``click_finish`` defaults to False: a full counter is never clicked here
        unless the caller explicitly opts in.
        """
        _ = name
        return self.run_observation(max_clicks=max_clicks, click_finish=click_finish, **kwargs)

    # ------------------------------------------------------------------ result
    def _result(self, outcome: ObservationOutcome, started: float, reason: str) -> ObservationResult:
        elapsed = max(0.0, self._now() - started)
        return ObservationResult(outcome=outcome, elapsed=float(elapsed), reason=reason)


class _TaskStopped(Exception):
    """Internal marker so a stopped capture maps to STOPPED, not failure."""


__all__ = [
    "TALK_TIMEOUT",
    "CLUE_CLICK_LIMIT",
    "VIEW_STEP_LIMIT",
    "VIEW_STEPS",
    "OBSERVE_TIMEOUT",
    "UNKNOWN_FRAME_LIMIT",
    "STORY_CHOICE_MODE_KEY",
    "STORY_PREFERRED_OPTIONS_KEY",
    "CHOICE_FIRST",
    "CHOICE_LAST",
    "CHOICE_PREFER",
    "DEFAULT_STORY_CHOICE_MODE",
    "BountyObservationError",
    "ObservationOutcome",
    "ObservationResult",
    "StoryOption",
    "DialogueView",
    "BountyObservationDriver",
    "parse_story_choice_mode",
    "parse_preferred_options",
    "choose_story_option",
    "story_choice_settings",
    "is_clue_progress_full",
]
