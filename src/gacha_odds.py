"""白银之城卡池的社区保底/出货概率纯函数（离线、无 IO / Qt）。

所有预测都是**社区估算（非官方）**：官方只公布基础概率、综合概率、软保底
起点与硬保底，中间概率由单调幂曲线拟合。这里独立实现数学行为，不携带
独立实现数学行为与展示文案。``Forecast.notice`` / ``rule`` 标识估算性质。

仅实现 Silver 卡池：UP 池以 UP 为目标（歪不重置 UP 计数），非 UP 池以
五星为目标；每池单次只计算一个目标，不做其他游戏的 50/50 混合模型。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Iterable, Mapping

from . import gacha_insights as gi


COMMUNITY_ESTIMATE_NOTE = "社区估算（非官方）"
PERSONAL_ODDS_THRESHOLD = 600
SOFT_PITY_CEILING = 0.99
SOFT_PITY_START = 66
_COOLDOWN_MESSAGE = "已导入记录超过保底抽数，请先核对记录。"
_MISSING_RULE_MESSAGE = "暂未确认这个卡池适用的保底规则。"


@dataclass(frozen=True)
class OddsRule:
    """Silver 单目标保底规则；有 soft/peak/consolidated 时 power 为拟合指数。"""

    name: str
    base: float
    hard: int
    soft: int | None = None
    peak: float | None = None
    consolidated: float | None = None
    increase: float | None = None
    power: float | None = None

    @property
    def has_estimate(self) -> bool:
        return (self.soft is not None and self.peak is not None and self.consolidated is not None
                and self.power is not None)

    def rate_at(self, pull: int | float) -> float:
        """拟合曲线在给定抽数（1-based）上的概率；非拟合规则返回基础概率。"""
        if not self.has_estimate:
            return self.base
        if pull < self.soft:
            return self.base
        return self.base + (self.peak - self.base) * (
            ((pull - self.soft + 1) / (self.hard - self.soft)) ** self.power
        )


def _fit_power(base: float, hard: int, peak: float, consolidated: float) -> float:
    """二分 40 次，使首次出货期望等于官方综合概率的倒数；返回 high。"""
    soft = SOFT_PITY_START

    def rate(pull: int, exponent: float) -> float:
        return base + (peak - base) * ((pull - soft + 1) / (hard - soft)) ** exponent

    low, high = 0.0, 16.0
    target = 1.0 / consolidated
    for _ in range(40):
        power = (low + high) / 2
        expected = 0.0
        survival = 1.0
        for pull in range(1, hard + 1):
            expected += survival
            if pull < hard:
                chance = base if pull < soft else rate(pull, power)
                survival *= 1 - chance
        if expected < target:
            low = power
        else:
            high = power
    return high


def silver_curve(base: float, hard: int, peak: float, consolidated: float, name: str = "") -> OddsRule:
    """构造 Silver 的社区拟合规则（soft 从第 66 抽开始，硬保底概率为 1）。"""
    return OddsRule(name, float(base), int(hard), SOFT_PITY_START, float(peak), float(consolidated),
                    None, _fit_power(float(base), int(hard), float(peak), float(consolidated)))


SILVER_ODDS_RULES: dict[str, OddsRule] = {
    "限时剧目": silver_curve(0.004, 100, 0.30, 0.014, "限时剧目"),
    "限时独白": silver_curve(0.004, 80, 0.144, 0.015, "限时独白"),
    "固定剧目": silver_curve(0.008, 80, 0.358, 0.018, "固定剧目"),
    "固定独白": silver_curve(0.008, 80, 0.358, 0.018, "固定独白"),
    "首演剧目": OddsRule("首演剧目", 0.008, 50),
}


def rule_for_pool(value: Any) -> OddsRule | None:
    """按名称/ID/别名取规则；未知或缺失返回 None。OddsRule 原样返回。"""
    if isinstance(value, OddsRule):
        return value
    canonical = gi.canonical_pool_name(value)
    return SILVER_ODDS_RULES.get(canonical) if canonical else None


def rule_hard(value: Any) -> int:
    """记录展示用硬保底：已知规则取规则值，未知回退 90。"""
    rule = rule_for_pool(value)
    return int(rule.hard) if rule is not None else 90


def pool_is_up(value: Any) -> bool:
    return gi.has_up(value)


def pool_target_name(value: Any) -> str | None:
    """归一后的卡池名；用于 UI 标题与规则关联。"""
    if isinstance(value, OddsRule):
        return value.name
    return gi.canonical_pool_name(value)


def next_drop_rate(rule_or_name: Any, pull: int | float) -> float | None:
    """第 ``pull`` 抽（1-based）的目标概率；硬保底抽恒为 1。"""
    rule = rule_for_pool(rule_or_name)
    if rule is None:
        return None
    if pull == rule.hard:
        return 1.0
    if rule.has_estimate:
        return rule.base if pull < rule.soft else rule.rate_at(pull)
    increase = 0.0
    if rule.soft is not None and rule.increase is not None:
        increase = max(0, pull - rule.soft + 1) * rule.increase
    return min(SOFT_PITY_CEILING, rule.base + increase)


@dataclass(frozen=True)
class CurvePoint:
    chance: float
    first_drop: float
    cumulative: float

    @property
    def firstDrop(self) -> float:
        return self.first_drop


def _personal_rate(personal: Any, pull: int) -> float | None:
    if personal is None:
        return None
    if isinstance(personal, PersonalRates):
        personal = personal.rates
    value: Any = None
    if isinstance(personal, Mapping):
        if pull in personal:
            value = personal[pull]
        elif str(pull) in personal:
            value = personal[str(pull)]
    else:
        try:
            if 0 <= pull < len(personal):
                value = personal[pull]
        except (TypeError, KeyError, IndexError):
            value = None
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def rarity_drops(rule_or_name: Any, pity: int, personal_rates: Any = None) -> list[CurvePoint]:
    """从当前已垫抽数出发的首次出货分布：当抽概率/首出概率/累计概率。"""
    rule = rule_for_pool(rule_or_name)
    if rule is None or isinstance(pity, bool) or not isinstance(pity, (int, float)):
        return []
    if not math.isfinite(float(pity)) or float(pity) != int(pity):
        return []
    pity = int(pity)
    if pity < 0 or pity >= rule.hard:
        return []
    curve: list[CurvePoint] = []
    survival = 1.0
    for pull in range(pity + 1, rule.hard + 1):
        if pull == rule.hard:
            chance = 1.0
        else:
            personal = _personal_rate(personal_rates, pull)
            chance = personal if personal is not None else float(next_drop_rate(rule, pull))
        first_drop = survival * chance
        survival *= 1 - chance
        curve.append(CurvePoint(chance, first_drop, 1 - survival))
    return curve


@dataclass(frozen=True)
class Forecast:
    """一个区间预测结果；默认带社区估算标识。"""

    entries: tuple[tuple[str, float], ...]
    remaining: int
    curve: tuple[CurvePoint, ...]
    median: int
    expected: float
    next_pull: float
    next_ten: float
    community_estimate: bool = True
    notice: str = COMMUNITY_ESTIMATE_NOTE

    @property
    def nextPull(self) -> float:
        return self.next_pull

    @property
    def nextTen(self) -> float:
        return self.next_ten


def build_forecast(rule_or_name: Any, curve: Iterable[CurvePoint], remaining: int) -> Forecast | None:
    """把出货分布汇总成区间概率、中位数、期望、下一抽/十抽累计。"""
    rule = rule_for_pool(rule_or_name)
    if rule is None:
        return None
    points = tuple(curve or [])
    horizon = len(points)
    if horizon <= 0:
        return None
    if remaining <= 30:
        cutoffs = [5, 10, remaining, remaining + 20, remaining + 50]
    else:
        cutoffs = [10, 30, 50, 70, rule.hard, rule.hard + 40]
    maxima = sorted({limit for limit in cutoffs if 0 < limit < horizon})
    maxima.append(horizon)
    entries: list[tuple[str, float]] = []
    previous = 0
    for limit in maxima:
        label = f"第 {limit} 抽" if previous + 1 == limit else f"{previous + 1}–{limit} 抽"
        probability = sum(point.first_drop for point in points[previous:limit])
        entries.append((label, probability))
        previous = limit
    median = next((index + 1 for index, point in enumerate(points) if point.cumulative >= 0.5), 0)
    expected = sum((index + 1) * point.first_drop for index, point in enumerate(points))
    return Forecast(tuple(entries), int(remaining), points, median, expected, points[0].chance,
                    points[min(10, horizon) - 1].cumulative)


def _js_integer(value: Any) -> int | None:
    """Number.isInteger 的数值语义：接受 5.0，不接受 bool / NaN / 字符串。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def next_top_drop(rule_or_name: Any, pity: Any, personal_rates: Any = None,
                  featured_chance: float = 1.0) -> Forecast | None:
    """Silver 最高稀有度目标的预测；pity 必须是 0..hard-1 的整数。"""
    rule = rule_for_pool(rule_or_name)
    if rule is None:
        return None
    if featured_chance != 1:
        raise ValueError("Silver 单目标预测仅支持 featured_chance=1（UP/五星目标由池类型决定）")
    value = _js_integer(pity)
    if value is None or value < 0 or value >= rule.hard:
        return None
    curve = rarity_drops(rule, value, personal_rates)
    return build_forecast(rule, curve, rule.hard - value)


@dataclass(frozen=True)
class PersonalRates:
    rates: tuple[float | None, ...]
    cycles: int
    featured_only: bool = False


def personal_top_drop_rates(rule_or_name: Any, draws: Iterable[Any], top_rank: int = 5,
                            featured_only: bool = False) -> PersonalRates | None:
    """单池超过 600 抽且完整间隔时，用 Beta/先验加权微调逐抽概率。

    draws 是完整池的 Draw（新 -> 旧，interval 已由全量历史计算）。UP 池传
    featured_only=True 使用 UP 间隔（非 UP 五星不重置）；否则使用同稀有度间隔。
    """
    rule = rule_for_pool(rule_or_name)
    if rule is None:
        return None
    items = [draw for draw in (draws or []) if isinstance(draw, gi.Draw)]
    if len(items) <= PERSONAL_ODDS_THRESHOLD:
        return None
    hard = rule.hard
    risk = [0] * (hard + 1)
    drops = [0] * (hard + 1)
    cycles = 0

    def is_target(draw: gi.Draw) -> bool:
        return draw.rank == top_rank and (not featured_only or draw.is_standard is False)

    for draw in items:
        interval = draw.featured_interval if featured_only else draw.interval
        value = _js_integer(interval)
        if not is_target(draw) or value is None or value < 1 or value > hard:
            continue
        risk[1] += 1
        if value < hard:
            risk[value + 1] -= 1
        drops[value] += 1
        cycles += 1
    if not cycles:
        return None
    ongoing = next((index for index, draw in enumerate(items) if is_target(draw)), -1)
    if 0 < ongoing < hard:
        risk[1] += 1
        risk[ongoing + 1] -= 1
    exposure = 0
    rates: list[float | None] = [None] * (hard + 1)
    for pull in range(0, hard + 1):
        exposure += risk[pull]
        if pull == 0 or pull == hard or exposure == 0:
            rates[pull] = None
            continue
        reference = float(next_drop_rate(rule, pull))
        rates[pull] = min(SOFT_PITY_CEILING, (40 * reference + drops[pull]) / (40 + exposure))
    return PersonalRates(tuple(rates), cycles, featured_only)


def personal_rates_for_pool(value: Any, draws: Iterable[Any], top_rank: int = 5) -> PersonalRates | None:
    """按池类型选择个人化口径：UP 池只统计完整 UP 间隔，其余统计五星间隔。"""
    rule = rule_for_pool(value)
    if rule is None:
        return None
    featured_only = gi.has_up(rule.name)
    return personal_top_drop_rates(rule, draws, top_rank=top_rank, featured_only=featured_only)


def silver_auto_pity(view: Any) -> int:
    """从 PoolView 或 gacha_analysis 池摘要取默认已垫抽数（缺失为 0）。"""
    if view is None:
        return 0
    if isinstance(view, Mapping):
        value = view.get("current_pity", view.get("currentPity", 0))
    else:
        value = getattr(view, "current_pity", 0)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    return int(number) if math.isfinite(number) else 0


# ---------------------------------------------------------------------------
# 展示格式化、说明与手工输入状态

percent = gi.format_percent


def is_rising(rule_or_name: Any, pity: Any) -> bool:
    """软保底递增区（用于下一抽显示 ``≈`` 两位小数）。"""
    rule = rule_for_pool(rule_or_name)
    if rule is None or not rule.has_estimate or isinstance(pity, bool) or not isinstance(pity, (int, float)):
        return False
    return pity >= rule.soft - 1 and pity < rule.hard - 2


def next_odds_text(rule_or_name: Any, pity: Any, result: Forecast | None) -> str:
    if result is None:
        return "—"
    if is_rising(rule_or_name, pity):
        return "≈" + gi.js_to_fixed(result.next_pull * 100, 2) + "%"
    return percent(result.next_pull)


def expected_text(result: Forecast | None) -> str:
    if result is None:
        return "—"
    return f"还需 {gi.js_to_fixed(result.expected, 1)} 抽"


def remaining_text(result: Forecast | None, target_is_up: bool) -> str:
    if result is None:
        return ""
    return f"最迟 {result.remaining} 抽出 UP" if target_is_up else f"距硬保底 {result.remaining} 抽"


def target_label(rule_or_name: Any, target_is_up: bool | None = None) -> str:
    if target_is_up is not None:
        return "UP" if target_is_up else "五星"
    rule = rule_for_pool(rule_or_name)
    return "UP" if rule is not None and gi.has_up(rule.name) else "五星"


def expected_label(rule_or_name: Any, target_is_up: bool) -> str:
    return target_label(rule_or_name, target_is_up) + "期望"


def next_label(rule_or_name: Any, target_is_up: bool) -> str:
    return "下一抽 " + target_label(rule_or_name, target_is_up)


def ring_title(rule_or_name: Any, target_is_up: bool) -> str:
    return "下一次 " + target_label(rule_or_name, target_is_up) + " 落点"


def center_text(result: Forecast | None) -> str:
    return f"{result.median} 抽内" if result is not None else ""


def segment_text(name: str, probability: float) -> str:
    return f"{name} · {percent(probability)}"


def curve_point_text(point: CurvePoint | Any) -> str:
    if not isinstance(point, CurvePoint):
        return ""
    return "当抽 · " + percent(point.chance)


@dataclass(frozen=True)
class OddsChart:
    x_labels: list[str]
    when: list[float]
    cumulative: list[float]
    colors: list[str]
    when_name: str
    cumulative_name: str
    when_text: list[str]
    cumulative_text: list[str]


def odds_chart(result: Forecast | None, target_is_up: bool = True) -> OddsChart:
    """未来概率曲线数据：x 为相对抽数，纵轴为百分比，带两条系列名。"""
    colors = list(gi.RANK_COLORS) + list(gi.CHART_PALETTE[4:])
    label = "UP" if target_is_up else "五星"
    if result is None:
        return OddsChart([], [], [], colors, "当抽出货", f"累计至少一个 {label}", [], [])
    points = result.curve
    when = [point.chance * 100 for point in points]
    cumulative = [point.cumulative * 100 for point in points]
    return OddsChart([f"+{index + 1} 抽" for index in range(len(points))], when, cumulative, colors,
                     "当抽出货", f"累计至少一个 {label}",
                     [percent(point.chance) for point in points], [percent(point.cumulative) for point in points])


def odds_explanation(rule_or_name: Any, target_is_up: bool) -> str:
    """G6 的规则解释正文（不含默认/手动状态前缀）。"""
    rule = rule_for_pool(rule_or_name)
    if rule is None:
        return _MISSING_RULE_MESSAGE
    target = "UP" if target_is_up else "五星"
    pct = lambda value: gi.js_to_fixed(value * 100, 1) + "%"
    if rule.has_estimate:
        return ("12 月 19 日公告中，" + target + "基础概率为 " + pct(rule.base)
                + "，从第 66 抽开始提升，第 " + str(rule.hard - 1) + " 抽达到 " + pct(rule.peak)
                + "，第 " + str(rule.hard) + " 抽必出" + target + "。"
                + ("歪出常驻五星不会重置 UP 计数。" if target_is_up else "")
                + "中间每抽的概率未公布，曲线按综合概率 " + pct(rule.consolidated) + " 拟合，仅供参考。")
    return (COMMUNITY_ESTIMATE_NOTE + f"：基础五星概率 {pct(rule.base)}，第 {rule.hard} 抽硬保底；"
            f"达到 {rule.hard} 抽后不再预测后续。")


def community_estimate_notice() -> str:
    return COMMUNITY_ESTIMATE_NOTE


def odds_sample_text(rule_or_name: Any, target_is_up: bool, personalized: bool = False, cycles: int = 0) -> str:
    if personalized:
        return f"{cycles} 个完整{' UP ' if target_is_up else '出货'}间隔 · 保留游戏硬保底"
    rule = rule_for_pool(rule_or_name)
    if rule is None:
        return _MISSING_RULE_MESSAGE
    if rule.has_estimate:
        return "第 66 抽起递增 · 逐抽概率为拟合值"
    return "首演剧目 · 基础概率估算"


def odds_tooltip(rule_or_name: Any, *, target_is_up: bool, auto_pity: int,
                 manual_pity: int | None = None) -> str:
    """帮助按钮全文；manual_pity 非 None 表示使用手动输入。"""
    rule = rule_for_pool(rule_or_name)
    if rule is None:
        return _MISSING_RULE_MESSAGE
    if manual_pity is None:
        state = f"默认按已导入记录推算，距上次{' UP ' if target_is_up else '五星 '}{auto_pity} 抽。"
    else:
        state = "按手动输入的已垫抽数计算。"
    return (state + odds_explanation(rule, target_is_up)
            + f"单池超过 {PERSONAL_ODDS_THRESHOLD} 抽且有完整{' UP ' if target_is_up else '五星'}间隔时可按记录微调，虚线为原模型。"
            + "单抽曲线假定此前还未取得目标，累计曲线表示截至该抽至少取得一次。"
            + "圆环中心显示累计达到 50% 的抽数；期望是按首次出货分布计算的平均抽数。")


def normalise_pity_input(raw: Any, hard: int) -> int | None:
    """模拟数字输入控件的 clamp：有限数字向下取整并限制在 [0, hard-1]。

    空串 / 非法 / NaN / inf 清空为 None；这不用于 ``next_top_drop`` 的严格
    整数校验，而是用于把输入框的脏值规范成随后参与预测的值。
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            return None
    elif isinstance(raw, (int, float)):
        value = float(raw)
    else:
        return None
    if not math.isfinite(value) or isinstance(hard, bool) or not isinstance(hard, (int, float)) or hard <= 0:
        return None
    return int(max(0, min(int(hard) - 1, math.floor(value))))


def parse_pity_for_forecast(value: Any, hard: int) -> int | None:
    """未经控件同步的原始数值只有严格整数 0..hard-1 才能预测。"""
    number = _js_integer(value)
    if number is None or isinstance(hard, bool) or not isinstance(hard, (int, float)):
        return None
    return number if 0 <= number < hard else None


@dataclass(frozen=True)
class PityState:
    rule: OddsRule | None
    input_value: int | None
    used_manual: bool
    forecast: Forecast | None
    error: str | None


def pity_state(rule_or_name: Any, manual_raw: Any = None, auto_pity: int = 0) -> PityState:
    """控件当前值 + 预测的完整状态。

    ``manual_raw is None``：未手动设置，输入框显示默认已垫抽数并据此预测。
    非空手动值先按控件语义 clamp/floor 再预测；显式空串清空输入且不预测。
    默认已垫数达到/超过硬保底时阻断并提示核对记录。
    """
    rule = rule_for_pool(rule_or_name)
    if rule is None:
        return PityState(None, None, False, None, _MISSING_RULE_MESSAGE)
    if manual_raw is None:
        auto = _js_integer(auto_pity)
        if auto is None:
            return PityState(rule, None, False, None, "已导入记录的保底抽数无效，请核对记录。")
        forecast = next_top_drop(rule, auto)
        if forecast is None:
            return PityState(rule, auto, False, None,
                             _COOLDOWN_MESSAGE if auto >= rule.hard else "已导入记录的保底抽数无效，请核对记录。")
        return PityState(rule, auto, False, forecast, None)
    if isinstance(manual_raw, str) and not manual_raw.strip():
        return PityState(rule, None, False, None, None)
    value = normalise_pity_input(manual_raw, rule.hard)
    if value is None:
        return PityState(rule, None, False, None, "请输入有效的已垫抽数。")
    forecast = next_top_drop(rule, value)
    return PityState(rule, value, True, forecast, None if forecast is not None else "请输入有效的已垫抽数。")


def odds_notice(rule_or_name: Any, *, status: str | None = None, total: int = 0) -> str | None:
    """阻断预测的规则/记录原因；可预测时返回 None。"""
    rule = rule_for_pool(rule_or_name)
    if rule is None:
        return _MISSING_RULE_MESSAGE
    if status == "invalid":
        return _COOLDOWN_MESSAGE
    if status == "debut_limit":
        return f"首演已记录 {total} 抽，保底已达成，不再预测后续。"
    return None
