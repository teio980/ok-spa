"""Presentational widgets for Silver gacha overview, ratings and trends.

Numbers come exclusively from :mod:`src.gacha_insights`; widgets only paint
and bind controls.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QDate, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox, QDateEdit, QFrame, QGridLayout, QHBoxLayout, QLabel, QSizePolicy,
    QToolButton, QVBoxLayout, QWidget,
)

from ok.ui.qt.kit import Label
from ok.ui.qt.kit.theme import theme

from src import gacha_insights as gi
from src.ui_text import tr as _tr

PRESETS = (("all", "全部记录", "All records"), ("30", "近 30 天", "Last 30 days"),
           ("90", "近 90 天", "Last 90 days"), ("180", "近 180 天", "Last 180 days"),
           ("custom", "自定义日期", "Custom dates"))
MIN_DATE = QDate(1900, 1, 1)


def chart_palette(dark: bool | None = None) -> dict[str, QColor]:
    """Single colour source for every hand-painted gacha chart.

    Dark keeps the original translucent-white strokes. Light swaps them for
    ink tones so tracks, frames, grid lines and labels stay readable on the
    pale panel; semantic series colours (rarity, bars, foil) are untouched.
    Shared by the analysis charts and the odds forecast widgets so the two
    never drift apart.
    """
    if dark is None:
        dark = theme.is_dark()
    if dark:
        return {
            "track": QColor(255, 255, 255, 26),
            "range_track": QColor(255, 255, 255, 18),
            "frame": QColor(255, 255, 255, 30),
            "frame_fill": QColor(255, 255, 255, 8),
            "grid": QColor(255, 255, 255, 26),
            "slot": QColor(255, 255, 255, 26),
            "hover": QColor(255, 255, 255, 90),
            "axis": QColor(163, 158, 184),
            "label": QColor(190, 185, 205),
            "value": QColor(220, 216, 238),
            "center": QColor(244, 241, 255),
            "legend_hits": QColor(130, 188, 255),
            "legend_cumulative": QColor(235, 199, 119),
        }
    return {
        "track": QColor(0, 0, 0, 44),
        "range_track": QColor(0, 0, 0, 26),
        "frame": QColor(0, 0, 0, 40),
        "frame_fill": QColor(0, 0, 0, 10),
        "grid": QColor(0, 0, 0, 44),
        "slot": QColor(0, 0, 0, 44),
        "hover": QColor(0, 0, 0, 110),
        "axis": theme.color("text_secondary"),
        "label": theme.color("text_secondary"),
        "value": theme.color("text"),
        "center": theme.color("text"),
        # Legend captions are text, not strokes: use deep inks on pale panels.
        # Dark keeps the bright blue/gold that already matches the series cues.
        "legend_hits": QColor(29, 78, 137),
        "legend_cumulative": QColor(122, 74, 0),
    }


# Kept as an alias for callers/tests written against the original private name.
_chart_palette = chart_palette


def tool_button_style(dark: bool | None = None, *, compact: bool = False) -> str:
    """Stylesheet for the page's standalone QToolButtons.

    The kit stylesheet has no generic QToolButton rule, so Qt otherwise paints
    them from the OS palette, which leaves near-white buttons with near-white
    text under the dark theme. Both themes therefore get an explicit surface,
    text and border colour, plus hover, pressed, checked and disabled states.
    ``compact`` trims the horizontal padding for narrow windows.
    """
    if dark is None:
        dark = theme.is_dark()
    bg = theme.color("control").name()
    hover = theme.color("control_hover").name()
    pressed = theme.color("control_pressed").name()
    border = theme.color("border_strong").name()
    border_hover = "#4A4A57" if dark else "#B9B9C2"
    text = theme.color("text").name()
    disabled = theme.color("text_disabled").name()
    if dark:
        checked_bg, checked_border, checked_text = "rgba(124, 92, 255, 0.24)", "rgba(124, 92, 255, 0.55)", "#d9ccff"
    else:
        checked_bg, checked_border, checked_text = "rgba(124, 92, 255, 0.14)", "rgba(124, 92, 255, 0.55)", text
    padding = "2px 4px" if compact else "4px 10px"
    return (
        "QToolButton { background: %s; color: %s; border: 1px solid %s; border-radius: 10px; padding: %s; }"
        " QToolButton:hover { background: %s; border-color: %s; }"
        " QToolButton:pressed { background: %s; }"
        " QToolButton:checked { background: %s; border-color: %s; color: %s; font-weight: 600; }"
        " QToolButton:disabled { color: %s; }"
    ) % (bg, text, border, padding, hover, border_hover, pressed, checked_bg, checked_border, checked_text, disabled)


def qdate_text(value: QDate) -> str | None:
    return None if value == MIN_DATE else value.toString("yyyy-MM-dd")


class GachaFilterBar(QWidget):
    rangeChanged = Signal(object)
    overviewToggled = Signal()

    def __init__(self, parent=None, *, today=None):
        super().__init__(parent)
        self.setObjectName("gachaFilterBar")
        self._today = gi.today_shanghai(today)
        self._state = gi.apply_range(None, "all", today=self._today)
        self._compact = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(Label(_tr("时间范围", "Time range"), "secondary", self))
        self.preset_combo = QComboBox(self)
        self.preset_combo.setObjectName("gachaRangePreset")
        for key, zh, en in PRESETS:
            self.preset_combo.addItem(_tr(zh, en), key)
        layout.addWidget(self.preset_combo)
        self.custom_box = QWidget(self)
        self.custom_box.setObjectName("gachaCustomDates")
        custom = QHBoxLayout(self.custom_box)
        custom.setContentsMargins(0, 0, 0, 0)
        custom.setSpacing(4)
        self.start_edit = QDateEdit(self.custom_box)
        self.start_edit.setObjectName("gachaRangeStart")
        self.start_edit.setCalendarPopup(True)
        self.start_edit.setDisplayFormat("yyyy-MM-dd")
        self.start_edit.setMinimumDate(MIN_DATE)
        self.start_edit.setSpecialValueText(_tr("不限", "Any"))
        self.start_edit.setDate(MIN_DATE)
        custom.addWidget(self.start_edit)
        custom.addWidget(Label(_tr("至", "to"), "caption", self.custom_box))
        self.end_edit = QDateEdit(self.custom_box)
        self.end_edit.setObjectName("gachaRangeEnd")
        self.end_edit.setCalendarPopup(True)
        self.end_edit.setDisplayFormat("yyyy-MM-dd")
        self.end_edit.setMinimumDate(MIN_DATE)
        self.end_edit.setSpecialValueText(_tr("不限", "Any"))
        self.end_edit.setDate(MIN_DATE)
        custom.addWidget(self.end_edit)
        self.custom_box.hide()
        layout.addWidget(self.custom_box)
        self.error_label = Label("", "caption", self, word_wrap=True)
        self.error_label.setObjectName("gachaRangeError")
        self.error_label.hide()
        layout.addWidget(self.error_label, 1)
        layout.addStretch(1)
        self.total_label = Label("0 抽", "secondary", self)
        self.total_label.setObjectName("gachaRangeTotal")
        layout.addWidget(self.total_label)
        self.overview_button = QToolButton(self)
        self.overview_button.setObjectName("gachaOverviewToggle")
        self.overview_button.setText(_tr("统计详情", "Details"))
        self.overview_button.setCheckable(True)
        self.overview_button.clicked.connect(self.overviewToggled.emit)
        layout.addWidget(self.overview_button)
        self._style_theme()
        theme.changed.connect(self._style_theme)
        self.preset_combo.currentIndexChanged.connect(self._changed)
        self.start_edit.dateChanged.connect(self._changed)
        self.end_edit.dateChanged.connect(self._changed)

    @property
    def state(self):
        return self._state

    def current_preset(self) -> str:
        return str(self.preset_combo.currentData() or "all")

    def _changed(self, *_args):
        self.apply_change(self.current_preset(), qdate_text(self.start_edit.date()), qdate_text(self.end_edit.date()))

    def set_preset(self, key: str, start=None, end=None, *, emit: bool = True):
        key = key if any(item[0] == key for item in PRESETS) else "all"
        widgets = (self.preset_combo, self.start_edit, self.end_edit)
        for widget in widgets:
            widget.blockSignals(True)
        self.preset_combo.setCurrentIndex(self.preset_combo.findData(key))
        if start:
            parsed = QDate.fromString(str(start), "yyyy-MM-dd")
            self.start_edit.setDate(parsed if parsed.isValid() else MIN_DATE)
        if end:
            parsed = QDate.fromString(str(end), "yyyy-MM-dd")
            self.end_edit.setDate(parsed if parsed.isValid() else MIN_DATE)
        for widget in widgets:
            widget.blockSignals(False)
        self.custom_box.setVisible(key == "custom")
        result = self.apply_change(key, qdate_text(self.start_edit.date()), qdate_text(self.end_edit.date()), emit=emit)
        return result

    def apply_change(self, preset: str, start=None, end=None, *, emit: bool = True):
        self.custom_box.setVisible(preset == "custom")
        previous_valid = self._state.active if self._state is not None else None
        self._state = gi.apply_range(previous_valid, preset, start, end, today=self._today)
        if self._state.error:
            self.error_label.setText(_tr(self._state.error, "The end date must be on or after the start date."))
            self.error_label.show()
        else:
            self.error_label.setText("")
            self.error_label.hide()
        if emit:
            self.rangeChanged.emit(self._state)
        return self._state

    def set_result(self, total: int, has_cards: bool):
        self.total_label.setText(f"{gi.format_count(total)} " + _tr("抽", "pulls"))
        self.overview_button.setVisible(bool(has_cards))
        if not has_cards:
            self.overview_button.setChecked(False)
            self.overview_button.setText(_tr("统计详情", "Details"))

    def toggle_text(self, expanded: bool):
        self.overview_button.setText(_tr("收起统计", "Hide details") if expanded else _tr("统计详情", "Details"))

    def _style_theme(self, *_args) -> None:
        """Keep the details toggle and validation text readable in both themes."""
        danger = "#ff8fa3" if theme.is_dark() else theme.color("danger").name()
        self.error_label.setStyleSheet(f"color:{danger};")
        self.overview_button.setStyleSheet(tool_button_style(compact=self._compact))

    def set_compact(self, compact: bool) -> None:
        """Tighten spacing and button padding on narrow windows.

        The English filter bar otherwise needs a few pixels more than the
        620 px layout the page still has to fit without horizontal clipping.
        """
        compact = bool(compact)
        if getattr(self, "_compact", None) == compact:
            return
        self._compact = compact
        self.layout().setSpacing(6 if compact else 8)
        self._style_theme()


class GachaOverview(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("gachaOverview")
        grid = QGridLayout(self)
        grid.setContentsMargins(12, 8, 12, 8)
        grid.setSpacing(8)
        self.cells = {}
        self.captions = {}
        self._keys = (("total", "总抽数", "Total pulls"), ("five", "五星", "Five-star"),
                      ("four", "四星", "Four-star"), ("avg5", "平均五星", "Avg five-star"),
                      ("avg_up", "平均UP", "Avg UP"), ("crystals", "折算反应釜晶体", "Estimated crystals"))
        for column, (key, zh, en) in enumerate(self._keys):
            box = QWidget(self)
            col = QVBoxLayout(box)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(1)
            caption = Label(_tr(zh, en), "caption", box)
            caption.setObjectName(f"gachaOverviewCaption_{key}")
            value = Label("—", "secondary", box)
            value.setObjectName(f"gachaOverview_{key}")
            col.addWidget(caption)
            col.addWidget(value)
            grid.addWidget(box, 0, column)
            grid.setColumnStretch(column, 1)
            self.cells[key] = value
            self.captions[key] = caption
            value.setToolTip(caption.text())
        self.cells["crystals"].setToolTip(_tr(
            "按 160 反应釜晶体 / 抽折算（1.0 口径，不计抽卡券等实际支付方式）；仅作参考，不是实际消耗。",
            "Reference only: 160 crystals per pull at the 1.0 baseline; not actual spending."))
        self._tips = {key: value.toolTip() for key, value in self.cells.items()}

    def set_compact(self, compact: bool) -> None:
        """Use two-line-friendly density on narrow windows.

        Captions are hidden visually below 720 px but remain the values'
        accessible names/tooltips, so the six metrics still fit at 620 px.
        """
        for key, caption in self.captions.items():
            caption.setVisible(not compact)
            self.cells[key].setAccessibleName(caption.text())
            self.cells[key].setToolTip(caption.text() if compact else self._tips[key])
            caption.parentWidget().layout().invalidate()
        self.layout().invalidate()
        self.updateGeometry()

    def set_overview(self, overview):
        self.cells["total"].setText(gi.format_count(overview.total))
        self.cells["five"].setText(gi.format_count(overview.five))
        self.cells["four"].setText(gi.format_count(overview.four))
        self.cells["avg5"].setText(gi.format_average(overview.avg5))
        self.cells["avg_up"].setText(gi.format_average(overview.avg_up))
        self.cells["crystals"].setText(gi.format_count(overview.crystals))


def donut_segments(entries, colors=()):
    """Return (start_degrees, span_degrees, colour, entry) clockwise from 12 o'clock."""
    total = sum(max(0.0, float(entry.count)) for entry in entries)
    if total <= 0:
        return []
    out = []
    start = 0.0
    for index, entry in enumerate(entries):
        span = 360.0 * max(0.0, float(entry.count)) / total
        out.append((start, span, entry.color or (colors[index] if index < len(colors) else "#80adff"), entry))
        start += span
    return out


class GachaDonut(QWidget):
    def __init__(self, parent=None, *, thickness: int = 14):
        super().__init__(parent)
        self.entries = []
        self.center = ""
        self.thickness = thickness
        theme.changed.connect(self.update)
        self.setMinimumSize(150, 150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def set_data(self, entries, center: str = ""):
        self.entries = list(entries or [])
        self.center = str(center or "")
        self.update()

    def paintEvent(self, _event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        side = max(20.0, min(self.width(), self.height()) - 14.0)
        rect = QRectF((self.width() - side) / 2.0, (self.height() - side) / 2.0, side, side)
        colors = _chart_palette()
        painter.setPen(QPen(colors["track"], self.thickness))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(rect.adjusted(self.thickness, self.thickness, -self.thickness, -self.thickness))
        for start, span, color, _entry in donut_segments(self.entries):
            if span <= 0:
                continue
            pen = QPen(QColor(color), self.thickness)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            painter.setPen(pen)
            box = rect.adjusted(self.thickness, self.thickness, -self.thickness, -self.thickness)
            painter.drawArc(box, int(round((90 - start) * 16)), int(round(-span * 16)))
        if self.center:
            painter.setPen(colors["center"])
            font = QFont(self.font())
            font.setPixelSize(20)
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.center)


class CountLegend(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(12)

    def set_entries(self, entries):
        while self._layout.count():
            item = self._layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        for entry in entries:
            label = QLabel(f"<span style='color:{entry.color}'>●</span> {entry.label} {gi.format_count(entry.count)}", self)
            label.setTextFormat(Qt.TextFormat.RichText)
            self._layout.addWidget(label)
        self._layout.addStretch(1)


class GachaLineChart(QWidget):
    def __init__(self, parent=None, *, title="", multi=False):
        super().__init__(parent)
        self.title = title
        self.multi = multi
        self.labels = []
        self.series = []
        self.window_offset = 0
        self.window_size = 0
        self.hover_index = -1
        self.setMouseTracking(True)
        theme.changed.connect(self.update)
        self.setMinimumHeight(180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def set_series(self, labels, series):
        self.labels = list(labels or [])
        self.series = list(series or [])
        self.window_offset = 0
        self.hover_index = -1
        self.window_size = 20 if len(self.labels) > 35 else 0
        self.setAccessibleName(self.title or _tr("抽卡趋势", "Pull trend"))
        self.setToolTip(self.title)
        self.update()

    def point_text(self, index: int) -> str:
        if not (0 <= index < len(self.labels)):
            return ""
        parts = [str(self.labels[index])]
        for item in self.series:
            values = item.get("values") or []
            if index < len(values):
                unit = item.get("unit", "")
                parts.append(f"{item.get('name', '')}: {values[index]}{unit}")
        return " · ".join(parts)

    def zoom_info(self):
        """Return the visible slice (start, stop, total) used by the plot."""
        total = len(self.labels)
        if not self.window_size or total <= self.window_size:
            return 0, total, total
        start = min(max(0, self.window_offset), max(0, total - self.window_size))
        return start, min(total, start + self.window_size), total

    def zoom(self, delta: int) -> None:
        start, _stop, total = self.zoom_info()
        self.window_offset = min(max(0, start + delta * max(1, self.window_size // 2)),
                                 max(0, total - self.window_size))
        self.update()

    def mouseMoveEvent(self, event):  # noqa: N802
        start, stop, _total = self.zoom_info()
        count = stop - start
        left, right = 42.0, 14.0
        width = max(10.0, self.width() - left - right)
        index = int(round((event.position().x() - left) / width * max(1, count - 1))) if count else -1
        self.hover_index = start + index if 0 <= index < count else -1
        text = self.point_text(self.hover_index) if self.hover_index >= 0 else ""
        self.setToolTip(text)
        self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self.hover_index = -1
        self.update()
        super().leaveEvent(event)

    def _bounds(self):
        values = [float(v) for item in self.series for v in (item.get("values") or []) if v is not None]
        if not values:
            return 0.0, 1.0
        if all(0.0 <= v <= 100.0 for v in values) and any(item.get("percent") for item in self.series):
            return 0.0, 100.0
        hi = max(values)
        if hi <= 10:
            return 0.0, max(5.0, float(math.ceil(hi / 5.0) * 5))
        mag = 10 ** max(0, int(math.floor(math.log10(hi))) - 1)
        return 0.0, float(math.ceil(hi / mag) * mag)

    def paintEvent(self, _event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        left, top, right, bottom = 42.0, 14.0, 14.0, 32.0
        plot = QRectF(left, top, max(10.0, self.width() - left - right), max(10.0, self.height() - top - bottom))
        colors = _chart_palette()
        painter.setPen(QPen(colors["frame"], 1))
        painter.setBrush(colors["frame_fill"])
        painter.drawRoundedRect(plot, 8, 8)
        start, stop, _total = self.zoom_info()
        shown_labels = self.labels[start:stop]
        shown_series = [dict(item, values=(item.get("values") or [])[start:stop])
                        for item in self.series]
        if not shown_labels or not shown_series:
            painter.setPen(colors["axis"])
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter,
                             _tr("这段时间没有可绘制的抽卡数据", "No pulls to chart in this range"))
            return
        saved = self.labels, self.series
        try:
            self.labels, self.series = shown_labels, shown_series
            lo, hi = self._bounds()
        finally:
            self.labels, self.series = saved
        span = max(1e-9, hi - lo)
        small = QFont(self.font())
        small.setPixelSize(10)
        painter.setFont(small)
        painter.setPen(colors["axis"])
        for tick in range(5):
            value = lo + span * tick / 4.0
            y = plot.bottom() - plot.height() * tick / 4.0
            label = f"{value:.0f}%" if self.series and any(item.get("percent") for item in self.series) else f"{value:.0f}"
            painter.drawText(QRectF(0, y - 7, left - 5, 14), Qt.AlignmentFlag.AlignRight, label)
        count = len(shown_labels)
        step = max(1, int(math.ceil(count / max(3, int(plot.width() / 76)))))

        def point(values, index):
            x = plot.left() + (plot.width() * index / max(1, count - 1) if count > 1 else plot.width() / 2)
            y = plot.bottom() - plot.height() * (max(lo, min(hi, float(values[index]))) - lo) / span
            return x, y

        for index in range(0, count, step):
            x, _ = point([0] * count, index)
            text = shown_labels[index]
            painter.drawText(QRectF(x - 34, plot.bottom() + 4, 68, 14), Qt.AlignmentFlag.AlignHCenter, text)
        for item in shown_series:
            values = list(item.get("values") or [])
            if len(values) != count:
                continue
            pen = QPen(QColor(item.get("color", "#82bcff")), float(item.get("width", 2.0)))
            if item.get("dashed"):
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            path = QPainterPath()
            for index in range(count):
                x, y = point(values, index)
                path.moveTo(x, y) if index == 0 else path.lineTo(x, y)
                painter.setBrush(QColor(item.get("color", "#82bcff")))
                painter.drawEllipse(QRectF(x - 2.0, y - 2.0, 4.0, 4.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        if self.hover_index >= 0:
            local = self.hover_index - start
            if 0 <= local < count:
                x, _ = point([0] * count, local)
                painter.setPen(QPen(colors["hover"], 1, Qt.PenStyle.DashLine))
                painter.drawLine(x, plot.top(), x, plot.bottom())


class RatingEmblem(QWidget):
    """Simple six-facet emblem tinted by the rating foil colour."""

    def __init__(self, parent=None, *, size: int = 44):
        super().__init__(parent)
        self._color = "#d3b9ff"
        self.setFixedSize(size, size)

    def set_color(self, color):
        self._color = color or "#d3b9ff"
        self.update()

    def paintEvent(self, _event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = min(self.width(), self.height()) / 2.0 - 3
        cx, cy = self.width() / 2.0, self.height() / 2.0
        color = QColor(self._color)
        polygon = [QRectF(0, 0, 1, 1).topLeft()]
        points = []
        for index in range(6):
            angle = math.radians(60 * index - 90)
            points.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
        path = QPainterPath()
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        path.closeSubpath()
        fill = QColor(color)
        fill.setAlpha(34)
        painter.setPen(QPen(color, 2))
        painter.setBrush(fill)
        painter.drawPath(path)
        inner = QPainterPath()
        for index in (0, 2, 4):
            inner.moveTo(*points[index])
            inner.lineTo(cx, cy + r * 0.15)
            inner.lineTo(*points[(index + 1) % 6])
        painter.setPen(QPen(color, 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(inner)


class RhythmBars(QWidget):
    """Up to twelve recent complete intervals as standalone coloured bars."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.bars = []
        theme.changed.connect(self.update)
        self.setMinimumHeight(92)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def set_bars(self, bars, hard: int = 90):
        self.bars = list(bars or [])
        self.setToolTip(gi.recent_tooltip(hard))
        self.setAccessibleDescription(self.toolTip())
        self.update()

    def paintEvent(self, _event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        area = QRectF(4, 14, max(10.0, self.width() - 8), max(10.0, self.height() - 30))
        colors = _chart_palette()
        painter.setPen(QPen(colors["grid"], 1))
        for fraction in (0.25, 0.5, 0.75, 1.0):
            y = area.bottom() - area.height() * fraction
            painter.drawLine(int(area.left()), int(y), int(area.right()), int(y))
        if not self.bars:
            painter.setPen(colors["axis"])
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter, _tr("暂无完整保底间隔", "No complete pity intervals yet"))
            return
        slot = area.width() / len(self.bars)
        width = max(4.0, min(18.0, slot * 0.58))
        for index, bar in enumerate(self.bars):
            height = max(3.0, area.height() * max(0.0, min(100.0, float(bar.height_percent))) / 100.0)
            x = area.left() + slot * index + (slot - width) / 2.0
            rect = QRectF(x, area.bottom() - height, width, height)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(bar.color))
            painter.drawRoundedRect(rect, min(4.0, width / 2.0), min(4.0, width / 2.0))
            small = QFont(self.font())
            small.setPixelSize(9)
            painter.setFont(small)
            painter.setPen(colors["label"])
            painter.drawText(QRectF(area.left() + slot * index, area.bottom() + 3, slot, 12),
                             Qt.AlignmentFlag.AlignHCenter, str(bar.interval))


class RatingStats(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("gachaRatingStats")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        top = QHBoxLayout()
        self.emblem = RatingEmblem(self)
        top.addWidget(self.emblem)
        titles = QVBoxLayout()
        self.heading_label = Label("", "caption", self)
        self.heading_label.setObjectName("gachaRatingHeading")
        self.title_label = Label("手气待揭晓", "secondary", self)
        self.title_label.setObjectName("gachaRatingTitle")
        titles.addWidget(self.heading_label)
        titles.addWidget(self.title_label)
        top.addLayout(titles, 1)
        self.rating_label = Label("", "secondary", self)
        self.rating_label.setObjectName("gachaRatingGrade")
        top.addWidget(self.rating_label)
        layout.addLayout(top)
        self.threshold_label = Label("", "caption", self)
        self.threshold_label.setObjectName("gachaRatingCaption")
        self.threshold_label.setWordWrap(True)
        layout.addWidget(self.threshold_label)

    def update_summary(self, summary):
        self.heading_label.setText(summary.heading or "")
        self.title_label.setText(summary.title or _tr("手气待揭晓", "Rating pending"))
        self.rating_label.setText(summary.rating or "")
        self.emblem.set_color(summary.foil or "#88839c")
        self.title_label.setToolTip(summary.tooltip or "")
        if summary.rating:
            thresholds = summary.thresholds or ()
            if summary.uses_featured and len(thresholds) >= 2:
                caption = _tr(f"五星平均 ≤ {thresholds[0]:g} 抽 · UP 平均 ≤ {thresholds[1]:g} 抽",
                              f"Avg five-star ≤ {thresholds[0]:g} · Avg UP ≤ {thresholds[1]:g}")
            elif thresholds:
                caption = _tr(f"五星平均 ≤ {thresholds[0]:g} 抽", f"Avg five-star ≤ {thresholds[0]:g}")
            else:
                caption = ""
        else:
            caption = _tr(summary.tooltip, "A title unlocks once pulls are recorded.")
        self.threshold_label.setText(caption)
        self.emblem.setVisible(bool(summary.rating))


class RatingMetrics(QFrame):
    """Silver score metrics: featured average (or rarity counts) and luck spread."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("gachaRatingMetrics")
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(4)
        self.primary_label = Label("", "caption", self)
        self.primary_value = Label("—", "secondary", self)
        self.primary_value.setObjectName("gachaRatingPrimaryValue")
        self.spread_label = Label(_tr("最欧 / 最非出货", "Luckiest / unluckiest"), "caption", self)
        self.spread_value = Label("—", "secondary", self)
        self.spread_value.setObjectName("gachaRatingSpreadValue")
        for column, (title, value) in enumerate(((self.primary_label, self.primary_value),
                                                  (self.spread_label, self.spread_value))):
            title.setWordWrap(True)
            layout.addWidget(title, 0, column)
            layout.addWidget(value, 1, column)
            layout.setColumnStretch(column, 1)

    def set_card(self, card) -> None:
        if card is None:
            self.primary_label.setText("")
            self.primary_value.setText("—")
            self.spread_value.setText("—")
            self.primary_value.setToolTip("")
            self.spread_value.setToolTip("")
            return
        if card.has_up:
            self.primary_label.setText(_tr("平均UP", "Average UP"))
            self.primary_value.setText(gi.format_average(card.stats.average_featured))
            count = card.stats.featured_count
            self.primary_value.setToolTip(_tr(f"{count} 次 UP", f"{count} UP pulls") if count else "")
        else:
            self.primary_label.setText(_tr("五星 / 四星", "5★ / 4★"))
            self.primary_value.setText(f"{card.view.five_count} / {card.view.four_count}")
            self.primary_value.setToolTip(_tr("按破幕记录的颜色统计", "Counted from recorded pull colours"))
        intervals = sorted(int(v) for v in card.stats.intervals if v is not None)
        self.spread_value.setText(f"{intervals[0]} / {intervals[-1]} {_tr('抽', ' pulls')}" if intervals else "—")
        self.spread_value.setToolTip(_tr("仅统计有完整间隔的五星出货", "Complete five-star intervals only"))


class DropBucketChart(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.buckets = None
        theme.changed.connect(self.update)
        self.setMinimumHeight(130)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def set_buckets(self, buckets):
        self.buckets = buckets
        self.update()

    def paintEvent(self, _event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        area = QRectF(8, 14, max(10.0, self.width() - 16), max(10.0, self.height() - 40))
        colors = _chart_palette()
        if self.buckets is None or not self.buckets.counts or sum(self.buckets.counts) <= 0:
            painter.setPen(colors["axis"])
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter,
                             _tr("暂无完整的五星间隔", "No complete five-star intervals yet"))
            return
        counts = list(self.buckets.counts)
        heights = gi.bucket_heights(counts)
        slot = area.width() / max(1, len(counts))
        width = max(4.0, min(30.0, slot * 0.62))
        small = QFont(self.font())
        small.setPixelSize(10)
        painter.setFont(small)
        for index, (count, height) in enumerate(zip(counts, heights)):
            bar_height = max(2.0, area.height() * height / 100.0) if count else 0.0
            x = area.left() + slot * index + (slot - width) / 2.0
            rect = QRectF(x, area.bottom() - bar_height, width, bar_height)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#82bcff") if count else colors["slot"])
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(colors["value"])
            painter.drawText(QRectF(area.left() + slot * index, rect.top() - 15, slot, 14),
                             Qt.AlignmentFlag.AlignHCenter, str(count))
            painter.setPen(colors["axis"])
            caption = self.buckets.captions[index] if index < len(self.buckets.captions) else ""
            painter.drawText(QRectF(area.left() + slot * index - 8, area.bottom() + 4, slot + 16, 16),
                             Qt.AlignmentFlag.AlignHCenter, caption)


class TrendPanel(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("gachaTrendPanel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(4)
        self.line_title = Label("抽卡走势", "secondary", self)
        layout.addWidget(self.line_title)
        self.line = GachaLineChart(self)
        layout.addWidget(self.line)
        zoom_row = QHBoxLayout()
        self.zoom_prev = QToolButton(self)
        self.zoom_prev.setText("‹")
        self.zoom_prev.setToolTip(_tr("查看较早区段", "Earlier period"))
        self.zoom_prev.clicked.connect(lambda: self._zoom(-1))
        self.zoom_next = QToolButton(self)
        self.zoom_next.setText("›")
        self.zoom_next.setToolTip(_tr("查看较新区段", "Later period"))
        self.zoom_next.clicked.connect(lambda: self._zoom(1))
        self._style_zoom_buttons()
        theme.changed.connect(self._style_zoom_buttons)
        self.zoom_info = Label("", "caption", self)
        self.zoom_info.setObjectName("gachaTrendZoomInfo")
        zoom_row.addStretch(1)
        zoom_row.addWidget(self.zoom_info)
        zoom_row.addWidget(self.zoom_prev)
        zoom_row.addWidget(self.zoom_next)
        layout.addLayout(zoom_row)
        self.bucket_title = Label(_tr("五星出货分布", "Five-star interval distribution"), "caption", self)
        layout.addWidget(self.bucket_title)
        self.buckets = DropBucketChart(self)
        layout.addWidget(self.buckets)
        self.bucket_caption = Label("", "caption", self)
        self.bucket_caption.setObjectName("gachaBucketCaption")
        self.bucket_caption.setWordWrap(True)
        layout.addWidget(self.bucket_caption)

    def _style_zoom_buttons(self) -> None:
        style = tool_button_style()
        for button in (self.zoom_prev, self.zoom_next):
            button.setStyleSheet(style)

    def _zoom(self, delta: int) -> None:
        self.line.zoom(delta)
        start, stop, total = self.line.zoom_info()
        self.zoom_info.setText(f"{start + 1}–{stop} / {total}" if total > self.line.window_size else "")
        self.zoom_prev.setEnabled(start > 0)
        self.zoom_next.setEnabled(stop < total)

    def set_data(self, trend, buckets):
        title = gi.trend_title(trend)
        self.line_title.setText(_tr(title, "Daily pulls" if title == "每日抽卡" else "Monthly pulls"))
        if trend is None or not trend.labels:
            self.line.set_series([], [])
        else:
            self.line.set_series(trend.labels, [{"name": _tr("抽数", "Pulls"), "values": trend.values,
                                                   "color": "#82bcff", "unit": _tr(" 抽", " pulls")}])
        start, stop, total = self.line.zoom_info()
        zoomed = bool(self.line.window_size and total > self.line.window_size)
        self.zoom_prev.setVisible(zoomed)
        self.zoom_next.setVisible(zoomed)
        self.zoom_info.setText(f"{start + 1}–{stop} / {total}" if zoomed else "")
        self.zoom_prev.setEnabled(start > 0)
        self.zoom_next.setEnabled(stop < total)
        self.buckets.set_buckets(buckets)
        if buckets is None or not buckets.counts or sum(buckets.counts) <= 0:
            self.bucket_caption.setText(gi.DROP_BUCKET_EMPTY_TEXT)
        else:
            summary = " · ".join(
                f"{caption} {gi.bucket_count_text(count)}"
                for caption, count in zip(buckets.captions, buckets.counts) if count
            )
            self.bucket_caption.setText(summary or gi.DROP_BUCKET_EMPTY_TEXT)


class RatingPanel(QFrame):
    """Rating emblem, recent rhythm bars and rarity composition for Silver."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("gachaRatingPanel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        self.stats = RatingStats(self)
        layout.addWidget(self.stats)
        self.metrics = RatingMetrics(self)
        layout.addWidget(self.metrics)
        rhythm = QHBoxLayout()
        rhythm.addWidget(Label(_tr("近期节奏", "Recent rhythm"), "secondary", self))
        rhythm.addStretch(1)
        self.rhythm_caption = Label("", "caption", self)
        rhythm.addWidget(self.rhythm_caption)
        layout.addLayout(rhythm)
        self.rhythm_bars = RhythmBars(self)
        layout.addWidget(self.rhythm_bars)
        self.rhythm_legend = Label(_tr("绿色为提前出货，其余按距保底进度着色；悬停查看说明",
                                        "Green marks early drops; other colours reflect pity progress"), "caption", self)
        self.rhythm_legend.setWordWrap(True)
        layout.addWidget(self.rhythm_legend)
        rarity = QHBoxLayout()
        rarity.setSpacing(10)
        self.donut = GachaDonut(self, thickness=13)
        self.donut.setMinimumSize(132, 132)
        rarity.addWidget(self.donut, 1)
        right = QVBoxLayout()
        right.addWidget(Label(_tr("稀有度构成", "Rarity makeup"), "secondary", self))
        self.legend = CountLegend(self)
        right.addWidget(self.legend)
        right.addStretch(1)
        rarity.addLayout(right, 1)
        layout.addLayout(rarity)

    def set_data(self, summary, ring, bars, *, hard: int = 90, card=None):
        self.stats.update_summary(summary)
        self.metrics.set_card(card)
        items = list(bars or [])
        self.rhythm_caption.setText(gi.recent_caption(items, hard) if items else "")
        self.rhythm_bars.set_bars(items, hard)
        entries = list(ring.entries) if ring is not None else []
        self.donut.set_data(entries, gi.format_count(ring.total) if ring is not None and ring.total else "")
        self.legend.set_entries(entries)


__all__ = ["CountLegend", "DropBucketChart", "GachaDonut", "GachaFilterBar", "GachaLineChart",
           "GachaOverview", "RatingEmblem", "RatingMetrics", "RatingPanel", "RatingStats", "RhythmBars", "TrendPanel",
           "donut_segments", "qdate_text", "tool_button_style"]
