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
import math

from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPalette, QPen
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

# The model materialises at most these batches while the virtualised delegate
# paints only the viewport.  Scrolling near either edge reveals another batch.
BATCH = 32
ROW_ESTIMATE = 58

# The enlarged history is a fixed, opaque deep layer inside the page overlay.
# Its delegate ink and header controls must describe this surface regardless of
# the application's current light/dark theme.
OVERLAY_PANEL_COLOR = "#1d1a29"
OVERLAY_TEXT_COLOR = "#ededf2"
OVERLAY_SECONDARY_COLOR = "#a6a6b3"
OVERLAY_ACTIVE_COLOR = "#d9ccff"

KIND_ROLE = int(Qt.ItemDataRole.UserRole) + 1
KEY_ROLE = int(Qt.ItemDataRole.UserRole) + 2
PAYLOAD_ROLE = int(Qt.ItemDataRole.UserRole) + 3


class ElidedLabel(QLabel):
    """Single-line label that elides visually while keeping the full tooltip."""

    def __init__(self, text: str = "", parent=None, *, reserve_width: bool = False):
        super().__init__(parent)
        self._full_text = ""
        self._reserve_width = bool(reserve_width)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(20)
        self.setFullText(text)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        hint = super().sizeHint()
        if self._reserve_width:
            # Eliding rewrites the visible text, which would otherwise shrink the
            # hint to "…" and starve the label inside compact rows (chips).
            wanted = self.fontMetrics().horizontalAdvance(self._full_text) + 6
            hint = QSize(max(hint.width(), wanted), hint.height())
        return hint

    def setFullText(self, text: str) -> None:  # noqa: N802 - compatibility API
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        if self._reserve_width:
            self.updateGeometry()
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
                  opacity: float = 1.0, focus: bool = False, dark: bool = True) -> bool:
        """Paint already-resolved artwork only.

        Pending, offline and failed lookups are deliberately invisible: a glyph
        or gradient in their place reads as a broken asset rather than a
        loading state.  Callers draw their ordinary typographic fallback.
        """
        pixmap = self.view.ensure_art(name, kind)
        if pixmap is None or pixmap.isNull():
            return False
        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.setClipPath(clip)
        if not focus:
            painter.setOpacity(opacity)
            paint_cover(painter, rect, pixmap, radius=radius)
        else:
            painter.setOpacity(max(0.0, min(1.0, opacity)))
            img_w, img_h = float(pixmap.width()), float(pixmap.height())
            asset_focus = self.view.bridge.focus(name, kind) if self.view.bridge is not None else None
            try:
                from src.gacha_art_catalog import framing
                fx, fy = framing(asset_focus, True)
            except Exception:
                fx, fy = 50.0, 25.0
            # Cover the rect with a single uniform scale, then anchor the
            # configured focus point inside the visible window.  Scaling width
            # and height independently squashes wide artwork; cover keeps the
            # original aspect ratio and lets the overflow be clipped.
            scale = max(rect.width() / img_w if img_w else 0.0,
                        rect.height() / img_h if img_h else 0.0)
            width = img_w * scale
            height = img_h * scale
            dx = rect.center().x() - float(fx) / 100.0 * width
            dy = rect.center().y() - float(fy) / 100.0 * height
            painter.drawPixmap(QRectF(dx, dy, width, height), pixmap, QRectF(0, 0, img_w, img_h))
        painter.restore()
        return True

    def _paint_banner(self, painter: QPainter, option, banner: QRectF, name: str, *, dark: bool) -> bool:
        """Paint the month banner with a left fade without erasing the viewport.

        Erasing the live painter with DestinationOut also removes the row
        background under the banner, so the hole exposes the view's fallback
        base colour and reads as a bright vertical slab.  The artwork is
        therefore drawn onto a private transparent layer, faded there with a
        DestinationIn alpha mask, and only then composited onto the row:
        transparent pixels now reveal the real row/panel behind the banner.
        The aspect-preserving focus crop, 0.65 opacity and 9 px rounding are
        unchanged.
        """
        ratio = 1.0
        device = painter.device()
        if device is not None:
            try:
                ratio = max(1.0, float(device.devicePixelRatioF() or 1.0))
            except Exception:
                ratio = 1.0
        layer = QImage(max(1, int(math.ceil(banner.width() * ratio))),
                       max(1, int(math.ceil(banner.height() * ratio))),
                       QImage.Format.Format_ARGB32_Premultiplied)
        layer.fill(Qt.GlobalColor.transparent)
        layer.setDevicePixelRatio(ratio)
        local = QRectF(0.0, 0.0, banner.width(), banner.height())
        layer_painter = QPainter(layer)
        try:
            layer_painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            layer_painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            if not self._draw_art(layer_painter, option, local, name, "banner", radius=9.0,
                                  opacity=0.65, focus=True, dark=dark):
                return False
            # The old DestinationOut gradient went 255 -> 130 at 55% of the
            # fade run -> 0 at 34% of the banner; the equivalent retained
            # alpha is 0 -> 130 -> 255, opaque for the rest of the banner.
            mask = QLinearGradient(0.0, 0.0, banner.width() * 0.34, 0.0)
            mask.setColorAt(0.0, QColor(0, 0, 0, 0))
            mask.setColorAt(0.55, QColor(0, 0, 0, 130))
            mask.setColorAt(1.0, QColor(0, 0, 0, 255))
            layer_painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            layer_painter.setPen(Qt.PenStyle.NoPen)
            layer_painter.setBrush(mask)
            layer_painter.drawRect(local)
        finally:
            layer_painter.end()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(banner.topLeft(), layer)
        painter.restore()
        return True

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
        art_rect = rect.adjusted(padding, 0, -padding, 0)
        if draw is not None:
            # A mask fades the banner into the row rather than ending in a hard
            # rectangle. No fallback plate/star is painted while art is absent.
            if self._paint_banner(painter, option, banner, draw.name, dark=dark):
                self.view.note_painted("header", draw.name)
                art_rect.setRight(banner.left() - padding)
        painter.setPen(text)
        painter.setFont(self._font(option, 15, bold=True))
        title_rect = QRectF(art_rect.left(), rect.top() + 10, max(40.0, art_rect.width()), 24)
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
        painted_avatar = _art_eligible(draw, row) and self._draw_art(
            painter, option, badge, row.name, "avatar", radius=7.0, dark=dark)
        if not painted_avatar:
            # Rule-coloured rarity badge; never initials or a fake portrait.
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_alpha(color, 235))
            painter.drawRoundedRect(badge, 7, 7)
            painter.setPen(QColor("#17131f") if color.lightness() > 140 else QColor("#ffffff"))
            painter.setFont(self._font(option, 10, bold=True))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, row.label or "—")
        right_w = min(154.0, max(92.0, rect.width() * 0.30))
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
            # A single capsule doubles as label and pull metric: coloured
            # diagonal stripes occupy only the elapsed fraction, while the
            # complete track remains legible behind the inset dark text.
            pill = QRectF(right.left(), rect.top() + pad_y + 3.0, right.width(), 24.0)
            fraction = max(0.0, min(1.0, float(meter.fraction)))
            painter.save()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_alpha(QColor(meter.color), 48))
            painter.drawRoundedRect(pill, 7, 7)
            clip_path = QPainterPath()
            clip_path.addRoundedRect(pill, 7, 7)
            painter.setClipPath(clip_path)
            painter.setBrush(QColor(meter.color))
            fill = QRectF(pill.left(), pill.top(), max(12.0, pill.width() * fraction), pill.height())
            painter.drawRect(fill)
            stripe_pen = QPen(_alpha(QColor("#221c28"), 42), 2.0)
            painter.setPen(stripe_pen)
            # 45-degree stripes clipped to the capsule, not to the fill, so
            # antialiased edges stay clean at every fraction.
            step = 7.0
            x = pill.left() - pill.height()
            while x < pill.right():
                painter.drawLine(QPointF(x, pill.bottom()), QPointF(x + pill.height(), pill.top()))
                x += step
            painter.restore()
            label = view.meter_label(draw, meter)
            painter.setPen(QColor("#221c28"))
            painter.setFont(self._font(option, 11, bold=True))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter,
                             QFontMetrics(painter.font()).elidedText(label, Qt.TextElideMode.ElideRight, int(pill.width() - 8)))
            if row.missed:
                stamp = QRectF(rect.right() - pad_x - 27.0, rect.top() + pad_y + 1.0, 27.0, 27.0)
                painter.save()
                painter.translate(stamp.center())
                painter.rotate(-12.0)
                painter.translate(-stamp.center())
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(meter.color), 1.8))
                painter.drawEllipse(stamp.adjusted(0.5, 0.5, -0.5, -0.5))
                painter.setPen(QPen(QColor(meter.color), 0.9))
                painter.drawEllipse(stamp.adjusted(3.0, 3.0, -3.0, -3.0))
                painter.setFont(self._font(option, 10, bold=True))
                painter.drawText(stamp, Qt.AlignmentFlag.AlignCenter, _tr("歪", "Off"))
                painter.restore()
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
        self._full_items: list[tuple[str, object, str]] = []
        self.offset_records = 0
        self.loaded_records = 0
        self.total_records = 0
        self._changing_window = False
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
        # Reserve a slim footer inside the list for the loading status without
        # overlaying the final record.  The list remains fully virtual.
        self.setViewportMargins(0, 0, 0, 24)
        self.status_label.setGeometry(0, 0, 10, 24)
        self.status_label.setAccessibleName(self.status_label.text())
        self.verticalScrollBar().valueChanged.connect(self._on_scroll)

    def set_surface_palette(self, palette: QPalette, *, overlay: bool = False) -> None:
        """Keep painted row ink and label roles on the actual backdrop.

        ``HistoryDelegate`` derives both its light/dark row treatment and its
        text colour from the view's palette.  A transparent stylesheet can
        leave that palette stale, so always install the caller's explicit
        palette and, while the fixed deep overlay is open, replace its window
        roles with the overlay surface ink.  Clearing the label styles on close
        restores the kit's theme-role text for the normal expanded panel.
        """
        resolved = QPalette(palette)
        if overlay:
            surface = QColor(OVERLAY_PANEL_COLOR)
            ink = QColor(OVERLAY_TEXT_COLOR)
            for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base):
                resolved.setColor(role, surface)
            for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                         QPalette.ColorRole.ButtonText):
                resolved.setColor(role, ink)
        self.setPalette(resolved)
        label_style = (
            f"color: {OVERLAY_SECONDARY_COLOR}; background: transparent;" if overlay else ""
        )
        self.status_label.setStyleSheet(label_style)
        self.empty_label.setStyleSheet(label_style)

    # QListView takes the model as its scroll area; expose the same transparent
    # content backdrop older layouts referenced without adding record widgets.
    @property
    def scroll(self):
        return self

    def indexAt(self, point):  # noqa: N802 - Qt override
        """Return the nearest row when ``point`` falls inside the item spacing.

        ``QListView`` lays rows out on a grid with a small gap between them and
        reports no index for pixels in that gap.  The gap is only a few pixels
        wide, so hovering or clicking there should still address the adjacent
        record instead of reading as "nothing under the pointer".
        """
        index = super().indexAt(point)
        if index.isValid():
            return index
        gap = max(2, int(self.spacing()) * 2 + 1)
        for offset in range(1, gap + 1):
            for probe in (QPoint(point.x(), point.y() - offset), QPoint(point.x(), point.y() + offset)):
                index = super().indexAt(probe)
                if index.isValid():
                    return index
        return QModelIndex()

    @property
    def status_text(self) -> str:
        if not self.display_draws:
            return _tr("这段时间没有抽卡记录", "No gacha records in this period")
        if self.offset_records > 0:
            return _tr("上下滚动查看更多", "Scroll up or down for more")
        if self.loaded_records < self.total_records:
            return _tr("向下滚动查看更多", "Scroll down for more")
        return _tr("已显示全部 {n} 条", "Showing all {n} records").format(n=f"{self.total_records:,}")

    def meter_label(self, draw: gi.Draw, meter: gi.LuckMeter | None = None) -> str:
        """Text inside the top-rarity meter; never presents a bound as exact."""

        meter = meter or self.meter_for(draw)
        # ``interval is None`` is itself proof that earlier history is
        # unavailable (first observed top rarity), independent of whether a
        # caller also flagged the whole pool as lower_bound. Never let that
        # lower bound masquerade as an exact pull count or a luck verdict.
        unknown = draw.interval is None
        label = ("≥" + meter.label) if unknown else meter.label
        if meter.badge and not unknown:
            label += " " + _tr(meter.badge, {"超欧": "Super lucky", "超非": "Super unlucky"}.get(meter.badge, meter.badge))
        return label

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
        # A row's identity must be unique even when many pulls share a month.
        # ``keys_by_draw`` is the month-group mapping used for headers only.
        return record_key(draw)

    def row_tooltip(self, draw: gi.Draw, row: gi.HistoryRow) -> str:
        parts = [f"{draw.rank}★ {row.name} · {row.label}".strip()]
        if row.result_text:
            parts.append(row.result_text)
        if row.is_top:
            meter = self.meter_for(draw)
            tip = meter.tooltip
            if draw.interval is None:
                tip += _tr(" · 已知下限，非精确记录", " · known lower bound, not an exact interval")
            parts.append(tip)
            if row.missed and row.stamp_title:
                parts.append(row.stamp_title)
        if self.record_key_of(draw) in self.expanded:
            parts.append(_tr("单击收起详情", "Click to collapse details"))
        else:
            parts.append(_tr("单击展开详情", "Click to expand details"))
        return "\n".join(part for part in parts if part)

    # -- artwork -----------------------------------------------------------
    def set_bridge(self, bridge: GachaArtBridge | None) -> None:
        """Follow the owning page to a freshly created artwork bridge."""
        if bridge is self.bridge:
            return
        self.bridge = bridge
        # Subscriptions belonged to the old bridge/account generation.
        self._art_requested.clear()
        self.viewport().update()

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
        detail_font = self.font()
        detail_font.setPixelSize(11)
        metrics = QFontMetrics(detail_font)
        bounds = metrics.boundingRect(0, 0, max(40, width - 22), 10000,
                                      int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft), row.detail)
        return max(18, bounds.height() + 8)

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
        if self._restoring or self._changing_window or self._pending_anchor is not None:
            return
        if not self.items:
            return
        bar = self.verticalScrollBar()
        # Near either edge: one bounded batch is appended, never the full log.
        if bar.value() <= 48 and self.offset_records > 0:
            self.load_more_up()
        elif bar.maximum() - bar.value() <= 48 and self.offset_records + self.loaded_records < self.total_records:
            self.load_more_down()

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
        self.total_records = len(self.display_draws)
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
        self._full_items = items

    def _window_items(self) -> list[tuple[str, object, str]]:
        """Project only the loaded contiguous record window and its headers."""

        first = self.offset_records
        end = min(self.total_records, first + self.loaded_records)
        if first >= self.total_records or end <= first:
            return []
        selected: list[tuple[str, object, str]] = []
        ordinal = -1
        pending_header = None
        for item in self._full_items:
            if item[0] == "header":
                pending_header = item
                continue
            ordinal += 1
            if ordinal < first:
                pending_header = None
                continue
            if ordinal >= end:
                break
            if pending_header is not None:
                selected.append(pending_header)
                pending_header = None
            selected.append(item)
        return selected

    def _record_ordinal(self, key: str | None) -> int | None:
        if key:
            for ordinal, draw in enumerate(self.display_draws):
                if self.record_key_of(draw) == key:
                    return ordinal
        return None

    def _install_window(self, first: int, loaded: int) -> None:
        """Replace the model's bounded rows without triggering another batch."""

        total = self.total_records
        first = max(0, min(int(first), total))
        loaded = max(0, min(int(loaded), total - first))
        self.offset_records = first
        self.loaded_records = loaded
        self.items = self._window_items()
        self.start, self.end = first, first + loaded
        was_changing = self._changing_window
        self._changing_window = True
        try:
            self.row_model.set_items(self.items)
        finally:
            self._changing_window = was_changing
        self.status_label.setText(self.status_text)
        self.status_label.setAccessibleName(self.status_label.text())
        self._sync_empty_overlay()

    def _anchor_before_reset(self) -> tuple[str | None, int, int]:
        if not self.items or not self.row_model.rowCount():
            return None, 0, 0
        bar = self.verticalScrollBar()
        model_row = self._first_visible_index()
        index = self.row_model.index(model_row, 0)
        top = self.visualRect(index).top() if index.isValid() else 0
        offset = max(0, bar.value() - top)
        key = self._first_visible_draw_key()
        if key is None:
            # A month header can be first; use its first record as the anchor.
            for i, (kind, payload, _group) in enumerate(self.items):
                if kind == "row":
                    key = self.record_key_of(payload)
                    model_row = i
                    break
        return key, model_row, offset

    def rebuild_items(self, *, keep_anchor: bool = False) -> None:
        self._restore_token += 1
        self._pending_anchor = None
        draw_key, ordinal, offset = self._anchor_before_reset() if keep_anchor else (None, 0, 0)
        self._build_items()
        self.reset_paint_log()
        first = 0
        if keep_anchor and draw_key:
            record = self._record_ordinal(draw_key)
            if record is not None:
                # Keep a couple of preceding context rows visible, in the
                # same bounded batch size.
                first = max(0, record - 2)
        loaded = min(BATCH, self.total_records - first)
        self._install_window(first, loaded)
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
        # A non-empty list announces whether further scrolling is possible;
        # an empty list shows only the dedicated empty-state message.
        self.status_label.setText(self.status_text)
        self.status_label.setAccessibleName(self.status_label.text())
        self.status_label.setGeometry(0, max(0, self.height() - 24), self.width(), 24)
        self.status_label.setVisible(bool(self.items))
        if self.items:
            self.status_label.raise_()

    def resizeEvent(self, event):  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._sync_empty_overlay()

    def showEvent(self, event):  # noqa: N802 - Qt override
        super().showEvent(event)
        self._sync_empty_overlay()
        self.status_label.raise_()

    def set_mode(self, mode: str) -> None:
        mode = "all" if str(mode).lower() == "all" else "top"
        if mode == self.mode:
            return
        draw_key, ordinal, offset = self._anchor_before_reset()
        self.mode = mode
        self.rebuild_items(keep_anchor=True)
        if self.items:
            self._schedule_anchor_restore(draw_key, ordinal, offset)
        self.modeChanged.emit(mode)

    # -- bounded batch loading ---------------------------------------------
    def load_more_down(self) -> bool:
        remaining = self.total_records - self.offset_records - self.loaded_records
        if remaining <= 0:
            return False
        bar = self.verticalScrollBar()
        value = bar.value()
        added = min(BATCH, remaining)
        self._restoring = True
        try:
            self._install_window(self.offset_records, self.loaded_records + added)
            bar.setValue(min(value, bar.maximum()))
        finally:
            self._restoring = False
        self.viewport().update()
        return True

    def load_more_up(self) -> bool:
        if self.offset_records <= 0:
            return False
        draw_key, model_row, offset = self._anchor_before_reset()
        added = min(BATCH, self.offset_records)
        self._restore_token += 1
        self._pending_anchor = None
        self._install_window(self.offset_records - added, self.loaded_records + added)
        if self.items:
            self._schedule_anchor_restore(draw_key, model_row, offset)
        self.viewport().update()
        return True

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
