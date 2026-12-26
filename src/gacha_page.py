"""Read-only visual analysis of locally stored Silver Palace gacha records."""
from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable
from dataclasses import is_dataclass
from pathlib import Path

from shiboken6 import isValid

from PySide6.QtCore import (
    QAbstractAnimation, QEasingCurve, QEvent, QParallelAnimationGroup, QPointF, QPropertyAnimation, QRectF,
    QSettings, QSize, Qt, QStandardPaths, QThread, QTimer, Signal,
)
from PySide6.QtGui import (
    QAction, QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFrame, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QToolButton,
    QVBoxLayout, QWidget,
)

from ok.ui.qt.kit import Button, Card, ComboBox, Label
from ok.ui.qt.kit.theme import theme
from ok.ui.qt.widget.CustomTab import CustomTab

from src import gacha_analysis
from src import gacha_insights as gi
from src.gacha_analysis_ui import (
    GachaFilterBar, GachaOverview, RatingPanel, TrendPanel,
)
from src.gacha_art_ui import GachaArtBridge, GachaAvatarBadge
from src.gacha_history_ui import (
    OVERLAY_ACTIVE_COLOR,
    OVERLAY_PANEL_COLOR,
    OVERLAY_SECONDARY_COLOR,
    ElidedLabel,
    GachaHistoryView,
)
from src.gacha_odds_ui import GachaOddsPanel
from src.gacha_preferences import GachaPreferences
from src.gacha_visuals import (
    GachaEmptyState, GachaEventRow, GachaIconTile, GachaMetricCard,
    GachaHero, GachaPoolCard, GachaSectionHeader, gacha_palette,
    pool_type_badge_colors, pool_type_label,
)
from src.gacha_store import GachaStore, GachaStoreError
from src.silver_gacha_api import SilverGachaError, sync_all
from src.ui_text import tr as _tr

UNKNOWN = "—"
EVENT_PAGE_SIZE = 40
# The expanded pool card switches to its two-column upstream layout (summary
# beside the title, analytics + history beneath) once it is at least this wide.
EXPANSION_WIDE_MIN = 560
# The header grid (title + progress beside the two metric tiles) needs room for
# the tiles' natural minimum width; below this the header stacks like upstream.
POOL_HEADER_WIDE_MIN = 600
QWIDGETSIZE_MAX = 16_777_215
# One soft, sheet-like silhouette for the whole page; the smaller surfaces use
# proportionally softer radii instead of sharp 3–8px corners.
PAPER_RADIUS = 24.0


def _blend(base: QColor, tint: QColor, amount: float) -> QColor:
    """Mix two opaque colours; ``amount`` is the tint's share in [0, 1]."""
    ratio = max(0.0, min(1.0, float(amount)))
    return QColor(
        int(round(base.red() * (1.0 - ratio) + tint.red() * ratio)),
        int(round(base.green() * (1.0 - ratio) + tint.green() * ratio)),
        int(round(base.blue() * (1.0 - ratio) + tint.blue() * ratio)),
    )


class _GachaPaperSurface(QWidget):
    """Warm stationery backdrop with a restrained indigo starlight wash."""

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        palette = gacha_palette()
        shape = QPainterPath()
        shape.addRoundedRect(rect, PAPER_RADIUS, PAPER_RADIUS)
        painter.save()
        painter.setClipPath(shape)
        base = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        base.setColorAt(0.0, QColor(palette["bg"]))
        base.setColorAt(1.0, QColor(palette["bg_bottom"]))
        painter.fillRect(rect, base)
        glow = QRadialGradient(QPointF(rect.right() - 80, 40), max(280.0, rect.width() * 0.48))
        violet = QColor(palette["violet"])
        violet.setAlpha(24 if theme.is_dark() else 20)
        glow.setColorAt(0.0, violet)
        violet.setAlpha(0)
        glow.setColorAt(1.0, violet)
        painter.fillRect(rect, glow)
        lower = QRadialGradient(QPointF(rect.left() + rect.width() * 0.22, rect.bottom()), max(240.0, rect.height() * 0.5))
        gold = QColor(palette["gold"])
        gold.setAlpha(15 if theme.is_dark() else 18)
        lower.setColorAt(0.0, gold)
        gold.setAlpha(0)
        lower.setColorAt(1.0, gold)
        painter.fillRect(rect, lower)
        # Fine paper fibres: sparse, low-contrast, never competing with the data.
        ink = QColor(palette["ink"])
        ink.setAlpha(11 if theme.is_dark() else 12)
        painter.setPen(QPen(ink, 1.0))
        step = 42
        for y in range(18, int(rect.height()), step):
            for x in range(18 + ((y // step) % 2) * 21, int(rect.width()), step):
                painter.drawPoint(x, y)
        painter.restore()
        # A fine paper edge keeps the rounded silhouette legible on themes
        # whose surrounding window colour is close to the sheet itself.
        outline = QPainterPath()
        outline.addRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), PAPER_RADIUS - 0.5, PAPER_RADIUS - 0.5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(palette["border"]), 1.0))
        painter.drawPath(outline)
        painter.end()


def _number(value) -> str:
    if value is None:
        return UNKNOWN
    return f"{float(value):.2f}"


def responsive_columns(
    available: int,
    minimum_width: int,
    candidates: tuple[int, ...],
    *,
    spacing: int = 0,
    preferred_width: int = 0,
) -> int:
    """Pick the widest candidate whose cells still show their full contents.

    ``minimum_width`` is the widest child's real minimum size hint. The optional
    preferred width keeps a grid readable before it reaches that hard limit;
    it never overrides the minimum-width guard.
    """

    slot_width = max(1, int(minimum_width), int(preferred_width))
    for columns in sorted(set(candidates), reverse=True):
        if columns < 1:
            continue
        needed = columns * slot_width + (columns - 1) * spacing
        if needed <= available:
            return columns
    return 1


def pity_text(stats: dict) -> str:
    """Never present a lower bound as an exact pity count."""

    if stats["status"] == "empty":
        return UNKNOWN
    if stats["status"] == "invalid":
        return _tr("记录异常", "Invalid records")
    if stats["status"] == "lower_bound":
        return _tr("≥{n}（缺更早记录）", "≥{n} (earlier history may be missing)").format(n=stats["current_pity"])
    count = stats["current_pity"]
    hard = stats["hard_pity"]
    if hard:
        text = f"{count} / {hard}"
        if stats["status"] == "debut_limit":
            text += _tr("（已达上限）", " (limit reached)")
        return text
    return str(count)


def pity_summary(stats, *, has_up: bool = False) -> str:
    """Lifetime pity sentence for a collapsed card (never range-filtered).

    The upstream wording is retained.  For ``lower_bound`` the local build
    additionally keeps the explicit ``≥N`` warning visible, because an
    incomplete import must not look like an exact counter.
    """
    value = vars(stats) if is_dataclass(stats) else dict(stats or {})
    status = str(value.get("status") or "empty")
    current = int(value.get("current_pity") or 0)
    hard = value.get("hard_pity")
    total = int(value.get("total") or 0)
    if status == "empty":
        return _tr("暂无破幕记录", "No Break Records yet")
    if status == "invalid":
        return _tr("已垫 {current} 抽，已超过 {hard} 抽保底，请核对记录",
                   "Recorded {current} pity pulls, beyond the {hard}-pull guarantee. Check the records."
                   ).format(current=current, hard=hard or 0)
    if status == "debut_limit":
        return _tr("已记录 {total} 抽，首演 {hard} 抽保底已达成",
                   "{total} pulls recorded; the {hard}-pull debut guarantee is reached.").format(
                       total=total, hard=hard or 0)
    parts = [_tr("已垫 {n} 抽", "{n} pulls since last guarantee reset").format(n=current)]
    remaining = value.get("remaining")
    if remaining is not None:
        parts.append((_tr("距 UP 保底 {n} 抽", "UP guarantee in {n}") if has_up
                      else _tr("距保底 {n} 抽", "Guarantee in {n}")).format(n=remaining))
    if has_up and value.get("since_any") is not None:
        parts.append(_tr("距上次五星 {n} 抽", "{n} pulls since any 5★").format(n=value["since_any"]))
    if value.get("history_error") or value.get("historyError"):
        parts.append(_tr("历史记录异常", "History anomaly"))
    if status == "lower_bound":
        parts.append(_tr("≥{n}（缺更早记录，真实垫抽可能更高）",
                         "≥{n} (earlier history missing; real pity may be higher)").format(n=current))
    return " · ".join(parts)


def latest_five_draws(card, limit: int = 3):
    """Newest five-star draws inside the currently filtered view."""
    stats = getattr(card, "stats", None)
    draws = list(getattr(stats, "top", []) or []) if stats is not None else []
    return [draw for draw in draws if getattr(draw, "rank", 0) == 5][:max(0, int(limit))]


def hide_pool_dialog(parent, names, is_hidden) -> list[str] | None:
    """Settings dialog for display-only pool hiding; returns chosen names."""
    dialog = QDialog(parent)
    dialog.setWindowTitle(_tr("隐藏卡池", "Hide pools"))
    layout = QVBoxLayout(dialog)
    note = QLabel(_tr("隐藏只影响卡池列表展示，不删除记录，也不改变总览、统计或导出。",
                      "Hiding only affects the pool list. Records, overview, statistics and export are unchanged."), dialog)
    note.setWordWrap(True)
    layout.addWidget(note)
    boxes: list[tuple[str, QCheckBox]] = []
    for name in names:
        box = QCheckBox(str(name), dialog)
        box.setObjectName("gachaHidePool")
        box.setChecked(not bool(is_hidden(name)))
        layout.addWidget(box)
        boxes.append((str(name), box))
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, dialog)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return [name for name, box in boxes if not box.isChecked()]


def display_pool_rows(summary: dict) -> list[list[str]]:
    rows = []
    for stats in summary["pools"]:
        rows.append([
            stats["pool_name"], str(stats["pulls"]), str(stats["five_stars"]),
            str(stats["up_five_stars"]), str(stats["four_stars"]),
            pity_text(stats), _number(stats["average_five_stars"]),
        ])
    return rows


def display_event_rows(summary: dict) -> list[list[str]]:
    rows = []
    for event in summary["five_star_events"]:
        if event["limited"]:
            result = _tr("UP", "UP") if event["is_up"] else _tr("未UP", "Off-rate")
        else:
            result = _tr("常驻", "Standard")
        rows.append([
            event["time"], event["pool_name"], event["name"], event.get("item_type", ""),
            result, str(event["five_pity"]),
            UNKNOWN if event.get("up_pity") is None else str(event["up_pity"]),
        ])
    return rows


def _search_text(value) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).casefold()


def event_result_key(event: dict) -> str:
    """Return the filtering key for a five-star result."""

    if not event.get("limited"):
        return "standard"
    return "up" if event.get("is_up") else "off"


def event_matches(
    event: dict, *, query: str = "", pool_id: str = "", result: str = "all",
) -> bool:
    """Match one five-star event without changing the original record order."""

    if pool_id and str(event.get("pool_id", "")) != str(pool_id):
        return False
    if result != "all" and event_result_key(event) != result:
        return False
    tokens = _search_text(query).split()
    if not tokens:
        return True
    haystack = _search_text(" ".join(str(event.get(field, "")) for field in (
        "name", "pool_name", "item_type", "time",
    )))
    return all(token in haystack for token in tokens)


def filter_five_star_events(
    events: list[dict], *, query: str = "", pool_id: str = "", result: str = "all",
) -> list[dict]:
    """Filter events for display only; aggregate statistics are never derived here."""

    return [
        event for event in (events or [])
        if event_matches(event, query=query, pool_id=pool_id, result=result)
    ]


class _SyncWorker(QThread):
    progress = Signal(str)
    completed = Signal(object)
    failed = Signal(str)

    def run(self):  # noqa: D401 - QThread entry point
        try:
            result = sync_all(
                progress=self.progress.emit, should_cancel=self.isInterruptionRequested,
            )
        except SilverGachaError as exc:
            if self.isInterruptionRequested():
                return
            self.failed.emit(str(exc))
        except Exception:
            if self.isInterruptionRequested():
                return
            self.failed.emit(_tr(
                "同步时发生意外错误，本机已有记录未改动。请稍后重试。",
                "Unexpected sync error. Existing local records were left unchanged.",
            ))
        else:
            if not self.isInterruptionRequested():
                self.completed.emit(result)



class LatestDrawChip(QFrame):
    """A compact newest-five-star entry that activates its pool card."""

    clicked = Signal(str)

    def __init__(self, draw, bridge=None, parent=None):
        super().__init__(parent)
        self.setObjectName("gachaLatestDrawChip")
        self.setProperty("characterName", str(draw.name))
        row = QHBoxLayout(self)
        row.setContentsMargins(5, 3, 6, 3)
        row.setSpacing(5)
        self.avatar = GachaAvatarBadge(self, size=26, circular=True)
        self.avatar.bind(bridge, str(draw.name), "avatar")
        row.addWidget(self.avatar)
        self.name_label = ElidedLabel(str(draw.name), self, reserve_width=True)
        self.name_label.setObjectName("gachaLatestDrawName")
        self.name_label.setMaximumWidth(92)
        self.name_label.setToolTip(str(draw.name))
        row.addWidget(self.name_label, 1)
        parts = [str(draw.name)]
        if getattr(draw, "day", None):
            parts.append(str(draw.day))
        if getattr(draw, "interval", None) is not None:
            parts.append(_tr("{n} 抽", "{n} pulls").format(n=draw.interval))
        self.full_title = " · ".join(parts)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(self.full_title + _tr(" · 点击展开当前卡池", " · Click to expand this pool"))
        self.setAccessibleName(self.full_title)
        self.apply_theme()

    def apply_theme(self, base: QColor | None = None) -> None:
        """Tint the chip against the surface it sits on (upstream #e9ba6c10)."""
        if base is None:
            base = QColor(theme.color("surface"))
        dark = theme.is_dark()
        background = _blend(QColor(base), QColor("#e9ba6c"), 0.07 if dark else 0.16)
        foreground = QColor("#f6d99f") if dark else QColor("#7a5516")
        self.setStyleSheet(
            f"QFrame#gachaLatestDrawChip {{ background: {background.name()}; border: none; border-radius: 13px; }}"
            f" QLabel#gachaLatestDrawName {{ color: {foreground.name()}; font-size: 12px; font-weight: 600;"
            " background: transparent; border: none; }"
        )

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(str(self.name_label.fullText()))
            event.accept()
            return
        super().mouseReleaseEvent(event)


class PoolMetricTile(QFrame):
    """Tinted metric block used by the pool card summary (upstream style)."""

    def __init__(self, key: str, caption: str, *, featured: bool = False, parent=None):
        super().__init__(parent)
        self.key = key
        self.featured = bool(featured)
        self._inline = False
        self._base = QColor(theme.color("surface"))
        self.setObjectName("gachaPoolMetric")
        self.setProperty("metric", key)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._layout = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self._layout.setContentsMargins(10, 7, 10, 8)
        self._layout.setSpacing(3)
        self.caption_label = QLabel(caption, self)
        self.caption_label.setObjectName("gachaPoolMetricCaption")
        self.caption_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.value_label = QLabel(UNKNOWN, self)
        self.value_label.setObjectName("gachaPoolMetricValue")
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._layout.addWidget(self.caption_label)
        self._layout.addWidget(self.value_label)
        theme.changed.connect(self._style)
        self._style()

    def set_value(self, text: str) -> None:
        self.value_label.setText(str(text))

    def set_base(self, base: QColor) -> None:
        self._base = QColor(base)
        self._style()

    def set_inline(self, inline: bool) -> None:
        """Lay the caption and value out on one row (expanded wide card)."""
        inline = bool(inline)
        if inline == self._inline:
            return
        self._inline = inline
        if inline:
            self._layout.setDirection(QBoxLayout.Direction.LeftToRight)
            self._layout.setContentsMargins(9, 7, 9, 7)
            self._layout.setSpacing(6)
            self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._layout.setStretch(0, 1)
        else:
            self._layout.setDirection(QBoxLayout.Direction.TopToBottom)
            self._layout.setContentsMargins(10, 7, 10, 8)
            self._layout.setSpacing(3)
            self.value_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self._layout.setStretch(0, 0)
        self._style()

    def _style(self, *_args) -> None:
        palette = gacha_palette()
        soft = palette["violet_soft"] if self.featured else palette["gold_soft"]
        top = _blend(QColor(palette["surface"]), QColor(soft), 0.70)
        bottom = QColor(palette["surface"])
        edge = QColor(palette["border_soft"])
        value = palette["violet"] if self.featured else palette["gold"]
        secondary = palette["muted_text"]
        size = 24 if self._inline else 28
        self.setStyleSheet(
            "QFrame#gachaPoolMetric {"
            f" background: qlineargradient(x1:0, y1:0, x2:1, y2:0.45, stop:0 {top.name()}, stop:1 {bottom.name()});"
            f" border: 1px solid {edge.name()}; border-radius: 12px; }}"
            "QLabel#gachaPoolMetricCaption {"
            f" color: {secondary}; font-size: 11px; background: transparent; border: none; }}"
            "QLabel#gachaPoolMetricValue {"
            f" color: {value}; font-size: {size}px; font-weight: 700; background: transparent; border: none; }}"
        )


class PoolHeaderButton(QPushButton):
    """Pool title row: bold title on the left, pull-count pill and chevron on the right.

    ``text()`` keeps the plain ``name  N 抽`` string for accessibility and
    tests; the pill and chevron are painted by the button itself.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("gachaPoolTitle")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFlat(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(32)
        self.setStyleSheet("QPushButton { background: transparent; border: none; padding: 0; }")
        self._title = ""
        self._count_text = ""
        self._expanded = False
        self._base = QColor(theme.color("surface"))

    def focusInEvent(self, event):  # noqa: N802 - Qt override
        super().focusInEvent(event)
        if event.reason() == Qt.FocusReason.MouseFocusReason:
            # Pointer users get the quiet card treatment, never an inset focus
            # rectangle. Keyboard traversal (Tab / Shift+Tab) still paints it.
            self.clearFocus()

    def set_content(self, title: str, count_text: str, expanded: bool) -> None:
        self._title = str(title)
        self._count_text = str(count_text)
        self._expanded = bool(expanded)
        self.update()

    def set_base(self, base: QColor) -> None:
        self._base = QColor(base)
        self.update()

    def sizeHint(self):  # noqa: N802 - Qt override
        return QSize(200, 32)

    def minimumSizeHint(self):  # noqa: N802 - Qt override
        return QSize(120, 32)

    def _title_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(17)
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def _pill_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(13 if self._expanded else 12)
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def paintEvent(self, event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rect = QRectF(self.rect())
        palette = gacha_palette()
        if self.hasFocus():
            ring = QColor(palette["violet"])
            ring.setAlpha(175)
            painter.setPen(QPen(ring, 1.4))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), 7.0, 7.0)
        center_y = rect.center().y()
        chevron = 7.0
        chevron_x = rect.right() - 4.0 - chevron / 2
        pen = QPen(QColor(palette["ink_secondary"]), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._expanded:
            painter.drawPolyline([
                QPointF(chevron_x - chevron / 2, center_y + 2.4),
                QPointF(chevron_x, center_y - 2.8),
                QPointF(chevron_x + chevron / 2, center_y + 2.4),
            ])
        else:
            painter.drawPolyline([
                QPointF(chevron_x - chevron / 2, center_y - 2.4),
                QPointF(chevron_x, center_y + 2.8),
                QPointF(chevron_x + chevron / 2, center_y - 2.4),
            ])
        pill_font = self._pill_font()
        pill_text_width = QFontMetrics(pill_font).horizontalAdvance(self._count_text)
        pill_width = pill_text_width + (10 if self._expanded else 20)
        pill_height = 22.0
        pill_right = chevron_x - chevron / 2 - 9.0
        pill_rect = QRectF(pill_right - pill_width, center_y - pill_height / 2, pill_width, pill_height)
        accent = QColor(palette["violet"])
        if not self._expanded:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_blend(QColor(palette["surface"]), QColor(palette["violet"]), 0.11))
            painter.drawRoundedRect(pill_rect, pill_height / 2, pill_height / 2)
        painter.setFont(pill_font)
        painter.setPen(accent)
        painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, self._count_text)
        title_font = self._title_font()
        painter.setFont(title_font)
        painter.setPen(QColor(palette["ink"]))
        title_left = rect.left() + 1.0
        title_width = max(0.0, pill_rect.left() - 8.0 - title_left)
        title = QFontMetrics(title_font).elidedText(self._title, Qt.TextElideMode.ElideRight, int(title_width))
        painter.drawText(QRectF(title_left, rect.top(), title_width, rect.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, title)
        painter.end()


class SilverPoolCard(QFrame):
    """Upstream-style pool card.

    Collapsed: title + pull-count pill, two tinted average tiles, the latest
    five-star chips and the lifetime pity line.  Expanded: the same card spans
    the whole grid row, moves the summary beside the title and hosts the shared
    analytics/history expansion inside its own frame.
    """

    clicked = Signal(str)

    def __init__(self, card, *, selected: bool = False, expanded: bool = False,
                 bridge=None, parent=None):
        super().__init__(parent)
        self.card = card
        self.selected = bool(selected)
        self.expanded = bool(expanded)
        self.bridge = bridge
        self.expansion_home: QWidget | None = None
        self._expansion: QWidget | None = None
        self._wide = False
        self._hover = False
        self._base = QColor(theme.color("surface"))
        self._tiles: list[PoolMetricTile] = []
        self.setObjectName("gachaSilverCard")
        self.setProperty("poolName", str(card.name))
        self.setProperty("selected", self.selected)
        self.setProperty("expanded", self.expanded)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAccessibleName(_tr("卡池：", "Pool: ") + str(card.name))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(15, 12, 15, 12)
        self._grid.setHorizontalSpacing(12)
        self._grid.setVerticalSpacing(10)

        self.title_button = PoolHeaderButton(self)
        self.title_button.clicked.connect(self._activate)
        self._grid.addWidget(self.title_button, 0, 0)
        type_text = pool_type_label(str(getattr(card, "pool_id", "")))
        self.type_label = QLabel(type_text, self)
        self.type_label.setObjectName("gachaPoolType")
        self.type_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.type_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._has_type_label = bool(type_text)
        if self._has_type_label:
            self.type_label.setAccessibleName(_tr("卡池类型：", "Pool type: ") + type_text)
        else:
            # Unknown pools keep their real record name and statistics, but do
            # not invent a family or expose an empty "Pool type:" label.
            self.type_label.setAccessibleName("")
            self.type_label.hide()

        self.summary_row = QWidget(self)
        self.summary_row.setObjectName("gachaPoolSummary")
        summary_layout = QHBoxLayout(self.summary_row)
        summary_layout.setContentsMargins(0, 0, 0, 0)
        summary_layout.setSpacing(8)
        self.metric_value: dict[str, QLabel] = {}
        view = card.view
        # Folded cards always describe the complete lifetime, never the selected range.
        tiles = [("avg5", _tr("平均五星", "Avg 5★"), gi.format_average(view.avg5), False)]
        if card.has_up:
            tiles.append(("avgUp", _tr("平均 UP", "Avg UP"), gi.format_average(view.average_up), True))
        else:
            tiles.append(("five", _tr("五星次数", "5★ count"), str(view.five_count), True))
        for key, caption, value, featured in tiles:
            tile = PoolMetricTile(key, caption, featured=featured, parent=self.summary_row)
            tile.set_value(value)
            summary_layout.addWidget(tile, 1)
            self.metric_value[key] = tile.value_label
            self._tiles.append(tile)
        self.metric_label = self.metric_value["avg5"]
        self._grid.addWidget(self.summary_row, 1, 0)

        self.recent_strip = QWidget(self)
        self.recent_strip.setObjectName("gachaRecentStrip")
        strip = QHBoxLayout(self.recent_strip)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(6)
        self.recent_caption = QLabel(_tr("最近五星", "Recent 5★"), self.recent_strip)
        self.recent_caption.setObjectName("gachaRecentCaption")
        strip.addWidget(self.recent_caption)
        self.chips: list[LatestDrawChip] = []
        recent = latest_five_draws(card, 3)
        for draw in recent:
            chip = LatestDrawChip(draw, bridge, self.recent_strip)
            chip.clicked.connect(self._activate)
            strip.addWidget(chip)
            self.chips.append(chip)
        if not recent:
            empty = QLabel(_tr("暂无记录", "No records yet"), self.recent_strip)
            empty.setObjectName("gachaRecentEmpty")
            strip.addWidget(empty)
        strip.addStretch(1)
        self._grid.addWidget(self.recent_strip, 2, 0)

        self.pity_label = QLabel(self)
        self.pity_label.setObjectName("gachaSilverCardPity")
        self.pity_label.setWordWrap(True)
        self._grid.addWidget(self.pity_label, 3, 0)
        self._grid.setColumnStretch(0, 1)

        theme.changed.connect(self._style)
        self.update_content()
        self._apply_layout()
        self._style()

    # -- content --------------------------------------------------------------
    def update_content(self) -> None:
        card = self.card
        count = card.view.total
        count_text = _tr("{n} 抽", "{n} pulls").format(n=gi.format_count(count))
        self.title_button.setText(f"{card.name}  {count_text}")
        self.title_button.set_content(str(card.name), count_text, self.expanded)
        self.title_button.setToolTip(_tr("卡池：", "Pool: ") + str(card.name) + f" · {count} {_tr('抽', 'pulls')}")
        self.title_button.setAccessibleName(
            f"{card.name}, {count} {_tr('抽', 'pulls')}, "
            + (_tr("已展开", "expanded") if self.expanded else _tr("已折叠", "collapsed")))
        self.pity_label.setText(pity_summary(card.full_view, has_up=card.has_up))
        self.pity_label.setToolTip(self.pity_label.text())
        self.recent_strip.setVisible(not self.expanded)

    def _activate(self, *_args) -> None:
        self.clicked.emit(str(self.card.name))

    def set_selected(self, selected: bool) -> None:
        selected = bool(selected)
        if selected == self.selected:
            return
        self.selected = selected
        self.setProperty("selected", self.selected)
        self._style()

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        if expanded == self.expanded:
            return
        self.expanded = expanded
        self.setProperty("expanded", self.expanded)
        self.update_content()
        self._apply_layout()

    def set_expansion(self, widget: QWidget | None) -> None:
        """Host the shared expansion widget in this card, or give it back."""
        if widget is not None:
            if self._expansion is not widget:
                self._expansion = widget
                widget.setParent(self)
            self._apply_layout()
            return
        if self._expansion is not None:
            old = self._expansion
            self._expansion = None
            home = self.expansion_home
            if home is not None and old.parent() is not home:
                old.hide()
                old.setParent(home)
            self._apply_layout()

    def _apply_layout(self) -> None:
        grid = self._grid
        while grid.count():
            grid.takeAt(0)
        expanded = self.expanded
        wide = expanded and self.width() >= POOL_HEADER_WIDE_MIN
        self._wide = wide
        for tile in self._tiles:
            tile.set_inline(wide)
        title = self.title_button
        if not expanded:
            grid.addWidget(title, 0, 0)
            row = 1
            if self._has_type_label:
                grid.addWidget(self.type_label, row, 0, Qt.AlignmentFlag.AlignLeft)
                row += 1
            grid.addWidget(self.summary_row, row, 0)
            grid.addWidget(self.recent_strip, row + 1, 0)
            grid.addWidget(self.pity_label, row + 2, 0)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 0)
            return
        self.recent_strip.hide()
        if wide:
            grid.addWidget(title, 0, 0)
            grid.addWidget(self.pity_label, 1, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(self.summary_row, 0, 1, 2, 1, Qt.AlignmentFlag.AlignVCenter)
            row = 2
            if self._has_type_label:
                # A full-width row for the type pill keeps it clear of both
                # header columns, so its English label never inflates the
                # card's minimum width.
                grid.addWidget(self.type_label, row, 0, 1, 2, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                row += 1
            grid.setColumnStretch(0, 3)
            grid.setColumnStretch(1, 2)
            if self._expansion is not None:
                grid.addWidget(self._expansion, row, 0, 1, 2)
        else:
            grid.addWidget(title, 0, 0)
            row = 1
            if self._has_type_label:
                grid.addWidget(self.type_label, row, 0, Qt.AlignmentFlag.AlignLeft)
                row += 1
            grid.addWidget(self.summary_row, row, 0)
            grid.addWidget(self.pity_label, row + 1, 0)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 0)
            if self._expansion is not None:
                grid.addWidget(self._expansion, row + 2, 0)

    def _style(self, *_args) -> None:
        palette = gacha_palette()
        base = QColor(palette["surface"])
        hover = QColor(palette["surface_raised"])
        violet = QColor(palette["violet"])
        selected = _blend(base, QColor(palette["violet_soft"]), 0.46)
        expanded_bg = _blend(base, QColor(palette["gold_soft"]), 0.16)
        hover_border = _blend(base, violet, 0.55)
        plain_border = QColor(palette["border"])
        badge_fg, badge_bg = pool_type_badge_colors(
            getattr(self.card, "pool_id", ""), palette,
        )
        if self.expanded:
            background = expanded_bg
            border = _blend(background, violet, 0.58)
        elif self.selected:
            background = selected
            border = hover_border
        elif self._hover:
            background = hover
            border = hover_border
        else:
            background = base
            border = plain_border
        self._base = background
        secondary = palette["ink_secondary"]
        self.setStyleSheet(
            f"QFrame#gachaSilverCard {{ background: {background.name()}; border: 1px solid {border.name()}; border-radius: 16px; }}"
            f" QLabel#gachaSilverCardPity {{ color: {secondary}; font-size: 12px; background: transparent; border: none; }}"
            f" QLabel#gachaRecentCaption, QLabel#gachaRecentEmpty {{ color: {secondary}; font-size: 12px; background: transparent; border: none; }}"
            f" QLabel#gachaPoolType {{ color: {badge_fg}; background: {badge_bg}; border: 1px solid {_blend(QColor(badge_bg), QColor(badge_fg), 0.22).name()}; border-radius: 8px; padding: 2px 8px; font-size: 11px; font-weight: 600; }}"
            " QWidget#gachaRecentStrip, QWidget#gachaPoolSummary { background: transparent; }"
        )
        for tile in self._tiles:
            tile.set_base(background)
        self.title_button.set_base(background)
        for chip in self.chips:
            chip.apply_theme(background)

    def enterEvent(self, event):  # noqa: N802 - Qt override
        self._hover = True
        self._style()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 - Qt override
        self._hover = False
        self._style()
        super().leaveEvent(event)

    def resizeEvent(self, event):  # noqa: N802 - Qt override
        super().resizeEvent(event)
        wide = self.expanded and self.width() >= POOL_HEADER_WIDE_MIN
        if wide != self._wide:
            self._apply_layout()

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(str(self.card.name))
            event.accept()
            return
        super().mouseReleaseEvent(event)


class HistoryFocusOverlay(QWidget):
    """Page-scoped modal layer that enlarges the *same* history view.

    The header and list are temporarily moved into the dialog panel rather
    than rebuilt, so the model, expanded rows, and current scroll offset are
    preserved.  Closing puts those widgets back into the pool expansion and
    restores keyboard focus to the zoom button.
    """

    closed = Signal()

    def __init__(self, page: "GachaPage"):
        super().__init__(page)
        self.page = page
        self.setObjectName("gachaHistoryOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QWidget#gachaHistoryOverlay { background-color: rgba(10, 9, 18, 195); }"
            f"QFrame#gachaHistoryFocusPanel {{ background-color: {OVERLAY_PANEL_COLOR};"
            " border: 1px solid rgba(206, 180, 223, 0.34); border-radius: 15px; }"
        )
        self.panel = QFrame(self)
        self.panel.setObjectName("gachaHistoryFocusPanel")
        self.panel.setAccessibleName("")
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(10)
        self._layout = layout
        self.saved_scroll = 0
        self._moved = False
        self.hide()

    @property
    def is_open(self) -> bool:
        return self._moved

    def place(self) -> None:
        """Cover the page and centre a 90vw / 920px panel with 46px margins."""
        self.setGeometry(self.page.rect())
        width = max(280, min(920, int(round(self.width() * 0.9))))
        height = max(240, self.height() - 92)
        x = max(0, (self.width() - width) // 2)
        y = max(0, (self.height() - height) // 2)
        self.panel.setGeometry(x, y, width, height)
        self.panel.raise_()

    def open(self) -> None:
        if self._moved:
            return
        page = self.page
        self.saved_scroll = page.history_view.verticalScrollBar().value()
        page.history_panel_layout.removeWidget(page.history_header)
        page.history_panel_layout.removeWidget(page.history_card)
        self._layout.addWidget(page.history_header)
        self._layout.addWidget(page.history_card, 1)
        page.history_header.show()
        page.history_card.show()
        page.history_view.setProperty("focusMode", True)
        page.history_view.setStyleSheet(
            "QListView { background: transparent; border: none; outline: none; font-size: 14px; }"
        )
        page.history_zoom_button.setText(_tr("收起记录", "Collapse"))
        page.history_zoom_button.setAccessibleName(_tr("收起抽卡记录", "Collapse pull history"))
        page.history_zoom_button.setChecked(True)
        title = page._card()
        name = str(title.name) if title is not None else ""
        page.history_title.setText(
            _tr("{name} · 抽卡记录", "{name} · Pull history").format(name=name)
        )
        self.panel.setAccessibleName(_tr("{name}抽卡记录", "{name} pull history").format(name=name))
        self._moved = True
        page._style_pool_panels(force=True)
        self.place()
        self.show()
        self.raise_()
        for widget in (page.history_view, page.history_view.viewport(), page.history_zoom_button,
                       page.history_five_button, page.history_all_button):
            widget.installEventFilter(self)
        page.history_view.setFocus(Qt.FocusReason.OtherFocusReason)
        QTimer.singleShot(0, self._restore_open_scroll)

    def _restore_open_scroll(self) -> None:
        if not self._moved:
            return
        bar = self.page.history_view.verticalScrollBar()
        bar.setValue(min(self.saved_scroll, bar.maximum()))

    def close(self) -> None:
        if not self._moved:
            return
        page = self.page
        for widget in (page.history_view, page.history_view.viewport(), page.history_zoom_button,
                       page.history_five_button, page.history_all_button):
            widget.removeEventFilter(self)
        self._layout.removeWidget(page.history_header)
        self._layout.removeWidget(page.history_card)
        page.history_header.setParent(page.history_panel)
        page.history_card.setParent(page.history_panel)
        page.history_panel_layout.addWidget(page.history_header)
        page.history_panel_layout.addWidget(page.history_card, 1)
        page.history_header.show()
        page.history_card.show()
        page.history_view.setProperty("focusMode", False)
        page.history_view.setStyleSheet(
            "QListView { background: transparent; border: none; outline: none; }"
        )
        page.history_zoom_button.setText(_tr("放大记录", "Zoom in"))
        page.history_zoom_button.setAccessibleName(_tr("放大抽卡记录", "Enlarge pull history"))
        page.history_zoom_button.setChecked(False)
        page.history_title.setText(_tr("抽卡记录", "Pull history"))
        self._moved = False
        page._style_pool_panels(force=True)
        self.hide()
        page.history_zoom_button.setFocus(Qt.FocusReason.OtherFocusReason)
        saved = self.saved_scroll
        QTimer.singleShot(0, lambda: page.history_view.verticalScrollBar().setValue(
            min(saved, page.history_view.verticalScrollBar().maximum())
        ))
        self.closed.emit()

    def focusables(self) -> list[QWidget]:
        page = self.page
        return [page.history_five_button, page.history_all_button,
                page.history_zoom_button, page.history_view]

    def eventFilter(self, watched, event):  # noqa: N802 - Qt override
        if self._moved and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self.close()
                return True
            if key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                widgets = self.focusables()
                current = QApplication.focusWidget()
                try:
                    index = widgets.index(current)
                except ValueError:
                    index = len(widgets) - 1
                delta = -1 if key == Qt.Key.Key_Backtab or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 1
                widgets[(index + delta) % len(widgets)].setFocus(Qt.FocusReason.TabFocusReason)
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):  # noqa: N802 - Qt override
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            local = self.panel.mapFrom(self, event.position().toPoint())
            if not self.panel.rect().contains(local):
                self.close()
                event.accept()
                return
        super().mouseReleaseEvent(event)


class GachaPage(CustomTab):
    """Silver analysis workspace over locally stored pulls.

    Syncing, importing, exporting and deletion remain explicit user actions;
    all analytics are derived from the local records and never write back.
    """

    add_after_default_tabs = True

    @property
    def name(self):
        return _tr("抽卡分析", "Gacha Analysis")

    def __init__(self, store: GachaStore | None = None, *, settings=None, preferences=None,
                 art_bridge=None):
        super().__init__()
        self.store = store if store is not None else GachaStore()
        self.preferences = preferences if preferences is not None else GachaPreferences()
        self.settings = settings if settings is not None else QSettings("ok-spa", "gacha")
        self.art_bridge = art_bridge
        if self.art_bridge is None:
            try:
                self.art_bridge = GachaArtBridge(None, self, online=bool(self.preferences.art_network))
            except Exception:
                # Artwork is optional; record analysis must work without cache access.
                self.art_bridge = None
        self._loaded = False
        self._sync_worker: _SyncWorker | None = None
        self._sync_cancelled = False
        self._summary: dict = gacha_analysis.summarise([])
        self._records: list[dict] = []
        self._all_cards: list[gi.SilverCard] = []
        self._cards: list[gi.SilverCard] = []
        self._card_by_name: dict[str, gi.SilverCard] = {}
        self._selected_pool: str | None = None
        self._expanded_pool: str | None = None
        self._pool_cards: list[SilverPoolCard] = []
        self._has_exportable = False
        self._last_rendered_uid: str | None = None
        self._building_cards = False
        self._pool_motion_token = 0
        self._pool_motion_timers: list[QTimer] = []
        self._pool_motion_callbacks: dict[QTimer, Callable[[], None]] = {}
        self._pool_anim_groups: list[QAbstractAnimation] = []
        self._pool_effects: dict[QWidget, QGraphicsOpacityEffect] = {}
        self._range_state = gi.apply_range(None, "all", today=gi.today_shanghai())
        self._history_mode_by_pool: dict[str, str] = {}
        self._build_ui()
        self._load_range_preference()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # -- construction ---------------------------------------------------------
    def _build_ui(self) -> None:
        self.content = _GachaPaperSurface(self.view)
        self.content.setObjectName("gachaContent")
        self.content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.vBoxLayout.addWidget(self.content, 1)
        root = QVBoxLayout(self.content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        self.hero = GachaHero(
            _tr("星轨回望", "Starlit Reckoning"),
            _tr(
                "每一抽，都是通往星海的轨迹。细读你的卡池记录、运气起伏与保底脉络。",
                "Every pull traces a path across the stars. Revisit your banners, luck and pity at a glance.",
            ),
            self.content,
        )
        self.hero.setObjectName("gachaHero")
        root.addWidget(self.hero)

        controls = Card(self.content)
        self.controls = controls
        controls.setObjectName("gachaControlsCard")
        controls_layout = QVBoxLayout(controls)
        controls_layout.setContentsMargins(14, 10, 14, 10)
        controls_layout.setSpacing(6)
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        bar.addWidget(Label(_tr("账号", "Account"), "secondary", controls))
        self.account_box = QComboBox(controls)
        self.account_box.setObjectName("gachaAccount")
        self.account_box.setMinimumWidth(170)
        self.account_box.currentIndexChanged.connect(self._on_account_changed)
        bar.addWidget(self.account_box, 1)
        self.refresh_button = QToolButton(controls)
        self.refresh_button.setObjectName("gachaRefresh")
        self.refresh_button.setText(_tr("刷新数据", "Refresh"))
        self.refresh_button.setToolTip(_tr("同步官方记录并重新读取本机记录", "Sync official records and reload local data"))
        # Upstream's refresh control fetches fresh official records; keeping
        # the local reload in refresh() is only the rendering path used after
        # sync/import/removal and by tests.
        self.refresh_button.clicked.connect(self.start_sync)
        bar.addWidget(self.refresh_button)
        self.settings_button = QToolButton(controls)
        self.settings_button.setObjectName("gachaSettings")
        # Let Qt draw the InstantPopup indicator: appending a "▾" glyph as well
        # produced a second, clipped arrow at the right edge of the button.
        self.settings_button.setText(_tr("显示设置", "Display"))
        self.settings_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.settings_button)
        menu.setObjectName("gachaSettingsMenu")
        self.hide_pools_action = QAction(_tr("隐藏卡池…", "Hide pools…"), menu)
        self.hide_pools_action.triggered.connect(self._open_hide_pools)
        menu.addAction(self.hide_pools_action)
        self.art_network_action = QAction(_tr("允许联网获取角色素材", "Allow online character artwork"), menu)
        self.art_network_action.setCheckable(True)
        self.art_network_action.setChecked(bool(self.preferences.art_network))
        self.art_network_action.toggled.connect(self._set_art_network)
        menu.addAction(self.art_network_action)
        self.reduced_motion_action = QAction(_tr("减少动态效果", "Reduce motion"), menu)
        self.reduced_motion_action.setCheckable(True)
        self.reduced_motion_action.setChecked(bool(self.preferences.reduced_motion()))
        self.reduced_motion_action.toggled.connect(self._set_reduced_motion)
        menu.addAction(self.reduced_motion_action)
        menu.addSeparator()
        self.import_action = QAction(_tr("导入 JSON…", "Import JSON…"), menu)
        self.import_action.setObjectName("gachaImportAction")
        self.import_action.triggered.connect(self.import_records)
        menu.addAction(self.import_action)
        self.export_action = QAction(_tr("导出当前账号 JSON…", "Export current account JSON…"), menu)
        self.export_action.setObjectName("gachaExportAction")
        self.export_action.triggered.connect(self.export_records)
        menu.addAction(self.export_action)
        self.remove_action = QAction(_tr("删除本机记录…", "Delete local records…"), menu)
        self.remove_action.setObjectName("gachaRemoveAction")
        self.remove_action.triggered.connect(self.remove_records)
        menu.addAction(self.remove_action)
        self.settings_button.setMenu(menu)
        bar.addWidget(self.settings_button)
        self._style_top_buttons()
        controls_layout.addLayout(bar)

        self.status = Label(
            _tr(
                "尚未读取本机记录。可同步官方记录，或导入 NekoGame / UIGF 风格的 JSON。",
                "No local records loaded yet. Sync official records or import NekoGame / UIGF-style JSON.",
            ),
            "secondary", self.content, word_wrap=True,
        )
        self.status.setParent(controls)
        self.status.setObjectName("gachaStatus")
        controls_layout.addWidget(self.status)
        root.addWidget(controls)

        self.error_state = GachaEmptyState(
            _tr("暂时无法读取这个账号的记录", "This account's records could not be read"),
            _tr(
                "本机文件保持原样。请查看上方状态提示，检查文件权限或稍后重试；"
                "也可以先备份原文件，再删除该账号的本机记录并重新同步。",
                "The local file is untouched. Check the status above for the cause, file "
                "permissions, or try again later. You can also back up the original file, "
                "delete this account's local records, and sync again.",
            ),
            self.content,
        )
        self.error_state.setObjectName("gachaReadError")
        self.error_state.hide()
        root.addWidget(self.error_state)

        self.range_bar = GachaFilterBar(self.content)
        self.range_bar.rangeChanged.connect(self._on_range_changed)
        self.range_bar.overviewToggled.connect(self._toggle_overview)
        root.addWidget(self.range_bar)

        self.overview = GachaOverview(self.content)
        self._overview_body = self.overview
        root.addWidget(self.overview)
        self._overview_expanded = True
        self._toggle_overview()

        # Legacy metric names stay as read-only summary aliases for existing
        # accessibility/state assertions; the new overview is the visible view.
        self.stats_row = self.overview
        self.total_label = self.overview.cells["total"]
        self.five_label = self.overview.cells["five"]
        self.average_label = self.overview.cells["avg5"]
        self.average_up_label = self.overview.cells["avg_up"]
        self.limited_label = QLabel(UNKNOWN, self.content)
        self.limited_label.hide()
        self.limited_caption = QLabel(_tr("总览含全部稀有度与参考折算", "Overview includes all rarities and reference conversion"),
                                      self.content)
        self.limited_caption.hide()

        self.pools_header = QWidget(self.content)
        self.pools_header.setObjectName("gachaPoolsHeader")
        header_layout = QHBoxLayout(self.pools_header)
        header_layout.setContentsMargins(0, 2, 0, 0)
        self.pools_title = Label(_tr("卡池一览", "Pool overview"), "secondary", self.pools_header)
        header_layout.addWidget(self.pools_title)
        self.pools_caption = Label(_tr("点击展开卡池 · 卡片指标按所选时间范围重算", "Select a pool · card metrics follow the selected range"),
                                   "caption", self.pools_header)
        self.pools_caption.setWordWrap(True)
        header_layout.addWidget(self.pools_caption, 1)
        self.pool_header = self.pools_header
        root.addWidget(self.pools_header)

        self.pool_card = QWidget(self.content)
        self.pool_card.setObjectName("gachaSilverPools")
        self.pool_grid = QGridLayout(self.pool_card)
        self.pool_grid.setContentsMargins(0, 0, 0, 0)
        self.pool_grid.setHorizontalSpacing(12)
        self.pool_grid.setVerticalSpacing(12)
        root.addWidget(self.pool_card)

        self.pool_nav = QWidget(self.content)
        self.pool_nav.setObjectName("gachaPoolNav")
        self._pool_nav_layout = QHBoxLayout(self.pool_nav)
        self._pool_nav_layout.setContentsMargins(8, 0, 8, 0)
        self._pool_nav_layout.setSpacing(6)
        self.pool_nav.hide()
        root.addWidget(self.pool_nav)

        self.analysis_grid = QGridLayout()
        self.analysis_grid.setSpacing(10)
        self.rating_panel = RatingPanel(self.content)
        self.trend_panel = TrendPanel(self.content)
        self.analysis_grid.addWidget(self.rating_panel, 0, 0)
        self.analysis_grid.addWidget(self.trend_panel, 0, 1)
        self.analysis_grid.setColumnStretch(0, 1)
        self.analysis_grid.setColumnStretch(1, 1)
        root.addLayout(self.analysis_grid)

        self.odds_host = QWidget(self.content)
        self.odds_host.setObjectName("gachaOddsHost")
        self._odds_layout = QVBoxLayout(self.odds_host)
        self._odds_layout.setContentsMargins(0, 0, 0, 0)
        self.odds_panel = None
        root.addWidget(self.odds_host)

        self.history_header = QWidget(self.content)
        self.history_header.setObjectName("gachaHistoryHeader")
        history_head_layout = QHBoxLayout(self.history_header)
        history_head_layout.setContentsMargins(0, 0, 0, 0)
        history_head_layout.setSpacing(8)
        self.history_title = Label(_tr("抽卡记录", "Pull history"), "secondary", self.history_header)
        history_head_layout.addWidget(self.history_title)
        history_head_layout.addStretch(1)
        self.history_five_button = QPushButton(_tr("五星记录", "5★"), self.history_header)
        self.history_five_button.setObjectName("gachaHistoryModeTop")
        self.history_five_button.setAccessibleName(_tr("仅显示五星记录", "Show five-star records only"))
        self.history_five_button.setCheckable(True)
        self.history_five_button.setChecked(True)
        self.history_all_button = QPushButton(_tr("全部记录", "All"), self.history_header)
        self.history_all_button.setObjectName("gachaHistoryModeAll")
        self.history_all_button.setAccessibleName(_tr("显示全部记录", "Show all records"))
        self.history_all_button.setCheckable(True)
        self.history_all_button.clicked.connect(lambda: self._set_history_mode("all"))
        self.history_five_button.clicked.connect(lambda: self._set_history_mode("top"))
        history_head_layout.addWidget(self.history_all_button)
        history_head_layout.addWidget(self.history_five_button)
        self.history_zoom_button = QPushButton(_tr("放大记录", "Zoom in"), self.history_header)
        self.history_zoom_button.setObjectName("gachaHistoryZoom")
        self.history_zoom_button.setCheckable(True)
        self.history_zoom_button.setAccessibleName(_tr("放大抽卡记录", "Enlarge pull history"))
        self.history_zoom_button.clicked.connect(self._toggle_history_focus)
        history_head_layout.addWidget(self.history_zoom_button)
        self.events_header = self.history_header
        root.addWidget(self.history_header)

        self.history_card = Card(self.content)
        self.history_card.setObjectName("gachaHistoryCard")
        self.history_card.setStyleSheet("QWidget#gachaHistoryCard { background: transparent; border: none; }")
        history_card_layout = QVBoxLayout(self.history_card)
        history_card_layout.setContentsMargins(2, 0, 2, 0)
        self.history_view = GachaHistoryView(self.history_card, bridge=self.art_bridge)
        self.history_view.setMinimumHeight(340)
        self.history_view.set_mode("top")
        history_card_layout.addWidget(self.history_view)
        self.event_card = self.history_card
        root.addWidget(self.history_card)

        self.expansion = QWidget(self.content)
        self.expansion.setObjectName("gachaPoolExpansion")
        self.expansion_layout = QVBoxLayout(self.expansion)
        self.expansion_layout.setContentsMargins(0, 10, 0, 0)
        self.expansion_layout.setSpacing(10)
        root.removeItem(self.analysis_grid)
        self.analysis_grid.removeWidget(self.rating_panel)
        self.analysis_grid.removeWidget(self.trend_panel)
        # Left column of the expanded card: analytical tabs and their pages.
        self.analytics_panel = QFrame(self.expansion)
        self.analytics_panel.setObjectName("gachaPoolAnalytics")
        analytics_layout = QVBoxLayout(self.analytics_panel)
        analytics_layout.setContentsMargins(10, 8, 10, 8)
        analytics_layout.setSpacing(8)
        self.insight_tabs = QWidget(self.analytics_panel)
        self.insight_tabs.setObjectName("gachaInsightTabs")
        tabs_layout = QVBoxLayout(self.insight_tabs)
        tabs_layout.setContentsMargins(0, 0, 0, 0)
        tabs_layout.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(4)
        self._insight_group = QButtonGroup(self)
        self._insight_group.setExclusive(True)
        self.insight_buttons: dict[str, QPushButton] = {}
        # QStackedWidget pages must keep their layouts referenced for the
        # lifetime of the page; otherwise the empty page can outlive its
        # layout and the analytical panels stay at their 100x30 default size.
        self._insight_pages: dict[str, QWidget] = {}
        self._insight_page_layouts: dict[str, QVBoxLayout] = {}
        for mode, zh, en in (("score", "手气评分", "Luck rating"),
                             ("trend", "抽卡趋势", "Draw trend"),
                             ("odds", "出货预估", "Drop odds")):
            button = QPushButton(_tr(zh, en), self.insight_tabs)
            button.setObjectName("gachaInsightTabs")
            button.setProperty("insight", mode)
            button.setCheckable(True)
            button.setAccessibleName(_tr(zh, en))
            button.clicked.connect(lambda _checked=False, value=mode: self._switch_insight(value))
            self._insight_group.addButton(button)
            self.insight_buttons[mode] = button
            row.addWidget(button)
        row.addStretch(1)
        tabs_layout.addLayout(row)
        self.insight_stack = QStackedWidget(self.insight_tabs)
        self.insight_stack.setObjectName("gachaInsightStack")
        # Hidden stack pages (the forecast panel is the widest one) must not
        # dictate the expanded card's minimum width; the visible page still
        # fills the whole column.
        self.insight_stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        for mode, panel in (("score", self.rating_panel), ("trend", self.trend_panel),
                            ("odds", self.odds_host)):
            page = QWidget(self.insight_stack)
            page.setObjectName("gachaInsightPage")
            page.setProperty("insight", mode)
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(0, 0, 0, 0)
            page_layout.addWidget(panel)
            self.insight_stack.addWidget(page)
            self._insight_pages[mode] = page
            self._insight_page_layouts[mode] = page_layout
        tabs_layout.addWidget(self.insight_stack, 1)
        analytics_layout.addWidget(self.insight_tabs, 1)
        # Right column of the expanded card: pull history list and its header.
        self.history_panel = QFrame(self.expansion)
        self.history_panel.setObjectName("gachaPoolHistory")
        self.history_panel_layout = QVBoxLayout(self.history_panel)
        self.history_panel_layout.setContentsMargins(10, 8, 10, 8)
        self.history_panel_layout.setSpacing(8)
        for widget in (self.history_header, self.history_card):
            root.removeWidget(widget)
            widget.setParent(self.history_panel)
        self.history_panel_layout.addWidget(self.history_header)
        self.history_panel_layout.addWidget(self.history_card, 1)
        self.expansion_layout.addWidget(self.analytics_panel)
        self.expansion_layout.addWidget(self.history_panel)
        root.removeWidget(self.odds_host)
        self.insight_mode = "score"
        self._insight_by_pool: dict[str, str] = {}
        self.set_insight("score", remember=False)
        self.expansion.hide()
        self._history_overlay = HistoryFocusOverlay(self)
        theme.changed.connect(self._on_theme_changed)

        self.footnote = Label(
            _tr(
                "「出金间隔」按卡池内每抽累计，出五星后归零；限定 UP 卡池的 UP 间隔只在抽到 UP 五星后归零，并显示与上次五星的间隔。"
                "首演池满 50 抽后不再累计。显示「≥」表示记录起点未知，真实垫抽可能更高；记录矛盾时只提示异常，不给出垫抽结论。"
                "卡池总数、最近五星与折叠/展开指标按所选时间范围重算；保底进度与全量保底文案仍按完整生涯记录计算。出货概率为参考模型或个人拟合估算，并非官方数据；"
                "折算按 160 反应釜晶体 / 抽的 1.0 口径，仅作参考。",
                "Pulls-per-5★ counts every pull in a pool and resets on any 5★; UP intervals reset only on an UP 5★ "
                "and the gap since any 5★ is shown too. The 50-pull debut pool stops at its limit. ≥ marks unknown "
                "earlier history, so real pity may be higher; contradictory records are flagged instead of concluding pity. "
                "Pool totals, recent 5★ chips and folded/expanded metrics follow the selected range; pity progress "
                "and lifetime pity text always use the complete history. Drop odds are reference or personal-fit estimates, not official data; "
                "crystal conversion uses the 160-per-pull 1.0 baseline for reference only.",
            ),
            "caption", self.content, word_wrap=True,
        )
        self.footnote.setObjectName("gachaFootnote")
        self.footnote.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.footnote)
        root.addStretch(1)
        self._data_widgets = (self.range_bar, self.overview, self.pools_header, self.pool_card, self.footnote)
        self._style_page_surface()

    # -- range / breakdown ----------------------------------------------------
    def _load_range_preference(self) -> None:
        raw = self.settings.value("gacha/silver_range")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                raw = None
        fallback = gi.apply_range(None, "all", today=gi.today_shanghai())
        state = gi.parse_range_preference(raw if isinstance(raw, dict) else None, fallback, gi.today_shanghai())
        self.range_bar.set_preset(state.preset, state.active.start, state.active.end, emit=False)
        self._range_state = self.range_bar.state

    def _save_range_preference(self) -> None:
        state = self._range_state
        if state is None or state.error or not state.active.valid:
            return
        payload = {"preset": state.preset, "start": state.active.start, "end": state.active.end}
        self.settings.setValue("gacha/silver_range", json.dumps(payload, ensure_ascii=False))

    def _on_range_changed(self, state) -> None:
        if state is None or state.error or not state.active.valid:
            return
        self._range_state = state
        self._save_range_preference()
        if self._loaded and not self.error_state.isVisible():
            self._apply_range()

    def _toggle_overview(self) -> None:
        self._overview_expanded = not self._overview_expanded
        self.overview.setVisible(self._overview_expanded)
        self.range_bar.toggle_text(self._overview_expanded)

    def _open_hide_pools(self) -> None:
        cards = list(getattr(self, "_all_cards", []) or [])
        if not cards:
            return
        names = [str(card.name) for card in cards]
        chosen = hide_pool_dialog(
            self, names, lambda name: self.preferences.is_hidden(name))
        if chosen is None:
            return
        for name in names:
            self.preferences.set_hidden(name, name in chosen)
        if self._selected_pool in chosen:
            self._selected_pool = None
        if self._expanded_pool in chosen:
            self._expanded_pool = None
        self._apply_range()

    def _set_art_network(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self.art_bridge is None or isinstance(self.art_bridge, GachaArtBridge):
            old = self.art_bridge
            if old is not None:
                old.close()
            try:
                self.art_bridge = GachaArtBridge(None, self, online=enabled)
            except Exception:
                self.art_bridge = None
            self.history_view.set_bridge(self.art_bridge)
            # bridge 的 store 是唯一事实来源：开关与偏好跟随实际生效的 allow_network。
            actual = bool(getattr(getattr(self.art_bridge, "store", None), "allow_network", False))
            self.preferences.set_art_network(actual)
            if self.art_network_action.isChecked() != actual:
                self.art_network_action.blockSignals(True)
                self.art_network_action.setChecked(actual)
                self.art_network_action.blockSignals(False)
            if self._loaded:
                self._apply_range()
        else:
            # 注入的自定义 bridge 由注入方决定网络策略，这里只记录偏好。
            self.preferences.set_art_network(enabled)

    def _set_reduced_motion(self, enabled: bool) -> None:
        self.preferences.set_reduced_motion(bool(enabled))
        self.content.setProperty("reducedMotion", bool(enabled))
        self.history_view.setProperty("reducedMotion", bool(enabled))
        self.history_view.viewport().update()
        if enabled and getattr(self, "_pool_cards", None):
            self._clear_pool_motion()
            for card in self._pool_cards:
                if self._expanded_pool is not None and str(card.card.name) != self._expanded_pool:
                    card.hide()
                    card.resize(0, 0)
                else:
                    card.show()
            self._arrange_pool_cards(force=True)
            self._refresh_pool_layout()

    def _apply_range(self) -> None:
        if self._building_cards:
            return
        self._building_cards = True
        try:
            state = self._range_state
            active = state.active if state is not None and state.active.valid else gi.DateRange()
            start, end = active.start, active.end
            cards = gi.build_silver_cards(self._records, start, end)
            # 与上游一致：范围内 0 抽的卡池仍保留卡片（0 抽 / — / 暂无记录 / 保底取全量），
            # 不因所选区间没有记录而隐藏整个卡池。
            self._all_cards = list(cards)
            visible = [card for card in self._all_cards if not self.preferences.is_hidden(str(card.name))]
            self._cards = visible
            self._card_by_name = {str(card.name): card for card in visible}
            filtered = gi.filter_records(self._records, start, end)
            overview = gi.overview_metrics(filtered, self._all_cards)
            self._overview = overview
            self.overview.set_overview(overview)
            self.range_bar.set_result(overview.total, bool(self._records))
            self._has_exportable = bool(self._records)
            self._render_pool_cards(visible)
            if self._selected_pool not in self._card_by_name:
                self._selected_pool = str(visible[0].name) if visible else None
                if self._expanded_pool not in self._card_by_name:
                    self._expanded_pool = None
            self._render_detail()
            self._refresh_control_states()
        finally:
            self._building_cards = False

    def _render_pool_cards(self, cards) -> None:
        self._clear_pool_motion()
        while self.pool_grid.count():
            item = self.pool_grid.takeAt(0)
            widget = item.widget()
            if isinstance(widget, SilverPoolCard):
                widget.set_expansion(None)
                widget.hide()
                widget.deleteLater()
        self._pool_cards = []
        names = {str(card.name) for card in cards}
        if self._expanded_pool not in names:
            self._expanded_pool = None
        for card in cards:
            name = str(card.name)
            widget = SilverPoolCard(
                card, selected=name == self._selected_pool, expanded=name == self._expanded_pool,
                bridge=self.art_bridge, parent=self.pool_card)
            widget.clicked.connect(self._select_pool)
            self._pool_cards.append(widget)
        self.pool_card.setVisible(bool(cards))
        self.pools_header.setVisible(bool(cards))
        self._host_expansion()
        self._arrange_pool_cards(force=True)
        if self._expanded_pool is not None:
            for widget in self._pool_cards:
                if str(widget.card.name) != self._expanded_pool:
                    self._drop_pool_opacity(widget)
                    widget.hide()
                    widget.resize(0, 0)
        self._render_pool_nav()
        if not cards:
            self.expansion.hide()

    def _host_expansion(self) -> None:
        """Move the shared analytics/history expansion into the expanded card."""
        cards = getattr(self, "_pool_cards", [])
        target = next((w for w in cards if w.expanded and str(w.card.name) == self._expanded_pool), None)
        for widget in cards:
            # The parking spot is the page content, never the expansion itself:
            # while hosted, the expansion is a child of one of these cards and
            # re-parenting a widget under its own descendant corrupts Qt's
            # child list (the UI thread never returns from setParent).
            widget.expansion_home = self.content
            if widget is not target:
                widget.set_expansion(None)
        if target is not None:
            target.set_expansion(self.expansion)
        else:
            self.expansion.hide()
            self.expansion.setParent(self.content)

    # -- pool focus motion ----------------------------------------------------
    POOL_FADE_OUT_MS = 95
    POOL_FOCUS_DELAY_MS = 55
    POOL_REVEAL_MS = 145
    POOL_RETURN_DELAY_MS = 35
    POOL_RETURN_MS = 155

    def _pool_motion_live(self, token: int, *targets: QWidget) -> bool:
        """Whether a deferred animation still owns live Qt objects on this page."""
        if not isValid(self) or token != self._pool_motion_token:
            return False
        return all(target is not None and isValid(target) for target in targets)

    def _schedule_pool_motion(self, delay: int, callback: Callable[[], None]) -> None:
        """Delay a launch on a timer owned by the page so teardown can cancel it."""
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._on_pool_motion_timeout)
        self._pool_motion_timers.append(timer)
        self._pool_motion_callbacks[timer] = callback
        timer.start(max(0, int(delay)))

    def _on_pool_motion_timeout(self) -> None:
        timer = self.sender()
        if not isinstance(timer, QTimer):
            return
        if timer in self._pool_motion_timers:
            self._pool_motion_timers.remove(timer)
        callback = self._pool_motion_callbacks.pop(timer, None)
        if isValid(timer):
            timer.deleteLater()
        if callback is not None:
            # Deliberately not caught: real errors inside animation callbacks
            # must stay visible instead of being mistaken for teardown noise.
            callback()

    def _clear_pool_motion(self) -> None:
        """Stop pending fades and delayed launches, restoring normal paint state."""
        self._pool_motion_token = int(getattr(self, "_pool_motion_token", 0)) + 1
        for timer in list(getattr(self, "_pool_motion_timers", [])):
            if isValid(timer):
                timer.stop()
                timer.deleteLater()
        self._pool_motion_timers = []
        self._pool_motion_callbacks = {}
        for animation in list(getattr(self, "_pool_anim_groups", [])):
            if isValid(animation):
                animation.stop()
                animation.deleteLater()
        self._pool_anim_groups = []
        for widget in list(getattr(self, "_pool_effects", {})):
            if isValid(widget):
                widget.setGraphicsEffect(None)
                widget.setMaximumHeight(QWIDGETSIZE_MAX)
        self._pool_effects = {}
        expansion = getattr(self, "expansion", None)
        if expansion is not None and isValid(expansion):
            expansion.setGraphicsEffect(None)
            expansion.setMaximumHeight(QWIDGETSIZE_MAX)

    def _pool_opacity(self, widget: QWidget) -> QGraphicsOpacityEffect:
        effect = self._pool_effects.get(widget)
        if effect is None:
            effect = QGraphicsOpacityEffect(widget)
            effect.setOpacity(1.0)
            widget.setGraphicsEffect(effect)
            self._pool_effects[widget] = effect
        return effect

    def _drop_pool_opacity(self, widget: QWidget) -> None:
        self._pool_effects.pop(widget, None)
        if not isValid(widget):
            return
        widget.setMaximumHeight(QWIDGETSIZE_MAX)
        widget.setGraphicsEffect(None)

    def _refresh_pool_layout(self) -> None:
        """Recompute the card grid immediately after a focus animation ends."""
        parent = self.expansion.parentWidget()
        if isinstance(parent, SilverPoolCard) and parent.expanded:
            # The expansion was clamped to zero height for the reveal.  Qt can
            # retain that size hint in the card's grid after maximumHeight is
            # restored, so rebuild the card layout before measuring the row.
            parent._apply_layout()
        widgets = [self.expansion]
        if parent is not None:
            widgets.insert(0, parent)
        widgets.append(self.pool_card)
        for widget in widgets:
            widget_layout = widget.layout()
            if widget_layout is not None:
                widget_layout.invalidate()
                widget_layout.activate()
            widget.updateGeometry()
        # Re-add the cards only after the expanded card's fresh size hint is
        # available, so the outer grid cannot keep the collapsed row height.
        self._arrange_pool_cards(force=True)
        self.pool_grid.invalidate()
        self.pool_grid.activate()
        self.pool_card.updateGeometry()
        layout = self.content.layout()
        if layout is not None:
            layout.invalidate()
            layout.activate()
        self.content.updateGeometry()

    def _start_pool_group(self, group: QParallelAnimationGroup) -> None:
        if group.animationCount() == 0:
            group.deleteLater()
            return
        self._pool_anim_groups.append(group)

        def finished() -> None:
            if group in self._pool_anim_groups:
                self._pool_anim_groups.remove(group)
            group.deleteLater()

        group.finished.connect(finished)
        group.start()

    def _fade_out_pool_cards(self, cards: list, token: int) -> None:
        if not self._pool_motion_live(token, *cards):
            return
        group = QParallelAnimationGroup(self)
        for card in cards:
            if not card.isVisible():
                continue
            effect = self._pool_opacity(card)
            effect.setOpacity(1.0)
            fade = QPropertyAnimation(effect, b"opacity", group)
            fade.setDuration(self.POOL_FADE_OUT_MS)
            fade.setStartValue(1.0)
            fade.setEndValue(0.0)
            fade.setEasingCurve(QEasingCurve.Type.OutCubic)
            group.addAnimation(fade)
            fold = QPropertyAnimation(card, b"maximumHeight", group)
            fold.setDuration(self.POOL_FADE_OUT_MS)
            fold.setStartValue(max(0, card.height()))
            fold.setEndValue(0)
            fold.setEasingCurve(QEasingCurve.Type.InOutCubic)
            group.addAnimation(fold)

        def done() -> None:
            if not self._pool_motion_live(token, *cards):
                return
            for card in cards:
                self._drop_pool_opacity(card)
                card.hide()
                # Hidden widgets are ignored by Qt layouts and keep their old
                # (possibly full-row expanded) width across later page resizes.
                card.resize(0, 0)
            self._arrange_pool_cards(force=True)
            self._refresh_pool_layout()

        group.finished.connect(done)
        self._start_pool_group(group)

    def _hold_cards_for_return(self, cards: list) -> dict:
        heights = {}
        self.pool_grid.activate()
        self.pool_card.updateGeometry()
        for card in cards:
            heights[card] = max(160, card.sizeHint().height())
            self._pool_opacity(card).setOpacity(0.0)
            card.setMaximumHeight(0)
        return heights

    def _reveal_pool_cards(self, heights: dict, token: int, delay: int) -> None:
        def launch() -> None:
            if not self._pool_motion_live(token, *heights):
                return
            group = QParallelAnimationGroup(self)
            for card, natural in heights.items():
                if card not in self._pool_cards:
                    continue
                effect = self._pool_opacity(card)
                fade = QPropertyAnimation(effect, b"opacity", group)
                fade.setDuration(self.POOL_RETURN_MS)
                fade.setStartValue(0.0)
                fade.setEndValue(1.0)
                fade.setEasingCurve(QEasingCurve.Type.OutCubic)
                group.addAnimation(fade)
                unfold = QPropertyAnimation(card, b"maximumHeight", group)
                unfold.setDuration(self.POOL_RETURN_MS)
                unfold.setStartValue(0)
                unfold.setEndValue(int(natural))
                unfold.setEasingCurve(QEasingCurve.Type.OutCubic)
                group.addAnimation(unfold)

            def done() -> None:
                if not self._pool_motion_live(token, *heights):
                    return
                for card in heights:
                    self._drop_pool_opacity(card)
                self._arrange_pool_cards(force=True)
                self._refresh_pool_layout()

            group.finished.connect(done)
            self._start_pool_group(group)

        self._schedule_pool_motion(max(0, int(delay)), launch)

    def _reveal_focus_expansion(self, token: int) -> None:
        expansion = self.expansion
        if not expansion.isVisible():
            return
        natural = max(180, expansion.sizeHint().height())
        self._pool_opacity(expansion).setOpacity(0.0)
        expansion.setMaximumHeight(0)

        def launch() -> None:
            if not self._pool_motion_live(token, expansion) or not expansion.isVisible():
                return
            group = QParallelAnimationGroup(self)
            effect = self._pool_opacity(expansion)
            fade = QPropertyAnimation(effect, b"opacity", group)
            fade.setDuration(self.POOL_REVEAL_MS)
            fade.setStartValue(0.0)
            fade.setEndValue(1.0)
            fade.setEasingCurve(QEasingCurve.Type.OutCubic)
            group.addAnimation(fade)
            unfold = QPropertyAnimation(expansion, b"maximumHeight", group)
            unfold.setDuration(self.POOL_REVEAL_MS)
            unfold.setStartValue(0)
            unfold.setEndValue(int(natural))
            unfold.setEasingCurve(QEasingCurve.Type.OutCubic)
            group.addAnimation(unfold)

            def done() -> None:
                if not self._pool_motion_live(token, expansion):
                    return
                self._drop_pool_opacity(expansion)
                self._arrange_pool_cards(force=True)
                self._refresh_pool_layout()

            group.finished.connect(done)
            self._start_pool_group(group)

        self._schedule_pool_motion(self.POOL_FOCUS_DELAY_MS, launch)

    def _render_pool_nav(self) -> None:
        while self._pool_nav_layout.count():
            item = self._pool_nav_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        expanded = self._expanded_pool
        others = [w for w in self._pool_cards if str(w.card.name) != expanded]
        if expanded is None or not others:
            self.pool_nav.hide()
            return
        hint = QLabel(_tr("切换卡池", "Switch pool"), self.pool_nav)
        hint.setObjectName("gachaPoolNavHint")
        self._pool_nav_layout.addWidget(hint)
        for widget in others:
            name = str(widget.card.name)
            button = QPushButton(name, self.pool_nav)
            button.setObjectName("gachaPoolNavButton")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(_tr("切换到", "Switch to ") + name)
            button.setAccessibleName(_tr("切换到卡池：", "Switch to pool: ") + name)
            button.clicked.connect(lambda _checked=False, target=name: self._select_pool(target))
            self._pool_nav_layout.addWidget(button)
        self._pool_nav_layout.addStretch(1)
        self.pool_nav.show()

    def _select_pool(self, name: str) -> None:
        if name not in self._card_by_name:
            return
        previous_expanded = self._expanded_pool
        was_visible = {widget: widget.isVisible() for widget in self._pool_cards}
        self._clear_pool_motion()
        self._selected_pool = name
        self._expanded_pool = None if previous_expanded == name else name
        for widget in self._pool_cards:
            own = str(widget.card.name)
            widget.set_selected(own == name)
            widget.set_expanded(own == self._expanded_pool)
            widget.show()
        self._host_expansion()
        self._render_detail()
        self._arrange_pool_cards(force=True)
        self._render_pool_nav()
        focused = self._expanded_pool
        reduced = bool(self.preferences.reduced_motion())
        if focused is None:
            if reduced:
                for widget in self._pool_cards:
                    self._drop_pool_opacity(widget)
                    widget.show()
                return
            restoring = [w for w in self._pool_cards
                         if str(w.card.name) != previous_expanded and not was_visible.get(w, False)]
            token = self._pool_motion_token
            if restoring:
                heights = self._hold_cards_for_return(restoring)
                self._reveal_pool_cards(heights, token, self.POOL_RETURN_DELAY_MS)
            return
        target = next((w for w in self._pool_cards if str(w.card.name) == focused), None)
        outgoing = [w for w in self._pool_cards if w is not target and was_visible.get(w, False)]
        if reduced or target is None:
            for widget in self._pool_cards:
                if widget is not target:
                    self._drop_pool_opacity(widget)
                    widget.hide()
                    widget.resize(0, 0)
            self._clear_pool_motion()
            self._arrange_pool_cards(force=True)
            self._refresh_pool_layout()
            return
        token = self._pool_motion_token
        for widget in self._pool_cards:
            if widget is not target and widget not in outgoing:
                self._drop_pool_opacity(widget)
                widget.hide()
                widget.resize(0, 0)
        for widget in outgoing:
            widget.show()
        target.show()
        self._fade_out_pool_cards(outgoing, token)
        self._reveal_focus_expansion(token)

    def set_insight(self, mode: str, *, remember: bool = True) -> None:
        """Show one of the three analytical pages without rebuilding history."""
        mode = mode if mode in ("score", "trend", "odds") else "score"
        order = {"score": 0, "trend": 1, "odds": 2}
        self.insight_mode = mode
        self.insight_stack.setCurrentIndex(order[mode])
        for key, button in self.insight_buttons.items():
            button.setChecked(key == mode)
            button.setAccessibleDescription(_tr("当前页签", "Active tab") if key == mode else "")
        if remember and self._expanded_pool is not None:
            self._insight_by_pool[self._expanded_pool] = mode

    def _switch_insight(self, mode: str) -> None:
        self.set_insight(mode)

    @property
    def history_focus_open(self) -> bool:
        return bool(getattr(self, "_history_overlay", None) and self._history_overlay.is_open)

    def _toggle_history_focus(self, *_args) -> None:
        overlay = getattr(self, "_history_overlay", None)
        if overlay is None or self._expanded_pool is None:
            if getattr(self, "history_zoom_button", None) is not None:
                self.history_zoom_button.setChecked(self.history_focus_open)
            return
        if overlay.is_open:
            overlay.close()
        else:
            overlay.open()

    def _card(self) -> gi.SilverCard | None:
        if self._selected_pool is None:
            return None
        return self._card_by_name.get(self._selected_pool)

    def _render_detail(self) -> None:
        overlay = getattr(self, "_history_overlay", None)
        if overlay is not None and overlay.is_open:
            overlay.close()
        card = self._card()
        state = self._range_state
        active = state.active if state is not None and state.active.valid else gi.DateRange()
        if card is None:
            summary = gi.rating_summary("", None, None, {"start": active.start, "end": active.end})
            self.rating_panel.set_data(summary, gi.rarity_ring({}), [], hard=90)
            self.trend_panel.set_data(gi.draw_trend([], active.start, active.end), gi.drop_buckets([], 90))
            self.history_view.set_source([], pool_has_up=False, full_count=0, hard=90)
            if self.odds_panel is not None:
                self.odds_panel.hide()
            self.expansion.hide()
            return
        if self._expanded_pool == self._selected_pool:
            self.set_insight(self._insight_by_pool.get(self._selected_pool or "", "score"))
        hard = int(card.hard_pity or 90)
        summary = gi.rating_summary(card.name, card.view.avg5, card.view.average_up,
                                    {"start": active.start, "end": active.end})
        self.rating_panel.set_data(summary, gi.rarity_ring(card.view.counts),
                                   gi.recent_bars(card.stats, hard, card.has_up), hard=hard, card=card)
        trend = gi.draw_trend(card.draws, active.start, active.end)
        self.trend_panel.set_data(trend, gi.drop_buckets(card.stats.intervals, hard))
        expanded = self._expanded_pool == self._selected_pool
        if expanded:
            if self.odds_panel is None:
                self.odds_panel = GachaOddsPanel(card, self.odds_host)
                self._odds_layout.addWidget(self.odds_panel)
            else:
                self.odds_panel.set_card(card)
            self.odds_panel.show()
            lower_bound = str(card.full_view.status) == "lower_bound"
            self.history_view.set_source(card.draws, pool_has_up=card.has_up,
                                         full_count=len(card.full_draws), hard=hard, lower_bound=lower_bound)
            self._set_history_mode(self._history_mode_by_pool.get(str(card.name), "top"))
        else:
            # Collapsed cards hold no charts or history rows: this keeps long
            # accounts cheap and mirrors upstream's panel.replaceChildren().
            if self.odds_panel is not None:
                self.odds_panel.hide()
            self.history_view.set_source([], pool_has_up=False, full_count=0, hard=hard)
        self.expansion.setVisible(expanded)

    def _set_history_mode(self, mode: str) -> None:
        mode = "top" if mode == "top" else "all"
        if self._selected_pool:
            self._history_mode_by_pool[self._selected_pool] = mode
        self.history_all_button.setChecked(mode == "all")
        self.history_five_button.setChecked(mode == "top")
        self.history_view.set_mode(mode)

    # -- data / rendering -----------------------------------------------------
    @staticmethod
    def _clear_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    def _arrange_pool_cards(self, *, force: bool = False) -> None:
        if not hasattr(self, "pool_grid") or not hasattr(self, "expansion"):
            return
        if not self._pool_cards:
            while self.pool_grid.count():
                self.pool_grid.takeAt(0)
            return
        available = max(0, self.viewport().width() - 56)
        minimum_width = max(card.minimumSizeHint().width() for card in self._pool_cards)
        candidates = tuple(c for c in (3, 2, 1) if c <= len(self._pool_cards))
        columns = responsive_columns(available, minimum_width, candidates, spacing=12, preferred_width=300)
        placement = (columns, self._expanded_pool, self._selected_pool, len(self._pool_cards))
        if not force and getattr(self, "_pool_placement", None) == placement:
            return
        self._pool_placement = placement
        while self.pool_grid.count():
            self.pool_grid.takeAt(0)
        # The expanded pool occupies a full row of its own; its analytics and
        # history live inside the card frame, so the remaining pools flow
        # around it in the cells below.
        row = col = 0
        for card in self._pool_cards:
            if str(card.card.name) == self._expanded_pool:
                if col:
                    row += 1
                    col = 0
                self.pool_grid.addWidget(card, row, 0, 1, columns)
                row += 1
                continue
            self.pool_grid.addWidget(card, row, col)
            col += 1
            if col == columns:
                row += 1
                col = 0
        for column in range(3):
            self.pool_grid.setColumnStretch(column, 1 if column < columns else 0)
        self._arrange_expansion()
        self._style_pool_panels()

    def _arrange_expansion(self) -> None:
        """Put analytics and history side by side (wide) or stacked (narrow)."""
        if not hasattr(self, "expansion_layout") or not hasattr(self, "analytics_panel"):
            return
        available = self.width()
        if available <= 0:
            available = self.viewport().width()
        # Content margins (28px each side), the card's own padding (15px each
        # side) and the expansion's border are outside the two panels.
        panel_width = max(0, available - 56 - 30 - 4)
        # Side by side only when both panels fit at their natural minimum width;
        # otherwise stack them so no panel is squeezed or clipped.
        analytics_min = self.analytics_panel.minimumSizeHint().width()
        history_min = self.history_panel.minimumSizeHint().width()
        wide = panel_width >= max(EXPANSION_WIDE_MIN, analytics_min + history_min + 10)
        if getattr(self, "_expansion_wide", None) == wide:
            return
        self._expansion_wide = wide
        self.expansion_layout.setDirection(
            QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom)
        self.expansion_layout.setContentsMargins(0, 10, 0, 0)
        self.expansion_layout.setSpacing(10)
        if wide:
            self.expansion_layout.setStretchFactor(self.analytics_panel, 93)
            self.expansion_layout.setStretchFactor(self.history_panel, 107)
        else:
            self.expansion_layout.setStretchFactor(self.analytics_panel, 0)
            self.expansion_layout.setStretchFactor(self.history_panel, 1)

    def _style_pool_panels(self, *, force: bool = False) -> None:
        """Theme the two expanded-card panels and their tab buttons."""
        if not hasattr(self, "analytics_panel"):
            return
        dark = theme.is_dark()
        overlay = self.history_focus_open
        if (not force and getattr(self, "_panel_dark", None) is dark
                and getattr(self, "_panel_overlay", None) is overlay):
            return
        self._panel_dark = dark
        self._panel_overlay = overlay
        palette = gacha_palette()
        base = QColor(palette["surface_alt"])
        border = QColor(palette["border_soft"])
        panel_style = (
            "QFrame#{name} {{ background: {bg}; border: 1px solid {border}; border-radius: 14px; }}"
        )
        self.analytics_panel.setStyleSheet(
            panel_style.format(name="gachaPoolAnalytics", bg=base.name(), border=border.name()))
        self.history_panel.setStyleSheet(
            panel_style.format(name="gachaPoolHistory", bg=base.name(), border=border.name()))
        secondary = OVERLAY_SECONDARY_COLOR if overlay else palette["ink_secondary"]
        accent = palette["violet"]
        active_text = OVERLAY_ACTIVE_COLOR if overlay else palette["violet_strong"]
        tab_style = (
            "QPushButton { border: 1px solid transparent; border-radius: 9px; padding: 5px 8px;"
            f" background: transparent; color: {secondary}; font-size: 12px; outline: 0; }}"
            f" QPushButton:hover {{ background: {palette['violet_soft']}; }}"
            f" QPushButton:pressed {{ background: {palette['violet_soft']}; }}"
            f" QPushButton:checked {{ background: {palette['violet_soft']}; border-color: {accent};"
            f" color: {active_text}; font-weight: 600; }}"
            f" QPushButton:focus {{ border-color: {accent}; }}"
        )
        for button in self.insight_buttons.values():
            button.setStyleSheet(tab_style)
        for button in (self.history_five_button, self.history_all_button, self.history_zoom_button):
            button.setStyleSheet(tab_style)
        self.history_title.setStyleSheet(
            f"color: {secondary}; font-size: 12px; font-weight: 600; background: transparent;")
        self.history_view.set_surface_palette(theme.palette(), overlay=overlay)

    def _style_top_buttons(self) -> None:
        """Warm, low-chrome controls that sit on the paper surface."""
        palette = gacha_palette()
        style = (
            f"QToolButton {{ background: {palette['surface_alt']}; color: {palette['ink']};"
            f" border: 1px solid {palette['border']}; border-radius: 12px; padding: 6px 11px; font-weight: 600; }}"
            f" QToolButton:hover {{ background: {palette['surface_raised']}; border-color: {palette['violet']}; }}"
            f" QToolButton:pressed, QToolButton:open {{ background: {palette['violet_soft']}; border-color: {palette['violet']}; }}"
            f" QToolButton:focus {{ border: 1px solid {palette['violet']}; }}"
            " QToolButton::menu-indicator { subcontrol-position: right center; right: 5px; }"
        )
        for button in (self.refresh_button, self.settings_button):
            button.setStyleSheet(style)

    def _style_page_surface(self) -> None:
        """Give the page one coherent paper / ink / indigo stationery scheme."""
        if not hasattr(self, "controls"):
            return
        p = gacha_palette()
        self.content.setStyleSheet(
            "QWidget#gachaContent { background: transparent; }"
            f" QWidget#gachaControlsCard {{ background: {p['surface']}; border: 1px solid {p['border']}; border-radius: 18px; }}"
            f" QLabel#gachaStatus {{ color: {p['ink_secondary']}; font-size: 12px; background: transparent; }}"
            f" QComboBox#gachaAccount {{ background: {p['surface_alt']}; color: {p['ink']}; border: 1px solid {p['border']};"
            " border-radius: 12px; padding: 5px 10px; min-height: 24px; outline: 0; }"
            f" QComboBox#gachaAccount:hover {{ border-color: {p['violet']}; }}"
            f" QComboBox#gachaAccount:focus {{ border-color: {p['violet']}; background: {p['surface_raised']}; }}"
            f" QComboBox#gachaAccount::drop-down {{ border: none; width: 22px; }}"
            f" QComboBox#gachaAccount QAbstractItemView {{ background: {p['surface']}; color: {p['ink']};"
            f" border: 1px solid {p['border']}; selection-background-color: {p['violet_soft']};"
            f" selection-color: {p['ink']}; outline: 0; padding: 4px; }}"
            f" QMenu {{ background: {p['surface']}; color: {p['ink']}; border: 1px solid {p['border']};"
            " border-radius: 14px; padding: 6px; }"
            " QMenu::item { padding: 6px 20px 6px 10px; border-radius: 8px; background: transparent; }"
            f" QMenu::item:selected {{ background: {p['violet_soft']}; color: {p['ink']}; }}"
            f" QMenu::separator {{ height: 1px; background: {p['border_soft']}; margin: 5px 8px; }}"
            " QMenu::indicator { width: 14px; height: 14px; }"
            " QWidget#gachaPoolNav { background: transparent; border: none; }"
            f" QLabel#gachaPoolNavHint {{ color: {p['muted_text']}; font-size: 11px; background: transparent; }}"
            f" QPushButton#gachaPoolNavButton {{ background: {p['surface']}; color: {p['ink_secondary']};"
            f" border: 1px solid {p['border']}; border-radius: 12px; padding: 4px 11px; font-size: 11px; outline: 0; }}"
            f" QPushButton#gachaPoolNavButton:hover {{ color: {p['violet_strong']}; border-color: {p['violet']}; background: {p['violet_soft']}; }}"
            f" QPushButton#gachaPoolNavButton:pressed {{ background: {p['violet_soft']}; }}"
            f" QPushButton#gachaPoolNavButton:focus {{ border-color: {p['violet']}; }}"
        )
        self._style_top_buttons()
        self.content.update()

    def _on_theme_changed(self, *_args) -> None:
        self._style_page_surface()
        self._style_top_buttons()
        self._style_pool_panels(force=True)

    def _arrange_metric_cards(self) -> None:
        # The overview is a six-column adaptive strip; narrow windows hide
        # captions (retained as accessible names/tooltips) instead of forcing
        # a horizontal scrollbar.
        width = max(0, self.viewport().width() - 56)
        compact = width < 720
        self.overview.set_compact(compact)
        self.range_bar.set_compact(compact)
        if hasattr(self, "content"):
            self.content.layout().invalidate()
            self.content.updateGeometry()

    def current_uid(self) -> str:
        return str(self.account_box.currentData() or "")

    def _on_account_changed(self, *_args) -> None:
        self.refresh()

    def _refresh_accounts(self, select: str | None = None) -> None:
        wanted = self.current_uid() if select is None else str(select)
        self.account_box.blockSignals(True)
        self.account_box.clear()
        for uid in self.store.accounts():
            self.account_box.addItem(uid, uid)
        index = self.account_box.findData(wanted)
        if index >= 0:
            self.account_box.setCurrentIndex(index)
        self.account_box.blockSignals(False)

    def refresh(self) -> None:
        uid = self.current_uid()
        if uid != self._last_rendered_uid:
            self._selected_pool = None
            self._expanded_pool = None
            self._last_rendered_uid = uid
        records: list[dict] = []
        error = ""
        if uid:
            try:
                records = self.store.load(uid)
            except GachaStoreError as exc:
                error = str(exc)
        if error:
            self._render_read_error()
            self._loaded = True
            self.status.setText(error)
            return
        self._records = list(records or [])
        self._render(gacha_analysis.summarise(records))
        self._loaded = True
        if not uid:
            self.status.setText(_tr(
                "暂无本机记录。点击「同步官方记录」或「导入 JSON」开始。",
                "No local records yet. Use Sync official records or Import JSON.",
            ))
        elif not records:
            self.status.setText(_tr(
                "这个账号还没有本机记录。同步官方记录或导入 JSON 后会在此分析。",
                "No local records for this account yet. Sync or import JSON to analyse them here.",
            ))
        else:
            self.status.setText(_tr("已读取 {n} 条本机记录。", "{n} local record(s) loaded.").format(n=len(records)))

    def _render(self, summary: dict) -> None:
        self.error_state.hide()
        for widget in self._data_widgets:
            widget.show()
        self.overview.setVisible(bool(self._overview_expanded))
        self._summary = summary
        self.limited_label.setText(UNKNOWN)
        self.limited_caption.setText(_tr("总览含全部稀有度与参考折算", "Overview includes all rarities and reference conversion"))
        self._apply_range()

    def _refresh_control_states(self) -> None:
        busy = self._sync_worker is not None
        for action, enabled in (
            (self.import_action, not busy),
            (self.export_action, self._has_exportable and not busy),
            (self.remove_action, bool(self.current_uid()) and not busy),
            (self.hide_pools_action, bool(self._all_cards) and not busy),
        ):
            action.setEnabled(enabled)

    def _render_read_error(self) -> None:
        """Show a dedicated error state instead of misreporting an empty account."""
        self._summary = gacha_analysis.summarise([])
        self._records = []
        self._all_cards = []
        self._cards = []
        self._card_by_name = {}
        self._selected_pool = None
        self._expanded_pool = None
        self._has_exportable = False
        self.error_state.show()
        self._render_pool_cards([])
        self._render_detail()
        # Clear the widgets without running the normal empty-data renderer:
        # "0" or "—" would look like a valid empty account instead of a
        # read failure and could be mistaken for a safe-to-overwrite state.
        for label in self.overview.cells.values():
            label.setText(UNKNOWN)
        self.limited_label.setText(UNKNOWN)
        self.limited_caption.setText(_tr("限定 UP 率（读取失败）", "Limited UP rate (read failed)"))
        for widget in self._data_widgets:
            widget.hide()
        self.import_action.setEnabled(self._sync_worker is None)
        self.export_action.setEnabled(False)
        self.remove_action.setEnabled(bool(self.current_uid()) and self._sync_worker is None)
        self.hide_pools_action.setEnabled(False)

    def showEvent(self, event):  # noqa: N802 - Qt override
        super().showEvent(event)
        if not self._loaded:
            self._refresh_accounts()
            self.refresh()
        self._arrange_all()

    def _arrange_all(self) -> None:
        self._arrange_pool_cards()
        self._arrange_metric_cards()
        self._arrange_expansion()

    def resizeEvent(self, event):  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._arrange_all()
        overlay = getattr(self, "_history_overlay", None)
        if overlay is not None and overlay.is_open:
            overlay.place()

    # -- sync -----------------------------------------------------------------
    def _set_sync_controls(self, busy: bool) -> None:
        self.account_box.setEnabled(not busy)
        self.refresh_button.setEnabled(True)
        self.refresh_button.setText(
            _tr("取消同步", "Cancel sync") if busy else _tr("刷新数据", "Refresh")
        )
        self.import_action.setEnabled(not busy)
        self.export_action.setEnabled(not busy and self._has_exportable)
        self.remove_action.setEnabled(not busy and bool(self.current_uid()))
        self.hide_pools_action.setEnabled(not busy and bool(self._all_cards))

    def start_sync(self):
        if self._sync_worker is not None:
            self.cancel_sync()
            return self._sync_worker
        worker = _SyncWorker(self)
        worker.progress.connect(self.status.setText)
        worker.completed.connect(self._on_sync_completed)
        worker.failed.connect(self._on_sync_failed)
        worker.finished.connect(self._on_sync_finished)
        self._sync_worker = worker
        self._sync_cancelled = False
        self._set_sync_controls(True)
        self.status.setText(_tr("正在读取本机登录态…", "Reading local login session…"))
        worker.start()
        return worker

    def cancel_sync(self) -> bool:
        worker = self._sync_worker
        if worker is None or not worker.isRunning():
            return False
        if not worker.isInterruptionRequested():
            worker.requestInterruption()
            self._sync_cancelled = True
            self.status.setText(_tr("正在取消同步，本机记录不会改动…", "Cancelling sync; local records are unchanged…"))
        return True

    def _on_sync_completed(self, result) -> None:
        self._sync_cancelled = False
        try:
            inserted, total = self.store.merge(result.uid, result.records)
        except GachaStoreError as exc:
            self.status.setText(str(exc))
            return
        self._refresh_accounts(result.uid)
        self.refresh()
        count = len(result.records)
        if result.errors:
            names = "、".join(error["pool_name"] for error in result.errors)
            first = result.errors[0]["message"]
            message = _tr(
                "已读取 {count} 条（新增 {added} 条）；以下卡池未成功：{names}。{first}",
                "Read {count} record(s) ({added} new); failed pools: {names}. {first}",
            ).format(count=count, added=inserted, names=names, first=first)
        else:
            message = _tr(
                "同步完成：读取 {count} 条，新增 {added} 条，本机共 {total} 条。",
                "Sync complete: {count} read, {added} new, {total} stored locally.",
            ).format(count=count, added=inserted, total=total)
        self.status.setText(message)

    def _on_sync_failed(self, message: str) -> None:
        self._sync_cancelled = False
        self.status.setText(_tr("同步失败：", "Sync failed: ") + message)

    def _on_sync_finished(self) -> None:
        worker = self._sync_worker
        cancelled = self._sync_cancelled
        self._sync_cancelled = False
        self._sync_worker = None
        if worker is not None:
            worker.deleteLater()
        self._set_sync_controls(False)
        if cancelled:
            self.status.setText(_tr("同步已取消，本机记录未改动。", "Sync cancelled; local records were unchanged."))

    def shutdown(self) -> None:
        """Stop sync and pending motion before the page or application is destroyed."""
        self._clear_pool_motion()
        worker = self._sync_worker
        if worker is not None and worker.isRunning():
            worker.requestInterruption()
            self._sync_cancelled = True
            # Network calls have a bounded timeout and check the flag after returning.
            worker.wait()
        bridge = self.art_bridge
        if bridge is not None and hasattr(bridge, "close"):
            bridge.close()

    def closeEvent(self, event):  # noqa: N802 - Qt override
        self.shutdown()
        super().closeEvent(event)

    # -- import / export / delete --------------------------------------------
    def import_payload(self, payload, fallback_uid: str | None = None) -> bool:
        """Merge parsed JSON into the selected account; pure enough for tests."""

        try:
            uid, records = gacha_analysis.parse_import(payload, fallback_uid)
            inserted, total = self.store.merge(uid, records)
        except (gacha_analysis.GachaFormatError, GachaStoreError) as exc:
            self.status.setText(_tr("导入失败：", "Import failed: ") + str(exc))
            return False
        self._refresh_accounts(uid)
        self.refresh()
        self.status.setText(_tr(
            "已导入 {count} 条到账号 {uid}，新增 {added} 条，本机共 {total} 条。",
            "Imported {count} record(s) for account {uid}; {added} new, {total} stored locally.",
        ).format(count=len(records), uid=uid, added=inserted, total=total))
        return True

    def import_records(self):
        path, _ = QFileDialog.getOpenFileName(
            self, _tr("导入抽卡记录", "Import gacha records"), "",
            _tr("JSON 文件 (*.json);;所有文件 (*)", "JSON files (*.json);;All files (*)"),
        )
        if not path:
            return False
        source = Path(path)
        try:
            if source.stat().st_size > gacha_analysis.MAX_IMPORT_BYTES:
                self.status.setText(_tr("导入失败：文件过大。", "Import failed: file is too large."))
                return False
            payload = json.loads(source.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, ValueError, RecursionError):
            self.status.setText(_tr("导入失败：文件不是可读取的 JSON 或编码不是 UTF-8。", "Import failed: file is not readable UTF-8 JSON."))
            return False
        return self.import_payload(payload, self.current_uid() or None)

    def export_records(self):
        uid = self.current_uid()
        if not uid:
            self.status.setText(_tr("请先同步或导入一个账号。", "Sync or import an account first."))
            return None
        documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        export_dir = Path(documents) if documents else Path.home()
        path, _ = QFileDialog.getSaveFileName(
            self, _tr("导出抽卡记录", "Export gacha records"),
            str(export_dir / "silver_palace_gacha.json"),
            _tr("JSON 文件 (*.json)", "JSON files (*.json)"),
        )
        if not path:
            return None
        try:
            target = self.store.export(uid, path)
        except GachaStoreError as exc:
            self.status.setText(_tr("导出失败：", "Export failed: ") + str(exc))
            return None
        self.status.setText(_tr("已导出 {name}", "Exported {name}").format(name=Path(target).name))
        return target

    def remove_records(self):
        uid = self.current_uid()
        if not uid:
            return False
        answer = QMessageBox.question(
            self, _tr("删除本机记录", "Delete local records"),
            _tr("确定删除账号 {uid} 的本机抽卡记录吗？不会影响游戏内数据。",
                "Delete local gacha records for account {uid}? In-game data is not affected.").format(uid=uid),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
        try:
            removed = self.store.delete(uid)
        except GachaStoreError:
            self.status.setText(_tr("删除失败：请检查文件权限。", "Delete failed: check file permissions."))
            return False
        self._refresh_accounts("")
        self.refresh()
        if removed:
            self.status.setText(_tr("已删除该账号的本机抽卡记录。", "Local gacha records for that account were deleted."))
        return removed
