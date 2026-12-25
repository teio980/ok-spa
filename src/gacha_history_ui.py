"""Virtualised, month-grouped gacha record history.

The model owns only lightweight record references.  ``QListView`` and
``HistoryDelegate`` paint just the viewport rows; there are no per-record
widgets, no layout entries for off-screen rows and no whole-list polling.  This
is what keeps a 5,000+ record history responsive while retaining native wheel,
keyboard, accessibility and scroll-bar behaviour.
"""

from __future__ import annotations

import hashlib
import json

from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QLabel,
    QListView,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QWidget,
)

from ok.ui.qt.kit import Label

from src import gacha_insights as gi
from src.gacha_art_ui import GachaArtBridge, paint_cover
from src.ui_text import tr as _tr

# Kept as public constants for callers that tuned scroll margins.  The model
# no longer pages by these counts; every record stays addressable.
BATCH = 32
ROW_ESTIMATE = 58

KIND_ROLE = int(Qt.ItemDataRole.UserRole) + 1
KEY_ROLE = int(Qt.ItemDataRole.UserRole) + 2
PAYLOAD_ROLE = int(Qt.ItemDataRole.UserRole) + 3


class ElidedLabel(QLabel):
    """Single-line label that elides visually while keeping the full tooltip."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full_text = ""
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(20)
        self.setFullText(text)

    def setFullText(self, text: str) -> None:  # noqa: N802 - compatibility API
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._apply_elide()

    def fullText(self) -> str:  # noqa: N802 - compatibility API
        return self._full_text

    def resizeEvent(self, event):  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        width = max(20, self.width() - 4)
        super().setText(self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, width))


class GachaRecordRow(QWidget):
    """Legacy name retained for imports.

    Rows are painted by :class:`HistoryDelegate` and are never instantiated as
    widgets.  ``findChildren(GachaRecordRow)`` on a live history must be empty.
    """


class MonthBanner(QWidget):
    """Legacy name retained; month headers are also delegate-painted."""


def record_key(draw: gi.Draw) -> str:
    record = draw.record if isinstance(draw.record, dict) else dict(draw.record or {})
    raw = record.get("id") or record.get("record_id")
    if isinstance(raw, (str, int)) and str(raw):
        return str(raw)
    try:
        payload = json.dumps(record, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        payload = repr(record)
    return hashlib.sha1(payload.encode("utf-8", "replace")).hexdigest()


def _alpha(color: QColor, alpha: int) -> QColor:
    value = QColor(color)
    value.setAlpha(max(0, min(255, int(alpha))))
    return value


def _is_dark(palette: QPalette) -> bool:
    return palette.color(QPalette.ColorRole.Window).lightness() < 128


def _art_eligible(draw: gi.Draw, row: gi.HistoryRow) -> bool:
    if not row.name or row.name == "未知物品":
        return False
    if draw.rank not in (4, 5):
        return False
    if draw.rank == 5:
        return True
    try:
        from src.gacha_art_catalog import eligible_draw as catalog_eligible
        return bool(catalog_eligible(draw))
    except Exception:
        # Unknown catalog is not evidence that an avatar exists.  Only the
        # explicit four-star eligibility check may request a four-star asset.
        return False


class HistoryModel(QAbstractListModel):
    """Read-only list model over the grouped ``(kind, payload, group_key)`` items."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._view = parent
        self._rows: list[tuple[str, object, str]] = []

    def set_items(self, items) -> None:
        self.beginResetModel()
        self._rows = list(items)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802 - Qt override
        if parent.isValid():
            return 0
        return len(self._rows)

    def item(self, index: int):
        return self._rows[index] if 0 <= index < len(self._rows) else None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        kind, payload, group = self._rows[index.row()]
        if role == KIND_ROLE:
            return kind
        if role == KEY_ROLE:
            return group
        if role == PAYLOAD_ROLE:
            return payload
        view = self._view
        if kind == "header":
            if role == Qt.ItemDataRole.DisplayRole:
                return payload.title
            if role == Qt.ItemDataRole.ToolTipRole:
                return f"{payload.title}\n{payload.span}\n{payload.tooltip}".strip()
            if role == Qt.ItemDataRole.SizeHintRole:
                return QSize(240, 88)
            return None
        draw: gi.Draw = payload
        row = view.row_info(draw)
        if role == Qt.ItemDataRole.DisplayRole:
            return f"{row.name} {row.label} {row.result_text}".strip()
        if role == Qt.ItemDataRole.ToolTipRole:
            return view.row_tooltip(draw, row)
        if role == Qt.ItemDataRole.SizeHintRole:
            height = 62
            if view.record_key_of(draw) in view.expanded:
                height += view.detail_height(draw, row, view.viewport().width())
            return QSize(240, height)
        return None


class HistoryDelegate(QStyledItemDelegate):
    """Theme-aware painter for month banners and compact/expanded record rows."""

    def __init__(self, view: "GachaHistoryView"):
        super().__init__(view)
        self.view = view

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 - Qt override
        return self.view.size_for(index)

    def _font(self, option, size: int, *, bold: bool = False):
        font = option.font
        font.setPixelSize(size)
        font.setBold(bold)
        return font

    def _draw_art(self, painter: QPainter, option, rect: QRectF, name: str, kind: str, *, radius: float,
                  opacity: float = 1.0, focus: bool = False, placeholder: str = "", dark: bool = True) -> None:
        pixmap = self.view.ensure_art(name, kind)
        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.setClipPath(clip)
        if pixmap is not None and not pixmap.isNull():
            if not focus:
                painter.setOpacity(opacity)
                paint_cover(painter, rect, pixmap, radius=radius)
            else:
                painter.setOpacity(opacity)
                img_w, img_h = float(pixmap.width()), float(pixmap.height())
                asset_focus = self.view.bridge.focus(name, kind) if self.view.bridge is not None else None
                try:
                    from src.gacha_art_catalog import SILVER_FALLBACK_FOCUS, framing
                    fx, fy = framing(asset_focus, True)
                except Exception:
                    fx, fy = 50.0, 25.0
                height = float(rect.height())
                width = img_w * height / img_h if img_h else rect.width()
                # Artwork covers the banner height and stays centred on its
                # configured focus point, as in the Silver header treatment.
                width = max(width, rect.width())
                dx = rect.center().x() - float(fx) / 100.0 * width
                dy = rect.center().y() - float(fy) / 100.0 * height
                painter.drawPixmap(QRectF(dx, dy, width, height), pixmap, QRectF(0, 0, img_w, img_h))
        else:
            # Explicit empty/loading/failed placeholder: never a blank hole.
            bg = QColor("#7a6ba8") if dark else QColor("#c8bfe0")
            painter.setOpacity(max(0.0, min(1.0, opacity)))
            gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
            gradient.setColorAt(0.0, _alpha(bg, 70))
            gradient.setColorAt(1.0, _alpha(bg, 18))
            painter.fillRect(rect, gradient)
            painter.setPen(_alpha(QColor("#f3c981"), 190 if self.view.art_state(name, kind) == "pending" else 110))
            font = self._font(option, 15 if kind == "banner" else 13, bold=True)
            painter.setFont(font)
            glyph = ("…" if self.view.art_state(name, kind) == "pending" else "✦") if focus else (placeholder or "?")
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, glyph)
        painter.restore()

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802 - Qt override
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        kind = index.data(KIND_ROLE)
        payload = index.data(PAYLOAD_ROLE)
        rect = QRectF(option.rect).adjusted(1, 1, -3, -1)
        dark = _is_dark(option.palette)
        text = option.palette.color(QPalette.ColorRole.WindowText)
        caption = _alpha(text, 156)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        focused = bool(option.state & QStyle.StateFlag.State_HasFocus)
        bg_alpha = 30 if hovered else 14
        base = QColor("#ffffff") if dark else QColor("#201b2c")
        painter.setPen(QPen(_alpha(text, 64 if focused else 24), 1))
        painter.setBrush(_alpha(base, bg_alpha if dark else (22 if hovered else 10)))
        painter.drawRoundedRect(rect, 10, 10)
        if kind == "header":
            self._paint_header(painter, option, rect, payload, text, caption, dark)
        else:
            self._paint_row(painter, option, rect, payload, text, caption, dark)
        painter.restore()

    def _paint_header(self, painter, option, rect, header: gi.MonthHeader, text, caption, dark) -> None:
        padding = 10.0
        banner_w = min(196.0, max(96.0, rect.width() * 0.44)) if rect.width() <= 560 else 196.0
        banner_h = min(64.0, rect.height() - 16.0)
        banner = QRectF(rect.right() - padding - banner_w, rect.center().y() - banner_h / 2.0,
                        banner_w, banner_h)
        draw = header.banner_draw
        if draw is not None:
            self.view.note_painted("header", draw.name)
            self._draw_art(painter, option, banner, draw.name, "banner", radius=9.0, opacity=0.65, focus=True, dark=dark)
        else:
            # No featured motif in this month: a quiet star plate still gives
            # the header a deliberate shape rather than an unexplained empty box.
            plate = QPainterPath()
            plate.addRoundedRect(banner, 9, 9)
            painter.fillPath(plate, _alpha(QColor("#f3c981"), 18 if dark else 24))
            painter.setPen(_alpha(QColor("#f3c981"), 130))
            font = self._font(option, 17)
            painter.setFont(font)
            painter.drawText(banner, Qt.AlignmentFlag.AlignCenter, "✦")
            self.view.note_painted("header", "placeholder")
        painter.setPen(text)
        painter.setFont(self._font(option, 15, bold=True))
        title_rect = QRectF(rect.left() + padding, rect.top() + 10, max(40.0, banner.left() - rect.left() - padding * 2), 24)
        painter.drawText(title_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(painter.font()).elidedText(header.title, Qt.TextElideMode.ElideRight, int(title_rect.width())))
        painter.setPen(caption)
        painter.setFont(self._font(option, 11))
        span_rect = QRectF(title_rect.left(), title_rect.bottom() - 1, title_rect.width(), 20)
        painter.drawText(span_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(painter.font()).elidedText(header.span, Qt.TextElideMode.ElideRight, int(span_rect.width())))

    def _paint_row(self, painter, option, rect, draw: gi.Draw, text, caption, dark) -> None:
        view = self.view
        row = view.row_info(draw)
        key = view.record_key_of(draw)
        expanded = key in view.expanded
        view.note_painted("row", key)
        pad_x, pad_y = 11.0, 7.0
        badge_size = 34.0
        badge = QRectF(rect.left() + pad_x, rect.top() + pad_y, badge_size, badge_size)
        color = QColor(row.color or "#8d88a3")
        if _art_eligible(draw, row):
            self._draw_art(painter, option, badge, row.name, "avatar", radius=7.0, placeholder=row.name[:1], dark=dark)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_alpha(color, 235))
            painter.drawRoundedRect(badge, 7, 7)
            painter.setPen(QColor("#17131f") if color.lightness() > 140 else QColor("#ffffff"))
            painter.setFont(self._font(option, 14, bold=True))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, row.name[:1] if row.name else "?")
        right_w = min(150.0, max(78.0, rect.width() * 0.29))
        stamp_w = 34.0 if (row.is_top and row.missed) else 0.0
        name_left = badge.right() + 10.0
        name_right = rect.right() - pad_x - right_w - stamp_w - 6.0
        name_rect = QRectF(name_left, rect.top() + pad_y - 1, max(24.0, name_right - name_left), 23.0)
        painter.setPen(text)
        painter.setFont(self._font(option, 13))
        painter.drawText(name_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(painter.font()).elidedText(row.name, Qt.TextElideMode.ElideRight, int(name_rect.width())))
        sub = row.label if not row.is_top or not row.result_text else f"{row.label} · {row.result_text}"
        sub_rect = QRectF(name_left, name_rect.bottom() - 1, max(24.0, rect.width() - (name_left - rect.left()) - pad_x), 18.0)
        painter.setPen(caption)
        painter.setFont(self._font(option, 11))
        painter.drawText(sub_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(painter.font()).elidedText(sub, Qt.TextElideMode.ElideRight, int(sub_rect.width())))
        right = QRectF(rect.right() - pad_x - right_w, rect.top() + pad_y, right_w, 24.0)
        if row.is_top:
            meter = view.meter_for(draw)
            label = meter.label
            if view.lower_bound and draw.interval is None:
                label = "≥" + label
            painter.setPen(QColor(meter.color))
            painter.setFont(self._font(option, 11, bold=True))
            painter.drawText(right, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             QFontMetrics(painter.font()).elidedText(label, Qt.TextElideMode.ElideRight, int(right.width())))
            bar = QRectF(right.left(), right.bottom() + 1.0, right.width(), 6.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_alpha(text, 26))
            painter.drawRoundedRect(bar, 3, 3)
            fraction = max(0.0, min(1.0, float(meter.fraction)))
            fill = QRectF(bar.left(), bar.top(), max(4.0, bar.width() * fraction), bar.height())
            painter.setBrush(QColor(meter.color))
            painter.drawRoundedRect(fill, 3, 3)
            if row.missed:
                stamp = QRectF(rect.right() - pad_x - 26.0, rect.top() + pad_y + 2.0, 26.0, 26.0)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(_alpha(QColor("#221c28"), 255), 1.4))
                painter.drawEllipse(stamp.adjusted(1, 1, -1, -1))
                painter.setPen(QPen(QColor("#f3c981"), 1.0))
                painter.drawEllipse(stamp.adjusted(2.5, 2.5, -2.5, -2.5))
                painter.setFont(self._font(option, 11, bold=True))
                painter.setPen(QColor("#f3c981"))
                painter.drawText(stamp, Qt.AlignmentFlag.AlignCenter, _tr("歪", "Off"))
        else:
            painter.setPen(QColor(row.color or caption.name()))
            painter.setFont(self._font(option, 11))
            painter.drawText(right, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             QFontMetrics(painter.font()).elidedText(row.result_text or "", Qt.TextElideMode.ElideRight, int(right.width())))
        if expanded:
            detail = QRectF(rect.left() + pad_x, rect.top() + 48.0, rect.width() - pad_x * 2.0, max(0.0, rect.height() - 52.0))
            painter.setPen(caption)
            painter.setFont(self._font(option, 11))
            painter.drawText(detail, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                             row.detail)


class GachaHistoryView(QListView):
    """Month-grouped virtual history with native scrolling and mode anchoring."""

    modeChanged = Signal(str)

    def __init__(self, parent=None, *, bridge: GachaArtBridge | None = None, modal: bool = False):
        super().__init__(parent)
        self.bridge = bridge
        self.modal = bool(modal)
        self.mode = "top"
        self.all_draws: list[gi.Draw] = []
        self.display_draws: list[gi.Draw] = []
        self.items: list[tuple[str, object, str]] = []
        self.history: gi.MonthHistory | None = None
        self.keys_by_draw: dict[int, str | None] = {}
        self.expanded: set[str] = set()
        self.pool_has_up = False
        self.full_count = 0
        self.hard = 90
        self.lower_bound = False
        self.start = 0
        self.end = 0
        self._row_cache: dict[int, tuple[gi.HistoryRow, str]] = {}
        self._meter_cache: dict[int, gi.LuckMeter] = {}
        self._art_requested: set[str] = set()
        self._painted_rows: list[str] = []
        self._painted_headers: list[str] = []
        self._restore_token = 0
        self._restoring = False
        self._pending_anchor: tuple[str | None, int, int] | None = None
        self._scroll_restore_scheduled = False
        self.setObjectName("gachaHistoryView")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setUniformItemSizes(False)
        self.setSpacing(2)
        self.setStyleSheet("QListView { background: transparent; border: none; outline: none; }")
        self.viewport().setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(_tr("滚动查看更多抽卡记录", "Scroll to view more gacha records"))
        self.row_model = HistoryModel(self)
        self.setModel(self.row_model)
        self.row_delegate = HistoryDelegate(self)
        self.setItemDelegate(self.row_delegate)
        self.status_label = Label("", "caption", self)
        self.status_label.setObjectName("gachaHistoryStatus")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.hide()
        self.empty_label = Label(_tr("这段时间没有抽卡记录", "No gacha records in this period"), "secondary", self)
        self.empty_label.setObjectName("gachaHistoryEmpty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setMinimumHeight(92)
        self.setMinimumHeight(220)
        self.verticalScrollBar().valueChanged.connect(self._on_scroll)

    # QListView takes the model as its scroll area; expose the same transparent
    # content backdrop older layouts referenced without adding record widgets.
    @property
    def scroll(self):
        return self

    @property
    def status_text(self) -> str:
        if not self.display_draws:
            return ""
        if len(self.display_draws) == len(self.all_draws):
            return _tr("已显示全部 {n} 条", "Showing all {n} records").format(n=f"{len(self.display_draws):,}")
        return _tr("已显示 {shown} / 共 {total} 条", "Showing {shown} of {total} records").format(
            shown=f"{len(self.display_draws):,}", total=f"{len(self.all_draws):,}")

    # -- data cache --------------------------------------------------------
    def row_info(self, draw: gi.Draw) -> gi.HistoryRow:
        cached = self._row_cache.get(id(draw))
        if cached is None:
            cached = (draw, gi.history_row(draw, self.pool_has_up, self.full_count))
            self._row_cache[id(draw)] = cached
        return cached[1]

    def meter_for(self, draw: gi.Draw) -> gi.LuckMeter:
        meter = self._meter_cache.get(id(draw))
        if meter is None:
            meter = gi.luck_meter(draw, self.full_count, self.hard, "UP" if self.pool_has_up else "五星")
            self._meter_cache[id(draw)] = meter
        return meter

    def record_key_of(self, draw: gi.Draw) -> str:
        cached = self._row_cache.get(id(draw))
        if cached is None:
            cached = (draw, gi.history_row(draw, self.pool_has_up, self.full_count))
            self._row_cache[id(draw)] = cached
        # Cache key as a private attribute on our tuple wrapper without altering gi.Draw.
        return self.keys_by_draw.get(id(draw)) or record_key(draw)

    def row_tooltip(self, draw: gi.Draw, row: gi.HistoryRow) -> str:
        parts = [f"{draw.rank}★ {row.name} · {row.label}".strip()]
        if row.result_text:
            parts.append(row.result_text)
        if row.is_top:
            meter = self.meter_for(draw)
            tip = meter.tooltip
            if self.lower_bound and draw.interval is None:
                tip += _tr(" · 已知下限，非精确记录", " · known lower bound, not an exact interval")
            parts.append(tip)
            if row.missed and row.stamp_title:
                parts.append(row.stamp_title)
        parts.append(_tr("单击展开详情", "Click to expand details"))
        return "\n".join(part for part in parts if part)

    # -- artwork -----------------------------------------------------------
    def ensure_art(self, name: str, kind: str):
        if self.bridge is None or not name:
            return None
        cached = self.bridge.cached(name, kind)
        if cached is not None:
            return cached
        token = f"{name}\u0000{kind}"
        if token not in self._art_requested:
            self._art_requested.add(token)
            # Weak callback: delegate/list lifetime controls when updates stop.
            self.bridge.subscribe(name, kind, self._art_ready)
        return None

    def _art_ready(self, _pixmap) -> None:
        self.viewport().update()

    def art_state(self, name: str, kind: str) -> str:
        if self.bridge is None:
            return "failed"
        token = f"{name}\u0000{kind}"
        if self.bridge.cached(token.split("\u0000", 1)[0], kind) is not None:
            return "ready"
        if self.bridge.is_failed(name, kind):
            return "failed"
        return "pending"

    # -- model / geometry --------------------------------------------------
    def size_for(self, index: QModelIndex) -> QSize:
        payload = index.data(PAYLOAD_ROLE)
        if index.data(KIND_ROLE) == "header":
            return QSize(max(120, self.viewport().width() - 4), 88)
        draw = payload
        height = 62
        if self.record_key_of(draw) in self.expanded:
            row = self.row_info(draw)
            height += self.detail_height(draw, row, max(160, self.viewport().width() - 24))
        return QSize(max(120, self.viewport().width() - 4), height)

    def detail_height(self, draw: gi.Draw, row: gi.HistoryRow, width: int) -> int:
        if not row.detail:
            return 0
        metrics = QFontMetrics(self.row_delegate._font(self._style_option(), 11))
        bounds = metrics.boundingRect(0, 0, max(40, width - 22), 10000,
                                      int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft), row.detail)
        return max(18, bounds.height() + 8)

    def _style_option(self):
        option = self.viewOptions()
        return option

    def note_painted(self, kind: str, key: str) -> None:
        if kind == "header":
            if key not in self._painted_headers:
                self._painted_headers.append(key)
        else:
            if key not in self._painted_rows:
                self._painted_rows.append(key)

    def reset_paint_log(self) -> None:
        self._painted_rows.clear()
        self._painted_headers.clear()

    def rendered_row_keys(self) -> list[str]:
        """Rows actually painted since the last reset (not the whole model)."""

        return list(self._painted_rows)

    def rendered_header_keys(self) -> list[str]:
        return list(self._painted_headers)

    def row_widgets(self) -> list["GachaRecordRow"]:
        """Compatibility helper: virtual rows have no widgets."""
        return []

    def month_widgets(self) -> list["MonthBanner"]:
        return []

    # -- scrolling anchors -------------------------------------------------
    def _first_visible_index(self) -> int:
        probe = QPoint(max(1, self.viewport().width() // 2), 1)
        index = self.indexAt(probe)
        if index.isValid():
            return index.row()
        # At the very top indexAt may miss before layout; ordinal zero is right.
        return 0

    def _first_visible_draw_key(self) -> str | None:
        index = self.indexAt(QPoint(max(1, self.viewport().width() // 2), 1))
        if not index.isValid():
            return None
        if index.data(KIND_ROLE) == "row":
            return self.record_key_of(index.data(PAYLOAD_ROLE))
        nxt = self.row_model.index(index.row() + 1, 0)
        if nxt.isValid() and nxt.data(KIND_ROLE) == "row":
            return self.record_key_of(nxt.data(PAYLOAD_ROLE))
        return None

    def _schedule_anchor_restore(self, draw_key: str | None, ordinal: int, offset: int) -> None:
        self._restore_token += 1
        token = self._restore_token
        self._pending_anchor = (draw_key, max(0, ordinal), max(0, offset))
        # Two turns allow QListView to finish laying out variable-size rows
        # after a reset before the scroll range is known.
        QTimer.singleShot(0, lambda: self._apply_anchor(token, final=False))
        QTimer.singleShot(15, lambda: self._apply_anchor(token, final=True))

    def _apply_anchor(self, token: int, *, final: bool) -> None:
        if token != self._restore_token or self._pending_anchor is None:
            return
        draw_key, ordinal, offset = self._pending_anchor
        target = None
        if draw_key:
            for i, (kind, payload, _key) in enumerate(self.items):
                if kind == "row" and self.record_key_of(payload) == draw_key:
                    target = i
                    break
        if target is None:
            # Nearest surviving ordinal is the fallback when a filter removes
            # the exact row.  Always clamp to an existing row.
            target = min(max(0, ordinal), max(0, self.items.__len__() - 1)) if self.items else -1
        if target >= 0:
            index = self.row_model.index(target, 0)
            self._restoring = True
            try:
                self.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtTop)
                if offset:
                    bar = self.verticalScrollBar()
                    bar.setValue(min(bar.maximum(), bar.value() + offset))
            finally:
                self._restoring = False
        if final:
            self._pending_anchor = None

    def _on_scroll(self, _value: int) -> None:
        # New rows are measured lazily by the view; no page loading is needed.
        return

    # -- source / mode -----------------------------------------------------
    def set_source(self, draws: list[gi.Draw], *, pool_has_up: bool, full_count: int, hard: int,
                   lower_bound: bool = False) -> None:
        self.all_draws = [draw for draw in draws if isinstance(draw, gi.Draw)]
        self.pool_has_up = bool(pool_has_up)
        self.full_count = int(full_count)
        self.hard = int(hard or 90)
        self.lower_bound = bool(lower_bound)
        self._row_cache.clear()
        self._meter_cache.clear()
        self._art_requested.clear()
        self.rebuild_items(keep_anchor=False)

    def _build_items(self) -> None:
        self.history = gi.group_draw_months(self.all_draws)
        self.display_draws = gi.history_mode_draws(self.all_draws, self.mode)
        self.keys_by_draw = {}
        by_identity = {id(draw): key for draw, key in zip(self.all_draws, self.history.keys_by_draw)}
        items: list[tuple[str, object, str]] = []
        seen_groups: set[str] = set()
        for draw in self.display_draws:
            key = by_identity.get(id(draw))
            self.keys_by_draw[id(draw)] = key
            if key and key not in seen_groups and key in self.history.groups:
                header = gi.month_header(self.history, key)
                items.append(("header", header, key))
                seen_groups.add(key)
            items.append(("row", draw, key or ""))
        self.items = items

    def rebuild_items(self, *, keep_anchor: bool = False) -> None:
        self._restore_token += 1
        self._pending_anchor = None
        draw_key = self._first_visible_draw_key() if keep_anchor else None
        ordinal = self._first_visible_index() if keep_anchor else 0
        bar = self.verticalScrollBar()
        offset = max(0, bar.value() - self.visualRect(self.row_model.index(ordinal, 0)).top()) if keep_anchor and self.row_model.rowCount() else 0
        self._build_items()
        self.start, self.end = 0, len(self.items)
        self.reset_paint_log()
        self.row_model.set_items(self.items)
        self.status_label.setText(self.status_text)
        self._sync_empty_overlay()
        if keep_anchor and self.items:
            self._schedule_anchor_restore(draw_key, ordinal, offset)
        else:
            self.scrollToTop()
        self.viewport().update()

    def _sync_empty_overlay(self) -> None:
        if self.empty_label.parent() is None:
            self.empty_label.setParent(self.viewport())
        self.empty_label.setGeometry(self.viewport().rect().adjusted(8, 8, -8, -8))
        self.empty_label.setVisible(not self.items)
        if not self.items:
            self.empty_label.raise_()

    def resizeEvent(self, event):  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._sync_empty_overlay()

    def set_mode(self, mode: str) -> None:
        mode = "all" if str(mode).lower() == "all" else "top"
        if mode == self.mode:
            return
        draw_key = self._first_visible_draw_key()
        ordinal = self._first_visible_index()
        bar = self.verticalScrollBar()
        index = self.row_model.index(ordinal, 0) if self.row_model.rowCount() else QModelIndex()
        offset = max(0, bar.value() - self.visualRect(index).top()) if index.isValid() else 0
        self.mode = mode
        self._build_items()
        self.start, self.end = 0, len(self.items)
        self.reset_paint_log()
        self.row_model.set_items(self.items)
        self.status_label.setText(self.status_text)
        self._sync_empty_overlay()
        if self.items:
            self._schedule_anchor_restore(draw_key, ordinal, offset)
        self.modeChanged.emit(mode)

    # -- loading compatibility --------------------------------------------
    def load_more_down(self) -> bool:
        return False

    def load_more_up(self) -> bool:
        return False

    # -- interaction -------------------------------------------------------
    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            index = self.indexAt(event.position().toPoint())
            if index.isValid() and index.data(KIND_ROLE) == "row":
                draw = index.data(PAYLOAD_ROLE)
                key = self.record_key_of(draw)
                if key in self.expanded:
                    self.expanded.discard(key)
                else:
                    self.expanded.add(key)
                self.row_model.dataChanged.emit(index, index, [Qt.ItemDataRole.SizeHintRole])
                self.viewport().update()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 - Qt override
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            index = self.currentIndex()
            if index.isValid() and index.data(KIND_ROLE) == "row":
                draw = index.data(PAYLOAD_ROLE)
                key = self.record_key_of(draw)
                if key in self.expanded:
                    self.expanded.discard(key)
                else:
                    self.expanded.add(key)
                self.row_model.dataChanged.emit(index, index, [Qt.ItemDataRole.SizeHintRole])
                self.viewport().update()
                event.accept()
                return
        super().keyPressEvent(event)

    def viewportEvent(self, event):  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.ToolTip:
            index = self.indexAt(event.pos())
            text = index.data(Qt.ItemDataRole.ToolTipRole) if index.isValid() else ""
            if text:
                from PySide6.QtWidgets import QToolTip
                QToolTip.showText(event.globalPos(), str(text), self.viewport())
            else:
                from PySide6.QtWidgets import QToolTip
                QToolTip.hideText()
            return True
        return super().viewportEvent(event)
