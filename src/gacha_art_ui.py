"""Qt bridge and paint widgets for gacha artwork.

The bridge keeps all file/network I/O off the GUI thread, deduplicates equal
requests, drops results from an older generation, retries a failure once and
stores decoded pixmaps in a small LRU.  Paint widgets never perform I/O.
"""

from __future__ import annotations

import threading
import weakref
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QWidget

from src.gacha_art import GachaArtStore
from src.gacha_art_catalog import SILVER_FALLBACK_FOCUS, framing

CACHE_LIMIT = 128


def _key(name: str, kind: str) -> str:
    return f"{name}\u0000{kind}"


def paint_cover(painter: QPainter, rect: QRectF, pixmap: QPixmap, *, radius: float = 7.0,
                circular: bool = False) -> None:
    """Draw a centre-cropped pixmap inside a rounded (or circular) clip."""

    if pixmap is None or pixmap.isNull() or rect.width() <= 0 or rect.height() <= 0:
        return
    painter.save()
    path = QPainterPath()
    if circular:
        path.addEllipse(rect)
    else:
        path.addRoundedRect(rect, radius, radius)
    painter.setClipPath(path)
    scaled = pixmap.scaled(int(rect.width()), int(rect.height()), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation)
    sx = max(0, (scaled.width() - int(rect.width())) // 2)
    sy = max(0, (scaled.height() - int(rect.height())) // 2)
    painter.drawPixmap(int(rect.x()), int(rect.y()), scaled, sx, sy, int(rect.width()), int(rect.height()))
    painter.restore()


class GachaArtBridge(QObject):
    """Resolve artwork on a private pool and notify widgets on the GUI thread."""

    _resolved = Signal(str, object, int)

    def __init__(self, store: GachaArtStore | None = None, parent=None, *, online: bool = False):
        super().__init__(parent)
        if store is None:
            self.store = GachaArtStore(allow_network=online)
        else:
            # 显式传入的 store 是 allow_network 的唯一事实来源。调用方要求联网
            # （online=True）却给了离线 store 时直接拒绝，而不是静默保持离线。
            if online and not bool(getattr(store, "allow_network", False)):
                raise ValueError("GachaArtBridge(online=True) requires a store with allow_network=True")
            self.store = store
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="gacha-art-ui")
        self._lock = threading.RLock()
        self._cache: OrderedDict[str, QPixmap] = OrderedDict()
        self._focus: dict[str, object] = {}
        self._callbacks: dict[str, list[weakref.ref]] = {}
        self._attempts: dict[str, int] = {}
        self._jobs: dict[str, object] = {}
        self._failed: set[str] = set()
        self._closed = False
        self._generation = 0
        self._resolved.connect(self._on_resolved)

    # -- cache / subscription ---------------------------------------------
    def cached(self, name: str, kind: str) -> QPixmap | None:
        with self._lock:
            value = self._cache.get(_key(name, kind))
            if value is not None:
                self._cache.move_to_end(_key(name, kind))
            return value

    def is_failed(self, name: str, kind: str) -> bool:
        with self._lock:
            return _key(name, kind) in self._failed

    def focus(self, name: str, kind: str):
        with self._lock:
            return self._focus.get(_key(name, kind))

    def is_pending(self, name: str, kind: str) -> bool:
        with self._lock:
            return _key(name, kind) in self._jobs

    def subscribe(self, name: str, kind: str, callback) -> QPixmap | None:
        """Register a weak callback and start resolution if not already done.

        ``callback(pixmap_or_None)`` runs on the GUI thread.  A cached pixmap is
        returned immediately (and also delivered through the callback on the
        next event-loop turn only by the caller's normal cached branch).
        """

        if not isinstance(name, str) or not name.strip() or kind not in {"avatar", "banner", "portrait"}:
            return None
        cached = self.cached(name, kind)
        if cached is not None:
            return cached
        key = _key(name, kind)
        with self._lock:
            if self._closed or key in self._failed:
                return None
            bucket = self._callbacks.setdefault(key, [])
            try:
                ref = weakref.WeakMethod(callback) if getattr(callback, "__self__", None) is not None else weakref.ref(callback)
            except TypeError:
                return None
            if not any(item() == callback for item in bucket):
                bucket.append(ref)
            if key not in self._jobs:
                self._submit_locked(name, kind)
        return None

    def _submit_locked(self, name: str, kind: str) -> None:
        key = _key(name, kind)
        generation = self._generation
        self._attempts[key] = self._attempts.get(key, 0) + 1
        try:
            self._jobs[key] = self._executor.submit(self._worker, name, kind, generation)
        except RuntimeError:
            self._jobs.pop(key, None)

    def _worker(self, name: str, kind: str, generation: int) -> None:
        image = QImage()
        focus = None
        try:
            asset = self.store.resolve(name, kind) if getattr(self.store, "allow_network", False) else self.store.resolve_cached(name, kind)
            if asset is not None and asset.path:
                focus = asset.focus
                with open(asset.path, "rb") as handle:
                    data = handle.read(6 * 1024 * 1024 + 1)
                if len(data) <= 6 * 1024 * 1024:
                    image = QImage.fromData(data)
        except Exception:
            image = QImage()
        if generation == self._generation or self._closed:
            try:
                self._resolved.emit(_key(name, kind), (image, focus), generation)
            except RuntimeError:
                pass

    def _on_resolved(self, key: str, image: object, generation: int) -> None:
        with self._lock:
            if self._closed:
                return
            if generation != self._generation:
                return
            self._jobs.pop(key, None)
            pixmap = None
            if isinstance(image, tuple) and len(image) == 2:
                image, focus = image
                self._focus[key] = focus
            if isinstance(image, QImage) and not image.isNull():
                pixmap = QPixmap.fromImage(image)
                if pixmap.isNull():
                    pixmap = None
            if pixmap is None:
                if self._attempts.get(key, 1) < 2:
                    name, kind = key.split("\u0000", 1)
                    self._submit_locked(name, kind)
                    return
                self._failed.add(key)
                callbacks = self._callbacks.pop(key, [])
            else:
                self._cache[key] = pixmap
                self._cache.move_to_end(key)
                while len(self._cache) > CACHE_LIMIT:
                    self._cache.popitem(last=False)
                callbacks = self._callbacks.pop(key, [])
        for ref in callbacks:
            callback = ref()
            if callback is None:
                continue
            try:
                callback(pixmap)
            except RuntimeError:
                continue

    def retry_failed(self) -> None:
        """Allow previously failed keys to be attempted again (e.g. went online)."""

        with self._lock:
            self._failed.clear()

    def invalidate(self) -> None:
        with self._lock:
            self._generation += 1
            self._cache.clear()
            self._callbacks.clear()
            self._attempts.clear()
            self._jobs.clear()
            self._failed.clear()
            self._focus.clear()
        try:
            self.store.invalidate()
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._generation += 1
            self._cache.clear()
            self._callbacks.clear()
            self._jobs.clear()
        try:
            self.store.close()
        except Exception:
            pass
        self._executor.shutdown(wait=False, cancel_futures=True)


class GachaAvatarBadge(QWidget):
    """Rounded/circular avatar; gracefully absent until artwork is ready."""

    def __init__(self, parent=None, *, size: int = 34, circular: bool = False, radius: float = 7.0,
                 fallback: str = "", color: str = "#f3c981"):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._size = int(size)
        self._circular = bool(circular)
        self._radius = float(radius)
        self._fallback = str(fallback or "")
        self._color = QColor(color)
        self.setFixedSize(self._size, self._size)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet("background: transparent;")

    def bind(self, bridge: GachaArtBridge | None, name: str, kind: str = "avatar") -> None:
        if bridge is None or not name:
            return
        cached = bridge.subscribe(name, kind, self._art_ready)
        if cached is not None:
            self._art_ready(cached)

    def _art_ready(self, pixmap) -> None:
        if pixmap is not None and not pixmap.isNull():
            self._pixmap = pixmap
            self.update()

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0, 0, self.width(), self.height())
        if not self._pixmap.isNull():
            paint_cover(painter, rect, self._pixmap, radius=self._radius, circular=self._circular)
        elif self._fallback:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._color)
            if self._circular:
                painter.drawEllipse(rect)
            else:
                painter.drawRoundedRect(rect, self._radius, self._radius)
        return


class GachaPortraitFrame(QWidget):
    """Framed portrait/banner with upstream focus arithmetic and fade edges."""

    def __init__(self, parent=None, *, width: int = 196, height: int = 72, banner: bool = True,
                 opacity: float = 0.65):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._focus = None
        self._banner = bool(banner)
        self._opacity = float(opacity)
        self._placeholder = ""
        self.setFixedSize(int(width), int(height))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def set_artwork(self, pixmap: QPixmap | None, focus=None, placeholder: str = "") -> None:
        self._pixmap = pixmap if pixmap is not None else QPixmap()
        self._focus = focus
        self._placeholder = placeholder
        self.update()

    def has_artwork(self) -> bool:
        return not self._pixmap.isNull()

    def paintEvent(self, _event):  # noqa: N802 - Qt override
        if self._pixmap.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        frame_w, frame_h = float(self.width()), float(self.height())
        rect = QRectF(0, 0, frame_w, frame_h)
        painter.setClipRect(rect)
        painter.setOpacity(self._opacity)
        img_w, img_h = float(self._pixmap.width()), float(self._pixmap.height())
        try:
            fx, fy, height = framing(self._focus, self._banner)
        except Exception:
            fx, fy, height = SILVER_FALLBACK_FOCUS["portrait" if self._banner else "avatar"]
        fx, fy, height = float(fx), float(fy), float(height)
        # Upstream: h = focus.h in logical px, w = img_w * h / img_h, then
        # centre the focus point in the frame.
        width = img_w * height / img_h if img_h else 0.0
        dx = frame_w / 2.0 - fx / 100.0 * width
        dy = frame_h / 2.0 - fy / 100.0 * height
        painter.drawPixmap(QRectF(dx, dy, width, height), self._pixmap, QRectF(0, 0, img_w, img_h))
        painter.resetTransform()
        if self._banner:
            # Left clear -> opaque artwork -> right clear.  Four stops match the
            # upstream alpha mask (2%, 36%, 74%, 99%).
            painter.setOpacity(1.0)
            from PySide6.QtGui import QLinearGradient
            fade = QLinearGradient(0, frame_h / 2, frame_w, frame_h / 2)
            # CSS mask: transparent 2%, opaque 36%..74%, transparent 99%.
            # DestinationIn keeps the artwork in proportion to the mask alpha.
            fade.setColorAt(0.02, QColor(0, 0, 0, 0))
            fade.setColorAt(0.36, QColor(0, 0, 0, 255))
            fade.setColorAt(0.74, QColor(0, 0, 0, 255))
            fade.setColorAt(0.99, QColor(0, 0, 0, 0))
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            painter.fillRect(rect, fade)
        return


__all__ = ["CACHE_LIMIT", "GachaArtBridge", "GachaAvatarBadge", "GachaPortraitFrame", "paint_cover"]
