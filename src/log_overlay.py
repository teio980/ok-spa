"""Optional read-only task log panel shown over the game and ok-spa windows.

The panel only observes logging output.  It has no input controls, is excluded
from hit testing, never activates on show, and stays visible while the option
is enabled and the game window is available.  It must remain visible when the
ok-spa window covers the game, because one-click daily runs are started there.
"""
from __future__ import annotations

from collections import deque
import logging
import re
import threading
import time

from src.config_options import (
    LOG_OVERLAY_ENABLED_KEY,
    LOG_OVERLAY_OPTION_NAME,
)

logger = logging.getLogger(__name__)

MAX_LINES = 9
DISPLAY_LINES = 7
MAX_TEXT = 120
_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s]+")
_TECH_RE = re.compile(r"^[a-z_]+[ (]")
_GOOD_PREFIXES = ("完成", "已", "成功", "发现", "击败", "结束", "任务完成")
_BAD_PREFIXES = ("失败", "错误", "异常", "停止", "超时")


def redact_text(text: str) -> str:
    """Keep one short, log-safe line without local absolute paths."""
    line = " ".join(str(text).splitlines()[:1]).strip() if str(text) else ""
    line = _PATH_RE.sub("<path>", line)
    if len(line) > MAX_TEXT:
        line = line[: MAX_TEXT - 1] + "…"
    return line


def translate_log(source: str, text: str, levelno: int = logging.INFO):
    """Translate one ``ok`` logger record to ``(grade, text)`` or ``None``.

    The purpose is a compact user-facing feed, not a full mirror of the task
    log.  Low-level click/OCR/geometry records are intentionally omitted.
    """
    source = str(source or "").strip()
    raw = str(text or "").strip()
    if not raw:
        return None
    if source == "ok":
        if raw.startswith(("info_set ", "Register ", "Unregister ")):
            return None
        if levelno < logging.WARNING:
            return None
    elif not source.endswith("Task"):
        if levelno < logging.WARNING:
            return None
    first = redact_text(raw)
    if not first or "hwnd=" in raw.lower() or "Traceback" in first:
        return None
    if source.endswith("Task"):
        lowered = first.lower()
        if first.startswith(("{", "[", "{")) or "after_sleep" in lowered:
            return None
        if first.startswith(("click", "move", "key_", "mouse_", "send_key", "sleep ")):
            return None
        if _TECH_RE.match(first) and not any(first.startswith(p) for p in _GOOD_PREFIXES):
            return None
    if levelno >= logging.ERROR or first.startswith(_BAD_PREFIXES):
        grade = "bad"
    elif levelno >= logging.WARNING:
        grade = "warn"
    elif first.startswith(_GOOD_PREFIXES):
        grade = "good"
    else:
        grade = "info"
    return grade, first


class LogFeed:
    """Bounded, thread-safe recent task-log lines for the panel."""

    def __init__(self, max_lines: int = MAX_LINES):
        self._lines = deque(maxlen=max_lines)
        self._lock = threading.Lock()
        self._last_text = None
        self._last_monotonic = 0.0

    def push(self, grade: str, text: str, *, when: float | None = None) -> bool:
        now = time.time() if when is None else float(when)
        mono = time.monotonic()
        with self._lock:
            if text == self._last_text and mono - self._last_monotonic < 1.0:
                return False
            self._last_text = text
            self._last_monotonic = mono
            self._lines.append((now, grade, text))
        return True

    def handle_record(self, record: logging.LogRecord) -> bool:
        if record.name != "ok" and not record.name.startswith("ok."):
            return False
        try:
            raw = record.getMessage()
        except Exception:
            return False
        source, sep, text = str(raw).partition(":")
        if not sep:
            source, text = "ok", raw
        translated = translate_log(source, text, record.levelno)
        if translated is None:
            return False
        grade, line = translated
        return self.push(grade, line, when=record.created)

    def visible(self, count: int = DISPLAY_LINES):
        with self._lock:
            return list(self._lines)[-count:]

    def reset(self) -> None:
        with self._lock:
            self._lines.clear()
            self._last_text = None
            self._last_monotonic = 0.0


_feed = LogFeed()


def default_log_feed() -> LogFeed:
    return _feed


class _FeedHandler(logging.Handler):
    def __init__(self, feed: LogFeed):
        super().__init__(level=logging.INFO)
        self._feed = feed

    def emit(self, record):
        try:
            self._feed.handle_record(record)
        except Exception:
            # A display concern must never interfere with task execution.
            pass


def _win_rect(hwnd):
    """Return ``(left, top, width, height)`` of a game client area or ``None``."""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        if not hwnd or not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
            return None
        if user32.IsIconic(hwnd):
            return None
        rect = wintypes.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return None
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if width < 320 or height < 240:
            return None
        origin = wintypes.POINT(0, 0)
        if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            return None
        return origin.x, origin.y, width, height
    except Exception:
        return None


def overlay_placement(enabled: bool, game_rect, line_count: int):
    """Return ``(x, y, width, height)`` for a visible overlay, else ``None``.

    Visibility depends only on the persisted option and an available game
    client area.  In particular it does not depend on which window is on top:
    one-click daily is started from the ok-spa window, which may cover the game
    while the task is running.
    """
    if not enabled or game_rect is None:
        return None
    gx, gy, gw, gh = game_rect
    width = max(360, min(660, int(gw * 0.36)))
    height = 54 + max(1, int(line_count)) * 25 + 18
    x = gx + 18
    y = gy + gh - height - 210
    if y < gy + 18:
        y = gy + 18
    return x, y, width, height


def _make_window():
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
    from PySide6.QtWidgets import QWidget

    class _LogOverlayWindow(QWidget):
        def __init__(self):
            super().__init__(None)
            self.setWindowTitle("ok-spa log overlay")
            flags = (
                Qt.Tool
                | Qt.FramelessWindowHint
                | Qt.WindowStaysOnTopHint
                | Qt.WindowTransparentForInput
                | Qt.WindowDoesNotAcceptFocus
            )
            self.setWindowFlags(flags)
            self.setAttribute(Qt.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self.setAttribute(Qt.WA_ShowWithoutActivating, True)
            self.setFocusPolicy(Qt.NoFocus)
            self._timer = QTimer(self)
            self._timer.timeout.connect(self.refresh)
            self._shown_for = None
            self._set_click_through()

        def _set_click_through(self):
            try:
                import ctypes
                from ctypes import wintypes

                hwnd = int(self.winId())
                user32 = ctypes.windll.user32
                GWL_EXSTYLE = -20
                WS_EX_TRANSPARENT = 0x20
                WS_EX_LAYERED = 0x80000
                WS_EX_TOOLWINDOW = 0x80
                WS_EX_NOACTIVATE = 0x08000000
                get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
                set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
                get_long.restype = ctypes.c_ssize_t
                get_long.argtypes = [wintypes.HWND, ctypes.c_int]
                set_long.restype = ctypes.c_ssize_t
                set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
                style = get_long(hwnd, GWL_EXSTYLE)
                style |= (
                    WS_EX_TRANSPARENT
                    | WS_EX_LAYERED
                    | WS_EX_TOOLWINDOW
                    | WS_EX_NOACTIVATE
                )
                set_long(hwnd, GWL_EXSTYLE, style)
            except Exception:
                pass

        def start(self):
            self._timer.start(200)

        def stop(self):
            self._timer.stop()
            self.hide()

        def refresh(self):
            from ok import og

            try:
                enabled = bool(_enabled_provider())
            except Exception:
                enabled = False
            if not enabled:
                self.hide()
                return
            hwnd = _game_hwnd()
            rect = _win_rect(hwnd) if hwnd else None
            if rect is None:
                self.hide()
                return
            lines = default_log_feed().visible(DISPLAY_LINES)
            placement = overlay_placement(enabled, rect, len(lines))
            if placement is None:
                self.hide()
                return
            x, y, width, height = placement
            if self._shown_for != (x, y, width, height):
                self.setGeometry(x, y, width, height)
                self._shown_for = (x, y, width, height)
            if not self.isVisible():
                self.show()
            self.raise_()
            self.update()

        def paintEvent(self, event):
            from PySide6.QtCore import QRectF, Qt
            from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen

            painter = QPainter(self)
            try:
                painter.setRenderHint(QPainter.Antialiasing, True)
                rect = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
                painter.setPen(QPen(QColor(255, 255, 255, 34), 1))
                painter.setBrush(QColor(12, 16, 23, 202))
                painter.drawRoundedRect(rect, 9, 9)
                title_font = QFont("Microsoft YaHei UI", 10)
                title_font.setBold(True)
                painter.setFont(title_font)
                painter.setPen(QColor(236, 240, 247))
                painter.drawText(16, 26, "ok-spa · 运行日志")
                hint_font = QFont("Microsoft YaHei UI", 8)
                painter.setFont(hint_font)
                painter.setPen(QColor(150, 164, 182))
                hint = "只读 · F8 显示/隐藏"
                fm = QFontMetrics(hint_font)
                painter.drawText(self.width() - 16 - fm.horizontalAdvance(hint), 26, hint)
                painter.setPen(QPen(QColor(255, 255, 255, 24), 1))
                painter.drawLine(14, 38, self.width() - 14, 38)
                colors = {
                    "info": QColor(205, 215, 228),
                    "good": QColor(132, 224, 160),
                    "warn": QColor(255, 205, 112),
                    "bad": QColor(255, 132, 132),
                }
                body_font = QFont("Microsoft YaHei UI", 9)
                painter.setFont(body_font)
                body_fm = QFontMetrics(body_font)
                lines = default_log_feed().visible(DISPLAY_LINES)
                if not lines:
                    painter.setPen(QColor(155, 168, 185))
                    painter.drawText(18, 64, "等待任务日志…")
                    return
                top = 52
                for when, grade, text in lines:
                    color = colors.get(grade, colors["info"])
                    painter.fillRect(14, top + 3, 3, 15, color)
                    painter.setPen(QColor(145, 159, 177))
                    stamp = time.strftime("%H:%M:%S", time.localtime(when))
                    painter.drawText(24, top + 16, stamp)
                    painter.setPen(color)
                    available = max(40, self.width() - 108)
                    shown = body_fm.elidedText(text, Qt.ElideRight, available)
                    painter.drawText(90, top + 16, shown)
                    top += 25
            finally:
                painter.end()

    return _LogOverlayWindow()


_overlay = None
_handler = None
_enabled_provider = lambda: False


def _game_hwnd():
    try:
        from ok import og

        dm = getattr(og, "device_manager", None)
        hwnd_window = getattr(dm, "hwnd_window", None)
        return getattr(hwnd_window, "hwnd", None)
    except Exception:
        return None


def overlay_enabled() -> bool:
    try:
        from ok import og

        config = og.global_config.get_config(LOG_OVERLAY_OPTION_NAME)
        return bool(config.get(LOG_OVERLAY_ENABLED_KEY, False))
    except Exception:
        return False


def install_log_overlay(enabled_provider=None):
    """Install the optional panel and its read-only handler once."""
    global _overlay, _handler, _enabled_provider
    if enabled_provider is not None:
        _enabled_provider = enabled_provider
    else:
        _enabled_provider = overlay_enabled
    if _overlay is not None:
        return _overlay
    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
    except Exception:
        app = None
    if not isinstance(app, QApplication):
        return None
    import logging as _logging

    target = _logging.getLogger("ok")
    _handler = _FeedHandler(default_log_feed())
    target.addHandler(_handler)
    _overlay = _make_window()
    _overlay.start()
    app.aboutToQuit.connect(close_log_overlay)
    return _overlay


def close_log_overlay():
    global _overlay, _handler
    if _handler is not None:
        try:
            logging.getLogger("ok").removeHandler(_handler)
        except Exception:
            pass
        _handler = None
    if _overlay is not None:
        try:
            _overlay.stop()
            _overlay.close()
            _overlay.deleteLater()
        except Exception:
            pass
        _overlay = None


def toggle_log_overlay() -> bool:
    """Flip the persisted overlay option; return the new enabled state."""
    from ok import og

    config = og.global_config.get_config(LOG_OVERLAY_OPTION_NAME)
    value = not bool(config.get(LOG_OVERLAY_ENABLED_KEY, False))
    config[LOG_OVERLAY_ENABLED_KEY] = value
    overlay = _overlay
    if overlay is not None:
        try:
            overlay.refresh()
        except Exception:
            pass
    return value
