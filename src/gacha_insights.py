"""抽卡分析的纯数据与展示投影（离线、无 Qt / IO / 全局状态）。

输入是 ``gacha_analysis.normalise_records`` 产生的规范化记录：北京时间
``time``、稀有度 ``rarity``、``is_up`` 布尔值以及同秒顺序 ``seen_order``。
本模块只读复用既有卡池定义与统计状态机，不修改记录，也不读取账号数据。

视图所需的统计口径：

* 池内抽卡 metadata 始终由**完整池历史**建立（新 -> 旧），再按日期过滤；
  ``interval`` / ``featured_interval`` 不因日期截断重新计算。
* Silver 的 UP 池用“平均 UP”评级与折叠指标；非 UP 池展示五星/四星，
  不伪造 UP 概率、不歪率。
* 数值舍入与 JS ``Number.prototype.toFixed`` 对齐；展示函数集中在本模块。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import math
import re
from typing import Any, Iterable, Mapping

from . import gacha_analysis as ga


CRYSTALS_PER_PULL = 160
RANGE_ERROR_TEXT = "结束日期须晚于或等于开始日期。"
RANGE_FORMAT_ERROR_TEXT = "日期格式无效。"

SILVER_CARD_ORDER = ("限时剧目", "限时独白", "固定剧目", "固定独白", "首演剧目")
RANK_COLORS = ("#f3c981", "#c8b7ff", "#80adff", "#a9d68b")
CHART_PALETTE = ("#c8abd8", "#92c5bb", "#e0bf92", "#9cadcf", "#d6a0b3", "#adbf91", "#d6a78f", "#b3a8c6")
LUCK_COLORS = {"normal": "#ffd46e", "early": "#65e2bc", "late": "#fc91ae"}
RHYTHM_COLORS = {"early": "#71dfc3", "normal": "#f6d385", "late": "#f595b1"}
DROP_BUCKET_EMPTY_TEXT = "再抽到一次同稀有度，就能统计本区间的出货间隔。"


_POOLS = {
    "限时剧目": {"id": "2001", "hard": 100, "has_up": True,
                 "aliases": ("限时剧目", "限時劇目")},
    "限时独白": {"id": "3001", "hard": 80, "has_up": True,
                 "aliases": ("限时独白", "限時獨白", "限時独白")},
    "固定剧目": {"id": "1001", "hard": 80, "has_up": False,
                 "aliases": ("固定剧目", "固定劇目")},
    "固定独白": {"id": "1002", "hard": 80, "has_up": False,
                 "aliases": ("固定独白", "固定獨白")},
    "首演剧目": {"id": "4001", "hard": 50, "has_up": False,
                 "aliases": ("首演剧目", "首演劇目")},
}
_POOL_BY_ID = {value["id"]: name for name, value in _POOLS.items()}
_POOL_BY_ALIAS = {alias: name for name, value in _POOLS.items() for alias in value["aliases"]}
SILVER_POOL_IDS = {name: value["id"] for name, value in _POOLS.items()}
SILVER_HARD_PITY = {name: value["hard"] for name, value in _POOLS.items()}
SILVER_HAS_UP = {name: value["has_up"] for name, value in _POOLS.items()}


def canonical_pool_name(value: Any) -> str | None:
    """把白银卡池 ID、简体/繁体名称归一到卡片名称；未知值返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return _POOL_BY_ID.get(text) or _POOL_BY_ALIAS.get(text)


def has_up(value: Any) -> bool:
    """该 Silver 卡池是否有 UP 保底（未知池为 False）。"""
    name = canonical_pool_name(value)
    return bool(_POOLS[name]["has_up"]) if name else False


def hard_pity(value: Any) -> int | None:
    """已知 Silver 卡池的硬保底；未知池返回 None。"""
    name = canonical_pool_name(value)
    return int(_POOLS[name]["hard"]) if name else None


# ---------------------------------------------------------------------------
# 数值格式化：JavaScript toFixed 的 IEEE-754 精确十进制语义

def js_to_fixed(value: float | int, digits: int = 2) -> str:
    """返回与 JavaScript ``Number(value).toFixed(digits)`` 一致的字符串。

    不能用 ``Decimal(repr(value))``（会把 1.005 当成精确十进制）或 Python
    ``format``（银行家舍入）。这里对 IEEE 双精度的精确值做 half-up 舍入；
    Node v26 已核对的边界见 ``TestGachaInsights`` 的黄金用例。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("value must be a real number")
    if not isinstance(digits, int) or isinstance(digits, bool) or digits < 0 or digits > 20:
        raise ValueError("digits must be an integer from 0 to 20")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("value must be finite")
    if number == 0:
        number = 0.0  # 与 JS 一样不保留 -0 的负号
    quantum = Decimal(1).scaleb(-digits)
    rounded = Decimal.from_float(number).quantize(quantum, rounding=ROUND_HALF_UP)
    return format(rounded, "f")


def js_round(value: float | int, digits: int = 2) -> float:
    """``Number(value.toFixed(digits))`` 的数值形式。"""
    return float(js_to_fixed(value, digits))


def format_fixed(value: Any, digits: int = 2) -> str:
    """展示用定点格式；缺失值或非有限数显示为 em dash。"""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    if not math.isfinite(float(value)):
        return "—"
    return js_to_fixed(value, digits)


def format_average(value: Any) -> str:
    """平均抽数：两位小数，缺失时显示 ``—``。"""
    return format_fixed(value, 2)


def format_count(value: Any) -> str:
    """千分位整数计数。"""
    if value is None or isinstance(value, bool):
        return "—"
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError, OverflowError):
        return "—"


def format_percent(value: Any) -> str:
    """概率百分比：1 -> 100%，>= 0.9995 -> ≈100%，其余一位小数。"""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    number = float(value)
    if not math.isfinite(number):
        return "—"
    if number == 1:
        return "100%"
    if number >= 0.9995:
        return "≈100%"
    return js_to_fixed(number * 100, 1) + "%"


def format_interval_range(intervals: Iterable[int]) -> str:
    """完整出货间隔的最小/最大文本；少于两个有效间隔时是 ``—``。"""
    values = sorted(int(value) for value in (intervals or []) if value is not None)
    if len(values) < 2:
        return "—"
    return f"{values[0]} / {values[-1]} 抽"


# ---------------------------------------------------------------------------
# 时间范围（Asia/Shanghai）与无效输入保留上次有效值

def today_shanghai(now: datetime | date | str | None = None) -> date:
    """返回北京时间日历日；无时区的 datetime 视为北京时间。"""
    if now is None:
        return datetime.now(ga.CST).date()
    if isinstance(now, datetime):
        value = now if now.tzinfo is not None else now.replace(tzinfo=ga.CST)
        return value.astimezone(ga.CST).date()
    if isinstance(now, date):
        return now
    if isinstance(now, str):
        text = now.strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return date.fromisoformat(text)
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=ga.CST)
        return value.astimezone(ga.CST).date()
    raise TypeError("today/now must be a date, datetime, ISO string or None")


@dataclass(frozen=True)
class DateRange:
    """闭区间日期边界，``YYYY-MM-DD``；None 表示该侧开放。"""

    start: str | None = None
    end: str | None = None
    valid: bool = True

    def __iter__(self):
        """允许 ``start, end, valid = date_range(...)`` 的轻量解包。"""
        yield self.start
        yield self.end
        yield self.valid


@dataclass(frozen=True)
class RangeState:
    """时间筛选控件状态；无效输入只更新输入框，active 保留上次有效区间。"""

    active: DateRange = field(default_factory=DateRange)
    preset: str = "all"
    start: str | None = None
    end: str | None = None
    error: str | None = None


def _clean_bound(value: Any) -> tuple[str | None, bool]:
    if value is None:
        return None, True
    if isinstance(value, datetime):
        return value.date().isoformat(), True
    if isinstance(value, date):
        return value.isoformat(), True
    if not isinstance(value, str):
        return None, False
    text = value.strip()
    if not text:
        return None, True
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text, False
    try:
        return date.fromisoformat(text).isoformat(), True
    except ValueError:
        return text, False


def date_range(preset: Any = "all", start: Any = None, end: Any = None, today: Any = None) -> DateRange:
    """按预设计算闭区间。

    ``all`` 无界；``30`` / ``90`` / ``180`` 为含今天在内的最近 N 个日历日；
    ``custom`` 允许单边为空，起止都填时必须 start <= end。未知预设、非法日期
    或倒置区间返回 ``valid=False``（不抛异常）。
    """
    key = "all" if preset is None or preset == "" else str(preset).strip().lower()
    if key == "all":
        return DateRange(None, None, True)
    if key in {"30", "90", "180"}:
        try:
            current = today_shanghai(today)
        except (TypeError, ValueError):
            return DateRange(None, None, False)
        days = int(key)
        return DateRange((current - timedelta(days=days - 1)).isoformat(), current.isoformat(), True)
    if key == "custom":
        cleaned_start, start_ok = _clean_bound(start)
        cleaned_end, end_ok = _clean_bound(end)
        valid = start_ok and end_ok and (cleaned_start is None or cleaned_end is None or cleaned_start <= cleaned_end)
        return DateRange(cleaned_start, cleaned_end, valid)
    return DateRange(None, None, False)


def apply_range(previous: RangeState | DateRange | None, preset: Any, start: Any = None,
                end: Any = None, today: Any = None) -> RangeState:
    """应用控件变更；无效时 active 保持上次有效区间并带 error 文案。"""
    if isinstance(previous, RangeState):
        last_valid = previous.active if previous.active.valid else DateRange()
    elif isinstance(previous, DateRange) and previous.valid:
        last_valid = previous
    else:
        last_valid = DateRange()
    key = "all" if preset is None or preset == "" else str(preset).strip().lower()
    candidate = date_range(key, start, end, today)
    if candidate.valid:
        return RangeState(candidate, key, candidate.start, candidate.end, None)
    ordered_dates = False
    if key == "custom":
        cleaned_start, start_ok = _clean_bound(start)
        cleaned_end, end_ok = _clean_bound(end)
        ordered_dates = start_ok and end_ok and cleaned_start is not None and cleaned_end is not None and cleaned_start > cleaned_end
    error = RANGE_ERROR_TEXT if ordered_dates else RANGE_FORMAT_ERROR_TEXT
    return RangeState(last_valid, key, candidate.start, candidate.end, error)


def parse_range_preference(raw: Mapping[str, Any] | None, fallback: RangeState | None = None,
                           today: Any = None) -> RangeState:
    """从持久化的普通映射恢复筛选；坏值回退到 fallback 的有效区间。"""
    base = fallback or RangeState()
    if not isinstance(raw, Mapping):
        return base
    preset = raw.get("preset", raw.get("range", "all"))
    start = raw.get("start", raw.get("customStart"))
    end = raw.get("end", raw.get("customEnd"))
    result = apply_range(base, preset, start, end, today)
    return result if result.active.valid else base


def _resolve_bounds(start: Any, end: Any) -> tuple[str | None, str | None]:
    if isinstance(start, DateRange):
        return start.start, start.end
    return _clean_bound(start)[0], _clean_bound(end)[0]


# ---------------------------------------------------------------------------
# 规范化记录、逐抽 metadata 与区间重算

def record_order_key(record: Mapping[str, Any]) -> tuple[str, int]:
    """规范记录的升序键：北京时间秒，然后同秒 seen_order。"""
    if not isinstance(record, Mapping):
        return "", 0
    try:
        seen = int(record.get("seen_order") or 0)
    except (TypeError, ValueError):
        seen = 0
    return str(record.get("time") or ""), seen


def to_chronological(records: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """返回按 (time, seen_order) 升序的记录列表，不修改输入。"""
    return sorted((item for item in (records or []) if isinstance(item, Mapping) and item), key=record_order_key)


def _record_time_text(record: Mapping[str, Any]) -> str:
    raw = record.get("timestamp")
    if raw is None or raw == "":
        raw = record.get("time", "")
    return "" if raw is None else str(raw)


def record_day(record: Mapping[str, Any] | None) -> str | None:
    """从 timestamp（优先）或 time 取前 10 位 ``YYYY-MM-DD``；坏值返回 None。"""
    if not isinstance(record, Mapping):
        return None
    text = _record_time_text(record)
    return text[:10] if re.match(r"^\d{4}-\d{2}-\d{2}(?:$|[ T])", text) else None


def _mapping_items(records: Any) -> list[Mapping[str, Any]]:
    if records is None or isinstance(records, (str, bytes, Mapping)):
        return []
    try:
        return [item for item in records if isinstance(item, Mapping) and item]
    except TypeError:
        return []


def _in_bounds(day: str | None, start: str | None, end: str | None) -> bool:
    if start is None and end is None:
        return True
    if day is None:
        return False
    return (start is None or day >= start) and (end is None or day <= end)


def filter_records(records: Iterable[Mapping[str, Any]], start: Any = None, end: Any = None) -> list[Mapping[str, Any]]:
    """按闭区间过滤记录；无边界时全部保留，有边界时缺失/非法日期被排除。"""
    start, end = _resolve_bounds(start, end)
    return [record for record in _mapping_items(records) if _in_bounds(record_day(record), start, end)]


def _raw_is_up(record: Mapping[str, Any]) -> bool | None:
    raw: Any = None
    found = False
    for key in ("is_up", "isUp", "up"):
        if key in record and record[key] is not None:
            raw = record[key]
            found = True
            break
    if not found:
        return None
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return raw == 1
    return str(raw).strip().lower() in {"1", "true"}


def record_is_up(record: Mapping[str, Any]) -> bool:
    """记录是否标记为 UP；缺失按 False（与规范化记录一致）。"""
    return bool(_raw_is_up(record)) if isinstance(record, Mapping) else False


def record_rank(record: Mapping[str, Any]) -> int:
    """读取 normalized ``rarity`` 或官方 quality_level/level，缺省按三星。"""
    if not isinstance(record, Mapping):
        return 3
    for key in ("quality_level", "rarity"):
        raw = record.get(key)
        if raw is None or raw == "" or isinstance(raw, bool):
            continue
        try:
            number = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and number == int(number):
            return int(number)
    raw_level = record.get("level")
    try:
        level = int(raw_level) if raw_level is not None and not isinstance(raw_level, bool) else -1
    except (TypeError, ValueError):
        level = -1
    if level == 0:
        return 3
    if level in (1, 2):
        return 4
    if level in (3, 4):
        return 5
    return 3


@dataclass(frozen=True, eq=False)
class Draw:
    """一次抽卡的展示 metadata。

    ``index`` 是完整池历史里的新 -> 旧下标（0 最新）；``interval`` 是距更早
    同稀有度出货的完整间隔，首次为 None；``featured_interval`` 是距更早
    UP 的间隔（仅 is_standard=False 的 UP 抽有）；``is_standard`` 对 Silver
    最高稀有度为 False（UP）或 None（非 UP）。eq=False 保留对象身份以便作键。
    """

    record: Mapping[str, Any]
    index: int | None
    day: str | None
    rank: int
    interval: int | None = None
    is_standard: bool | None = None
    is_chance: bool = False
    featured_interval: int | None = None

    @property
    def name(self) -> str:
        return str(self.record.get("name") or "未知物品")

    @property
    def is_up(self) -> bool:
        return record_is_up(self.record)

    @property
    def time(self) -> str:
        return _record_time_text(self.record)


def prepare_pool_draws(records: Iterable[Mapping[str, Any]], top_rank: int = 5) -> list[Draw]:
    """单池完整历史 -> 新到旧 Draw，并从旧到新计算 interval/UP 间隔。

    输入应为规范化后按时间升序的记录；同秒以较大 ``seen_order`` 更新。
    非映射或空映射条目被忽略；不修改输入。UP 标记缺省为 False。
    """
    entries: list[tuple[str, int, int, Mapping[str, Any]]] = []
    for order, record in enumerate(_mapping_items(records)):
        try:
            seen = int(record.get("seen_order")) if record.get("seen_order") is not None else order
        except (TypeError, ValueError):
            seen = order
        entries.append((_record_time_text(record), seen, order, record))
    entries.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    draws = [Draw(record, index, record_day(record), record_rank(record)) for index, (_, _, _, record) in enumerate(entries)]
    older_by_rank: dict[int, Draw] = {}
    previous_featured: Draw | None = None
    for index in range(len(draws) - 1, -1, -1):
        draw = draws[index]
        older = older_by_rank.get(draw.rank)
        interval = older.index - draw.index if older is not None else None
        is_standard: bool | None = None
        is_chance = False
        featured_interval: int | None = None
        if draw.rank == top_rank:
            is_standard = False if record_is_up(draw.record) else None
            is_chance = bool(older is not None and older.is_standard is False and isinstance(is_standard, bool))
            if is_standard is False:
                featured_interval = previous_featured.index - draw.index if previous_featured is not None else None
        final = Draw(draw.record, draw.index, draw.day, draw.rank, interval, is_standard, is_chance, featured_interval)
        draws[index] = final
        older_by_rank[final.rank] = final
        if final.rank == top_rank and final.is_standard is False:
            previous_featured = final
    return draws


def filter_draws(draws: Iterable[Draw], start: Any = None, end: Any = None) -> list[Draw]:
    """按闭区间保留 Draw，顺序、index 与完整历史间隔均不变。"""
    start, end = _resolve_bounds(start, end)
    return [draw for draw in (draws or []) if isinstance(draw, Draw) and _in_bounds(draw.day, start, end)]


@dataclass(frozen=True)
class DrawStats:
    """一次过滤后重算的抽卡统计（新 -> 旧顺序的 intervals）。"""

    top: list[Draw]
    intervals: list[int]
    featured_intervals: list[int]
    counted: int
    average: float | None
    featured_count: int
    featured_counted: int
    average_featured: float | None
    chances: int = 0
    wins: int = 0

    @property
    def averageFeatured(self) -> float | None:  # 供 UI 平滑读取 JS 风格字段
        return self.average_featured

    @property
    def featuredCount(self) -> int:
        return self.featured_count

    @property
    def featuredCounted(self) -> int:
        return self.featured_counted

    @property
    def featuredIntervals(self) -> list[int]:
        return self.featured_intervals


def summarise_draws(draws: Iterable[Draw], top_rank: int = 5) -> DrawStats:
    """重算 avg5 / avgUP / 完整间隔；无对应样本时为 None 而非 0。"""
    items = [draw for draw in (draws or []) if isinstance(draw, Draw)]
    top = [draw for draw in items if draw.rank == top_rank]
    intervals = [draw.interval for draw in top if draw.interval is not None]
    featured = [draw for draw in top if draw.is_standard is False]
    featured_intervals = [draw.featured_interval for draw in featured if draw.featured_interval is not None]
    counted = 0
    average = None
    if top:
        first_top = next(index for index, draw in enumerate(items) if draw.rank == top_rank)
        counted = len(items) - first_top
        average = counted / len(top)
    first_featured = next((index for index, draw in enumerate(items)
                           if draw.rank == top_rank and draw.is_standard is False), None)
    featured_counted = len(items) - first_featured if first_featured is not None else 0
    average_featured = featured_counted / len(featured) if featured else None
    chance_draws = [draw for draw in top if draw.is_chance]
    wins = sum(1 for draw in chance_draws if draw.is_standard is False)
    return DrawStats(top, intervals, featured_intervals, counted, average, len(featured),
                     featured_counted, average_featured, len(chance_draws), wins)


# ---------------------------------------------------------------------------
# 高保真投影：池、折叠卡、总览、评级

@dataclass(frozen=True)
class PoolView:
    """一个 Silver 池在筛选区间的视图；保底状态始终来自完整历史。"""

    pool_name: str
    pool_id: str
    has_up: bool
    hard_pity: int | None
    total: int
    counts: dict[int, int]
    five_count: int
    four_count: int
    three_count: int
    other_count: int
    avg5: float | None
    average_up: float | None
    featured_count: int
    current_pity: int
    remaining: int | None
    since_any: int
    status: str


@dataclass(frozen=True)
class SilverCard:
    """Silver 折叠卡的全部纯数据：filtered 视图与全量视图并列。"""

    name: str
    pool_id: str
    has_up: bool
    hard_pity: int | None
    full_records: list[Mapping[str, Any]]
    full_draws: list[Draw]
    draws: list[Draw]
    stats: DrawStats
    view: PoolView
    full_view: PoolView

    @property
    def summary(self) -> PoolView:
        return self.view


@dataclass(frozen=True)
class Overview:
    """总览六项指标：区间抽数、五/四星、平均五星期望、平均 UP、晶体。"""

    total: int
    five: int
    four: int
    avg5: float | None
    avg_up: float | None
    crystals: int


def _full_pool_summary(name: str, records: list[Mapping[str, Any]]) -> Mapping[str, Any]:
    summary = ga.summarise(list(records))
    pools = summary.get("pools") or []
    if not pools:
        return {"pulls": 0, "hard_pity": hard_pity(name), "has_up": has_up(name), "current_pity": 0,
                "status": "empty", "last_five_position": 0}
    pool_id = SILVER_POOL_IDS.get(name)
    if pool_id:
        for pool in pools:
            if pool.get("pool_id") == pool_id:
                return pool
    return pools[0]


def _make_view(name: str, pool_id: str, has_up_flag: bool, hard: int | None,
               full_records: list[Mapping[str, Any]], full_pool: Mapping[str, Any],
               draws: list[Draw], stats: DrawStats) -> PoolView:
    counts = {5: 0, 4: 0, 3: 0}
    other = 0
    for draw in draws:
        if draw.rank in counts:
            counts[draw.rank] += 1
        else:
            other += 1
    avg5 = js_round(stats.counted / len(stats.top), 2) if stats.top else None
    average_up = stats.average_featured if has_up_flag and stats.featured_count else None
    status = str(full_pool.get("status") or "empty")
    current = int(full_pool.get("current_pity") or 0)
    remaining = None
    if hard is not None and status in {"ok", "known", "lower_bound"}:
        remaining = hard - current
    full_total = int(full_pool.get("pulls") or len(full_records))
    since_any = max(0, full_total - int(full_pool.get("last_five_position") or 0))
    return PoolView(name, pool_id, has_up_flag, hard, len(draws), counts, counts[5], counts[4], counts[3],
                    other, avg5, average_up, stats.featured_count, current, remaining, since_any, status)


def build_silver_cards(records: Iterable[Mapping[str, Any]], start: Any = None, end: Any = None) -> list[SilverCard]:
    """按 Silver 展示顺序聚合记录，并用同一 DateRange/边界生成折叠卡。

    输入应为本游戏规范化记录。只返回有记录的池（未知池排在已知池之后）；
    interval 等 metadata 在完整池上计算一次，视图统计由过滤后的 draws 重算。
    """
    start_bound, end_bound = _resolve_bounds(start, end)
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    ids: dict[str, str] = {}
    for record in _mapping_items(records):
        pool_name = record.get("pool_name") or record.get("poolName") or record.get("card_pool_type")
        pid = str(record.get("pool_id") or record.get("poolId") or "")
        name = canonical_pool_name(pid) or canonical_pool_name(pool_name) or canonical_pool_name(record.get("pool"))
        if name is None:
            name = str(pool_name or record.get("pool") or pid or "其他卡池")
        grouped.setdefault(name, []).append(record)
        if name not in ids or (pid and not ids[name]):
            ids[name] = pid or str(record.get("pool_id") or "")
    ordered = [name for name in SILVER_CARD_ORDER if name in grouped]
    ordered += sorted(name for name in grouped if name not in SILVER_CARD_ORDER)
    cards: list[SilverCard] = []
    for name in ordered:
        full_records = sorted(grouped[name], key=record_order_key)
        known = canonical_pool_name(name) == name
        pid = SILVER_POOL_IDS.get(name, "") if known else ids.get(name, "")
        up_flag = bool(_POOLS[name]["has_up"]) if known else False
        hard = int(_POOLS[name]["hard"]) if known else None
        full_draws = prepare_pool_draws(full_records)
        draws = filter_draws(full_draws, start_bound, end_bound)
        full_stats = summarise_draws(full_draws)
        stats = summarise_draws(draws)
        full_pool = _full_pool_summary(name, full_records)
        view = _make_view(name, pid, up_flag, hard, full_records, full_pool, draws, stats)
        full_view = _make_view(name, pid, up_flag, hard, full_records, full_pool, full_draws, full_stats)
        cards.append(SilverCard(name, pid, up_flag, hard, full_records, full_draws, draws, stats, view, full_view))
    return cards


def overview_metrics(records: Iterable[Mapping[str, Any]], cards: Iterable[SilverCard] | None = None) -> Overview:
    """区间总览；avg5 与总览平均 UP 按既定顺序计算并在 avg5 上做 JS 舍入。"""
    valid = _mapping_items(records)
    if not valid:
        return Overview(0, 0, 0, None, None, 0)
    summary = ga.summarise(list(valid))
    total = int(summary.get("total_pulls") or 0)
    five = int(summary.get("five_stars") or 0)
    four = int(summary.get("four_stars") or 0)
    avg5 = js_round(summary["average_five_stars"], 2) if five and summary.get("average_five_stars") is not None else None
    counted = count = 0
    if cards is not None:
        for card in cards:
            counted += card.stats.featured_counted
            count += card.stats.featured_count
    else:
        for pool in summary.get("pools") or []:
            if pool.get("has_up") and pool.get("basis") == "up":
                count += int(pool.get("up_five_stars") or 0)
                counted += int(pool.get("last_up_position") or 0)
    avg_up = (counted / count) if count else None
    return Overview(total, five, four, avg5, avg_up, total * CRYSTALS_PER_PULL)


# 评级常量：真正的末尾阈值含 Infinity（与既定 endRating 相同）。
RATING_RANKS = ("万里挑一至尊欧皇", "万里挑一欧皇", "尊贵欧皇", "薛定谔的欧皇", "欧非守恒",
                "薛定谔的非酋", "绝世非酋", "万里挑一非酋", "万里挑一绝世非酋")
FEATURED_RATING_RANKS = ("万里挑一至臻欧皇", RATING_RANKS[0], RATING_RANKS[1], "至臻欧皇", "至尊欧皇") + RATING_RANKS[3:]
RATING_ART = {
    "万里挑一至臻欧皇": "#ffcf58", "万里挑一至尊欧皇": "#ffc181", "万里挑一欧皇": "#ffdf84",
    "至臻欧皇": "#ffeaa0", "至尊欧皇": "#ffb59c", "尊贵欧皇": "#8de6c7", "薛定谔的欧皇": "#87e7ed",
    "欧非守恒": "#d3b9ff", "薛定谔的非酋": "#a3caff", "绝世非酋": "#9baeff", "万里挑一非酋": "#ec9cdb",
    "万里挑一绝世非酋": "#ff92ad",
}
_INF = math.inf
RATING_THRESHOLDS_TOP = {
    "限时剧目": (15, 35, 65, 70, 75, 80, 85, 90, _INF),
    "限时独白": (15, 30, 60, 65, 70, 75, 80, 85, _INF),
    "固定剧目": (15, 25, 45, 50, 55, 60, 65, 70, _INF),
    "固定独白": (15, 25, 45, 50, 55, 60, 65, 70, _INF),
    "首演剧目": (10, 20, 30, 35, 40, 45, 50, 55, _INF),
}
RATING_THRESHOLDS_FEATURED = {
    "限时剧目": (15, 30, 35, 45, 60, 65, 75, 85, 90, 95, _INF),
    "限时独白": (15, 25, 35, 40, 50, 55, 60, 65, 70, 75, _INF),
}
_FALLBACK_TOP = (15, 30, 55, 60, 65, 70, 75, 80, _INF)
_FALLBACK_FEATURED = (20, 35, 45, 55, 75, 85, 95, 115, 125, 135, _INF)


def rating_tone(title: str) -> str | None:
    """称号对应的箔色；未知/待揭晓称号返回 None。"""
    return RATING_ART.get(title)


def rating_for(pool_name: Any, average: Any, average_featured: Any = None) -> str:
    """按既定阈值表取首个 ``value <= threshold`` 的称号；无样本返回空串。"""
    if average is None or isinstance(average, bool):
        return ""
    try:
        avg = float(average)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(avg):
        return ""
    canonical = canonical_pool_name(pool_name) or str(pool_name or "")
    use_featured = average_featured is not None and not isinstance(average_featured, bool)
    if use_featured:
        try:
            featured = float(average_featured)
        except (TypeError, ValueError):
            use_featured = False
        else:
            if not math.isfinite(featured):
                use_featured = False
    if use_featured:
        thresholds = RATING_THRESHOLDS_FEATURED.get(canonical, _FALLBACK_FEATURED)
        ranks = FEATURED_RATING_RANKS
        value = featured
    else:
        thresholds = RATING_THRESHOLDS_TOP.get(canonical, _FALLBACK_TOP)
        ranks = RATING_RANKS
        value = avg
    for index, threshold in enumerate(thresholds):
        if value <= threshold:
            return ranks[index]
    return ranks[-1]


def rating_heading(value: Any = None) -> str:
    """有任一日期边界为区间评级，否则生涯评级。"""
    if isinstance(value, DateRange) and (value.start is not None or value.end is not None):
        return "区间评级"
    if isinstance(value, Mapping) and (value.get("start") or value.get("end")):
        return "区间评级"
    return "生涯评级"


@dataclass(frozen=True)
class RatingSummary:
    heading: str
    title: str
    rating: str
    foil: str | None
    tooltip: str
    uses_featured: bool
    thresholds: tuple[float, ...]


def rating_summary(pool_name: Any, average: Any, average_featured: Any, range_: Any = None) -> RatingSummary:
    """生成大标题区的评级文本；待揭晓时 title=手气待揭晓、tooltip=出货后解锁。"""
    canonical = canonical_pool_name(pool_name) or str(pool_name or "")
    uses_featured = has_up(canonical) and average_featured is not None
    rating = rating_for(canonical or pool_name, average, average_featured if uses_featured else None)
    heading = rating_heading(range_)
    if not rating:
        return RatingSummary(heading, "手气待揭晓", "", None, "出货后解锁娱乐评级", False, ())
    thresholds = (RATING_THRESHOLDS_FEATURED if uses_featured else RATING_THRESHOLDS_TOP).get(
        canonical, _FALLBACK_FEATURED if uses_featured else _FALLBACK_TOP)
    tooltip = "按平均 UP 间隔评级" if uses_featured else "按截止最后一个最高稀有度的抽数评级"
    return RatingSummary(heading, rating, rating, RATING_ART.get(rating), tooltip, uses_featured, thresholds)


def silver_metric(pool_name: Any, stats: DrawStats | None, *, five: int = 0, four: int = 0) -> dict[str, str]:
    """折叠卡右侧主指标：UP 池平均 UP，非 UP 池五星/四星；不伪造概率。"""
    featured = stats.average_featured if stats is not None else None
    count = stats.featured_count if stats is not None else 0
    if has_up(pool_name):
        return {"label": "平均UP", "value": format_average(featured),
                "small": f"{count} 次 UP" if count else "", "title": "按最新 UP 前的抽数统计"}
    return {"label": "五星 / 四星", "value": f"{five} / {four}", "small": "", "title": "按破幕记录的颜色统计"}


def pity_text(status: str, *, total: int = 0, current_pity: int = 0, remaining: int | None = None,
              hard_pity: int | None = None, has_up: bool = False, since_any: int = 0,
              history_error: bool = False) -> str:
    """全量保底摘要文案（不受区间筛选影响）。"""
    hard = hard_pity if hard_pity is not None else 0
    if status == "empty":
        return "暂无破幕记录"
    if status == "invalid":
        return f"已垫 {current_pity} 抽，已超过 {hard} 抽保底，请核对记录"
    if status == "debut_limit":
        return f"已记录 {total} 抽，首演 {hard} 抽保底已达成"
    parts = [f"已垫 {current_pity} 抽"]
    if remaining is not None:
        parts.append(("距 UP 保底 " if has_up else "距保底 ") + f"{remaining} 抽")
    if has_up:
        parts.append(f"距上次五星 {since_any} 抽")
    if history_error:
        parts.append("历史记录异常")
    return " · ".join(parts)


# ---------------------------------------------------------------------------
# 稀有度圆环与最近出货节奏

@dataclass(frozen=True)
class RingEntry:
    label: str
    count: int
    color: str
    fraction: float


@dataclass(frozen=True)
class RarityRing:
    total: int
    entries: list[RingEntry]
    colors: tuple[str, ...] = RANK_COLORS


def rarity_ring(counts: Mapping[int, int] | None) -> RarityRing:
    """五/四/三星占比；不足抽数归入“其他”，总数为零时不产生数据环。"""
    source = counts if isinstance(counts, Mapping) else {}
    def get(rank: int) -> int:
        value = source.get(rank, source.get(str(rank), 0))
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0
    total = sum(get(rank) for rank in (5, 4, 3)) + sum(
        int(value or 0) for key, value in source.items()
        if str(key) not in {"5", "4", "3"} and isinstance(value, (int, float)) and not isinstance(value, bool))
    if total <= 0:
        return RarityRing(0, [])
    entries: list[RingEntry] = []
    for index, (rank, label) in enumerate(((5, "五星"), (4, "四星"), (3, "三星"))):
        count = get(rank)
        entries.append(RingEntry(label, count, RANK_COLORS[index], count / total))
    other = total - sum(entry.count for entry in entries)
    if other > 0:
        entries.append(RingEntry("其他", other, RANK_COLORS[3], other / total))
    return RarityRing(total, entries)


@dataclass(frozen=True)
class RecentBar:
    interval: int
    height_percent: float
    color: str
    outcome: str = ""
    name: str = ""
    day: str = ""
    title: str = ""


def bar_height(interval: int | float, hard: int) -> float:
    if not hard or hard <= 0:
        return 10.0
    return max(10.0, min(100.0, float(interval) / hard * 100))


def bar_color(interval: int | float, hard: int) -> str:
    if interval <= hard * 0.39:
        return RHYTHM_COLORS["early"]
    if interval >= hard * 0.73:
        return RHYTHM_COLORS["late"]
    return RHYTHM_COLORS["normal"]


def recent_bars(stats: DrawStats | None, hard: int = 90, pool_has_up: bool = False) -> list[RecentBar]:
    """最近最多 12 次有完整间隔的最高稀有度，返回旧 -> 新供柱图绘制。"""
    if stats is None:
        return []
    selected = [draw for draw in stats.top if draw.interval is not None][:12]
    bars: list[RecentBar] = []
    for draw in reversed(selected):
        interval = int(draw.interval)
        outcome = ""
        if pool_has_up and _raw_is_up(draw.record) is False:
            outcome = "歪"
        title = " · ".join(part for part in (draw.name, f"{interval} 抽", outcome) if part)
        bars.append(RecentBar(interval, bar_height(interval, hard), bar_color(interval, hard),
                              outcome, draw.name, draw.day or "", title))
    return bars


def recent_caption(bars: Iterable[RecentBar], hard: int) -> str:
    items = list(bars or [])
    early = sum(1 for bar in items if bar.interval <= math.floor(hard * 0.39))
    return f"提前出货  ·  {early} / {len(items)} 次"


def recent_tooltip(hard: int) -> str:
    return f"以完整间隔中 {math.floor(hard * 0.39)} 抽内出货为准，仅供娱乐"


# ---------------------------------------------------------------------------
# 抽卡趋势与出货间隔分布

@dataclass(frozen=True)
class Trend:
    labels: list[str]
    values: list[int]
    daily: bool


def _item_day(item: Any) -> str | None:
    if isinstance(item, Draw):
        return item.day
    if isinstance(item, Mapping):
        day = item.get("day")
        return str(day)[:10] if day else record_day(item)
    return None


def draw_trend(draws: Iterable[Any], start: Any = None, end: Any = None) -> Trend:
    """抽卡走势：跨度 <= 60 天按日，否则按月；月数 > 120 时只保留有记录的月。"""
    start, end = _resolve_bounds(start, end)
    items = list(draws or [])
    days = [day for day in (_item_day(item) for item in items) if day]
    if not days:
        return Trend([], [], False)
    first = start or min(days)
    last = end or max(days)
    try:
        first_date = date.fromisoformat(first[:10])
        last_date = date.fromisoformat(last[:10])
    except (TypeError, ValueError):
        return Trend([], [], False)
    if first_date > last_date:
        return Trend([], [], False)
    daily = (last_date - first_date).days <= 60
    totals: dict[str, int] = {}
    for day in days:
        key = day if daily else day[:7]
        totals[key] = totals.get(key, 0) + 1
    if daily:
        labels: list[str] = []
        cursor = first_date
        while cursor <= last_date:
            labels.append(cursor.isoformat())
            cursor += timedelta(days=1)
    else:
        month_start = date(first_date.year, first_date.month, 1)
        periods = (last_date.year - month_start.year) * 12 + (last_date.month - month_start.month) + 1
        if periods > 120:
            labels = sorted(totals)
        else:
            labels = []
            year, month = month_start.year, month_start.month
            for _ in range(periods):
                labels.append(f"{year:04d}-{month:02d}")
                month += 1
                if month == 13:
                    year += 1
                    month = 1
    return Trend(labels, [totals.get(label, 0) for label in labels], daily)


def trend_title(trend: Trend | None) -> str:
    if trend is None or not trend.labels:
        return "抽卡走势"
    return "每日抽卡" if trend.daily else "每月抽卡"


@dataclass(frozen=True)
class DropBuckets:
    counts: list[int]
    captions: list[str]
    limit: int
    overflow: int

    @property
    def peak(self) -> int:
        return max(self.counts, default=0)


def drop_buckets(intervals: Iterable[int], hard: int | None = None) -> DropBuckets:
    """20 抽一桶的出货间隔分布；超过上限的归入最后一个 ``>limit 抽`` 桶。"""
    values: list[int] = []
    for value in intervals or []:
        if isinstance(value, bool):
            continue
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if number > 0:
            values.append(number)
    maximum = max(values, default=0)
    limit = int(hard) if isinstance(hard, (int, float)) and not isinstance(hard, bool) and hard > 0 else min(100, max(maximum, 20))
    size = math.ceil(limit / 20)
    counts = [0] * size
    captions = [f"{i * 20 + 1}–{min((i + 1) * 20, limit)} 抽" for i in range(size)]
    overflow = 0
    for value in values:
        if value > limit:
            overflow += 1
        else:
            counts[(value - 1) // 20] += 1
    if overflow:
        counts.append(overflow)
        captions.append(f">{limit} 抽")
    return DropBuckets(counts, captions, limit, overflow)


def bucket_heights(counts: Iterable[int]) -> list[float]:
    values = list(counts or [])
    peak = max(values, default=0)
    if peak <= 0:
        return [0.0 for _ in values]
    return [value / peak * 100 for value in values]


def bucket_count_text(count: int | float) -> str:
    return f"{count} 次"


# ---------------------------------------------------------------------------
# 抽卡记录：月份聚合、标题、行与幸运条

@dataclass
class MonthGroup:
    key: str
    start: str
    total: int
    top: int
    latest: Draw
    oldest: Draw
    first_drop: Draw | None
    featured: Draw | None
    second_drop: Draw | None


@dataclass(frozen=True)
class MonthHistory:
    groups: dict[str, MonthGroup]
    keys_by_draw: list[str | None]


def group_draw_months(draws: Iterable[Draw], top_rank: int = 5, second_rank: int | None = None) -> MonthHistory:
    """按记录月份聚合，并把无最高稀有度的旧月份并入更新月份的组。

    ``groups`` 保持首次出现（新 -> 旧）的插入顺序；每个组携带既定口径的 start
    （可被旧的无货月份/后续有货月份改写）。``keys_by_draw`` 与输入 draws 对齐，
    给出每条记录应显示的月份组标题键。
    """
    second_rank = top_rank - 1 if second_rank is None else second_rank
    items = [draw for draw in (draws or []) if isinstance(draw, Draw)]
    months: dict[str, dict[str, Any]] = {}
    for draw in items:
        month = draw.day[:7] if draw.day else ""
        if month not in months:
            months[month] = {"total": 0, "top": 0, "latest": draw, "oldest": draw,
                             "first_drop": None, "featured": None, "second_drop": None}
        stats = months[month]
        stats["total"] += 1
        stats["oldest"] = draw
        if draw.rank == second_rank and stats["second_drop"] is None:
            stats["second_drop"] = draw
        if draw.rank != top_rank:
            continue
        stats["top"] += 1
        if stats["first_drop"] is None:
            stats["first_drop"] = draw
        if draw.is_standard is False and stats["featured"] is None:
            stats["featured"] = draw
    groups: dict[str, MonthGroup] = {}
    key: str | None = None
    for month, stats in months.items():
        if key and month and stats["top"]:
            groups[key].start = month
        if key is None or stats["top"] or not month:
            key = month
            groups[key] = MonthGroup(key, month, stats["total"], stats["top"], stats["latest"], stats["oldest"],
                                     stats["first_drop"], stats["featured"], stats["second_drop"])
        else:
            current = groups[key]
            current.total += stats["total"]
            current.oldest = stats["oldest"]
            current.start = month
        stats["key"] = key
    keys = [months[draw.day[:7] if draw.day else ""]["key"] for draw in items]
    return MonthHistory(groups, keys)


def month_label(start: str | None, end: str | None) -> str:
    """月份组标题：``2026 年 01 月`` / ``2025 年 11–12 月`` / 跨年带空格。"""
    if not end:
        return "日期未知"
    def full(month: str) -> str:
        return month.replace("-", " 年 ", 1) + " 月"
    if not start or start == end:
        return full(end)
    if start[:4] == end[:4]:
        return start.replace("-", " 年 ", 1) + "–" + end[5:] + " 月"
    return full(start) + " – " + full(end)


@dataclass(frozen=True)
class MonthHeader:
    title: str
    span: str
    tooltip: str
    banner_draw: Draw | None


def month_header(history: MonthHistory, month_key: str, top_label: str = "五星") -> MonthHeader:
    group = history.groups[month_key]
    title = month_label(group.start, month_key)
    span = f"合计 {group.total} 抽   ·   {top_label} × {group.top}"
    tooltip = f"{group.oldest.day} 至 {group.latest.day} 的记录" if month_key else ""
    banner = group.featured or group.first_drop or group.second_drop
    return MonthHeader(title, span, tooltip, banner)


def history_mode_draws(draws: Iterable[Draw], mode: str = "all", top_rank: int = 5) -> list[Draw]:
    items = [draw for draw in (draws or []) if isinstance(draw, Draw)]
    return [draw for draw in items if draw.rank == top_rank] if mode == "top" else items


@dataclass(frozen=True)
class HistoryPage:
    items: list[Draw]
    total: int
    rendered: int
    status: str
    mode: str = "all"


def history_page(draws: Iterable[Draw], mode: str = "all", rendered: int = 32, top_rank: int = 5,
                 first: int = 0) -> HistoryPage:
    """纯分页投影：已加载的前 rendered 条 + 既定状态文案（每批默认 32）。"""
    records = history_mode_draws(draws, mode, top_rank)
    count = max(0, int(rendered))
    if first > 0:
        status = "上下滚动查看更多"
    elif count < len(records):
        status = "向下滚动查看更多"
    else:
        status = f"已显示全部 {len(records):,} 条"
    return HistoryPage(records[:count], len(records), count, status, mode)


@dataclass(frozen=True)
class HistoryRow:
    draw: Draw
    label: str
    color: str | None
    name: str
    result_text: str
    detail: str
    missed: bool
    stamp_title: str
    is_top: bool


def history_row(draw: Draw, pool_has_up: bool = False, full_draw_count: int | None = None) -> HistoryRow:
    """记录行展示字段；首位五星没有 interval 时可传全量抽数得到可见下限。"""
    label, color, index = "—", None, -1
    for idx, (rank, name, tone) in enumerate(((5, "五星", RANK_COLORS[0]), (4, "四星", RANK_COLORS[1]),
                                              (3, "三星", RANK_COLORS[2]))):
        if draw.rank == rank:
            label, color, index = name, tone, idx
            break
    is_top = index == 0
    result = ""
    if is_top:
        if draw.interval is not None:
            result = f"{draw.interval} 抽"
        elif full_draw_count is not None and draw.index is not None:
            result = f"{full_draw_count - draw.index} 抽"
    elif index == 1 and draw.interval is not None:
        result = f"{draw.interval} 抽"
    fields: list[Any] = [draw.record.get("timestamp") or draw.record.get("time") or "—",
                         draw.record.get("item_type"), label]
    if draw.interval is not None and index <= 1 and index >= 0:
        fields.append(f"距上次同稀有度 {draw.interval} 抽")
    detail = " · ".join(str(value) for value in fields if value)
    missed = bool(is_top and pool_has_up and _raw_is_up(draw.record) is False)
    return HistoryRow(draw, label, color, draw.name, result, detail, missed,
                      "非 UP 五星，不重置 UP 保底" if missed else "", is_top)


@dataclass(frozen=True)
class LuckMeter:
    gap: int
    fraction: float
    luck: str
    color: str
    badge: str | None
    label: str
    tooltip: str


def luck_meter(draw: Draw, full_draw_count: int, hard: int = 90, rank_label: str = "五星") -> LuckMeter:
    """最高稀有度行的 gap / 档位 / 颜色 / 徽标；首次出货使用已知抽数下限。"""
    if draw.interval is not None:
        gap = int(draw.interval)
    else:
        gap = int(full_draw_count) - int(draw.index or 0)
    fraction = min(1.0, gap / hard) if hard and hard > 0 else 0.0
    if fraction <= 0.39:
        luck = "early"
    elif fraction >= 0.73:
        luck = "late"
    else:
        luck = "normal"
    badge = "超欧" if fraction <= 0.2 else "超非" if fraction >= 0.85 else None
    tooltip = "首次出货只知道已导入的抽数下限" if draw.interval is None else f"距上次{rank_label}的抽数"
    return LuckMeter(gap, fraction, luck, LUCK_COLORS[luck], badge, f"{gap} 抽", tooltip)


# ---------------------------------------------------------------------------
# 普通映射投影，便于 UI/日志序列化

def draw_to_dict(draw: Draw) -> dict[str, Any]:
    return {"index": draw.index, "day": draw.day, "rank": draw.rank, "interval": draw.interval,
            "is_standard": draw.is_standard, "is_chance": draw.is_chance,
            "featured_interval": draw.featured_interval, "name": draw.name,
            "record": dict(draw.record)}


def stats_to_dict(stats: DrawStats) -> dict[str, Any]:
    return {"top": [draw_to_dict(draw) for draw in stats.top], "intervals": list(stats.intervals),
            "featured_intervals": list(stats.featured_intervals), "counted": stats.counted,
            "average": stats.average, "featured_count": stats.featured_count,
            "featured_counted": stats.featured_counted, "average_featured": stats.average_featured,
            "chances": stats.chances, "wins": stats.wins}


def card_to_dict(card: SilverCard) -> dict[str, Any]:
    """可 JSON 序列化的纯数据快照（不包含 Qt 对象）。"""
    return {"name": card.name, "pool_id": card.pool_id, "has_up": card.has_up, "hard_pity": card.hard_pity,
            "stats": stats_to_dict(card.stats), "view": asdict(card.view), "full_view": asdict(card.full_view),
            "draws": [draw_to_dict(draw) for draw in card.draws]}
