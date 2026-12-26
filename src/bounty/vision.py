"""Read bounty screens from one normalized 1920x1080 frame.

The reader only recognizes widgets, text and markers.  It never clicks, sends
keys or sleeps, so the same instance can be shared with the observation driver.
"""
from __future__ import annotations

from functools import lru_cache
from math import ceil, hypot
import re
from typing import Any, Callable, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from .model import (
    BoardSlot,
    BountyObservation,
    CombatState,
    Lead,
    OcrWord,
    Page,
    TargetPanel,
)
from .rules import (
    classify_result,
    is_progress_name,
    is_secret_name,
    join_names,
    min_wait_seconds,
    normalize_title,
    parse_enemy_count,
    simplify_ocr,
)

# Reference coordinate areas (1920x1080), left, top, right, bottom.
MENU_AREA = (275, 455, 1650, 625)
TITLE_AREA = (100, 40, 270, 90)
EMPTY_AREA = (850, 540, 1085, 600)
NAME_AREA = (780, 575, 1135, 645)
PANEL_AREA = (1350, 30, 1770, 90)
FIGHT_AREA = (1350, 200, 1560, 900)
BUTTON_AREA = (1440, 955, 1800, 1022)
PROMPT_AREA = (660, 495, 1260, 565)
CONFIRM_AREA = (1050, 610, 1220, 670)
ACCEPT_AREA = (980, 685, 1215, 745)
SLOT_AREAS = ((370, 625, 705, 725), (775, 625, 1115, 725), (1230, 625, 1565, 725))
TIMER_AREAS = ((370, 765, 705, 825), (775, 765, 1115, 825), (1230, 765, 1565, 825))
KEY_AREA = (985, 535, 1300, 590)
MOUSE_AREA = (1780, 750, 1880, 815)
OBJECTIVE_AREA = (40, 235, 420, 300)
RESULT_AREA = (760, 180, 1160, 340)
NEXT_AREA = (600, 955, 1330, 1020)
CLUE_AREA = (1400, 125, 1900, 210)
BODY_AREA = (270, 40, 1650, 1080)
BIG_TARGET = (966.0, 450.0)
CASE, BOARD = "悬赏缉录", "万事公契栏"
TRACK, LOCKED, ACCEPT = "追踪调查", "未发现悬赏目标", "接取悬赏令"
TRAVEL, GOTO, CONFIRM, TALK, FINISH = "快速移动", "前往", "确认", "对话", "结束观察"
RESULT_NAMES = ("悬赏目标已发现", "悬赏目标已达成", "追踪结论已归纳", "战斗失败")
EYE_THRESHOLD = 0.7


def _inside(word: OcrWord, area) -> bool:
    x0, y0, x1, y1 = area
    return x0 <= word.center_x <= x1 and y0 <= word.center_y <= y1


def _in_area(words: Sequence[OcrWord], area) -> List[OcrWord]:
    return [word for word in words if _inside(word, area)]


def _texts(words: Iterable[OcrWord]) -> List[str]:
    return [word.text for word in words]


def _merged(words: Iterable[OcrWord]) -> str:
    return "".join(word.compact for word in words)


def _find(words: Sequence[OcrWord], token: str, area=None, *, contains=True):
    token = normalize_title(token)
    for word in words:
        if area is not None and not _inside(word, area):
            continue
        value = normalize_title(word.text) if contains else word.compact
        if (token in value) if contains else (token == value):
            return word
    return None


def _box_text(box: Any) -> str:
    for name in ("name", "text", "words"):
        value = getattr(box, name, None)
        if isinstance(value, str) and value.strip():
            return value
    if isinstance(box, dict):
        for name in ("name", "text"):
            value = box.get(name)
            if isinstance(value, str) and value.strip():
                return value
    return ""


def _box_number(box: Any, name: str, default: float = 0.0) -> float:
    value = box.get(name) if isinstance(box, dict) else getattr(box, name, default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_word(box: Any, offset_x: float = 0.0, offset_y: float = 0.0, scale: float = 1.0):
    text = _box_text(box)
    if not text:
        return None
    text = simplify_ocr(text)
    left = _box_number(box, "x") / scale + offset_x
    top = _box_number(box, "y") / scale + offset_y
    width = _box_number(box, "width") / scale
    height = _box_number(box, "height") / scale
    confidence = _box_number(box, "score", _box_number(box, "confidence", 1.0))
    return OcrWord(text, left, top, width, height, confidence)


@lru_cache(maxsize=1)
def _eye_pattern():
    import cv2

    lid = (62, 0), (49, 6), (29, 22), (17, 29), (7, 32)
    white = (46, 0), (33, 6), (16, 23), (5, 28)
    pupil = (21.5, 0), (0, 7)
    fine, half = 8, (ceil(62 / 2) + 3, ceil(32 / 2) + 3)
    size = 2 * half[1] + 1, 2 * half[0] + 1
    big = np.zeros((size[0] * fine, size[1] * fine), np.float32)
    for quarter, value in ((lid, 1), (white, 0), (pupil, 1)):
        ring = [(x, y) for x, y in quarter]
        ring += [(-x, y) for x, y in reversed(quarter)]
        ring = np.array(ring + [(-x, -y) for x, y in ring]) / 2 + half + 0.5
        cv2.fillPoly(big, [np.round((ring * fine - 0.5) * 16).astype(np.int32)], value, shift=4)
    image = cv2.GaussianBlur(big.reshape(size[0], fine, size[1], fine).mean((1, 3)), (0, 0), 0.5)
    mask = cv2.dilate((image > 0.3).astype(np.uint8), np.ones((5, 5), np.uint8)).astype("float32")
    return image, mask


class BountyVision:
    """OCR + geometry reader.  ``ocr`` is either a callable taking a frame or a
    task exposing ``ocr(frame=..., threshold=..., log=False, screenshot=False)``.
    """

    def __init__(self, task: Any = None, ocr: Optional[Callable[[Any], Iterable[Any]]] = None):
        self.task = task
        self._ocr = ocr

    def _read_words(self, frame: np.ndarray, threshold: float = 0.8) -> List[OcrWord]:
        if frame is None or getattr(frame, "size", 0) == 0:
            return []
        rgb = frame[:, :, :3] if getattr(frame, "ndim", 0) == 3 else frame
        boxes = None
        if self._ocr is not None:
            boxes = self._ocr(rgb, threshold=threshold)
        elif self.task is not None:
            from src.compat.ok_script.onnx_ocr import read_onnx_ocr_boxes

            boxes = read_onnx_ocr_boxes(self.task, rgb, threshold=threshold)
            if boxes is None:
                boxes = self.task.ocr(frame=rgb, threshold=threshold, log=False, screenshot=False)
        elif self._ocr is None and self.task is None:
            return []
        words = []
        for box in boxes or ():
            word = _to_word(box)
            if word is not None:
                words.append(word)
        return words

    def observe(self, frame: Any) -> BountyObservation:
        if not isinstance(frame, np.ndarray):
            frame = np.asarray(frame)
        words = tuple(self._read_words(frame))
        texts = _texts(words)
        merged = _merged(words)
        title_words = _in_area(words, TITLE_AREA)
        title = _merged(title_words)
        page = Page.UNKNOWN
        panel = self._panel(words, title)
        slots = self._slots(words, title)

        enemy = parse_enemy_count([merged])
        combat = None
        has_combat_words = bool(re.search(r"击败[^\n]{0,12}\d+\s*/\s*\d+", merged)) or (
            "击败所有敌人" in merged and ("化解" in merged or "闪避" in merged)
        )
        if has_combat_words or _find(words, "简化模式") is not None:
            combat = CombatState(True, enemy[0] if enemy else None, enemy[1] if enemy else None)

        result = None
        if self._outcome_word(words) is not None:
            result = classify_result(texts)

        has_finish = _find(words, FINISH) is not None
        clue_words = _in_area(words, CLUE_AREA)
        clue_merged = _merged(clue_words) or merged
        clue_progress = None
        match = re.search(r"(?<!\d)(\d{1,2})\s*[/／]\s*(\d{1,2})(?!\d)", clue_merged)
        if ("线索" in clue_merged or "线索" in merged) and match:
            clue_progress = match.group(0).replace("／", "/")
        is_clue = has_finish or ("点击收集线索" in merged) or (
            clue_progress is not None and "线索" in clue_merged
        )

        panel_track = _find(words, TRACK, BUTTON_AREA) is not None
        panel_locked = _find(words, LOCKED, BUTTON_AREA) is not None
        fast_travel = _find(words, TRAVEL) is not None
        confirm_word = _find(words, CONFIRM, CONFIRM_AREA)
        has_question = "追踪目标" in merged and fast_travel
        accept_word = _find(words, ACCEPT, ACCEPT_AREA)
        vacant_word = _find(words, "前往" + BOARD, EMPTY_AREA)
        menu_entry = _find(words, CASE, MENU_AREA)
        has_board_prompt = _find(words, BOARD, KEY_AREA) is not None
        has_talk = _find(words, TALK, PROMPT_AREA) is not None
        has_challenge = _find(words, "宣战", MOUSE_AREA) is not None

        if combat is not None:
            page = Page.COMBAT
        elif result is not None:
            page = Page.RESULT
        elif self._looks_like_menu(words):
            page = Page.MENU
        elif is_clue:
            page = Page.CLUE
        elif confirm_word is not None and has_question:
            page = Page.CONFIRM
        elif "跳过剧情" in merged or "剧情梗概" in merged:
            page = Page.DIALOGUE
        elif "悬赏缉录" in title and panel is not None:
            page = Page.PANEL
        elif "悬赏缉录" in title:
            page = Page.CASE
        elif BOARD in title:
            page = Page.BOARD
        elif panel_track or panel_locked:
            page = Page.MAP if fast_travel else Page.PANEL
        elif fast_travel or _find(words, GOTO, BUTTON_AREA) is not None:
            page = Page.MAP
        elif accept_word is not None or "接取悬赏令" in merged:
            page = Page.DETAIL
        elif menu_entry is not None:
            page = Page.MENU_ENTRY
        elif self._looks_like_world(words, has_board_prompt, has_talk, has_challenge):
            page = Page.WORLD
        elif "加载中" in merged or "正在加载" in merged:
            page = Page.LOADING

        target_name = None
        target_words = _in_area(words, NAME_AREA)
        if page in (Page.CASE, Page.PANEL):
            raw = join_names(_texts(target_words)) or _merged(target_words) or None
            if raw and not is_secret_name(raw) and not is_progress_name(raw):
                target_name = normalize_title(raw)
        if page == Page.BOARD and not slots:
            slots = self._slots(words, title)
        leads = self._leads(frame, words) if page in (Page.CASE, Page.PANEL) else ()

        waits = [slot.wait_seconds for slot in slots if slot.wait_seconds is not None]
        return BountyObservation(
            page=page,
            words=words,
            slots=slots,
            target_name=target_name,
            panel=panel,
            leads=leads,
            result=result,
            combat=combat,
            has_challenge=has_challenge,
            has_board_prompt=has_board_prompt,
            has_talk=has_talk,
            has_new_clue=is_clue and bool(clue_progress),
            end_observation=has_finish,
            clue_progress=clue_progress,
            countdown_seconds=min(waits) if waits else None,
        )

    # -------------------------------------------------------------- pieces
    @staticmethod
    def _looks_like_world(words, board_prompt=False, talk=False, challenge=False) -> bool:
        merged = _merged(words)
        if board_prompt or talk or challenge:
            return True
        return any(token in merged for token in ("召唤马匹", "功能轮盘", "缓行", "跳跃", "观察", "追踪"))

    @staticmethod
    def _looks_like_menu(words) -> bool:
        merged = _merged(words)
        return ("待办事项" in merged or "万事公契" in merged and "侦探行令" in merged or
                ("角色" in merged and "商城" in merged and "地图" in merged))

    @staticmethod
    def _outcome_word(words):
        area = _in_area(words, RESULT_AREA)
        if not area:
            return None
        texts = [w.compact for w in area]
        merged = "".join(texts)
        for name in RESULT_NAMES:
            if name not in merged:
                continue
            if name != "战斗失败" and "挑战成功" not in merged:
                continue
            action = "查看其他悬赏" if name == "悬赏目标已达成" else ("复苏" if name == "战斗失败" else GOTO)
            if _find(words, action, NEXT_AREA) is not None:
                return name
        return None

    def _panel(self, words: Sequence[OcrWord], title: str) -> Optional[TargetPanel]:
        track = _find(words, TRACK, BUTTON_AREA)
        locked = _find(words, LOCKED, BUTTON_AREA)
        button = track or locked
        if button is None:
            return None
        names = join_names(_texts(_in_area(words, PANEL_AREA))) or _merged(_in_area(words, PANEL_AREA))
        name = normalize_title(names) if names else None
        if not name:
            return None
        fight = _find(words, "敌人预览", FIGHT_AREA) is not None
        return TargetPanel(
            title=name,
            ready=track is not None,
            locked=locked is not None and track is None,
            action_text=TRACK if track is not None else LOCKED,
            fight=fight,
        )

    def _slots(self, words: Sequence[OcrWord], title: str) -> Tuple[BoardSlot, ...]:
        if BOARD not in title:
            return ()
        found = []
        for index, (area, timer_area) in enumerate(zip(SLOT_AREAS, TIMER_AREAS)):
            timer_text = _merged(_in_area(words, timer_area))
            wait = min_wait_seconds([timer_text]) if timer_text else None
            name_parts = _texts(_in_area(words, area))
            raw = join_names(name_parts) or "".join("".join(t.split()) for t in name_parts) or None
            name = normalize_title(raw) if raw else None
            if name and (is_secret_name(name) or is_progress_name(name)):
                name = None
            vacant = wait is not None or not bool(name)
            if vacant:
                name = None
            found.append(BoardSlot(index=index, name=name, vacant=vacant, wait_seconds=wait))
        return tuple(found)

    def _leads(self, frame: np.ndarray, words: Sequence[OcrWord]) -> Tuple[Lead, ...]:
        try:
            import cv2

            x0, y0, x1, y1 = 300, 480, 1620, 980
            gray = cv2.GaussianBlur(
                cv2.cvtColor(frame[y0:y1, x0:x1, :3], cv2.COLOR_BGR2GRAY), (5, 5), 0
            )
            circles = cv2.HoughCircles(
                gray, cv2.HOUGH_GRADIENT, 1.5, 90, param1=140, param2=48, minRadius=70, maxRadius=92
            )
            points = [(round(float(x)) + x0, round(float(y)) + y0) for x, y, _ in
                      (circles[0] if circles is not None else ())]
            points = sorted(p for p in points
                            if 330 < hypot(p[0] - BIG_TARGET[0], p[1] - BIG_TARGET[1]) < 470)
        except Exception:
            return ()
        leads = []
        for index, (x, y) in enumerate(points):
            area = (x - 110, y - 45, x + 110, y + 45)
            label = _merged(_in_area(words, area))
            complete = bool(re.search(r"omplet|已完成", label))
            leads.append(Lead(index=index, center_x=float(x), center_y=float(y), big=False, completed=complete))
        return tuple(sorted(leads, key=lambda lead: lead.completed))

    def find_eyes(self, frame: Any) -> List[Tuple[int, int]]:
        """Locate uncollected eye icons from left to right in a 1920x1080 frame."""
        try:
            import cv2

            if frame is None or getattr(frame, "size", 0) == 0:
                return []
            rgb = frame[:, :, :3] if getattr(frame, "ndim", 0) == 3 else frame
            image, mask = _eye_pattern()
            high, wide = image.shape
            x0, y0, x1, y1 = BODY_AREA
            part = rgb[y0:y1, x0:x1, :3].min(axis=2).astype("float32")
            score = np.nan_to_num(
                cv2.matchTemplate(part, image, cv2.TM_CCOEFF_NORMED, mask=mask),
                posinf=0.0, neginf=0.0,
            )
            found = []
            while True:
                _, best, _, (x, y) = cv2.minMaxLoc(score)
                if best < EYE_THRESHOLD:
                    return sorted(found)
                found.append((x0 + x + wide // 2, y0 + y + high // 2))
                score[max(0, y - high // 2):y + high // 2 + 1,
                      max(0, x - wide // 2):x + wide // 2 + 1] = 0
        except Exception:
            return []


__all__ = ["BountyVision"]
