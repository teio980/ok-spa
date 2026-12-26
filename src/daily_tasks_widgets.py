"""Presentation-only widgets for the daily task queue.

The queue page deliberately keeps all state and persistence in
``daily_tasks_page``/``daily_queue``.  This module only builds the native-looking
controls used by the page and emits plain UI intents.  All colours come from the
shared kit theme (via the page stylesheet) so the queue follows the same light
and dark look as every other settings page.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QSizePolicy,
    QVBoxLayout, QWidget,
)

from ok.ui.qt.kit import Button, Label
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.theme import set_style_property, theme


TOOLTIP_COLORS = {
    "light": {"bg": "#FFFFFF", "text": "#172B44", "border": "#8DAED6"},
    "dark": {"bg": "#14263D", "text": "#F3F8FF", "border": "#5A86BD"},
}


class ElidedLabel(QLabel):
    """A single-line caption that always ends with an ellipsis instead of clipping."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full_text = ""
        self._native_tooltip = True
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(20)
        self.setFullText(text)

    def fullText(self) -> str:
        return self._full_text

    def setFullText(self, text: str) -> None:
        self._full_text = str(text or "")
        self._update_elided()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_elided()

    def _update_elided(self) -> None:
        width = max(20, self.width())
        text = self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, width,
        )
        if super().text() != text:
            super().setText(text)
        self.setToolTip(self._full_text if self._native_tooltip else "")

    def set_native_tooltip(self, enabled: bool) -> None:
        self._native_tooltip = bool(enabled)
        self.setToolTip(self._full_text if self._native_tooltip else "")


class HoverTip(QLabel):
    """In-panel caption for hovered add-panel rows.

    Native tooltips render black under the frameless shell, so the description
    is shown in a small themed label inside the panel instead.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("dailyHoverTip")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.hide()

    def show_for(self, anchor, text: str, dark: bool = False) -> None:
        parent = self.parentWidget()
        if parent is None or not text:
            self.hide()
            return
        c = TOOLTIP_COLORS["dark" if dark else "light"]
        self.setStyleSheet(
            "QLabel#dailyHoverTip {"
            f" background-color: {c['bg']}; color: {c['text']};"
            f" border: 1px solid {c['border']}; border-radius: 8px;"
            " padding: 8px 10px; }"
        )
        self.setFixedWidth(max(220, min(360, parent.width() - 36)))
        self.setText(text)
        self.adjustSize()
        origin = anchor.mapTo(parent, QPoint(12, anchor.height() + 4))
        x = max(12, min(origin.x(), parent.width() - self.width() - 12))
        y = origin.y()
        if y + self.height() > parent.height() - 10:
            y = anchor.mapTo(parent, QPoint(0, 0)).y() - self.height() - 6
        self.move(x, max(8, y))
        self.raise_()
        self.show()


class AddTaskRow(QFrame):
    """One hoverable result row in the inline Add Task panel."""

    add_requested = Signal(str, str)

    def __init__(self, entry: dict, tr, parent=None):
        super().__init__(parent)
        self.kind = entry["kind"]
        self.target = entry["target"]
        self._title = entry["title"]
        self._description = entry.get("description", "")
        self._hovered = False
        self._tip = None
        self.setObjectName("dailyAddTaskRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        set_style_property(self, "hovered", False)
        self.setFixedHeight(48)
        self.setMouseTracking(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(8)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(1)
        self.title_label = QLabel(self._title, self)
        self.title_label.setObjectName("dailyAddTaskTitle")
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.desc_label = ElidedLabel(self._description, self)
        self.desc_label.setObjectName("dailyAddTaskDesc")
        self.desc_label.set_native_tooltip(False)
        self.desc_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_box.addWidget(self.title_label)
        text_box.addWidget(self.desc_label)
        layout.addLayout(text_box, 1)

        self.add_button = Button(
            tr("添加", "Add"), variant="subtle", size="small", parent=self,
        )
        self.add_button.setObjectName("dailyAddRowButton")
        self.add_button.setAccessibleName(
            tr("添加 {title}", "Add {title}").format(title=self._title)
        )
        self.add_button.clicked.connect(
            lambda: self.add_requested.emit(self.kind, self.target)
        )
        layout.addWidget(self.add_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self._tr = tr
        self._editing = True
        self._lock_reason = ""

    def set_editing(self, editing: bool, lock_reason: str) -> None:
        self._editing = bool(editing)
        self._lock_reason = str(lock_reason or "")
        self.add_button.setEnabled(self._editing)
        self.add_button.setToolTip("")

    def set_tooltip_host(self, tip) -> None:
        self._tip = tip

    def _hover_text(self) -> str:
        return f"{self._title}\n{self._description}" if self._description else self._title

    def enterEvent(self, event) -> None:
        self._hovered = True
        set_style_property(self, "hovered", True)
        if self._tip is not None:
            self._tip.show_for(self, self._hover_text(), dark=bool(theme.is_dark()))
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        set_style_property(self, "hovered", False)
        if self._tip is not None:
            self._tip.hide()
        super().leaveEvent(event)
class AddTaskPanel(Card):
    """Inline right-hand panel that replaces details while adding tasks."""

    add_requested = Signal(str, str)
    closed = Signal()

    def __init__(self, tr, parent=None):
        super().__init__(parent)
        self._tr = tr
        self._entries: list[dict] = []
        self._rows: list[AddTaskRow] = []
        self._editing = True
        self._lock_reason = ""
        self.setObjectName("dailyAddPanel")
        self.hover_tip = HoverTip(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        self.title_label = Label(tr("添加任务", "Add Task"), "title", self)
        self.title_label.setObjectName("dailyAddTitle")
        header.addWidget(self.title_label)
        header.addStretch(1)
        self.done_button = Button(tr("完成", "Done"), variant="subtle", size="small", parent=self)
        self.done_button.setObjectName("dailyAddDone")
        self.done_button.clicked.connect(self.closed.emit)
        header.addWidget(self.done_button)
        layout.addLayout(header)

        self.search = QLineEdit(self)
        self.search.setObjectName("dailyAddSearch")
        self.search.setPlaceholderText(tr("搜索任务…", "Search tasks…"))
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName(tr("搜索可添加的任务", "Search tasks to add"))
        self.search.textChanged.connect(self._rebuild)
        layout.addWidget(self.search)

        self.notice_label = QLabel("", self)
        self.notice_label.setObjectName("dailyAddNotice")
        self.notice_label.setWordWrap(True)
        self.notice_label.hide()
        layout.addWidget(self.notice_label)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("dailyAddScroll")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setStyleSheet(
            "QScrollArea#dailyAddScroll { background: transparent; border: none; }"
        )
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.viewport().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.items_host = QWidget(self.scroll)
        self.items_host.setObjectName("dailyAddItemsHost")
        self.items_host.setStyleSheet("QWidget#dailyAddItemsHost { background: transparent; }")
        self.items_layout = QVBoxLayout(self.items_host)
        self.items_layout.setContentsMargins(0, 2, 0, 0)
        self.items_layout.setSpacing(2)
        self.scroll.setWidget(self.items_host)
        layout.addWidget(self.scroll, 1)
        self.hint_label = QLabel(tr(
            "小提示：搜索会同时匹配名称与说明。添加后的步骤可按住左侧圆点拖动排序。",
            "Tip: search matches titles and descriptions. Drag the dots on the left of an added step to reorder it.",
        ), self)
        self.hint_label.setObjectName("dailyAddHint")
        self.hint_label.setWordWrap(True)
        self.hint_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.hint_label, 0)

    def reset_search(self) -> None:
        self.search.clear()

    def focus_search(self) -> None:
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def set_choices(self, entries: list[dict], editing: bool, lock_reason: str) -> None:
        self._entries = list(entries)
        self._editing = bool(editing)
        self._lock_reason = str(lock_reason or "")
        self._rebuild()

    def _clear(self) -> None:
        self._rows = []
        self.hover_tip.hide()
        while self.items_layout.count():
            item = self.items_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _message(self, text: str) -> None:
        label = QLabel(text, self.items_host)
        label.setObjectName("dailyAddEmpty")
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setMinimumHeight(100)
        self.items_layout.addWidget(label)
        self.items_layout.addStretch(1)

    def _rebuild(self, *_args) -> None:
        self._clear()
        query = " ".join(self.search.text().split()).casefold()
        filtered = []
        for entry in self._entries:
            haystack = " ".join((
                str(entry.get("title", "")), str(entry.get("description", "")),
                str(entry.get("group", "")), str(entry.get("target", "")),
            )).casefold()
            if not query or query in haystack:
                filtered.append(entry)
        if not self._entries:
            self._message(self._tr(
                "所有可添加的步骤和任务都已经在队列中。",
                "Every available step and task is already in the queue.",
            ))
        elif not filtered:
            self._message(self._tr(
                "没有找到匹配的任务，换个关键词试试。",
                "No matching tasks. Try another keyword.",
            ))
        else:
            current_group = None
            for entry in filtered:
                group = entry.get("group") or self._tr("任务", "Tasks")
                if group != current_group:
                    heading = QLabel(group, self.items_host)
                    heading.setObjectName("dailyAddGroup")
                    self.items_layout.addWidget(heading)
                    current_group = group
                row = AddTaskRow(entry, self._tr, self.items_host)
                row.set_tooltip_host(self.hover_tip)
                row.set_editing(self._editing, self._lock_reason)
                row.add_requested.connect(self.add_requested.emit)
                self.items_layout.addWidget(row)
                self._rows.append(row)
            self.items_layout.addStretch(1)
        notice = "" if self._editing else self._lock_reason
        self.notice_label.setText(notice)
        self.notice_label.setVisible(bool(notice))
