"""Settings page for the built-in automation key bindings.

The page edits ``configs/keybindings.json`` through :mod:`src.keybindings`.
Input sites resolve the action table when they send a key, so a successful save
applies to the next key press without restarting the app.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget,
)

from ok.ui.qt.kit import Button, Card, Label
from ok.ui.qt.widget.CustomTab import CustomTab

from src import keybindings
from src.ui_text import tr as _tr

_KEY_LABELS = {
    "space": "Space",
    "esc": "Esc",
    "tab": "Tab",
    "enter": "Enter",
    "backspace": "Backspace",
    "delete": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "page_up": "Page Up",
    "page_down": "Page Down",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "shift": "Shift",
    "ctrl": "Ctrl",
    "alt": "Alt",
}


def key_label(key: str) -> str:
    """Human-readable label for a stored key name."""
    folded = str(key).casefold()
    if len(folded) == 1:
        return folded.upper()
    if folded in _KEY_LABELS:
        return _KEY_LABELS[folded]
    if folded.startswith("f") and folded[1:].isdigit():
        return folded.upper()
    return folded


class KeybindingsPage(CustomTab):
    """A small custom tab for editing the automation action -> key table."""

    icon = str(Path(__file__).resolve().parents[1] / "icons" / "tasks" / "keybindings.svg")
    add_after_default_tabs = True

    @property
    def name(self):
        return _tr("按键设置", "Key Bindings")

    def __init__(self, store=None):
        super().__init__()
        self.store = store if store is not None else keybindings.KeybindingStore()
        self.combos: dict[str, QComboBox] = {}
        self._build_ui()
        self._load()

    # -- construction ---------------------------------------------------------
    def _build_ui(self) -> None:
        self.content = QWidget(self.view)
        self.content.setObjectName("keybindingsContent")
        self.content.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding,
        )
        self.vBoxLayout.addWidget(self.content, 1)
        root = QVBoxLayout(self.content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        root.addWidget(Label(_tr("按键设置", "Key Bindings"), "title", self.content))
        intro = Label(
            _tr(
                "修改内置自动化发送的键位。保存后，下一次按键就会使用新键位，无需重启。"
                "自动战斗任务中的 Dodge Key、Lock Button 和兑换码输入仍由各自设置管理；"
                "F9 是 ok-script 的启动/停止热键，不能绑定。",
                "Change the keys sent by built-in automation. A saved change applies to the next "
                "key press without restarting. Auto Battle's dodge key, Lock Button and "
                "redemption-code typing keep their own settings. F9 is reserved "
                "for ok-script's Start/Stop hotkey and cannot be bound.",
            ),
            "secondary", self.content, word_wrap=True,
        )
        intro.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(intro)

        self.card = Card(self.content)
        self.card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        rows = QVBoxLayout(self.card)
        rows.setContentsMargins(20, 16, 20, 16)
        rows.setSpacing(14)
        for action in keybindings.ACTIONS:
            row = QWidget(self.card)
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(16)
            text = QVBoxLayout()
            text.setSpacing(2)
            text.addWidget(Label(
                _tr(action.zh, action.en), "body", row,
            ))
            description = Label(
                _tr(action.description_zh, action.description_en),
                "secondary", row, word_wrap=True,
            )
            description.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse,
            )
            text.addWidget(description)
            line.addLayout(text, 1)

            combo = QComboBox(row)
            combo.setObjectName(f"keybinding_{action.id}")
            combo.setMinimumWidth(150)
            for choice in keybindings.KEY_CHOICES:
                combo.addItem(key_label(choice), choice)
            combo.setToolTip(_tr(
                f"当前动作：{action.zh}", f"Action: {action.en}",
            ))
            line.addWidget(combo, 0, Qt.AlignmentFlag.AlignVCenter)
            rows.addWidget(row)
            self.combos[action.id] = combo
        rows.addStretch(1)
        root.addWidget(self.card, 1)

        self.status_label = Label("", "secondary", self.content, word_wrap=True)
        self.status_label.setObjectName("keybindingsStatus")
        self.status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse,
        )
        root.addWidget(self.status_label)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.reset_button = Button(
            _tr("恢复默认", "Reset defaults"), icon="reset", variant="subtle",
            size="small", parent=self.content,
        )
        self.reset_button.clicked.connect(self._on_reset)
        self.save_button = Button(
            _tr("保存", "Save"), icon="check", variant="primary", parent=self.content,
        )
        self.save_button.clicked.connect(self._on_save)
        bar.addWidget(self.reset_button)
        bar.addStretch(1)
        bar.addWidget(self.save_button)
        root.addLayout(bar)

    # -- state ---------------------------------------------------------------
    def _load(self) -> None:
        state = self.store.load()
        self._show_bindings(state.bindings)
        warning = state.warning
        if warning == "corrupt":
            self._set_status(_tr(
                "键位文件已损坏，原文件已备份；当前临时使用默认键位。点击“保存”可写入这里的选择。",
                "The key bindings file was corrupt; the original was backed up and defaults are "
                "in use. Click Save to write the choices above.",
            ))
        elif warning == "invalid":
            self._set_status(_tr(
                "键位文件内容无效，当前临时使用默认键位。点击“保存”可用这里的选择覆盖。",
                "The key bindings file was invalid and defaults are in use. Click Save to "
                "replace it with the choices above.",
            ))
        elif warning == "unreadable":
            self._set_status(_tr(
                "无法读取键位文件，当前临时使用默认键位。",
                "The key bindings file could not be read; defaults are in use for now.",
            ))
        else:
            self._set_status("")

    def _show_bindings(self, bindings) -> None:
        for action in keybindings.ACTIONS:
            value = str(bindings.get(action.id, action.default)).casefold()
            combo = self.combos[action.id]
            index = combo.findData(value)
            if index >= 0:
                combo.setCurrentIndex(index)

    def _collect(self) -> dict[str, str]:
        return {
            action_id: str(combo.currentData())
            for action_id, combo in self.combos.items()
        }

    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)

    # -- actions -------------------------------------------------------------
    def _on_reset(self) -> None:
        self._show_bindings(keybindings.DEFAULT_BINDINGS)
        self._set_status(_tr(
            "已填入默认键位；点击“保存”后生效。",
            "Defaults are selected; click Save to apply them.",
        ))

    def _on_save(self) -> None:
        try:
            saved = self.store.save(self._collect())
        except keybindings.KeybindingError as error:
            self._set_status(_tr(f"无法保存：{error}", f"Could not save: {error}"))
            return
        except OSError as error:
            self._set_status(_tr(
                f"无法写入键位文件：{error}", f"Could not write the key bindings file: {error}",
            ))
            return
        keybindings.set_active_bindings(saved)
        self._set_status(_tr(
            "已保存；新的键位将在下一次按键时生效。",
            "Saved; the new keys apply from the next key press.",
        ))


__all__ = ["KeybindingsPage", "key_label"]
