"""The Daily Automation page: one freely arranged queue of steps and tasks.

The page owns only configuration and presentation.  ``daily_queue`` validates
and persists every change, while the task runner executes the same ordered
rows.  Start/stop use ok-script's public task helpers; no game input happens
here.
"""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy,
    QVBoxLayout, QWidget,
)

from ok import og
from ok.ui.qt.Communicate import communicate
from ok.ui.qt.kit import Button, Card, Label, icon as kit_icon
from ok.ui.qt.kit.theme import rgba, set_style_property, theme
from ok.ui.qt.tasks.tasks_page import start_pending, start_task, stop_task
from ok.ui.qt.widget.CustomTab import CustomTab
from src import daily_queue, training_options, training_queue
from src.daily_gift_panel import DailyGiftOptions
from src.daily_plan import (
    DAILY_STEPS, DEFAULT_PLAN_ORDER, ORDER_KEY, PLAN_VERSION, STEP_BY_ID,
    STEP_CONFIG_KEYS, VERSION_KEY, enabled_steps, step_reason_key, step_state_key,
)
from src.daily_plan_panel import (
    DailyOverviewRow, Separator, _RESULT_VIEWS, _result_color, _result_tooltip,
    _tr,
)
from src.daily_training_panel import DailyTrainingOptions
from src.game_close import CLOSE_AFTER_DAILY_KEY
from src.task_icons import task_icon
from src.ui_dialogs import confirm_dialog as _confirm_dialog
from src.ui_polish import config_has_changes


_PLAN_KEYS = (*STEP_CONFIG_KEYS, ORDER_KEY)
_READ_ONLY_KEY = "Read Only (No Claim)"


def _sync_enabled(widget, enabled: bool) -> None:
    enabled = bool(enabled)
    if widget.isEnabled() != enabled:
        widget.setEnabled(enabled)


def _sync_visible(widget, visible: bool) -> None:
    visible = bool(visible)
    if widget.isHidden() == visible:
        widget.setVisible(visible)


def _sync_text(widget, text: str) -> None:
    if widget.text() != text:
        widget.setText(text)


def _sync_tooltip(widget, text: str) -> None:
    if widget.toolTip() != text:
        widget.setToolTip(text)


def _sync_checked(widget, checked: bool) -> None:
    if widget.isChecked() != bool(checked):
        blocker = QSignalBlocker(widget)
        try:
            widget.setChecked(bool(checked))
        finally:
            del blocker


def _queue_result_tooltip(title: str, state: str, reason: str) -> str:
    """Keep the shared outcome tooltip and add the queue row's completion detail."""
    tooltip = _result_tooltip(title, state, reason)
    if state == "completed" and reason and tooltip:
        detail = " ".join(str(reason).split())
        return f"{title}\n{_tr('已完成：', 'Completed: ')}{detail}"
    return tooltip


def _default_display_config() -> dict:
    config = {step.config_key: step.default_enabled for step in DAILY_STEPS}
    config.update({
        ORDER_KEY: list(DEFAULT_PLAN_ORDER),
        VERSION_KEY: PLAN_VERSION,
        training_options.TRAINING_DUNGEON_CATEGORY: training_options.NOT_SELECTED,
    })
    config.update(training_options.TRAINING_DEFAULTS)
    config.update(training_queue.TRAINING_QUEUE_DEFAULTS)
    config[training_options.FOLLOW_GOAL] = training_options.GOAL_CHOOSE
    for category in training_options.PICKER_CATEGORIES:
        config[category] = training_options.CHOOSE
    return config


class _QueueRow(QFrame):
    """One compact queue row with a real switch, status mark and row actions."""

    picked = Signal(str)
    enabled_changed = Signal(str, bool)
    shift_requested = Signal(str, int)
    remove_requested = Signal(str)

    def __init__(self, row: dict, title: str, description: str,
                 index: int, total: int, parent=None):
        super().__init__(parent)
        self.key = row["key"]
        self._title = title
        self._description = description
        self._result_key = None
        self._result_state = ""
        self._result_reason = ""
        self.setObjectName("dailyRoutineRow")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        set_style_property(self, "selected", False)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(6)
        self.switch = QCheckBox(self)
        self.switch.setObjectName("dailyRoutineCheck")
        self.switch.setChecked(bool(row["enabled"]))
        self.switch.stateChanged.connect(
            lambda state: self.enabled_changed.emit(
                self.key, state == Qt.CheckState.Checked.value
            )
        )
        layout.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)

        self.title_label = Label(title, "strong", self)
        self.title_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True,
        )
        self.title_label.setSizePolicy(QSizePolicy.Policy.Expanding,
                                       QSizePolicy.Policy.Preferred)
        layout.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)

        self.result_label = QLabel(self)
        self.result_label.setObjectName("dailyStepResult")
        self.result_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.result_label.setMinimumWidth(20)
        self.result_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True,
        )
        self.result_label.hide()
        layout.addWidget(self.result_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.up_button = Button(
            _tr("上移", "Up"), variant="subtle", size="small", parent=self,
        )
        self.down_button = Button(
            _tr("下移", "Down"), variant="subtle", size="small", parent=self,
        )
        self.remove_button = Button(
            _tr("移除", "Remove"), variant="subtle", size="small", parent=self,
        )
        self.up_button.clicked.connect(lambda: self.shift_requested.emit(self.key, -1))
        self.down_button.clicked.connect(lambda: self.shift_requested.emit(self.key, 1))
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self.key))
        for button in (self.up_button, self.down_button, self.remove_button):
            layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)

        self._index = index
        self._total = total
        self._editing = False
        self._lock_reason = ""
        self._sync_controls(row["enabled"])
        self.title_label.setToolTip(description)
        self.setToolTip(description)

    def set_selected(self, selected: bool) -> None:
        if bool(self.property("selected")) != bool(selected):
            set_style_property(self, "selected", bool(selected))

    def sync(self, row: dict, index: int, total: int, editing: bool,
             lock_reason: str) -> None:
        self._index, self._total = index, total
        self._editing, self._lock_reason = editing, lock_reason
        _sync_checked(self.switch, row["enabled"])
        self._sync_controls(row["enabled"])

    def _sync_controls(self, enabled: bool) -> None:
        editing = self._editing
        title = self._title
        switch_tip = (
            _tr(
                "已启用「{title}」。本轮会执行；取消勾选只会停用它，仍保留在队列中。",
                "“{title}” is on and will run. Clear the box to pause it while keeping it in the queue.",
            ).format(title=title)
            if enabled else _tr(
                "「{title}」已停用，本轮会跳过；勾选后才会执行。",
                "“{title}” is off and will be skipped. Check the box to run it.",
            ).format(title=title)
        )
        switch_name = (
            _tr("启用：{title}", "Enable: {title}").format(title=title)
        )
        self.switch.setToolTip(switch_tip if editing else self._lock_reason)
        self.switch.setAccessibleName(switch_name)
        _sync_enabled(self.switch, editing)

        can_up = editing and self._index > 0
        can_down = editing and self._index < self._total - 1
        self.up_button.setAccessibleName(_tr("上移 {title}", "Move {title} up").format(title=title))
        self.down_button.setAccessibleName(_tr("下移 {title}", "Move {title} down").format(title=title))
        self.remove_button.setAccessibleName(_tr("移除 {title}", "Remove {title}").format(title=title))
        if not editing:
            up_tip = down_tip = remove_tip = self._lock_reason
        else:
            up_tip = (
                _tr("把这行上移一位，越靠前越先执行。", "Move this row up one place; earlier rows run first.")
                if self._index > 0 else _tr("已经在队首，无法继续上移。", "Already first; it cannot move up.")
            )
            down_tip = (
                _tr("把这行下移一位，越靠后越晚执行。", "Move this row down one place; later rows run afterwards.")
                if self._index < self._total - 1 else _tr("已经在队尾，无法继续下移。", "Already last; it cannot move down.")
            )
            remove_tip = _tr(
                "把这行从队列中移除，仍可在左下方重新添加。",
                "Remove this row from the queue; it can be added again below.",
            )
        self.up_button.setToolTip(up_tip)
        self.down_button.setToolTip(down_tip)
        self.remove_button.setToolTip(remove_tip)
        _sync_enabled(self.up_button, can_up)
        _sync_enabled(self.down_button, can_down)
        _sync_enabled(self.remove_button, editing)

    def update_result(self, state, reason) -> None:
        normalized = str(state or "").strip().lower()
        if normalized not in _RESULT_VIEWS:
            normalized = ""
        cleaned = " ".join(str(reason or "").split())
        key = (normalized, cleaned)
        if key == self._result_key:
            return
        self._result_key = key
        self._result_state = normalized
        self._result_reason = cleaned
        self._render_result()

    def refresh_result_style(self) -> None:
        self._render_result()

    def _render_result(self) -> None:
        view = _RESULT_VIEWS.get(self._result_state)
        if view is None:
            self.result_label.hide()
            self.result_label.clear()
            self.result_label.setToolTip("")
            self.result_label.setAccessibleName("")
            self.setToolTip(self._description)
            return
        glyph, color_token = view
        tooltip = _queue_result_tooltip(self._title, self._result_state, self._result_reason)
        self.result_label.setText(glyph)
        self.result_label.setStyleSheet(
            "QLabel#dailyStepResult {"
            f" color: {_result_color(color_token)}; background: transparent;"
            " border: none; font-weight: 700; padding: 0px; }"
        )
        self.result_label.setToolTip(tooltip)
        self.result_label.setAccessibleName(tooltip.replace("\n", "："))
        self.setToolTip(tooltip)
        self.result_label.show()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
                event.position().toPoint()):
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.picked.emit(self.key)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.picked.emit(self.key)
            event.accept()
            return
        super().keyPressEvent(event)


class DailyTasksPage(CustomTab):
    """A focused daily queue mounted as a Game-section tab."""

    icon = task_icon("daily")
    add_after_default_tabs = True

    @property
    def name(self):
        return "Daily Tasks"

    def __init__(self):
        super().__init__()
        self._task = None
        self._queue_config = _default_display_config()
        self._rows: list[dict] = []
        self._rows_loaded = False
        self._row_widgets: dict[str, _QueueRow] = {}
        self._selected_key: str | None = None
        self._queue_error = ""
        self._save_error = ""
        self._add_signature = None
        self._add_choices: list[tuple[str, str]] = []
        self._editing_queue = False
        self._lock_reason = ""
        self._disposed = False
        self._syncing_select_all = False
        self._syncing_read_only = False
        self._syncing_close_game = False

        self._build_ui()
        self._replace_source(None)
        self._apply_theme()
        theme.changed.connect(self._apply_theme)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._refresh)
        self._signals = (
            communicate.task,
            communicate.task_done,
            communicate.task_list_updated,
            communicate.executor_exclusive,
            communicate.executor_paused,
        )
        for signal in self._signals:
            signal.connect(self._on_task_event)
        self._refresh()

    # -- construction ---------------------------------------------------------
    def _build_ui(self) -> None:
        self.content = QWidget(self.view)
        self.content.setObjectName("dailyTasksContent")
        self.content.setSizePolicy(QSizePolicy.Policy.Expanding,
                                   QSizePolicy.Policy.Expanding)
        self.vBoxLayout.addWidget(self.content, 1)
        root = QVBoxLayout(self.content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QWidget(self.content)
        self.body = body
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(16)
        body.setMinimumHeight(430)
        root.addWidget(body, 1)

        # Left: the freely ordered queue and its add/remove/reorder controls.
        self.list_card = Card(body)
        self.list_card.setSizePolicy(QSizePolicy.Policy.Expanding,
                                     QSizePolicy.Policy.Expanding)
        left = QVBoxLayout(self.list_card)
        left.setContentsMargins(8, 10, 8, 10)
        left.setSpacing(6)
        self.overview_row = DailyOverviewRow(self.list_card)
        self.overview_row.picked.connect(self._on_overview_picked)
        left.addWidget(self.overview_row)
        left.addWidget(Separator(self.list_card, spacing=10))

        self.queue_error_label = QLabel("", self.list_card)
        self.queue_error_label.setObjectName("dailyQueueError")
        self.queue_error_label.setWordWrap(True)
        self.queue_error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.queue_error_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.queue_error_label.hide()
        left.addWidget(self.queue_error_label)

        self.task_scroll = QScrollArea(self.list_card)
        self.task_scroll.setObjectName("dailyRoutineListScroll")
        self.task_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.task_scroll.setWidgetResizable(True)
        self.task_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.task_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.task_scroll.setStyleSheet(
            "QScrollArea#dailyRoutineListScroll { background: transparent; border: none; }"
        )
        self.task_scroll.viewport().setAutoFillBackground(False)
        self.task_scroll.viewport().setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.plan_host = QWidget(self.task_scroll)
        self.plan_host.setObjectName("dailyRoutineListHost")
        self.plan_host.setStyleSheet(
            "QWidget#dailyRoutineListHost { background: transparent; }"
        )
        self.plan_host_layout = QVBoxLayout(self.plan_host)
        self.plan_host_layout.setContentsMargins(0, 0, 0, 0)
        self.plan_host_layout.setSpacing(2)
        self.task_scroll.setWidget(self.plan_host)
        left.addWidget(self.task_scroll, 1)

        self.add_bar = QFrame(self.list_card)
        self.add_bar.setObjectName("dailyQueueAddBar")
        add_layout = QHBoxLayout(self.add_bar)
        add_layout.setContentsMargins(2, 4, 2, 0)
        add_layout.setSpacing(6)
        self.count_label = Label("", "secondary", self.add_bar)
        self.count_label.setObjectName("dailyQueueCount")
        add_layout.addWidget(self.count_label)
        self.add_combo = QComboBox(self.add_bar)
        self.add_combo.setObjectName("dailyQueueAddCombo")
        self.add_combo.setSizePolicy(QSizePolicy.Policy.Expanding,
                                     QSizePolicy.Policy.Fixed)
        self.add_combo.setAccessibleName(_tr("可添加的步骤或任务", "Step or task to add"))
        self.add_combo.setToolTip(_tr(
            "选择一个尚未加入队列的内置步骤或独立任务。",
            "Choose a built-in step or standalone task that is not in the queue yet.",
        ))
        self.add_combo.currentIndexChanged.connect(self._sync_add_button)
        add_layout.addWidget(self.add_combo, 1)
        self.add_button = Button(
            _tr("添加", "Add"), variant="primary", size="small", parent=self.add_bar,
        )
        self.add_button.clicked.connect(self._on_add_clicked)
        add_layout.addWidget(self.add_button, 0)
        left.addWidget(self.add_bar)
        body_layout.addWidget(self.list_card, 1)

        # Right: the selected row's explanation and the settings it needs.
        self.detail_card = Card(body)
        self.detail_card.setSizePolicy(QSizePolicy.Policy.Expanding,
                                       QSizePolicy.Policy.Expanding)
        detail = QVBoxLayout(self.detail_card)
        detail.setContentsMargins(28, 24, 28, 18)
        detail.setSpacing(10)

        self.detail_title = Label(_tr("日常任务", "Daily Tasks"), "title", self.detail_card)
        detail.addWidget(self.detail_title)
        self.detail_description = Label("", "secondary", self.detail_card, word_wrap=True)
        self.detail_description.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        detail.addWidget(self.detail_description)
        self.training_panel = DailyTrainingOptions(
            _default_display_config(), self.detail_card,
        )
        self.training_panel.value_changed.connect(self._on_training_changed)
        self.training_panel.hide()
        detail.addWidget(self.training_panel)
        self.gift_panel = DailyGiftOptions(self.detail_card)
        self.gift_panel.hide()
        detail.addWidget(self.gift_panel)
        detail.addStretch(1)

        self.read_only_checkbox = QCheckBox(
            _tr("只读预览（不领取、不执行历练）",
                "Read-only preview (no claims or training)"),
            self.detail_card,
        )
        self.read_only_checkbox.setObjectName("dailyReadOnlyPreview")
        self.read_only_checkbox.stateChanged.connect(self._on_read_only_changed)
        detail.addWidget(self.read_only_checkbox)
        self.close_game_checkbox = QCheckBox(
            _tr("日常全部完成后关闭游戏",
                "Close the game after all daily steps finish"),
            self.detail_card,
        )
        self.close_game_checkbox.setObjectName("dailyCloseGameAfterRun")
        self.close_game_checkbox.stateChanged.connect(self._on_close_game_changed)
        detail.addWidget(self.close_game_checkbox)
        detail.addWidget(Separator(self.detail_card, spacing=8))
        self.action_bar = QFrame(self.detail_card)
        self.action_bar.setObjectName("dailyActionBar")
        self.action_bar.setFixedHeight(48)
        bar = QHBoxLayout(self.action_bar)
        bar.setContentsMargins(0, 4, 0, 4)
        bar.setSpacing(8)
        self.select_all_checkbox = QCheckBox(_tr("全选", "Select all"), self.action_bar)
        self.select_all_checkbox.setTristate(True)
        self.select_all_checkbox.setEnabled(False)
        self.select_all_checkbox.stateChanged.connect(self._on_select_all)
        self.reset_button = Button(
            _tr("恢复默认", "Reset"), icon="reset", variant="subtle",
            size="small", parent=self.action_bar,
        )
        self.reset_button.clicked.connect(self._on_reset_plan)
        self.stop_button = Button(
            _tr("停止", "Stop"), icon="stop", variant="secondary",
            parent=self.action_bar,
        )
        self.run_button = Button(
            _tr("开始", "Start"), icon="play", variant="primary",
            parent=self.action_bar,
        )
        self.stop_button.clicked.connect(self._on_stop)
        self.run_button.clicked.connect(self._on_run)
        bar.addWidget(self.select_all_checkbox)
        bar.addWidget(self.reset_button)
        bar.addStretch(1)
        bar.addWidget(self.stop_button)
        bar.addWidget(self.run_button)
        detail.addWidget(self.action_bar)
        body_layout.addWidget(self.detail_card, 2)

    # -- theme ---------------------------------------------------------------
    def _apply_theme(self, *_args) -> None:
        accent = theme.accent()
        self.setStyleSheet(
            "QFrame#dailyRoutineRow { background: transparent;"
            " border: 1px solid transparent; border-radius: 10px; }"
            "QFrame#dailyRoutineRow:hover {"
            f" background: {theme.tokens()['control_hover']}; }}"
            "QFrame#dailyRoutineRow[selected=\"true\"] {"
            f" background: {rgba(accent, 0.12)}; border-color: {rgba(accent, 0.24)}; }}"
            "QFrame#dailyRoutineRow:focus {"
            f" border-color: {accent.name()}; }}"
            "QLabel#dailyQueueError {"
            f" color: {theme.color('danger').name()}; background: transparent;"
            " border: none; padding: 2px 6px; }"
        )
        self.overview_row.calendar.setPixmap(
            kit_icon("calendar", "text_secondary", 1.75).pixmap(20, 20)
        )
        for row_widget in self._row_widgets.values():
            row_widget.refresh_result_style()

    # -- task resolution ------------------------------------------------------
    def _executor(self):
        executor = self.executor if self.executor is not None else getattr(og, "executor", None)
        return executor

    def _resolve_task(self):
        executor = self._executor()
        if executor is None:
            return None
        getter = getattr(executor, "get_task_by_class", None)
        if not callable(getter):
            return None
        from src.tasks.AutoDailyTask import AutoDailyTask

        try:
            return getter(AutoDailyTask)
        except Exception as error:  # task registry may be mid-reload
            self.logger.warning(f"Could not resolve AutoDailyTask: {error}")
            return None

    def _replace_source(self, task) -> None:
        self._queue_config = task.config if task is not None else _default_display_config()
        self.training_panel.set_config(self._queue_config)
        self.gift_panel.set_config(self._queue_config)
        self._rows = []
        self._rows_loaded = False
        self._selected_key = None
        self._queue_error = ""
        self._save_error = ""
        self._reload_rows()

    @staticmethod
    def _is_pending(task) -> bool:
        try:
            return bool(start_pending(task))
        except Exception:
            return False

    def _is_busy(self, task) -> bool:
        if task is None:
            return False
        return bool(
            getattr(task, "enabled", False)
            or getattr(task, "running", False)
            or self._is_pending(task)
        )

    def _can_edit(self) -> bool:
        task = self._resolve_task() if self._task is None else self._task
        return task is not None and not self._is_busy(task)

    # -- queue model ----------------------------------------------------------
    def _task_option(self, task_id: str):
        for option in daily_queue.TASK_OPTIONS:
            if option.task_id == task_id:
                return option
        return None

    def _row_text(self, row: dict) -> tuple[str, str]:
        if row["kind"] == "builtin":
            step = STEP_BY_ID[row["target"]]
            return _tr(step.title_zh, step.title_en), _tr(step.help_zh, step.help_en)
        option = self._task_option(row["target"])
        if option is None:
            return row["target"], ""
        title = _tr(option.title_zh, option.title_en)
        description = _tr(
            "独立手动任务：加入队列后按顺序单独运行；完成后由日常队列统一收尾，返回大世界或主菜单。",
            "Standalone manual task: runs on its own in queue order; afterwards the daily queue performs the shared exit back to the world or main menu.",
        )
        return title, description

    def _default_rows(self) -> list[dict]:
        rows, error = daily_queue.read_rows(_default_display_config())
        return rows if not error else []

    def _queue_is_dirty(self) -> bool:
        return bool(self._queue_error) or self._rows != self._default_rows()

    def _reload_rows(self) -> None:
        if self._disposed:
            return
        rows, error = daily_queue.read_rows(self._queue_config)
        changed = (
            not self._rows_loaded or rows != self._rows or error != self._queue_error
        )
        if changed:
            self._save_error = ""
        self._queue_error = error
        self._rows = rows
        self._rows_loaded = True
        if changed:
            self._rebuild_rows()
        self._update_error_label()

    def _rebuild_rows(self) -> None:
        while self.plan_host_layout.count():
            item = self.plan_host_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._row_widgets = {}
        total = len(self._rows)
        for index, row in enumerate(self._rows):
            title, description = self._row_text(row)
            widget = _QueueRow(row, title, description, index, total, self.plan_host)
            widget.picked.connect(self._on_row_picked)
            widget.enabled_changed.connect(self._on_row_enabled)
            widget.shift_requested.connect(self._on_row_shift)
            widget.remove_requested.connect(self._on_row_remove)
            self.plan_host_layout.addWidget(widget)
            self._row_widgets[row["key"]] = widget
        self.plan_host_layout.addStretch(1)
        if self._selected_key not in self._row_widgets:
            self._selected_key = None

    def _update_error_label(self) -> None:
        if self._queue_error:
            text = _tr(
                "任务队列配置无效，未更改已保存设置：{reason}",
                "The task queue configuration is invalid; saved settings were not changed: {reason}",
            ).format(reason=self._queue_error)
        else:
            text = self._save_error
        _sync_text(self.queue_error_label, text)
        _sync_visible(self.queue_error_label, bool(text))
        self.queue_error_label.setToolTip(text)

    def _commit_queue_rows(self, candidate) -> bool:
        """Persist one candidate through daily_queue, then refresh from config."""
        try:
            error = daily_queue.save_rows(self._queue_config, candidate)
        except (TypeError, ValueError, KeyError) as exc:
            error = str(exc)
        if error:
            self._save_error = _tr(
                "无法保存任务队列，配置未更改：{reason}",
                "Could not save the task queue; the configuration was not changed: {reason}",
            ).format(reason=error)
            self._update_error_label()
            self._refresh()
            return False
        self._queue_error = ""
        self._save_error = ""
        self._reload_rows()
        self._refresh()
        return True

    def _apply_queue_change(self, operation) -> bool:
        """Validate through daily_queue, persist once, then refresh from config."""
        if self._disposed or not self._can_edit():
            self._refresh()
            return False
        rows, error = daily_queue.read_rows(self._queue_config)
        if error:
            self._reload_rows()
            self._refresh()
            return False
        try:
            candidate = operation(rows)
        except (TypeError, ValueError, KeyError) as exc:
            error = str(exc)
        else:
            return self._commit_queue_rows(candidate)
        self._save_error = _tr(
            "无法保存任务队列，配置未更改：{reason}",
            "Could not save the task queue; the configuration was not changed: {reason}",
        ).format(reason=error)
        self._update_error_label()
        self._refresh()
        return False

    def _reset_queue_to_defaults(self) -> bool:
        """Explicitly confirmed recovery path for an unreadable saved queue.

        Ordinary edits stay fail-closed in _apply_queue_change.  Only Reset,
        after confirmation, may overwrite an invalid or duplicate queue; it
        still persists the default rows through daily_queue.save_rows so an
        invalid default can never be written.
        """
        if self._disposed or not self._can_edit():
            self._refresh()
            return False
        return self._commit_queue_rows(self._default_rows())

    @staticmethod
    def _row_progress(info, row: dict) -> tuple[str, str]:
        """Read canonical per-row info; legacy bare state keys are read-only fallback."""
        if not isinstance(info, dict):
            return "", ""
        suffix = daily_queue.state_key(row)
        state = info.get(step_state_key(suffix))
        if state is None:
            state = info.get(suffix, "")
        reason = info.get(step_reason_key(suffix), "")
        return state, reason

    def _runnable_rows(self) -> list[dict]:
        """Enabled rows this run may attempt, accounting for Read Only."""
        rows = [row for row in self._rows if row["enabled"]]
        if self._queue_config.get(_READ_ONLY_KEY, True):
            return [
                row for row in rows
                if row["kind"] == "builtin" and row["target"] == "estate"
            ]
        return rows

    def _training_row_enabled(self) -> bool:
        return any(
            row["enabled"] and row["kind"] == "builtin" and row["target"] == "training"
            for row in self._rows
        )

    def _training_selection_missing(self, task) -> bool:
        """Whether a real run would try training without a valid dungeon choice."""
        if task is None or self._queue_config.get(_READ_ONLY_KEY, True):
            return False
        if not self._training_row_enabled():
            return False
        config = self._queue_config
        if training_queue.enabled(config):
            try:
                return not training_queue.read(config)
            except training_queue.QueueError:
                return True
        return training_options.selection(config) is None

    def _selected_row(self, task=None):
        if self._selected_key is None:
            return None
        for row in self._rows:
            if row["key"] == self._selected_key:
                return row
        return None

    # -- state ---------------------------------------------------------------
    def _on_task_event(self, *_args) -> None:
        self._refresh()

    def _on_overview_picked(self, *_args) -> None:
        self._selected_key = None
        self._refresh()

    def _on_row_picked(self, key: str) -> None:
        if key in self._row_widgets:
            self._selected_key = key
            self._refresh()

    def _refresh(self) -> None:
        if self._disposed:
            return
        task = self._resolve_task()
        if task is not self._task:
            self._task = task
            self._replace_source(task)
        config = self._queue_config
        self._reload_rows()

        paused = bool(task is not None and getattr(task, "paused", False))
        busy = self._is_busy(task)
        editing = task is not None and not busy
        self._editing_queue = editing
        if task is None:
            lock_reason = _tr("尚未找到日常任务，暂时不能调整。",
                              "The daily task is not available yet.")
        else:
            lock_reason = _tr(
                "任务运行时计划已锁定；停止后可调整下一轮。",
                "The plan is locked while the task runs. Stop it to edit the next run.",
            )
        self._lock_reason = lock_reason

        info = task.info if task is not None else {}
        total = len(self._rows)
        for index, row in enumerate(self._rows):
            widget = self._row_widgets.get(row["key"])
            if widget is None:
                continue
            widget.sync(row, index, total, editing, lock_reason)
            state, reason = self._row_progress(info, row)
            widget.update_result(state, reason)
            widget.set_selected(row["key"] == self._selected_key)

        self.training_panel.set_editing_enabled(editing, lock_reason)
        _sync_enabled(self.gift_panel, editing)

        read_only = bool(config.get(_READ_ONLY_KEY, True))
        _sync_checked(self.read_only_checkbox, read_only)
        _sync_enabled(self.read_only_checkbox, editing)
        _sync_tooltip(
            self.read_only_checkbox,
            lock_reason if not editing else _tr(
                "开启时只核对内置的城市地产步骤，不领取奖励、不执行历练或其他独立任务。",
                "When checked, only the built-in City Estate step is checked; no rewards, training or standalone tasks run.",
            ),
        )
        close_game = bool(config.get(CLOSE_AFTER_DAILY_KEY, False))
        _sync_checked(self.close_game_checkbox, close_game)
        _sync_enabled(self.close_game_checkbox, editing)
        _sync_tooltip(
            self.close_game_checkbox,
            lock_reason if not editing else _tr(
                "默认关闭。开启后仅在整轮日常完成并确认回到世界 HUD 时，"
                "向本次 ok-spa 启动的游戏进程发送正常关闭请求；"
                "不会触碰此前已在运行的游戏，强制结束仍在任务详细设置中单独开启。",
                "Off by default. When enabled, only after the whole daily run completes "
                "and the world HUD is confirmed does this ok-spa run ask the game process "
                "it started to close normally. A game that was already running is never "
                "touched; force termination remains a separate advanced task setting.",
            ),
        )

        enabled_count = sum(1 for row in self._rows if row["enabled"])
        if self._rows_count_text(enabled_count, total) != self.count_label.text():
            self.count_label.setText(self._rows_count_text(enabled_count, total))
        _sync_tooltip(
            self.count_label,
            _tr(
                "队列中已开的步骤与任务数量；停用的行仍保留，不会被删除。",
                "How many steps and tasks in the queue are switched on; disabled rows stay in place.",
            ),
        )
        _sync_enabled(self.count_label, True)

        if total and enabled_count == total:
            select_all_state = Qt.CheckState.Checked
        elif enabled_count == 0:
            select_all_state = Qt.CheckState.Unchecked
        else:
            select_all_state = Qt.CheckState.PartiallyChecked
        if self.select_all_checkbox.checkState() != select_all_state:
            self._syncing_select_all = True
            try:
                blocker = QSignalBlocker(self.select_all_checkbox)
                self.select_all_checkbox.setCheckState(select_all_state)
                del blocker
            finally:
                self._syncing_select_all = False
        _sync_enabled(self.select_all_checkbox, editing and total > 0)
        if not editing:
            select_all_tip = lock_reason
        elif not total:
            select_all_tip = _tr("队列为空，没有可选择的内容。", "The queue is empty; there is nothing to select.")
        else:
            select_all_tip = _tr(
                "开启或停用队列中的全部步骤和任务；不会移除任何一行。",
                "Switch every step and task in the queue on or off; no row is removed.",
            )
        _sync_tooltip(self.select_all_checkbox, select_all_tip)

        dirty = self._queue_is_dirty()
        _sync_enabled(self.reset_button, task is not None and not busy and dirty)
        if not editing:
            reset_tip = lock_reason
        elif not dirty:
            reset_tip = _tr("当前队列已经是默认设置。", "The queue is already at its default settings.")
        else:
            reset_tip = _tr(
                "恢复默认的内置步骤、顺序和开关，并移除手动添加的任务。",
                "Restore the default built-in steps, order and switches, and remove manually added tasks.",
            )
        _sync_tooltip(self.reset_button, reset_tip)

        self._sync_add_choices(editing, lock_reason)

        executor = self._executor()
        exclusive_owner = getattr(executor, "exclusive_owner", None)
        can_run = (
            task is not None
            and not exclusive_owner
            and (paused or (
                not busy and bool(self._runnable_rows())
                and not self._training_selection_missing(task)
            ))
        )
        can_stop = task is not None and busy
        _sync_enabled(self.run_button, can_run)
        _sync_enabled(self.stop_button, can_stop)
        _sync_text(
            self.run_button,
            _tr("继续", "Resume") if paused else _tr("开始", "Start"),
        )
        if task is None:
            run_tip = _tr("日常任务尚未就绪。", "The daily task is not ready yet.")
        elif exclusive_owner:
            run_tip = _tr("另一个独占任务正在使用自动化，结束后才能启动日常任务。",
                          "Another exclusive task owns automation. Run daily after it finishes.")
        elif paused:
            run_tip = _tr("继续执行已暂停的日常计划。", "Resume the paused daily run.")
        elif not self._runnable_rows():
            read_only = bool(config.get(_READ_ONLY_KEY, True))
            enabled_any = any(row["enabled"] for row in self._rows)
            if read_only and enabled_any:
                run_tip = _tr(
                    "只读模式只会核对内置的城市地产；请先开启这个步骤，或关闭只读选项。",
                    "Read Only checks only the built-in City Estate step. Turn that step on, or switch off Read Only.",
                )
            else:
                run_tip = _tr("没有启用的步骤或任务。打开至少一个开关后再运行。",
                              "Nothing is enabled. Switch on at least one step or task before running.")
        elif busy:
            run_tip = _tr("任务正在启动、排队或运行中。",
                          "The task is starting, queued, or running.")
        elif config.get(_READ_ONLY_KEY, True):
            run_tip = _tr(
                "只读预览只核对城市地产，不领取奖励，也不执行其他步骤或任务。",
                "Read-only preview checks City Estate only; no rewards or other steps or tasks run.",
            )
        elif self._training_selection_missing(task):
            if training_queue.enabled(config):
                run_tip = _tr(
                    "已启用历练队列，但队列为空或条目无效。请打开「编辑队列…」添加有效条目。",
                    "The training queue is on but empty or invalid. Open Edit queue and add valid entries.",
                )
            else:
                run_tip = _tr(
                    "已启用自动历练，但还没选好副本。请选择副本分类和具体副本。",
                    "Auto Training is on but no dungeon is ready. Choose a category and dungeon.",
                )
        else:
            run_tip = _tr("按当前顺序运行已启用的步骤和任务。",
                          "Run the enabled steps and tasks in their saved order.")
        _sync_tooltip(self.run_button, run_tip)
        _sync_tooltip(
            self.stop_button,
            _tr("停止当前日常任务。", "Stop the current daily task.")
            if can_stop else _tr("当前没有运行中的日常任务。",
                                 "No daily task is running."),
        )
        self._refresh_detail(task)

    @staticmethod
    def _rows_count_text(enabled_count: int, total: int) -> str:
        if not total:
            return _tr("队列为空", "Queue is empty")
        return _tr(
            f"已启用 {enabled_count} / {total}",
            f"{enabled_count} of {total} on",
        )

    def _sync_add_choices(self, editing: bool, lock_reason: str) -> None:
        present = {row["key"] for row in self._rows}
        choices: list[tuple[str, str, str]] = []
        for step in DAILY_STEPS:
            if daily_queue.BUILTIN_PREFIX + step.id not in present:
                choices.append(("builtin", step.id, _tr(step.title_zh, step.title_en)))
        for option in daily_queue.TASK_OPTIONS:
            if option.key not in present:
                choices.append(("task", option.task_id, _tr(option.title_zh, option.title_en)))
        signature = tuple(choices)
        if signature != self._add_signature:
            previous = self._add_combo_data()
            blocker = QSignalBlocker(self.add_combo)
            try:
                self.add_combo.clear()
                if choices:
                    self.add_combo.addItem(
                        _tr("选择要添加的步骤或任务…", "Choose a step or task to add…"), None,
                    )
                    for kind, target, title in choices:
                        self.add_combo.addItem(title, (kind, target))
                    restore = 0
                    if previous is not None:
                        for index in range(1, self.add_combo.count()):
                            if self.add_combo.itemData(index) == previous:
                                restore = index
                                break
                    self.add_combo.setCurrentIndex(restore)
                else:
                    self.add_combo.addItem(
                        _tr("没有可添加的任务", "Nothing left to add"), None,
                    )
            finally:
                del blocker
            self._add_signature = signature
            self._add_choices = [(kind, target) for kind, target, _ in choices]
        _sync_enabled(self.add_combo, editing and bool(choices))
        if not editing:
            combo_tip = lock_reason
        elif not choices:
            combo_tip = _tr(
                "所有内置步骤和任务都已经在队列中。",
                "Every built-in step and available task is already in the queue.",
            )
        else:
            combo_tip = _tr(
                "选择一个尚未加入队列的内置步骤或独立任务。",
                "Choose a built-in step or standalone task that is not in the queue yet.",
            )
        _sync_tooltip(self.add_combo, combo_tip)
        self._sync_add_button()

    def _add_combo_data(self):
        try:
            return self.add_combo.currentData()
        except RuntimeError:
            return None

    def _sync_add_button(self, *_args) -> None:
        if not hasattr(self, "add_button"):
            return
        editing = bool(getattr(self, "_editing_queue", False))
        has_choice = self._add_combo_data() is not None
        _sync_enabled(self.add_button, editing and has_choice)
        if not editing:
            tip = self._lock_reason or _tr("任务队列暂时不能调整。", "The task queue cannot be edited right now.")
        elif not self._add_choices:
            tip = _tr("所有可添加的步骤和任务都在队列中。", "Every available step and task is already in the queue.")
        elif not has_choice:
            tip = _tr("先从左侧选单选择一个步骤或任务，再点添加。", "Choose a step or task from the list first, then press Add.")
        else:
            tip = _tr("把选中的步骤或任务追加到队尾并开启；顺序可用上移、下移调整。", "Append the chosen step or task to the end, switched on; use Up and Down to reorder.")
        _sync_tooltip(self.add_button, tip)

    def _refresh_detail(self, task) -> None:
        selected = self._selected_row(task)
        is_training = bool(
            selected is not None and selected["kind"] == "builtin"
            and selected["target"] == "training"
        )
        is_gifts = bool(
            selected is not None and selected["kind"] == "builtin"
            and selected["target"] == "gifts"
        )
        _sync_visible(self.training_panel, is_training)
        _sync_visible(self.gift_panel, is_gifts)
        overview_selected = selected is None
        if bool(self.overview_row.property("selected")) != overview_selected:
            self.overview_row.set_selected(overview_selected)
        if selected is None:
            _sync_text(self.detail_title, _tr("日常任务", "Daily Tasks"))
            _sync_text(self.detail_description, _tr(
                "按自己的顺序勾选每天的步骤和任务。用每行的上移、下移调整先后，移除后可随时重新添加；点击一行查看说明，更改会自动保存。",
                "Choose and arrange your daily steps and tasks. Use Up and Down to reorder, remove a row and add it again at any time; click a row for details. Changes save automatically.",
            ))
            return
        title, description = self._row_text(selected)
        _sync_text(self.detail_title, title)
        _sync_text(self.detail_description, description)

    # -- row actions ---------------------------------------------------------
    def _on_row_enabled(self, key: str, checked: bool) -> None:
        self._apply_queue_change(lambda rows: daily_queue.set_enabled(rows, key, bool(checked)))

    def _on_row_shift(self, key: str, offset: int) -> None:
        self._apply_queue_change(lambda rows: daily_queue.shift_row(rows, key, offset))

    def _on_row_remove(self, key: str) -> None:
        self._apply_queue_change(lambda rows: daily_queue.remove_row(rows, key))

    def _on_add_clicked(self) -> None:
        data = self._add_combo_data()
        if not data or not isinstance(data, (tuple, list)) or len(data) != 2:
            return
        kind, target = data
        if kind == "builtin":
            operation = lambda rows: daily_queue.add_builtin(rows, target)
        elif kind == "task":
            operation = lambda rows: daily_queue.add_task(rows, target)
        else:
            return
        self._apply_queue_change(operation)

    def _on_select_all(self, state) -> None:
        if self._syncing_select_all or not self._rows:
            return
        if not self._can_edit():
            self._refresh()
            return
        desired = Qt.CheckState(state) == Qt.CheckState.Checked

        def apply(rows):
            result = rows
            for row in rows:
                result = daily_queue.set_enabled(result, row["key"], desired)
            return result

        self._apply_queue_change(apply)

    # -- run/settings actions ------------------------------------------------
    def _on_run(self) -> None:
        task = self._task
        if task is None or self._is_busy(task) and not getattr(task, "paused", False):
            return
        self.run_button.setEnabled(False)
        try:
            start_task(task, self)
        except Exception as error:
            self.logger.warning(f"Could not start AutoDailyTask: {error}")
        self._refresh()

    def _on_stop(self) -> None:
        task = self._task
        if task is None or not self._is_busy(task):
            return
        self.stop_button.setEnabled(False)
        try:
            stop_task(task)
        except Exception as error:
            self.logger.warning(f"Could not stop AutoDailyTask: {error}")
        self._refresh()

    def _on_training_changed(self) -> None:
        self._refresh()

    def _on_read_only_changed(self, state) -> None:
        if self._syncing_read_only or self._task is None:
            return
        if self._is_busy(self._task):
            self._refresh()
            return
        self._queue_config[_READ_ONLY_KEY] = (
            Qt.CheckState(state) == Qt.CheckState.Checked
        )
        self._refresh()

    def _on_close_game_changed(self, state) -> None:
        if self._syncing_close_game or self._task is None:
            return
        if self._is_busy(self._task):
            self._refresh()
            return
        self._queue_config[CLOSE_AFTER_DAILY_KEY] = (
            Qt.CheckState(state) == Qt.CheckState.Checked
        )
        self._refresh()

    def _on_reset_plan(self) -> None:
        task = self._task
        if task is None or self._is_busy(task) or not self._queue_is_dirty():
            self._refresh()
            return
        if not _confirm_dialog(
            self,
            _tr("恢复默认日常计划", "Reset daily plan"),
            _tr(
                "将任务队列恢复为默认的内置步骤开关和顺序？手动添加的任务会被移除。"
                "只读、完成后关闭游戏、历练和同谋赠礼的详细设置不会改变。",
                "Restore the default built-in step switches and order? Manually added tasks "
                "will be removed. Read Only, post-daily shutdown, training and partner gift "
                "settings stay unchanged.",
            ),
            _tr("恢复默认", "Reset"),
        ):
            return
        self._reset_queue_to_defaults()

    # -- lifecycle -----------------------------------------------------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh()
        if not self._disposed:
            self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def dispose(self) -> None:
        """Release the timer and EventBus callbacks (safe to call twice)."""
        if self._disposed:
            return
        self._disposed = True
        self._timer.stop()
        for signal in self._signals:
            try:
                signal.disconnect(self._on_task_event)
            except (RuntimeError, TypeError):
                pass
        try:
            theme.changed.disconnect(self._apply_theme)
        except (RuntimeError, TypeError):
            pass
