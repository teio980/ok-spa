"""Shared pending-charge status and the global review entry."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PendingSummary:
    state: str
    count: int
    zh: str
    en: str


def pending_summary(snapshot) -> PendingSummary:
    """Single status wording shared by every pending-record entry."""
    if getattr(snapshot, "corrupt", False):
        return PendingSummary(
            "corrupt",
            0,
            "待核文件异常，领奖已暂停",
            "Claim ledger unreadable — claims paused",
        )
    count = len(getattr(snapshot, "pending", ()) or ())
    if count:
        return PendingSummary(
            "pending",
            count,
            f"核对待核记录（{count}）",
            f"Review pending records ({count})",
        )
    return PendingSummary(
        "clear",
        0,
        "查看领奖与归档记录",
        "Review claim history",
    )


def _tr(zh: str, en: str) -> str:
    from src.ui_text import tr

    return tr(zh, en)


class PendingReviewButton:
    """Create a self-refreshing button wired to the shared review dialog."""

    def __new__(cls, parent=None, *, refresh_ms: int = 1500):
        from PySide6.QtCore import QTimer
        from ok.ui.qt.kit.buttons import Button

        button = Button(parent=parent)
        button.setObjectName("globalPendingReview")
        button._pending_timer = QTimer(button)
        button._pending_timer.timeout.connect(lambda: cls.refresh(button))
        button.clicked.connect(lambda: cls.review(button))
        cls.refresh(button)
        button._pending_timer.start(refresh_ms)
        return button

    @staticmethod
    def refresh(button):
        try:
            from src.pending_charges import default_ledger

            summary = pending_summary(default_ledger().snapshot())
            text = _tr(summary.zh, summary.en)
            button.setText(text)
            button.setAccessibleName(text)
            if summary.state == "corrupt":
                button.setToolTip(_tr(
                    "待核记录文件无法读取；请打开窗口查看损坏信息与保留副本。",
                    "The pending-record file cannot be read; open the window for details and the preserved copy.",
                ))
            elif summary.state == "pending":
                button.setToolTip(_tr(
                    "打开待核记录窗口，核对后逐条归档；归档不会补记或恢复预算。",
                    "Open pending records to check and archive them; archiving does not restore budget.",
                ))
            else:
                button.setToolTip("")
        except Exception:
            button.setText(_tr("核对待核记录", "Review pending records"))
            button.setAccessibleName(button.text())

    @staticmethod
    def review(button):
        from src.pending_review_ui import open_pending_review

        open_pending_review(button)
        PendingReviewButton.refresh(button)
