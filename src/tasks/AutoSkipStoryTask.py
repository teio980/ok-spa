import time

import cv2
import numpy as np
from ok import Logger
from ok.feature.Box import Box
from src import keybindings
from src.diagnostic_log import record_diagnostic
from src.input_guard import is_child_session_interaction
from src.story_vision import (
    DIALOGUE_STATUS_TEXTS,
    STORY_CANVAS_HEIGHT,
    STORY_CANVAS_WIDTH,
    STORY_OCR_TEXT_THRESHOLD,
    STORY_OCR_UNAVAILABLE_LABEL,
    STORY_OPTION_CONFIG_KEY,
    STORY_OPTION_DEFAULT,
    STORY_OPTION_MODES,
    STORY_OPTION_PAUSE,
    STORY_OPTIONS_UNCERTAIN_LABEL,
    STORY_TEXT_BOTTOM_REGION,
    STORY_TEXT_MID_REGION,
    STORY_TEXT_PENDING_REGION,
    STORY_TEXT_TOP_REGIONS,
    STORY_WAITING_FOR_PROMPT_LABEL,
    StoryOptionStability,
    StoryText,
    StoryTextDecision,
    StoryVision,
    classify_story_texts,
    clean_story_texts,
    choose_story_option,
    normalize_story_frame,
    story_option_signature,
    story_gray,
)
from src.task_diagnostics import describe_box, record_poll
from src.tasks.GameTriggerTask import GameTriggerTask
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard

logger = Logger.get_logger(__name__)

# 由 ok_templates/coco_annotations.json 的「跳过键」标注导出的模板名。
SKIP_BUTTON_TEMPLATE = "skip_button"
# 原生 16:9 剧情截图新导出的同一按钮；与旧 16:10 模板并列保留。
SKIP_BUTTON_TEMPLATE_16X9 = "skip_button_16x9"
# 点击第一次跳过按钮后出现的“剧情梗概”确认窗口，识别其中的“跳过剧情”按钮。
SKIP_STORY_CONFIRM_BUTTON_TEMPLATE = "skip_story_confirm_button"

# 点击一次剧情跳过按钮后，等待并仅接受“确认跳过剧情”的时间窗口（秒）。
SKIP_CONFIRM_PENDING_SECONDS = 4.0
# 时间窗只是下限；至少完成两次确认阶段的观察，避免主循环卡顿错过短暂弹窗。
SKIP_CONFIRM_PENDING_POLLS = 2
# OCR 只做视觉锚点未命中时的兜底，按此最小间隔节流，降低常驻轮询开销。
STORY_OCR_MIN_INTERVAL = 0.6
# 前台点击前让真实鼠标产生一点相对位移，唤醒游戏自动隐藏的指针。
CURSOR_WAKE_DISTANCE_PX = 2
CURSOR_WAKE_SETTLE_SECONDS = 0.03


class StoryOCRError(RuntimeError):
    """One story OCR reading failed and cannot be trusted as empty."""


class AutoSkipStoryTask(ForegroundGuard, GameTriggerTask):
    """Trigger task: advance story dialogue, optionally using story Skip controls."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("story")
        self.name = "Auto Advance Story"
        self.description = (
            "Automatically advances story dialogue by sending the advance key (Space by default). "
            "Turn on 'Skip Story' to use story Skip buttons and confirmations instead. "
            "Only acts while the game window is foreground."
        )
        # 连续对话会很快切换分幕，缩短轮询间隔以尽快响应剧情推进提示。
        self.trigger_interval = 0.15
        self._last_click_at = 0.0
        self._last_ocr_at = float("-inf")
        self._skip_pending_until = 0.0
        self._skip_pending_polls = 0
        self._story_vision = StoryVision()
        self._option_stability = StoryOptionStability()
        self._consumed_option_signature = None
        self.default_config.update({
            "_enabled": True,
            "Match Threshold": 0.8,
            "Click Cooldown (s)": 1.0,
            "Skip Story": False,
            STORY_OPTION_CONFIG_KEY: STORY_OPTION_DEFAULT,
        })
        self.config_description.update({
            "Match Threshold": "Minimum template-matching confidence (0-1) required to accept the story Skip button.",
            "Click Cooldown (s)": "Minimum seconds between two automatic story actions.",
            "Skip Story": (
                "When enabled, click story Skip controls and confirmation buttons instead of only advancing dialogue. "
                "When disabled, only dialogue advancement is performed."
            ),
            STORY_OPTION_CONFIG_KEY: (
                "How story choice menus are handled. Choices are never clicked with the mouse; the "
                "configured interact key selects the game's current choice. 'Unique Only' (default) "
                "sends the key only when exactly one option stays identical across consecutive OCR "
                "frames. 'Auto Pick First' sends it for a stable option menu without moving the "
                "cursor. 'Pause on Options' never sends it and waits for a manual selection."
            ),
        })
        self.config_type.update({
            STORY_OPTION_CONFIG_KEY: {"options": list(STORY_OPTION_MODES)},
        })

    def validate_config(self, key, value):
        if key == "Match Threshold":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return "Match Threshold must be a number between 0 and 1."
            if not 0 <= value <= 1:
                return "Match Threshold must be between 0 and 1."
            return None
        if key == "Click Cooldown (s)":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return "Click Cooldown must be a number between 0 and 60 seconds."
            if not 0 <= value <= 60:
                return "Click Cooldown must be between 0 and 60 seconds."
            return None
        if key == "Skip Story":
            if not isinstance(value, bool):
                return "Skip Story must be true or false."
            return None
        if key == STORY_OPTION_CONFIG_KEY:
            if value not in STORY_OPTION_MODES:
                return "Option Handling must be Auto Pick First, Unique Only, or Pause on Options."
            return None
        return None

    def _find_skip_button(self, threshold):
        """Return the best Skip match across the calibrated screen profiles."""
        boxes = []
        for template in (SKIP_BUTTON_TEMPLATE, SKIP_BUTTON_TEMPLATE_16X9):
            box = self.find_one(template, threshold=threshold)
            if box is not None:
                boxes.append(box)
        if not boxes:
            return None
        return max(boxes, key=lambda box: box.confidence)

    def _find_confirm_button(self, threshold):
        """Return the second-step 'Skip Story' button in the synopsis dialog."""
        return self.find_one(SKIP_STORY_CONFIRM_BUTTON_TEMPLATE, threshold=threshold)

    def _normalized_frame(self):
        """Return the normalized story canvas together with the original frame shape."""
        try:
            frame = self.frame
        except Exception as error:  # frame source may be unavailable while loading.
            record_poll(self, "no_frame", error=str(error))
            return None
        if not isinstance(frame, np.ndarray) or frame.size == 0:
            record_poll(self, "no_frame")
            return None
        try:
            return normalize_story_frame(frame), frame.shape[:2]
        except Exception as error:
            record_poll(self, "invalid_frame", error=str(error))
            return None

    def _box_from_target(self, target, frame_shape):
        """Convert a 2560x1440-canvas target into a Box in original frame pixels."""
        height, width = frame_shape[:2]
        sx = width / STORY_CANVAS_WIDTH
        sy = height / STORY_CANVAS_HEIGHT
        # ok-script's Box rejects zero-sized boxes; one pixel preserves a point target.
        box_width = max(1, int(round(target.width * sx)))
        box_height = max(1, int(round(target.height * sy)))
        x = int(round(target.x * sx - box_width / 2.0))
        y = int(round(target.y * sy - box_height / 2.0))
        return Box(
            x, y, box_width, box_height, float(target.confidence), target.kind,
        )

    def _read_story_texts(self, normalized, region, *, keep_uncertain=False):
        left, top, right, bottom, scale = region
        crop = normalized[top:bottom, left:right]
        if crop.size == 0:
            return []
        if scale != 1.0:
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        crop = np.ascontiguousarray(crop)
        try:
            boxes = self.ocr(frame=crop, threshold=STORY_OCR_TEXT_THRESHOLD) or []
            words = []
            for item in boxes:
                raw_text = getattr(item, "name", None) or getattr(item, "text", "")
                confidence = float(getattr(item, "confidence", 1.0))
                # The option band keeps weak readings so a low-confidence row
                # becomes an explicit uncertainty instead of silently letting a
                # Space advance confirm an unread choice.
                if not keep_uncertain and confidence < STORY_OCR_TEXT_THRESHOLD:
                    continue
                box_x = float(getattr(item, "x", 0.0))
                box_y = float(getattr(item, "y", 0.0))
                box_width = float(getattr(item, "width", 0.0))
                box_height = float(getattr(item, "height", 0.0))
                center_x = left + (box_x + box_width / 2.0) / scale
                center_y = top + (box_y + box_height / 2.0) / scale
                words.append(StoryText(
                    text=str(raw_text or ""),
                    x=int(round(center_x)),
                    y=int(round(center_y)),
                    width=max(0, int(round(box_width / scale))),
                    height=max(0, int(round(box_height / scale))),
                    confidence=confidence,
                ))
            return words
        except Exception as error:
            # OCR failure must not be mistaken for an empty option reading.
            raise StoryOCRError(
                f"story OCR failed in region {region}: {type(error).__name__}: {error}"
            ) from error

    def _ocr_story_decision(self, normalized, *, skip_enabled, pending=False):
        try:
            if pending:
                mid = self._read_story_texts(normalized, STORY_TEXT_PENDING_REGION)
                return classify_story_texts(
                    [], [], mid, skip_enabled=skip_enabled, pending=True,
                )

            top = []
            for region in STORY_TEXT_TOP_REGIONS:
                top.extend(self._read_story_texts(normalized, region))
            first = classify_story_texts(top, [], [], skip_enabled=skip_enabled)
            if first.target is not None:
                return first
            # 与参考实现一致：顶部没有对话控件或“跳过”字样时，不继续 OCR
            # 底部字幕和中部选项区，减少无谓开销。
            if not any(
                text in DIALOGUE_STATUS_TEXTS or "跳过" in text
                for text, _ in clean_story_texts(top)
            ):
                return first
            bottom = self._read_story_texts(normalized, STORY_TEXT_BOTTOM_REGION)
            mid = self._read_story_texts(
                normalized, STORY_TEXT_MID_REGION, keep_uncertain=True,
            )
            return classify_story_texts(
                top, bottom, mid, skip_enabled=skip_enabled, pending=False,
            )
        except StoryOCRError as error:
            record_poll(self, "ocr_failed", error=str(error))
            return StoryTextDecision(None, STORY_OCR_UNAVAILABLE_LABEL)

    def _reset_option_stability(self):
        tracker = getattr(self, "_option_stability", None)
        if tracker is not None:
            tracker.reset()

    def _forget_story_options(self):
        """Break the stability streak and forget the consumed choice menu."""
        self._reset_option_stability()
        self._consumed_option_signature = None

    def _option_handling_mode(self):
        mode = self.config.get(STORY_OPTION_CONFIG_KEY, STORY_OPTION_DEFAULT)
        # An unknown or unreadable value fails closed to the pause policy.
        return mode if mode in STORY_OPTION_MODES else STORY_OPTION_PAUSE

    def _consider_story_options(self, decision):
        """Apply the stable-option policy to one OCR decision.

        Returns ``(handled, acted)``: ``handled`` means this reading belongs to
        option handling and no other story action may run for it; ``acted``
        means the option key was actually sent.  No choice is made before the
        same rows have been observed on consecutive OCR readings.
        """
        options = tuple(getattr(decision, "options", ()) or ())
        label = str(getattr(decision, "label", ""))
        uncertain_labels = (STORY_OPTIONS_UNCERTAIN_LABEL, STORY_OCR_UNAVAILABLE_LABEL)
        if not options:
            self._reset_option_stability()
            if label in uncertain_labels:
                record_poll(self, "story_options_uncertain", label=label)
                return True, False
            if label == STORY_WAITING_FOR_PROMPT_LABEL:
                # A confirmed dialogue reading without any choice row means the
                # consumed menu is gone, so a later identical menu may act again.
                self._consumed_option_signature = None
            # Other empty readings do not prove the menu vanished (for example
            # the top status may simply be unreadable this poll), so a consumed
            # choice stays consumed instead of being clicked twice.
            return False, False

        stable = self._option_stability.observe(options)
        if stable is None:
            record_poll(
                self, "story_options_stabilizing", count=len(options),
                observed=self._option_stability.consecutive,
                required=self._option_stability.required_frames,
            )
            return True, False

        signature = story_option_signature(stable)
        mode = self._option_handling_mode()
        if mode == STORY_OPTION_PAUSE:
            record_poll(self, "story_options_paused", count=len(stable), mode=mode)
            return True, False
        if self._consumed_option_signature is not None:
            # The menu that was just chosen may still be fading, or a subset of
            # its rows may still be visible.  Never choose from it again until a
            # genuinely different menu, a confirmed prompt-only screen, another
            # story action or exploration UI has cleared the consumption.
            if set(signature) <= set(self._consumed_option_signature):
                record_poll(
                    self, "story_options_consumed", count=len(stable), mode=mode,
                )
                return True, False
            self._consumed_option_signature = None
        chosen = choose_story_option(stable, mode)
        if chosen is None:
            record_poll(
                self, "story_options_waiting_for_manual_choice",
                count=len(stable), mode=mode,
            )
            return True, False

        clicked = self._send_option_key(
            chosen.as_target(), stage="story option select",
        )
        if clicked:
            # Consume the whole menu: the next automatic option key needs a
            # changed or newly presented menu, in addition to the input cooldown.
            self._consumed_option_signature = signature
        return True, clicked

    def _click_box(self, box, *, kind, stage, notify=False):
        if not self._is_foreground():  # 匹配期间切到其他窗口则丢弃结果。
            self._reset_option_stability()
            record_poll(self, "focus_lost_after_match", stage=stage, kind=kind,
                        box=describe_box(box))
            return False  # 不计入冷却。
        guard = self._input_guard_check()
        if not guard.ok:
            self._reset_option_stability()
            record_poll(self, guard.code, stage=stage, kind=kind,
                        box=describe_box(box), detail=guard.detail)
            return False
        record_diagnostic(self, "match", stage=stage, kind=kind, box=describe_box(box))
        logger.info(
            f"Story {stage} detected: {box} kind={kind} conf={box.confidence:.2f}"
        )
        # 点击后移开光标，避免悬停高亮改变按钮外观，导致下一幕或确认阶段无法再次匹配。
        # 游戏会在鼠标静止几秒后隐藏指针并忽略点击；每次前台点击前都重新唤醒它。
        original_cursor = self._wake_cursor(box)
        try:
            self.click_box(box, after_sleep=0.1, move_back=True)
        finally:
            if original_cursor is not None:
                self._restore_cursor(original_cursor)
        clicked_at = time.monotonic()
        self._last_click_at = clicked_at
        if kind == "skip":
            self._skip_pending_until = clicked_at + SKIP_CONFIRM_PENDING_SECONDS
            self._skip_pending_polls = SKIP_CONFIRM_PENDING_POLLS
        elif kind == "confirm":
            self._skip_pending_until = 0.0
            self._skip_pending_polls = 0
        if kind in ("skip", "confirm"):
            event = "skip_clicked"
        elif kind == "option":
            event = "option_clicked"
        else:
            event = "advance_clicked"
        record_diagnostic(
            self, event,
            stage=stage,
            kind=kind,
            box=describe_box(box),
            after_sleep=0.1,
            move_back=True,
        )
        self.info_set("Last Match", f"{box.confidence:.2f}")
        if kind == "confirm":
            message = (
                f"Story skip confirmation button detected (confidence {box.confidence:.2f}); "
                "clicked it to confirm skipping the story."
            )
        elif kind == "skip":
            message = (
                f"Story Skip button detected (confidence {box.confidence:.2f}); "
                "clicked it to skip the story."
            )
        elif kind == "next":
            message = (
                f"Story dialogue advance prompt detected (confidence {box.confidence:.2f}); "
                "clicked it to advance the dialogue."
            )
        elif kind == "option":
            message = (
                f"Story dialogue option detected (confidence {box.confidence:.2f}); "
                "clicked the top option to choose it."
            )
        else:
            message = (
                f"Story dialogue subtitle detected (confidence {box.confidence:.2f}); "
                "sent Space to advance the dialogue."
            )
        logger.info(message)
        self.log_info(message, notify=notify)
        if kind != "option":
            # Skip/confirm/advance clicks change the screen; any option streak or
            # consumed menu from before the click is stale now.
            self._forget_story_options()
        return True

    def _wakes_host_cursor(self):
        """Whether a click needs the host's real cursor woken up first.

        Only ok-script's host foreground backends (Pynput/PyDirect) do.  The
        PostMessage backend posts messages, and the ChildSession backend moves
        the cursor inside the child session through the agent; waking the host
        pointer for either would move the user's own mouse without reaching
        the game.
        """
        if self._uses_background_input():
            return False
        interaction = getattr(getattr(self, "executor", None), "interaction", None)
        return not is_child_session_interaction(interaction)

    def _wake_cursor(self, box):
        """Wake an auto-hidden foreground game cursor and return its prior position."""
        if not self._wakes_host_cursor():
            return None
        try:
            import win32api
            import win32con

            original = win32api.GetCursorPos()
            target_x = int(round(box.x + box.width / 2.0))
            target_y = int(round(box.y + box.height / 2.0))
            # 绝对定位让游戏窗口内的指针落到目标附近；再发相对移动事件唤醒自动隐藏状态。
            self.move(target_x, target_y)
            cursor_x, _ = win32api.GetCursorPos()
            delta_x = CURSOR_WAKE_DISTANCE_PX
            if cursor_x + delta_x >= win32api.GetSystemMetrics(0) or cursor_x - delta_x < 0:
                delta_x = -delta_x
            win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, delta_x, 0, 0, 0)
            time.sleep(CURSOR_WAKE_SETTLE_SECONDS)
            win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, -delta_x, 0, 0, 0)
            time.sleep(CURSOR_WAKE_SETTLE_SECONDS)
            record_diagnostic(
                self, "cursor_woken", box=describe_box(box),
                target=[target_x, target_y],
            )
            return original
        except Exception as error:
            record_diagnostic(
                self, "cursor_wake_failed", box=describe_box(box),
                error=f"{type(error).__name__}: {error}",
            )
            return None

    def _restore_cursor(self, position):
        if position is None or not self._wakes_host_cursor():
            return
        try:
            import win32api

            win32api.SetCursorPos(position)
        except Exception as error:
            record_diagnostic(
                self, "cursor_restore_failed", position=list(position),
                error=f"{type(error).__name__}: {error}",
            )

    def _send_advance_space(self, target, *, stage):
        if not self._is_foreground():
            record_poll(self, "focus_lost_after_match", stage=stage, kind=target.kind)
            return False
        box = self._box_from_target(target, (STORY_CANVAS_HEIGHT, STORY_CANVAS_WIDTH))
        record_diagnostic(self, "match", stage=stage, kind=target.kind,
                          box=describe_box(box))
        key = keybindings.key_for("advance_story")
        self.send_key(key, after_sleep=0.1)
        clicked_at = time.monotonic()
        self._last_click_at = clicked_at
        self._skip_pending_until = 0.0
        self._skip_pending_polls = 0
        record_diagnostic(
            self, "advance_clicked",
            stage=stage,
            kind=target.kind,
            key=key,
            after_sleep=0.1,
        )
        self.info_set("Last Match", f"{target.confidence:.2f}")
        if target.kind == "next":
            message = (
                f"Story dialogue advance prompt detected (confidence {target.confidence:.2f}); "
                f"sent {key} to advance the dialogue."
            )
        else:
            message = (
                f"Story dialogue subtitle detected (confidence {target.confidence:.2f}); "
                f"sent {key} to advance the dialogue."
            )
        logger.info(message)
        self.log_info(message)
        self._forget_story_options()
        return True

    def _send_option_key(self, target, *, stage):
        """Choose a stable story option with the interact key, without a cursor."""
        if not self._is_foreground():
            self._reset_option_stability()
            record_poll(self, "focus_lost_after_match", stage=stage, kind=target.kind)
            return False
        guard = self._input_guard_check()
        if not guard.ok:
            self._reset_option_stability()
            record_poll(self, guard.code, stage=stage, kind=target.kind,
                        detail=guard.detail)
            return False
        box = self._box_from_target(target, (STORY_CANVAS_HEIGHT, STORY_CANVAS_WIDTH))
        record_diagnostic(self, "match", stage=stage, kind=target.kind,
                          box=describe_box(box))
        key = keybindings.key_for("interact")
        self.send_key(key, after_sleep=0.1)
        self._last_click_at = time.monotonic()
        self._skip_pending_until = 0.0
        self._skip_pending_polls = 0
        record_diagnostic(
            self, "option_clicked",
            stage=stage,
            kind=target.kind,
            key=key,
            after_sleep=0.1,
        )
        self.info_set("Last Match", f"{target.confidence:.2f}")
        message = (
            f"Story option detected (confidence {target.confidence:.2f}); "
            f"sent {key} to choose it."
        )
        logger.info(message)
        self.log_info(message, notify=True)
        self._forget_story_options()
        return True

    def _click_target(self, target, frame_shape):
        # target 使用标准化剧情画布坐标，点击必须按原始帧尺寸换算回截图坐标。
        box = self._box_from_target(target, frame_shape)
        stage = target.stage or target.kind
        # 推进提示和字幕都走可配置的推进键（默认空格），不移动鼠标；
        # 只有开启“跳过剧情”后的跳过/确认按钮才保留鼠标点击。
        if target.kind in ("next", "space"):
            return self._send_advance_space(target, stage=stage)
        return self._click_box(
            box,
            kind=target.kind,
            stage=stage,
            notify=target.kind in ("skip", "confirm", "option"),
        )

    def run(self):
        # 点击后按钮可能还在淡出或等待响应，冷却期内不重复点击。
        cooldown = float(self.config.get("Click Cooldown (s)", 1.0))
        now = time.monotonic()
        skip_enabled = self.config.get("Skip Story", False) is True
        if not skip_enabled:
            self._skip_pending_until = 0.0
            self._skip_pending_polls = 0
        elif (
            self._skip_pending_until
            and now >= self._skip_pending_until
            and self._skip_pending_polls <= 0
        ):
            self._skip_pending_until = 0.0
        if now - self._last_click_at < cooldown:
            record_poll(
                self, "cooldown",
                remaining=round(cooldown - (now - self._last_click_at), 3),
            )
            return False
        # 只在前台输入：后台游戏等待用户呼出窗口，避免抢焦点或误点。
        if not self._is_foreground():
            self._reset_option_stability()
            record_poll(self, "not_foreground")
            return False
        guard = self._input_guard_check()
        if not guard.ok:
            self._reset_option_stability()
            record_poll(self, guard.code, detail=guard.detail)
            return False

        threshold = float(self.config.get("Match Threshold", 0.8))

        if skip_enabled:
            # 确认弹窗出现时优先点其中的“跳过剧情”，避免继续点击被遮挡的首次跳过按钮。
            confirm_box = self._find_confirm_button(threshold)
            if confirm_box is not None:
                return self._click_box(
                    confirm_box, kind="confirm", stage="confirmation button", notify=True,
                )

            pending = self._skip_pending_polls > 0 or now < self._skip_pending_until
            if pending:
                story_frame = self._normalized_frame()
                if story_frame is None:
                    record_poll(self, "awaiting_skip_confirmation", reason="no_frame")
                    return False
                normalized, frame_shape = story_frame
                self._last_ocr_at = time.monotonic()
                decision = self._ocr_story_decision(
                    normalized, skip_enabled=True, pending=True,
                )
                if decision.target is not None:
                    return self._click_target(decision.target, frame_shape)
                if self._skip_pending_polls > 0:
                    self._skip_pending_polls -= 1
                record_poll(
                    self, "awaiting_skip_confirmation", label=decision.label,
                    remaining=round(max(0.0, self._skip_pending_until - now), 3),
                    polls=self._skip_pending_polls,
                )
                return False

            skip_box = self._find_skip_button(threshold)
            if skip_box is not None:
                return self._click_box(
                    skip_box, kind="skip", stage="button", notify=True,
                )
        else:
            pending = False

        story_frame = self._normalized_frame()
        if story_frame is None:
            self._reset_option_stability()
            return False
        normalized, frame_shape = story_frame

        if not pending and time.monotonic() - self._last_ocr_at < STORY_OCR_MIN_INTERVAL:
            record_poll(
                self, "ocr_throttled", interval=STORY_OCR_MIN_INTERVAL,
                threshold=threshold,
            )
            return False

        gray = story_gray(normalized)
        visual = self._story_vision.scan(gray, skip_enabled=skip_enabled)
        if visual.exploration:
            self._forget_story_options()
            record_poll(self, "exploration_ui", scores=visual.scores)
            return False
        if visual.target is not None:
            return self._click_target(visual.target, frame_shape)

        if not pending:
            self._last_ocr_at = time.monotonic()
        decision = self._ocr_story_decision(
            normalized, skip_enabled=skip_enabled, pending=pending,
        )
        if decision.target is not None:
            return self._click_target(decision.target, frame_shape)
        handled, acted = self._consider_story_options(decision)
        if handled:
            return acted
        record_poll(
            self, "no_action", label=decision.label, threshold=threshold,
            scores=visual.scores,
        )
        return False
