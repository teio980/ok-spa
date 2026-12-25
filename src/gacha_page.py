"""Read-only visual analysis of locally stored Silver Palace gacha records."""
from __future__ import annotations

import json
import unicodedata
from dataclasses import is_dataclass
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QStandardPaths, QThread, Signal
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QToolButton,
    QVBoxLayout, QWidget,
)

from ok.ui.qt.kit import Button, Card, ComboBox, Label
from ok.ui.qt.widget.CustomTab import CustomTab

from src import gacha_analysis
from src import gacha_insights as gi
from src.gacha_analysis_ui import (
    GachaFilterBar, GachaOverview, RatingPanel, TrendPanel,
)
from src.gacha_art import GachaArtStore
from src.gacha_art_ui import GachaArtBridge, GachaAvatarBadge, GachaPortraitFrame
from src.gacha_history_ui import ElidedLabel, GachaHistoryView
from src.gacha_odds_ui import GachaOddsPanel
from src.gacha_preferences import GachaPreferences
from src.gacha_visuals import (
    GachaEmptyState, GachaEventRow, GachaHero, GachaIconTile, GachaMetricCard,
    GachaPoolCard, GachaSectionHeader,
)
from src.gacha_store import GachaStore, GachaStoreError
from src.silver_gacha_api import SilverGachaError, sync_all
from src.ui_text import tr as _tr

UNKNOWN = "—"
EVENT_PAGE_SIZE = 40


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
    """A compact newest-five-star entry: cached/fallback avatar plus name."""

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
        self.name_label = ElidedLabel(str(draw.name), self)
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
        self.setToolTip(self.full_title)
        self.setAccessibleName(self.full_title)
        self.setStyleSheet("QFrame#gachaLatestDrawChip { background: rgba(255,255,255,0.045); border-radius: 13px; }")

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(str(self.name_label.fullText()))
            event.accept()
            return
        super().mouseReleaseEvent(event)


class GachaCharacterDialog(QDialog):
    """Frameless enlarged character artwork; Esc or a backdrop click closes it."""

    def __init__(self, name: str, bridge=None, parent=None):
        super().__init__(parent)
        self.character_name = name
        self.setObjectName("gachaCharacterDialog")
        self.setWindowTitle(name)
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        self.frame = GachaPortraitFrame(self, width=620, height=330, banner=True)
        self.frame.setObjectName("gachaCharacterLarge")
        layout.addWidget(self.frame)
        caption = QLabel(name, self)
        caption.setObjectName("gachaCharacterLargeCaption")
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(caption)
        self.focus = None
        pixmap = None
        if bridge is not None:
            self.focus = bridge.focus(name, "portrait")
            pixmap = bridge.cached(name, "portrait")
            if pixmap is None:
                bridge.subscribe(name, "portrait", self._art_ready)
        self.frame.set_artwork(pixmap, self.focus, name[:1])
        self.resize(640, 390)

    def _art_ready(self, pixmap) -> None:
        self.frame.set_artwork(pixmap, self.focus, self.character_name[:1])

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            local = self.frame.mapFrom(self, event.position().toPoint())
            if not self.frame.rect().contains(local):
                self.reject()
                event.accept()
                return
        super().mouseReleaseEvent(event)


class SilverPoolCard(QFrame):
    """Collapsed, selectable pool card with lifetime pity and recent pulls."""

    clicked = Signal(str)
    characterClicked = Signal(str)

    def __init__(self, card, *, selected: bool = False, expanded: bool = False,
                 bridge=None, parent=None):
        super().__init__(parent)
        self.card = card
        self.selected = bool(selected)
        self.expanded = bool(expanded)
        self.setObjectName("gachaSilverCard")
        self.setProperty("poolName", card.name)
        self.setProperty("selected", self.selected)
        self.setProperty("expanded", self.expanded)
        self.setAccessibleName(_tr("卡池：", "Pool: ") + str(card.name))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(7)
        self.title_button = QPushButton(self)
        self.title_button.setObjectName("gachaPoolTitle")
        self.title_button.setFlat(True)
        self.title_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.title_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.title_button.clicked.connect(self._activate)
        self.title_button.setStyleSheet(
            "QPushButton#gachaPoolTitle { text-align: left; border: none; background: transparent;"
            " font-size: 14px; font-weight: 600; padding: 2px 0; }")
        layout.addWidget(self.title_button)
        metrics = QHBoxLayout()
        metrics.setSpacing(18)
        self.metric_value: dict[str, QLabel] = {}
        view = card.view
        if card.has_up:
            pairs = [("avgUp", _tr("平均 UP", "Average UP"), gi.format_average(view.average_up)),
                     ("fiveRate", _tr("综合出率", "5★ rate"),
                      (_number(view.avg5) + _tr(" 抽", " pulls")) if view.avg5 is not None else UNKNOWN)]
        else:
            pairs = [("five", _tr("五星次数", "5★ count"), str(view.five_count)),
                     ("four", _tr("四星次数", "4★ count"), str(view.four_count))]
        for key, caption, value in pairs:
            block = QVBoxLayout()
            block.setSpacing(0)
            caption_label = QLabel(caption, self)
            caption_label.setObjectName("gachaPoolMetricCaption")
            value_label = QLabel(value, self)
            value_label.setObjectName("gachaPoolMetricValue")
            block.addWidget(caption_label)
            block.addWidget(value_label)
            metrics.addLayout(block)
            self.metric_value[key] = value_label
        metrics.addStretch(1)
        self.expand_label = QLabel(self)
        self.expand_label.setObjectName("gachaPoolExpandHint")
        metrics.addWidget(self.expand_label)
        layout.addLayout(metrics)
        self.recent_strip = QWidget(self)
        self.recent_strip.setObjectName("gachaRecentStrip")
        strip = QHBoxLayout(self.recent_strip)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(6)
        caption = QLabel(_tr("最近五星", "Recent 5★"), self.recent_strip)
        caption.setObjectName("gachaRecentCaption")
        strip.addWidget(caption)
        self.chips: list[LatestDrawChip] = []
        recent = latest_five_draws(card, 3)
        for draw in recent:
            chip = LatestDrawChip(draw, bridge, self.recent_strip)
            chip.clicked.connect(self.characterClicked.emit)
            strip.addWidget(chip)
            self.chips.append(chip)
        if not recent:
            empty = QLabel(_tr("暂无", "None yet"), self.recent_strip)
            empty.setObjectName("gachaRecentEmpty")
            strip.addWidget(empty)
        strip.addStretch(1)
        layout.addWidget(self.recent_strip)
        self.pity_label = QLabel(self)
        self.pity_label.setObjectName("gachaSilverCardPity")
        self.pity_label.setWordWrap(True)
        layout.addWidget(self.pity_label)
        self.metric_label = self.metric_value
        self.update_content()

    def update_content(self) -> None:
        card = self.card
        count = card.view.total
        self.title_button.setText(
            f"{card.name}  {_tr('{n} 抽', '{n} pulls').format(n=count)}  {'▴' if self.expanded else '▾'}")
        self.title_button.setToolTip(_tr("卡池：", "Pool: ") + str(card.name) + f" · {count} {_tr('抽', 'pulls')}")
        self.title_button.setAccessibleName(
            f"{card.name}, {count} {_tr('抽', 'pulls')}, "
            + (_tr("已展开", "expanded") if self.expanded else _tr("已折叠", "collapsed")))
        self.pity_label.setText(pity_summary(card.full_view, has_up=card.has_up))
        self.pity_label.setToolTip(self.pity_label.text())
        self.expand_label.setText(_tr("收起", "Collapse") if self.expanded else _tr("展开", "Expand"))
        self.recent_strip.setVisible(not self.expanded)
        self._style()

    def _activate(self, *_args) -> None:
        self.clicked.emit(str(self.card.name))

    def set_selected(self, selected: bool) -> None:
        self.selected = bool(selected)
        self.setProperty("selected", self.selected)
        self._style()

    def set_expanded(self, expanded: bool) -> None:
        self.expanded = bool(expanded)
        self.setProperty("expanded", self.expanded)
        self.update_content()

    def _style(self) -> None:
        accent = "#b79a55" if self.selected else "rgba(150,145,180,0.22)"
        background = "rgba(183,154,85,0.08)" if self.selected else "transparent"
        self.setStyleSheet(
            f"QFrame#gachaSilverCard {{ border: 1px solid {accent}; border-radius: 9px; background: {background}; }}"
        )

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(str(self.card.name))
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
                self.art_bridge = GachaArtBridge(GachaArtStore(), self, online=self.preferences.art_network)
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
        self._range_state = gi.apply_range(None, "all", today=gi.today_shanghai())
        self._history_mode_by_pool: dict[str, str] = {}
        self._build_ui()
        self._load_range_preference()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # -- construction ---------------------------------------------------------
    def _build_ui(self) -> None:
        self.content = QWidget(self.view)
        self.content.setObjectName("gachaContent")
        self.content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.vBoxLayout.addWidget(self.content, 1)
        root = QVBoxLayout(self.content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        self.hero = GachaHero(
            _tr("星轨回望", "Starfall Retrospective"),
            _tr(
                "从《白银之城》国服客户端读取「破幕记录」，或导入 NekoGame / UIGF 风格的 JSON。"
                "回望已发生的历史，探索卡池节奏、出货分布与参考概率；预估值基于记录或公开参考，不是官方承诺。"
                "抽卡记录只留在本机，同步只在你点击后开始，本页不会操作游戏。",
                "Reads Break Records from the signed-in China mainland Windows client or imports "
                "NekoGame / UIGF-style JSON. Explore pool rhythm, drop distributions and reference odds; "
                "estimates come from your records or public references, not official promises. Records "
                "stay on this PC, syncing starts only on your click, and this page never controls the game.",
            ),
            self.content,
        )
        root.addWidget(self.hero)

        controls = Card(self.content)
        self.controls = controls
        controls.setObjectName("gachaControlsCard")
        controls_layout = QVBoxLayout(controls)
        controls_layout.setContentsMargins(14, 11, 14, 11)
        controls_layout.setSpacing(8)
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
        self.refresh_button.setText(_tr("刷新", "Refresh"))
        self.refresh_button.setToolTip(_tr("重新读取本机记录", "Reload local records"))
        self.refresh_button.clicked.connect(self.refresh)
        bar.addWidget(self.refresh_button)
        self.settings_button = QToolButton(controls)
        self.settings_button.setObjectName("gachaSettings")
        self.settings_button.setText(_tr("显示设置", "Display") + " ▾")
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
        self.sync_button = Button(_tr("同步官方记录", "Sync official records"), parent=controls)
        self.sync_button.setObjectName("gachaSync")
        self.sync_button.clicked.connect(self.start_sync)
        self.import_button = Button(_tr("导入 JSON", "Import JSON"), parent=controls)
        self.import_button.setObjectName("gachaImport")
        self.import_button.clicked.connect(self.import_records)
        self.export_button = Button(_tr("导出 JSON", "Export JSON"), parent=controls)
        self.export_button.setObjectName("gachaExport")
        self.export_button.clicked.connect(self.export_records)
        self.remove_button = Button(_tr("删除本机记录", "Delete local records"), parent=controls)
        self.remove_button.setObjectName("gachaRemove")
        self.remove_button.clicked.connect(self.remove_records)
        controls_layout.addLayout(bar)
        self._action_buttons = (
            self.sync_button, self.import_button, self.export_button, self.remove_button,
        )
        self.actions_grid = QGridLayout()
        self.actions_grid.setContentsMargins(0, 0, 0, 0)
        self.actions_grid.setHorizontalSpacing(8)
        self.actions_grid.setVerticalSpacing(8)
        for column, button in enumerate(self._action_buttons):
            self.actions_grid.addWidget(button, 0, column)
            self.actions_grid.setColumnStretch(column, 1)
        controls_layout.addLayout(self.actions_grid)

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
        header_layout.setContentsMargins(0, 4, 0, 0)
        self.pools_title = Label(_tr("卡池一览", "Pool overview"), "secondary", self.pools_header)
        header_layout.addWidget(self.pools_title)
        self.pools_caption = Label(_tr("点击切换卡池 · 生涯统计不受区间筛选影响", "Select a pool · lifetime metrics ignore the range filter"),
                                   "caption", self.pools_header)
        self.pools_caption.setWordWrap(True)
        header_layout.addWidget(self.pools_caption, 1)
        self.pool_header = self.pools_header
        root.addWidget(self.pools_header)

        self.pool_card = QWidget(self.content)
        self.pool_card.setObjectName("gachaSilverPools")
        self.pool_grid = QGridLayout(self.pool_card)
        self.pool_grid.setContentsMargins(0, 0, 0, 0)
        self.pool_grid.setHorizontalSpacing(10)
        self.pool_grid.setVerticalSpacing(8)
        root.addWidget(self.pool_card)

        self.analysis_grid = QGridLayout()
        self.analysis_grid.setSpacing(10)
        self.rating_panel = RatingPanel(self.content)
        self.trend_panel = TrendPanel(self.content)
        self.analysis_grid.addWidget(self.rating_panel, 0, 0)
        self.analysis_grid.addWidget(self.trend_panel, 0, 1)
        self.analysis_grid.setColumnStretch(0, 1)
        self.analysis_grid.setColumnStretch(1, 1)
        root.addLayout(self.analysis_grid)

        self.pool_detail = Card(self.content)
        self.pool_detail.setObjectName("gachaSilverPoolDetail")
        detail_layout = QVBoxLayout(self.pool_detail)
        detail_layout.setContentsMargins(14, 10, 14, 10)
        detail_layout.setSpacing(4)
        detail_top = QHBoxLayout()
        self.pool_detail_title = Label("", "secondary", self.pool_detail)
        self.pool_detail_title.setObjectName("gachaPoolDetailTitle")
        detail_top.addWidget(self.pool_detail_title, 1)
        self.pool_detail_count = Label("", "caption", self.pool_detail)
        self.pool_detail_count.setObjectName("gachaPoolDetailCount")
        detail_top.addWidget(self.pool_detail_count)
        detail_layout.addLayout(detail_top)
        self.pool_pity = Label("", "secondary", self.pool_detail, word_wrap=True)
        self.pool_pity.setObjectName("gachaPoolPity")
        detail_layout.addWidget(self.pool_pity)
        self.pool_breakdown = Label("", "caption", self.pool_detail, word_wrap=True)
        self.pool_breakdown.setObjectName("gachaPoolBreakdown")
        detail_layout.addWidget(self.pool_breakdown)
        root.addWidget(self.pool_detail)

        self.odds_host = QWidget(self.content)
        self.odds_host.setObjectName("gachaOddsHost")
        self._odds_layout = QVBoxLayout(self.odds_host)
        self._odds_layout.setContentsMargins(0, 0, 0, 0)
        self.odds_panel = None
        root.addWidget(self.odds_host)

        self.history_header = QWidget(self.content)
        self.history_header.setObjectName("gachaHistoryHeader")
        history_head_layout = QHBoxLayout(self.history_header)
        history_head_layout.setContentsMargins(0, 4, 0, 0)
        history_head_layout.setSpacing(8)
        history_title = Label(_tr("抽卡记录", "Pull history"), "secondary", self.history_header)
        history_head_layout.addWidget(history_title)
        history_head_layout.addStretch(1)
        self.history_all_button = QPushButton(_tr("全部", "All"), self.history_header)
        self.history_all_button.setObjectName("gachaHistoryModeAll")
        self.history_all_button.setCheckable(True)
        self.history_all_button.setChecked(True)
        self.history_five_button = QPushButton(_tr("仅五星", "5★ only"), self.history_header)
        self.history_five_button.setObjectName("gachaHistoryModeTop")
        self.history_five_button.setCheckable(True)
        self.history_all_button.clicked.connect(lambda: self._set_history_mode("all"))
        self.history_five_button.clicked.connect(lambda: self._set_history_mode("top"))
        history_head_layout.addWidget(self.history_all_button)
        history_head_layout.addWidget(self.history_five_button)
        self.events_header = self.history_header
        root.addWidget(self.history_header)

        self.history_card = Card(self.content)
        self.history_card.setObjectName("gachaHistoryCard")
        history_card_layout = QVBoxLayout(self.history_card)
        history_card_layout.setContentsMargins(10, 8, 10, 8)
        self.history_view = GachaHistoryView(self.history_card, bridge=self.art_bridge)
        self.history_view.setMinimumHeight(340)
        self.history_view.set_mode("all")
        history_card_layout.addWidget(self.history_view)
        self.event_card = self.history_card
        root.addWidget(self.history_card)

        self.expansion = QWidget(self.content)
        self.expansion.setObjectName("gachaPoolExpansion")
        self.expansion_layout = QVBoxLayout(self.expansion)
        self.expansion_layout.setContentsMargins(0, 0, 0, 4)
        self.expansion_layout.setSpacing(10)
        root.removeItem(self.analysis_grid)
        self.analysis_grid.removeWidget(self.rating_panel)
        self.analysis_grid.removeWidget(self.trend_panel)
        self.insight_tabs = QWidget(self.expansion)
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
        tabs_layout.addWidget(self.insight_stack)
        self.expansion_layout.addWidget(self.insight_tabs)
        self.expansion_layout.addWidget(self.pool_detail)
        for widget in (self.history_header, self.history_card):
            root.removeWidget(widget)
            self.expansion_layout.addWidget(widget)
        root.removeWidget(self.odds_host)
        self.insight_mode = "score"
        self._insight_by_pool: dict[str, str] = {}
        self.set_insight("score", remember=False)
        self.expansion.hide()

        self.footnote = Label(
            _tr(
                "「出金间隔」按卡池内每抽累计，出五星后归零；限定 UP 卡池的 UP 间隔只在抽到 UP 五星后归零，并显示与上次五星的间隔。"
                "首演池满 50 抽后不再累计。显示「≥」表示记录起点未知，真实垫抽可能更高；记录矛盾时只提示异常，不给出垫抽结论。"
                "卡池折叠指标始终按完整生涯记录计算，区间筛选只影响总览、评级、趋势与记录列表。出货概率为参考模型或个人拟合估算，并非官方数据；"
                "折算按 160 反应釜晶体 / 抽的 1.0 口径，仅作参考。",
                "Pulls-per-5★ counts every pull in a pool and resets on any 5★; UP intervals reset only on an UP 5★ "
                "and the gap since any 5★ is shown too. The 50-pull debut pool stops at its limit. ≥ marks unknown "
                "earlier history, so real pity may be higher; contradictory records are flagged instead of concluding pity. "
                "Pool cards always use the complete lifetime history; the range filter only affects overview, rating, "
                "trends and the history list. Drop odds are reference or personal-fit estimates, not official data; "
                "crystal conversion uses the 160-per-pull 1.0 baseline for reference only.",
            ),
            "caption", self.content, word_wrap=True,
        )
        self.footnote.setObjectName("gachaFootnote")
        self.footnote.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.footnote)
        self._data_widgets = (self.range_bar, self.overview, self.pools_header, self.pool_card, self.footnote)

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
        self.preferences.set_art_network(bool(enabled))
        if self.art_bridge is None or isinstance(self.art_bridge, GachaArtBridge):
            old = self.art_bridge
            if old is not None:
                old.close()
            try:
                self.art_bridge = GachaArtBridge(GachaArtStore(), self, online=bool(enabled))
            except Exception:
                self.art_bridge = None
            if self._loaded:
                self._apply_range()

    def _set_reduced_motion(self, enabled: bool) -> None:
        self.preferences.set_reduced_motion(bool(enabled))
        self.content.setProperty("reducedMotion", bool(enabled))
        self.history_view.setProperty("reducedMotion", bool(enabled))
        self.history_view.viewport().update()

    def _apply_range(self) -> None:
        if self._building_cards:
            return
        self._building_cards = True
        try:
            state = self._range_state
            active = state.active if state is not None and state.active.valid else gi.DateRange()
            start, end = active.start, active.end
            cards = gi.build_silver_cards(self._records, start, end)
            self._all_cards = [card for card in cards if card.view.total > 0]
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
        while self.pool_grid.count():
            item = self.pool_grid.takeAt(0)
            widget = item.widget()
            if isinstance(widget, SilverPoolCard):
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
            widget.characterClicked.connect(self._open_character)
            self._pool_cards.append(widget)
        self.pool_card.setVisible(bool(cards))
        self.pools_header.setVisible(bool(cards))
        self._arrange_pool_cards(force=True)
        if not cards:
            self.expansion.hide()

    def _select_pool(self, name: str) -> None:
        if name not in self._card_by_name:
            return
        self._selected_pool = name
        self._expanded_pool = None if self._expanded_pool == name else name
        for widget in self._pool_cards:
            own = str(widget.card.name)
            widget.set_selected(own == name)
            widget.set_expanded(own == self._expanded_pool)
        self._render_detail()
        self._arrange_pool_cards(force=True)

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

    def create_character_dialog(self, name: str) -> GachaCharacterDialog:
        """Build the enlarged artwork dialog (kept separate for offscreen tests)."""
        return GachaCharacterDialog(name, self.art_bridge, self)

    def _open_character(self, name: str) -> None:
        dialog = self.create_character_dialog(name)
        dialog.exec()

    def _card(self) -> gi.SilverCard | None:
        if self._selected_pool is None:
            return None
        return self._card_by_name.get(self._selected_pool)

    def _render_detail(self) -> None:
        card = self._card()
        state = self._range_state
        active = state.active if state is not None and state.active.valid else gi.DateRange()
        if card is None:
            summary = gi.rating_summary("", None, None, {"start": active.start, "end": active.end})
            self.rating_panel.set_data(summary, gi.rarity_ring({}), [], hard=90)
            self.trend_panel.set_data(gi.draw_trend([], active.start, active.end), gi.drop_buckets([], 90))
            self.pool_detail_title.setText(_tr("卡池详情", "Pool details"))
            self.pool_detail_count.setText("")
            self.pool_pity.setText(_tr("当前时间范围内没有可分析的卡池记录。", "No pool records to analyse in this range."))
            self.pool_breakdown.setText("")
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
        self.pool_detail_title.setText(_tr("卡池详情 · ", "Pool details · ") + str(card.name))
        self.pool_detail_count.setText(_tr("当前区间 ", "In range ") + f"{gi.format_count(card.view.total)} " + _tr("抽", "pulls"))
        full = card.full_view
        self.pool_pity.setText(_tr("完整生涯：", "Lifetime: ") + gi.pity_text(
            full.status, total=full.total, current_pity=full.current_pity, remaining=full.remaining,
            hard_pity=card.hard_pity, has_up=card.has_up, since_any=full.since_any,
        ))
        self.pool_breakdown.setText(
            _tr("区间分布：", "Range breakdown: ") +
            _tr("五星 ", "5★ ") + str(card.view.five_count) + " · " +
            _tr("四星 ", "4★ ") + str(card.view.four_count) + " · " +
            _tr("三星 ", "3★ ") + str(card.view.three_count) +
            (_tr(" · 其他 ", " · other ") + str(card.view.other_count) if card.view.other_count else "") +
            "    |    " + _tr("生涯平均五星 ", "Lifetime avg 5★ ") + gi.format_average(card.stats.average) +
            " · " + _tr("UP ", "UP ") + gi.format_average(card.stats.average_featured) +
            "    |    " + _tr("区间平均五星 ", "Range avg 5★ ") + gi.format_average(card.view.avg5)
        )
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
            self._set_history_mode(self._history_mode_by_pool.get(str(card.name), "all"))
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
        columns = responsive_columns(available, minimum_width, candidates, spacing=10, preferred_width=300)
        placement = (columns, self._expanded_pool, self._selected_pool, len(self._pool_cards))
        if not force and getattr(self, "_pool_placement", None) == placement:
            return
        self._pool_placement = placement
        while self.pool_grid.count():
            self.pool_grid.takeAt(0)
        for index, card in enumerate(self._pool_cards):
            self.pool_grid.addWidget(card, index // columns, index % columns)
        if self._expanded_pool is not None:
            for index, card in enumerate(self._pool_cards):
                if str(card.card.name) == self._expanded_pool:
                    self.pool_grid.addWidget(self.expansion, index // columns + 1, 0, 1, columns)
                    break
        for column in range(3):
            self.pool_grid.setColumnStretch(column, 1 if column < columns else 0)

    def _arrange_metric_cards(self) -> None:
        # The overview is a six-column adaptive strip; narrow windows hide
        # captions (retained as accessible names/tooltips) instead of forcing
        # a horizontal scrollbar.
        width = max(0, self.viewport().width() - 56)
        compact = width < 720
        self.overview.set_compact(compact)
        if hasattr(self, "content"):
            self.content.layout().invalidate()
            self.content.updateGeometry()

    def _arrange_action_buttons(self) -> None:
        if not hasattr(self, "actions_grid"):
            return
        available = max(0, self.viewport().width() - 56 - 28)
        widths = [button.sizeHint().width() for button in self._action_buttons]
        columns = responsive_columns(available, max(widths), (4, 2, 1), spacing=8)
        while self.actions_grid.count():
            self.actions_grid.takeAt(0)
        for index, button in enumerate(self._action_buttons):
            self.actions_grid.addWidget(button, index // columns, index % columns)
        for column in range(len(self._action_buttons)):
            self.actions_grid.setColumnStretch(column, 1 if column < columns else 0)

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
        self.export_button.setEnabled(self._has_exportable and not busy)
        self.remove_button.setEnabled(bool(self.current_uid()) and not busy)
        self.import_button.setEnabled(not busy)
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
        self.export_button.setEnabled(False)
        self.remove_button.setEnabled(bool(self.current_uid()) and self._sync_worker is None)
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
        self._arrange_action_buttons()
        self._arrange_metric_cards()

    def resizeEvent(self, event):  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._arrange_all()

    # -- sync -----------------------------------------------------------------
    def _set_sync_controls(self, busy: bool) -> None:
        self.account_box.setEnabled(not busy)
        self.sync_button.setEnabled(True)
        self.sync_button.setText(
            _tr("取消同步", "Cancel sync") if busy else _tr("同步官方记录", "Sync official records")
        )
        self.import_button.setEnabled(not busy)
        self.export_button.setEnabled(not busy and self._has_exportable)
        self.remove_button.setEnabled(not busy and bool(self.current_uid()))
        self.import_action.setEnabled(not busy)
        self.export_action.setEnabled(not busy and self._has_exportable)
        self.remove_action.setEnabled(not busy and bool(self.current_uid()))
        self.hide_pools_action.setEnabled(not busy and bool(self._all_cards))
        self._arrange_action_buttons()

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
        """Stop an in-flight sync before the page or application is destroyed."""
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
