"""Pure text and configuration rules for the manual bounty feature.

The helpers in this module never touch OCR engines, the game window, clicks or
wall-clock time.  Vision code turns frames into text; these rules only
interpret the text and the task configuration so the runner can decide what to
do next.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .model import ResultKind

STAGES = 6
WALK_ATTEMPTS = 2
TALK_TIMEOUT = 120.0
CLUE_CLICKS = 30
WAIT_CAP = 360
WAIT_MARGIN = 2

LIMIT_KEY = "Max Bounties"
WAIT_KEY = "Wait for Board Refresh"
SKIP_KEY = "Skip Bounties"
MAX_LIMIT = 99

_SECRET_MARKS = "?？"
_SKIP_SPLIT = re.compile(r"[,，;；、\r\n]+")

_SUCCESS_OUTCOMES = ("悬赏目标已达成", "悬赏目标已发现", "追踪结论已归纳")
_ACTION_PRIORITY = ("复苏", "前往", "查看其他悬赏")

# OCR occasionally returns a Traditional form of a Simplified UI label (for
# example 未发现悬賞目标).  Normalize the characters used by bounty screens
# before any text comparison so one stray variant cannot hide a button.
_OCR_SIMPLIFIED = str.maketrans({
    "懸": "悬", "賞": "赏", "緝": "缉", "錄": "录", "發": "发", "現": "现",
    "標": "标", "敵": "敌", "預": "预", "覽": "览", "蹤": "踪", "調": "调",
    "動": "动", "確": "确", "認": "认", "對": "对", "話": "话", "結": "结",
    "觀": "观", "萬": "万", "欄": "栏", "尋": "寻", "達": "达", "戰": "战",
    "鬥": "斗", "敗": "败", "復": "复", "蘇": "苏", "簡": "简", "擊": "击",
    "過": "过", "劇": "剧", "開": "开", "啟": "启", "關": "关", "閉": "闭",
    "點": "点", "擊": "击", "選": "选", "擇": "择", "查": "查", "線": "线",
    "索": "索", "進": "进", "度": "度", "獎": "奖", "勵": "励", "圖": "图",
    "鑑": "鉴", "別": "别", "異": "异", "常": "常", "確": "确", "認": "认",
})


def simplify_ocr(text: str) -> str:
    """Map Traditional OCR lookalikes used on bounty pages to Simplified."""
    return str(text).translate(_OCR_SIMPLIFIED)


@dataclass(frozen=True, init=False)
class BountyPlan:
    """Immutable snapshot of the user's bounty preferences.

    ``max_bounties`` is the maximum number of new bounties to take, with ``0``
    meaning unlimited.  ``wait_for_refill`` allows waiting for a board slot to
    refresh.  ``skip_words`` holds substrings that exclude a bounty from
    selection.

    The constructor also accepts the short aliases ``limit``, ``wait`` and
    ``skip`` as keywords, and those names stay readable as properties.  The
    positional order is the same for both spellings: count, wait flag, words.
    """

    max_bounties: int = 0
    wait_for_refill: bool = True
    skip_words: tuple[str, ...] = ()

    def __init__(
        self,
        max_bounties: int = 0,
        wait_for_refill: bool = True,
        skip_words: tuple[str, ...] = (),
        *,
        limit: int | None = None,
        wait: bool | None = None,
        skip: tuple[str, ...] | None = None,
    ) -> None:
        """Store the three settings, honouring the short alias keywords."""
        if limit is not None:
            max_bounties = limit
        if wait is not None:
            wait_for_refill = wait
        if skip is not None:
            skip_words = tuple(skip)
        object.__setattr__(self, "max_bounties", max_bounties)
        object.__setattr__(self, "wait_for_refill", wait_for_refill)
        object.__setattr__(self, "skip_words", tuple(skip_words))

    @property
    def limit(self) -> int:
        """Alias of :attr:`max_bounties`."""
        return self.max_bounties

    @property
    def wait(self) -> bool:
        """Alias of :attr:`wait_for_refill`."""
        return self.wait_for_refill

    @property
    def skip(self) -> tuple[str, ...]:
        """Alias of :attr:`skip_words`."""
        return self.skip_words


def parse_plan(config: Mapping[str, object]) -> BountyPlan:
    """Read bounty settings from a task configuration mapping.

    ``Max Bounties`` must be a real ``int`` in ``0..99``; anything else
    (including ``bool`` and out-of-range numbers) falls back to ``0``.
    ``Wait for Board Refresh`` must be a real ``bool``; anything else falls
    back to ``True``.  ``Skip Bounties`` must be a ``str``; a non-string is
    treated as empty.  Keywords are split on ASCII/CJK commas, semicolons,
    the enumeration comma and line breaks, then stripped, dropped when empty
    and de-duplicated in first-seen order.
    """
    raw_limit = config.get(LIMIT_KEY)
    limit = raw_limit if type(raw_limit) is int and 0 <= raw_limit <= MAX_LIMIT else 0

    raw_wait = config.get(WAIT_KEY)
    wait = raw_wait if type(raw_wait) is bool else True

    raw_skip = config.get(SKIP_KEY)
    skip: list[str] = []
    if isinstance(raw_skip, str):
        for piece in _SKIP_SPLIT.split(raw_skip):
            keyword = piece.strip()
            if keyword and keyword not in skip:
                skip.append(keyword)
    return BountyPlan(max_bounties=limit, wait_for_refill=wait, skip_words=tuple(skip))


def settings(config: Mapping[str, object]) -> BountyPlan:
    """Alias of :func:`parse_plan`; accepts an ordinary configuration dict."""
    return parse_plan(config)


def _words_of(plan_or_words: BountyPlan | Iterable[str]) -> tuple[str, ...]:
    if isinstance(plan_or_words, BountyPlan):
        return plan_or_words.skip_words
    if isinstance(plan_or_words, str):
        return (plan_or_words,)
    return tuple(plan_or_words)


def should_skip(plan_or_words: BountyPlan | Iterable[str], name: str) -> bool:
    """Return whether *name* contains any configured skip keyword.

    *plan_or_words* may be a :class:`BountyPlan` or the keyword words
    themselves.  Matching is case-sensitive substring containment.  An empty
    name is never skipped.
    """
    if not name:
        return False
    return any(keyword and keyword in name for keyword in _words_of(plan_or_words))


def wanted(plan_or_words: BountyPlan | Iterable[str], name: str) -> bool:
    """Return whether *name* is a real name that no skip keyword excludes."""
    return bool(name) and not should_skip(plan_or_words, name)


def compact(text: str) -> str:
    """Remove every whitespace character from *text*."""
    return "".join(text.split())


# --- Title assembly and classification ------------------------------------

_HAN_RANGES = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF))
_MIDDLE_DOTS = frozenset("·・•‧∙･")
_FULLWIDTH_ALNUM_RANGES = ((0xFF10, 0xFF19), (0xFF21, 0xFF3A), (0xFF41, 0xFF5A))


def _is_han(ch: str) -> bool:
    code = ord(ch)
    return any(low <= code <= high for low, high in _HAN_RANGES)


def _is_name_char(ch: str) -> bool:
    if _is_han(ch) or ch in _MIDDLE_DOTS or ch in _SECRET_MARKS:
        return True
    if ch.isascii() and ch.isalnum():
        return True
    code = ord(ch)
    return any(low <= code <= high for low, high in _FULLWIDTH_ALNUM_RANGES)


def _only_question_marks(text: str) -> bool:
    return bool(text) and all(ch in _SECRET_MARKS for ch in text)


def _merge_fragment(assembled: str, fragment: str) -> str:
    """Append *fragment* to *assembled*, removing duplicated overlap."""
    if not assembled:
        return fragment
    if _only_question_marks(assembled) and _only_question_marks(fragment):
        # Question marks are placeholders, one per hidden character; keep the
        # count instead of treating equal placeholders as duplicate OCR.
        if assembled == fragment and len(fragment) > 1:
            return assembled
        return assembled + fragment
    if fragment in assembled:
        # The whole fragment was already read (possibly as a mid-string part).
        return assembled
    if assembled in fragment:
        # A wider re-read covers everything assembled so far.
        return fragment
    for size in range(min(len(assembled), len(fragment)), 0, -1):
        if assembled.endswith(fragment[:size]):
            return assembled + fragment[size:]
    return assembled + fragment


def join_names(texts: Iterable[str], *, min_han: int = 2) -> str | None:
    """Join x-ordered OCR title fragments into one bounty title.

    The caller supplies the fragments already sorted by their x position;
    input order is preserved.  Fragments are compacted and only kept when
    every remaining character is a Han character, a middle dot, a question
    mark, or an ASCII/full-width letter or digit.  A shared boundary (the
    tail of the assembled text equals the head of the next fragment) is
    removed, a fragment already contained in the assembled text is dropped,
    and a wider re-read replaces the part it covers.  Question-mark-only
    placeholders keep their count.  The result is rejected when it contains
    fewer than *min_han* Han characters, unless it consists only of question
    marks.
    """
    assembled = ""
    for raw in texts:
        if not isinstance(raw, str):
            continue
        fragment = compact(raw)
        if not fragment or not all(_is_name_char(ch) for ch in fragment):
            continue
        assembled = _merge_fragment(assembled, fragment)
    if not assembled:
        return None
    if _only_question_marks(assembled):
        return assembled
    han_count = sum(1 for ch in assembled if _is_han(ch))
    if han_count < min_han:
        return None
    return assembled


_ELLIPSIS_RUN = re.compile(r"\.{2,}|。{2,}|．{2,}|…+|⋯+|·{3,}")


def normalize_title(text: str) -> str:
    """Return a comparison-friendly title.

    Whitespace is removed, half-width question marks become the full-width
    ``？``, and runs of dots, full stops, middle dots or ellipsis characters
    collapse to a single ``…``.  Everything else, including decorative
    quotes, is preserved verbatim.
    """
    result = compact(text).replace("?", "？")
    return _ELLIPSIS_RUN.sub("…", result)


def is_secret_name(title: str | None) -> bool:
    """Return whether *title* is non-empty and made only of question marks."""
    if title is None:
        return False
    return _only_question_marks(compact(title))


def is_progress_name(title: str | None) -> bool:
    """Return whether *title* carries an incomplete-display marker.

    A pure question-mark title counts.  Otherwise the normalized title must
    contain an ellipsis or two consecutive question marks.  A single trailing
    question mark on an otherwise real name (``银刃？``) is not treated as a
    progress marker.
    """
    if title is None:
        return False
    normalized = normalize_title(title)
    if not normalized:
        return False
    if _only_question_marks(normalized):
        return True
    return "…" in normalized or "？？" in normalized


# --- Countdown --------------------------------------------------------------

# Two digits per field, with ASCII/full-width colons.  Whitespace may surround
# the separators, sit between digits (OCR boxes), or stand in for a colon.
_TIMER_RE = re.compile(
    r"(?<!\d)(\d)\s*(\d)\s*(?:[:：]|\s)\s*(\d)\s*(\d)\s*(?:[:：]|\s)\s*(\d)\s*(\d)(?!\d)"
)


def parse_wait(text: str) -> int | None:
    """Parse an ``HH:MM:SS`` countdown into seconds.

    The text may use ASCII or full-width colons, and OCR whitespace is
    tolerated around and even between the digit pairs; a whitespace run may
    stand in for a colon.  Hours are two digits (0-99), minutes and seconds
    are two digits in 0-59.  The first valid timer in *text* wins; malformed
    values return ``None``.
    """
    for match in _TIMER_RE.finditer(text):
        hour = int(match.group(1) + match.group(2))
        minute = int(match.group(3) + match.group(4))
        second = int(match.group(5) + match.group(6))
        if minute <= 59 and second <= 59:
            return hour * 3600 + minute * 60 + second
    return None


def min_wait_seconds(texts: Iterable[str]) -> int | None:
    """Return the smallest countdown found in *texts*, or ``None``.

    Each text is tried on its own first, so several timers in the list do not
    bleed into one another.  When no single text holds a complete timer, the
    concatenation is tried once to cover OCR fragments split across boxes.
    """
    items = list(texts)
    seconds = [value for text in items if (value := parse_wait(text)) is not None]
    if seconds:
        return min(seconds)
    if len(items) > 1:
        return parse_wait("".join(items))
    return None


def wait_seconds_for(remaining: int | None) -> float | None:
    """Return the bounded wait for a board countdown.

    ``None`` stays ``None`` (nothing to wait for).  Otherwise the wait is the
    remaining seconds clamped to at least zero, plus ``WAIT_MARGIN``, capped at
    ``WAIT_CAP``.
    """
    if remaining is None:
        return None
    return float(min(max(remaining, 0) + WAIT_MARGIN, WAIT_CAP))


# --- Counter parsing --------------------------------------------------------

def _fold_digits(text: str) -> str:
    """Fold full-width digits, slashes and colons to ASCII and drop spaces."""
    return unicodedata.normalize("NFKC", compact(text))


def _validated_pair(current: int, total: int) -> tuple[int, int] | None:
    """Return ``(current, total)`` when the values form a valid count pair."""
    if total > 0 and 0 <= current <= total:
        return current, total
    return None


_ENEMY_COUNT_RE = re.compile(r"击败[^\d]{0,16}?(\d+)/(\d+)")


def parse_enemy_count(texts: Iterable[str]) -> tuple[int, int] | None:
    """Parse an objective line such as ``击败所有敌人：0/1``.

    All fragments are concatenated before matching so a line split across OCR
    boxes still parses.  Whitespace, full-width digits/slashes and a short
    noise run between ``击败`` and the counter are tolerated.  The result is
    ``(remaining, total)`` where ``remaining = total - current``; a
    non-positive total or a current value outside ``0..total`` yields
    ``None``.
    """
    folded = _fold_digits("".join(texts))
    for match in _ENEMY_COUNT_RE.finditer(folded):
        current = int(match.group(1))
        total = int(match.group(2))
        pair = _validated_pair(current, total)
        if pair is not None:
            return total - current, total
    return None


_CLUE_PAIR_RE = re.compile(r"(\d+)/(\d+)")


def parse_clue_progress(texts: Iterable[str]) -> tuple[int, int] | None:
    """Parse a clue counter such as ``线索 1/3``.

    Fragments are concatenated before matching.  The merged text must mention
    ``线索`` (whitespace ignored).  The first ``n/m`` pair whose values satisfy
    ``0 <= n <= m <= 9`` and ``m > 0`` is returned as ``(n, m)``; full-width
    digits and slashes are accepted.  Pairs outside that range, such as
    two-digit values, yield ``None``.
    """
    folded = _fold_digits("".join(texts))
    if "线索" not in folded:
        return None
    for match in _CLUE_PAIR_RE.finditer(folded):
        current = int(match.group(1))
        total = int(match.group(2))
        if 0 <= current <= total <= 9 and total > 0:
            return current, total
    return None


# --- Settlement result ------------------------------------------------------

def _merged_text(texts: Iterable[str]) -> str:
    """Concatenate fragments first, then drop all whitespace."""
    return compact("".join(texts))


def classify_result(texts: Iterable[str]) -> ResultKind | None:
    """Classify a settlement screen as success or failure.

    Failure requires both ``战斗失败`` and ``复苏``.  Success requires
    ``挑战成功`` together with one of ``悬赏目标已达成``, ``悬赏目标已发现`` or
    ``追踪结论已归纳``.  A lone keyword is never enough.  All fragments are
    concatenated before matching, so a sentence split across OCR boxes still
    matches.  When a noisy frame contains both complete signals, failure wins.
    """
    merged = _merged_text(texts)
    if "战斗失败" in merged and "复苏" in merged:
        return ResultKind.FAILURE
    if "挑战成功" in merged and any(mark in merged for mark in _SUCCESS_OUTCOMES):
        return ResultKind.SUCCESS
    return None


def has_challenge_success(texts: Iterable[str]) -> bool:
    """Return whether the merged text contains ``挑战成功``."""
    return "挑战成功" in _merged_text(texts)


def is_bounty_caught(texts: Iterable[str]) -> bool:
    """Return whether the merged text contains ``悬赏目标已达成``.

    Only the caught outcome counts; ``悬赏目标已发现`` and ``追踪结论已归纳`` do
    not.
    """
    return "悬赏目标已达成" in _merged_text(texts)


def result_action_name(texts: Iterable[str]) -> str | None:
    """Return the settlement action label found in the merged OCR text.

    Candidates are checked in priority order: ``复苏`` (failure), then
    ``前往``, then ``查看其他悬赏``.  Matching is substring containment after
    whitespace removal because OCR may attach prefixes or suffixes.  No
    candidate present yields ``None``.
    """
    merged = _merged_text(texts)
    for action in _ACTION_PRIORITY:
        if action in merged:
            return action
    return None


__all__ = [
    "STAGES",
    "WALK_ATTEMPTS",
    "TALK_TIMEOUT",
    "CLUE_CLICKS",
    "WAIT_CAP",
    "WAIT_MARGIN",
    "BountyPlan",
    "parse_plan",
    "settings",
    "should_skip",
    "wanted",
    "compact",
    "join_names",
    "normalize_title",
    "is_secret_name",
    "is_progress_name",
    "parse_wait",
    "min_wait_seconds",
    "wait_seconds_for",
    "parse_enemy_count",
    "parse_clue_progress",
    "classify_result",
    "has_challenge_success",
    "is_bounty_caught",
    "result_action_name",
]
