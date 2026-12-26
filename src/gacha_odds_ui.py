"""Qt presentation for upstream-style single-target drop forecasts.

All probability math and wording live in :mod:`src.gacha_odds` and
:mod:`src.gacha_insights`; this module only binds them to widgets.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from ok.ui.qt.kit import Card, Label
from ok.ui.qt.kit.theme import theme

from src import gacha_odds as go
from src.gacha_analysis_ui import chart_palette
from src.gacha_insights import CHART_PALETTE, RANK_COLORS
from src.ui_text import tr as _tr


class OddsRangeBar(QWidget):
    """Segmented probability strip for the forecast entries."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.entries: list[tuple[str, float]] = []
        self.setMinimumHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def set_entries(self, entries) -> None:
        self.entries = list(entries or [])
        texts = [go.segment_text(name, prob) for name, prob in self.entries]
        self.setToolTip(" · ".join(texts))
        self.setAccessibleName("出货区间概率 " + (" · ".join(texts) if texts else "暂无"))
        self.update()

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        colors = chart_palette()
        rect = QRectF(0, 2, self.width(), max(12, self.height() - 4))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colors["range_track"])
        painter.drawRoundedRect(rect, 7, 7)
        if not self.entries:
            return
        total = sum(max(0.0, float(prob)) for _, prob in self.entries) or 1.0
        path = QPainterPath()
        path.addRoundedRect(rect, 7, 7)
        painter.setClipPath(path)
        x = rect.x()
        for index, (_, prob) in enumerate(self.entries):
            width = rect.width() * max(0.0, float(prob)) / total
            painter.setBrush(QColor(ODDS_COLORS[index % len(ODDS_COLORS)]))
            painter.drawRect(QRectF(x, rect.y(), max(0.0, width), rect.height()))
            x += width


class OddsDonut(QWidget):
    """Probability landing ring; centre text is the median pull horizon."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.entries: list[tuple[str, float]] = []
        self.center = ""
        self.setMinimumSize(150, 150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(160)
        theme.changed.connect(self.update)

    def set_data(self, entries, center: str) -> None:
        self.entries = list(entries or [])
        self.center = str(center or "")
        self.setAccessibleName(f"{self.center} 出货落点")
        self.update()

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        colors = chart_palette()
        side = float(min(self.width(), self.height())) - 14.0
        rect = QRectF((self.width() - side) / 2.0, 7.0, side, side)
        painter.setPen(QPen(colors["track"], 14, Qt.PenStyle.SolidLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(rect.adjusted(12, 12, -12, -12))
        total = sum(max(0.0, float(p)) for _, p in self.entries)
        if self.entries and total > 0:
            start = 90 * 16
            box = rect.adjusted(12, 12, -12, -12)
            for index, (_, prob) in enumerate(self.entries):
                span = -int(round(360 * 16 * max(0.0, float(prob)) / total))
                if span == 0:
                    continue
                pen = QPen(QColor(ODDS_COLORS[index % len(ODDS_COLORS)]), 14)
                pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                painter.setPen(pen)
                painter.drawArc(box, start, span)
                start += span
        if self.center:
            painter.setPen(colors["center"])
            font = QFont(self.font())
            font.setPixelSize(20)
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.center)


class OddsCurveChart(QWidget):
    """Two-series future probability chart with an optional dashed original."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.primary = None
        self.base = None
        self.target_is_up = True
        self.setMinimumHeight(180)
        self.setFixedHeight(190)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def set_chart(self, primary, base=None, target_is_up: bool = True) -> None:
        self.primary = primary
        self.base = base
        self.target_is_up = bool(target_is_up)
        self.setAccessibleName("未来出货概率曲线 " + ("个人化微调 + 原模型" if base is not None else "原模型"))
        self.update()

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        colors = chart_palette()
        left, top, right, bottom = 42.0, 12.0, 14.0, 26.0
        plot = QRectF(left, top, max(10.0, self.width() - left - right), max(10.0, self.height() - top - bottom))
        painter.setPen(QPen(colors["frame"], 1))
        painter.setBrush(colors["frame_fill"])
        painter.drawRoundedRect(plot, 8, 8)
        primary = self.primary
        if primary is None or not primary.x_labels:
            painter.setPen(colors["axis"])
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, _tr("暂无预测", "No forecast"))
            return
        count = len(primary.x_labels)
        label_color = colors["legend_hits"]
        cumulative_color = colors["legend_cumulative"]

        def point(values, index: int):
            x = plot.left() + plot.width() * (index / max(1, count - 1))
            y = plot.bottom() - plot.height() * max(0.0, min(100.0, float(values[index]))) / 100.0
            return x, y

        def line(chart, values, color, dashed=False, width=2.0):
            pen = QPen(QColor(color), width)
            if dashed:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            path = QPainterPath()
            for index in range(min(len(values), count)):
                x, y = point(values, index)
                if index == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            painter.drawPath(path)

        if self.base is not None:
            line(self.base, self.base.when, "#82bcff", True, 1.5)
            line(self.base, self.base.cumulative, "#ebc777", True, 1.5)
        line(primary, primary.when, "#82bcff")
        line(primary, primary.cumulative, "#ebc777")
        painter.setPen(colors["axis"])
        small = QFont(self.font())
        small.setPixelSize(10)
        painter.setFont(small)
        # Sparse x labels, plus first/last, keep 4:3 and wide layouts readable.
        step = max(1, math.ceil(count / 8))
        for index in range(0, count, step):
            x, _ = point(primary.cumulative, index)
            text = primary.x_labels[index]
            painter.drawText(QRectF(x - 28, plot.bottom() + 4, 56, 16), Qt.AlignmentFlag.AlignHCenter, text)
        painter.setPen(label_color)
        painter.drawText(QRectF(left, self.height() - 14, 260, 14), Qt.AlignmentFlag.AlignLeft,
                         _tr("当抽出货", "Hits on that pull"))
        painter.setPen(cumulative_color)
        painter.drawText(QRectF(left + 130, self.height() - 14, 280, 14), Qt.AlignmentFlag.AlignLeft,
                         _tr("累计至少一个", "At least one by then"))
        painter.setPen(colors["axis"])
        painter.drawText(QRectF(0, top, left - 4, 16), Qt.AlignmentFlag.AlignRight, "100%")
        painter.drawText(QRectF(0, top + plot.height() / 2 - 7, left - 4, 16), Qt.AlignmentFlag.AlignRight, "50%")


ODDS_COLORS = list(RANK_COLORS) + list(CHART_PALETTE[4:])


class GachaOddsPanel(Card):
    """Per-pool forecast panel embedded in an expanded silver card."""

    def __init__(self, card, parent=None):
        super().__init__(parent)
        self.card = card
        self.setObjectName("gachaOdds")
        self._manual_set = False
        self._target_is_up = bool(getattr(card, "has_up", False))
        self._personal = False
        self.state = None
        self.base_result = None
        self.result = None
        self.oscillating_notice = None
        self._personal_rates = None
        self._maybe_personal = None
        if len(card.full_draws) > go.PERSONAL_ODDS_THRESHOLD:
            try:
                self._maybe_personal = go.personal_rates_for_pool(card.name, card.full_draws)
            except Exception:
                self._maybe_personal = None
        self._build_ui()
        self._recalculate()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)
        header = QHBoxLayout()
        header.setSpacing(8)
        title = Label(_tr("出货预估", "Drop forecast"), "secondary", self)
        title.setObjectName("gachaOddsTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.personal_toggle = QPushButton(_tr("按我的记录微调", "Fit to my records"), self)
        self.personal_toggle.setObjectName("gachaOddsPersonal")
        self.personal_toggle.setCheckable(True)
        self.personal_toggle.setVisible(self._maybe_personal is not None)
        self.personal_toggle.toggled.connect(self._on_personal_toggled)
        header.addWidget(self.personal_toggle)
        self.up_toggle = QPushButton(_tr("预估 UP 出货", "Forecast UP"), self)
        self.up_toggle.setObjectName("gachaOddsTarget")
        self.up_toggle.setCheckable(True)
        self.up_toggle.setChecked(self._target_is_up)
        # Silver forecast always targets the pool's single top-rarity rule;
        # the 50/50 UP switch belongs to other games and stays hidden here.
        self.up_toggle.setVisible(False)
        self.up_toggle.toggled.connect(self._on_target_toggled)
        header.addWidget(self.up_toggle)
        self.help_button = QPushButton("?", self)
        self.help_button.setObjectName("gachaOddsHelp")
        self.help_button.setFixedSize(26, 26)
        self.help_button.setAccessibleName(_tr("出货算法说明", "Drop algorithm help"))
        header.addWidget(self.help_button)
        root.addLayout(header)

        self.notice_label = Label("", "secondary", self, word_wrap=True)
        self.notice_label.setObjectName("gachaOddsNotice")
        self.notice_label.hide()
        root.addWidget(self.notice_label)

        manual_row = QHBoxLayout()
        manual_row.setSpacing(8)
        self.manual_label = Label(
            _tr("已垫抽数（距上次 UP）", "Pulls since last UP") if self._target_is_up
            else _tr("已垫抽数（距上次五星）", "Pulls since last five-star"), "secondary", self)
        manual_row.addWidget(self.manual_label)
        self.manual_edit = QLineEdit(self)
        self.manual_edit.setObjectName("gachaOddsManual")
        self.manual_edit.setMaximumWidth(104)
        self.manual_edit.setAccessibleName(_tr("手动输入已垫抽数（不写入记录）", "Manual pity input (not saved)"))
        self.manual_edit.textEdited.connect(self._on_manual_edited)
        manual_row.addWidget(self.manual_edit)
        self.auto_button = QPushButton(_tr("按记录", "Use records"), self)
        self.auto_button.setObjectName("gachaOddsAuto")
        self.auto_button.clicked.connect(self._use_auto)
        manual_row.addWidget(self.auto_button)
        manual_row.addStretch(1)
        root.addLayout(manual_row)

        values = QHBoxLayout()
        values.setSpacing(12)
        self.next_caption = Label("", "caption", self)
        self.next_value = Label("—", "secondary", self)
        self.ten_caption = Label("", "caption", self)
        self.ten_value = Label("—", "secondary", self)
        self.expected_caption = Label("", "caption", self)
        self.expected_value = Label("—", "secondary", self)
        for caption, value in ((self.next_caption, self.next_value), (self.ten_caption, self.ten_value),
                               (self.expected_caption, self.expected_value)):
            cell = QVBoxLayout()
            cell.setSpacing(2)
            cell.addWidget(caption)
            cell.addWidget(value)
            box = QWidget(self)
            box.setLayout(cell)
            values.addWidget(box, 1)
        root.addLayout(values)
        self.remaining_label = Label("", "caption", self)
        root.addWidget(self.remaining_label)

        body = QHBoxLayout()
        body.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(4)
        self.ring_title_label = Label("", "secondary", self)
        left.addWidget(self.ring_title_label)
        self.ring = OddsDonut(self)
        left.addWidget(self.ring)
        self.range_bar = OddsRangeBar(self)
        left.addWidget(self.range_bar)
        left_box = QWidget(self)
        left_box.setLayout(left)
        body.addWidget(left_box, 2)

        right = QVBoxLayout()
        right.setSpacing(4)
        self.chart_title = Label(_tr("未来出货概率曲线", "Future drop probability"), "secondary", self)
        right.addWidget(self.chart_title)
        self.chart = OddsCurveChart(self)
        right.addWidget(self.chart)
        self.chart_hint = Label(_tr("实线：按我的记录微调　虚线：原模型", "Solid: fitted to my records  Dashed: original model"),
                                "caption", self, word_wrap=True)
        right.addWidget(self.chart_hint)
        right.addStretch(1)
        right_box = QWidget(self)
        right_box.setLayout(right)
        body.addWidget(right_box, 3)
        root.addLayout(body)

    # -- inputs -----------------------------------------------------------
    def set_card(self, card) -> None:
        """Bind another pool's complete history and recompute from defaults."""
        if card is None:
            return
        self.card = card
        # Silver pools do not share a forecast target or an empirical sample.
        # Rebinding the visible panel (range change, pool switch) must not carry
        # the previous card's UP wording, personal fit or manual pity over.
        self._target_is_up = bool(getattr(card, "has_up", False))
        self._maybe_personal = None
        if len(card.full_draws) > go.PERSONAL_ODDS_THRESHOLD:
            try:
                self._maybe_personal = go.personal_rates_for_pool(card.name, card.full_draws)
            except Exception:
                self._maybe_personal = None
        self._personal = False
        for toggle in (self.personal_toggle, self.up_toggle):
            toggle.blockSignals(True)
        self.personal_toggle.setChecked(False)
        self.personal_toggle.setVisible(self._maybe_personal is not None)
        self.up_toggle.setChecked(self._target_is_up)
        for toggle in (self.personal_toggle, self.up_toggle):
            toggle.blockSignals(False)
        self.manual_label.setText(
            _tr("已垫抽数（距上次 UP）", "Pulls since last UP") if self._target_is_up
            else _tr("已垫抽数（距上次五星）", "Pulls since last five-star"))
        self._use_auto()

    def _on_personal_toggled(self, checked: bool) -> None:
        self._personal = bool(checked)
        self._recalculate()

    def _on_target_toggled(self, checked: bool) -> None:
        if not getattr(self.card, "has_up", False):
            checked = False
        self._target_is_up = bool(checked)
        self._recalculate()

    def _on_manual_edited(self, text: str) -> None:
        self._manual_set = True
        self._recalculate()

    def _use_auto(self) -> None:
        self._manual_set = False
        self._recalculate()

    def set_manual_pity(self, raw) -> None:
        """Programmatic equivalent of editing the control (used by tests)."""

        if raw is None:
            self._use_auto()
            return
        self._manual_set = True
        self.manual_edit.blockSignals(True)
        self.manual_edit.setText("" if raw == "" else str(raw))
        self.manual_edit.blockSignals(False)
        self._recalculate()

    def _recalculate(self) -> None:
        card = self.card
        rule = go.rule_for_pool(card.name)
        target = self._target_is_up
        auto = go.silver_auto_pity(card.full_view)
        if not self._manual_set:
            self.manual_edit.setText(str(auto) if auto is not None else "")
            self.state = go.pity_state(rule, None, auto)
            manual_raw = None
        else:
            manual_raw = self.manual_edit.text()
            self.state = go.pity_state(rule, manual_raw, auto)
        notice = None
        if rule is None:
            notice = go.odds_notice(None)
        else:
            notice = go.odds_notice(rule, status=card.full_view.status, total=card.full_view.total)
        if notice is None and self.state is not None and self.state.error:
            notice = self.state.error
        self.oscillating_notice = notice
        forecast = None if notice else (self.state.forecast if self.state is not None else None)
        self.base_result = forecast
        self.result = forecast
        if forecast is not None and self._personal and self._maybe_personal is not None and self.state.input_value is not None:
            try:
                self.result = go.next_top_drop(rule, self.state.input_value, self._maybe_personal.rates)
            except Exception:
                self.result = forecast
        self._render(rule, target, auto, manual_raw)

    def _render(self, rule, target, auto, manual_raw) -> None:
        self.next_caption.setText(go.next_label(rule, target))
        self.ten_caption.setText(_tr("未来 10 抽内", "Within next 10 pulls"))
        self.expected_caption.setText(go.expected_label(rule, target))
        self.ring_title_label.setText(go.ring_title(rule, target))
        if self.result is None:
            for label in (self.next_value, self.ten_value, self.expected_value, self.remaining_label):
                label.setText("—")
            if self.oscillating_notice:
                self.notice_label.setText(self.oscillating_notice)
                self.notice_label.show()
            else:
                self.notice_label.setText(_tr("请输入已垫抽数后查看预估。", "Enter pity to see a forecast."))
                self.notice_label.show()
            self.ring.set_data([], "")
            self.range_bar.set_entries([])
            self.chart.set_chart(None, None, target)
            self.help_button.setToolTip(go.odds_tooltip(rule, target_is_up=target, auto_pity=auto,
                                                       manual_pity=self.state.input_value if self.state and self.state.used_manual else None))
            # No forecast was drawn. The notice above already explains why;
            # do not label an empty chart as a community estimate.
            self.chart_hint.hide()
            return
        self.notice_label.setText("")
        self.notice_label.hide()
        self.next_value.setText(go.next_odds_text(rule, self.state.input_value, self.result))
        self.ten_value.setText(go.percent(self.result.next_ten))
        self.expected_value.setText(go.expected_text(self.result))
        self.remaining_label.setText(go.remaining_text(self.result, target))
        if self.card.full_view.status == "lower_bound":
            self.remaining_label.setText(self.remaining_label.text() + " " + _tr(
                "（仅按已知下限，真实已垫可能更高）", "(known lower bound only; real pity may be higher)"))
        self.ring.set_data(self.result.entries, go.center_text(self.result))
        self.range_bar.set_entries(self.result.entries)
        if self.result is not self.base_result and self.base_result is not None:
            primary_chart = go.odds_chart(self.result, target)
            base_chart = go.odds_chart(self.base_result, target)
            self.chart.set_chart(primary_chart, base_chart, target)
            self.chart_hint.setText(_tr("实线：按我的记录微调　虚线：原模型", "Solid: fitted to my records  Dashed: original model"))
            self.chart_hint.show()
        else:
            self.chart.set_chart(go.odds_chart(self.result, target), None, target)
            self.chart_hint.setVisible(True)
            if self.result is not None and self.result.community_estimate:
                self.chart_hint.setText(_tr("社区估算（非官方），仅供娱乐参考。", "Community estimate (unofficial), for entertainment only."))
            else:
                self.chart_hint.setText(_tr("曲线按综合概率拟合，仅供参考。", "Curve fitted to the consolidated rate, for reference only."))
        self.help_button.setToolTip(go.odds_tooltip(
            rule, target_is_up=target, auto_pity=auto,
            manual_pity=self.state.input_value if self.state and self.state.used_manual else None))


__all__ = ["GachaOddsPanel", "OddsCurveChart", "OddsDonut", "OddsRangeBar"]
