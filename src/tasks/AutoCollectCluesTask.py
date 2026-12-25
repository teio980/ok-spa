import math
import time

from ok import Logger
from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, CLICK_HOVER_SECONDS
from src.diagnostic_log import record_diagnostic
from src.frame_geometry import ASPECT_RATIO, ASPECT_TOLERANCE
from src.task_diagnostics import describe_box, record_poll
from src.tasks.GameTriggerTask import GameTriggerTask
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard

logger = Logger.get_logger(__name__)

# 由 ok_templates/0.png（1920x1080）的标注导出到 assets/templates，名称保持与 COCO 分类一致。
# 「线索1」「线索2」「线索3」只是同一类线索图标的三个外观样本，并不是三种不同的线索；
# 每次画面上可以出现任意数量，命中的外观样本由 deduplicate_clue_boxes 合并。
CLUE_INTERFACE_TEMPLATE = "线索收集界面"
# 16:9 下界面标题固定在右上角（1920x1080 实测位于 x=1443..1645、y=144..202），
# 只在该区域附近查找，避免在普通探索画面每轮都全帧匹配而阻塞其他触发任务。
# 16:9 未命中时不能回退到全帧：普通画面本来就没有标题，回退会重新引入整轮延迟；
# 仍在寻找线索的暗屏由下方右下角的「寻找线索操作提示」兜底。
CLUE_INTERFACE_SEARCH_X = 0.68
CLUE_INTERFACE_SEARCH_Y = 0.07
CLUE_INTERFACE_SEARCH_TO_X = 0.94
CLUE_INTERFACE_SEARCH_TO_Y = 0.25
CLUE_TEMPLATES = ("线索1", "线索2", "线索3")
# 线索的光芒会随动画变化，但中心白色靶心较稳定；补充它以便识别新的光线外观。
CLUE_CORE_TEMPLATE = "线索核心"
CLUE_SEARCH_TEMPLATES = (*CLUE_TEMPLATES, CLUE_CORE_TEMPLATE)
# 实机画面都会先命中稳定的核心靶心，此时无需再扫描三个旧外观模板；
# 三个旧模板仅在核心未命中时兜底，兼容旧截图里靶心不明显的外观。
CLUE_PRIORITY_TEMPLATES = (CLUE_CORE_TEMPLATE, *CLUE_TEMPLATES)
# 最后一个线索消失后，画面会切换为「线索已集齐」并出现右下角的「结束观察」按钮。
END_OBSERVATION_TEMPLATE = "结束观察"
# 「线索已集齐」也可能同时显示「继续观察」和「结束观察」两个按钮，右侧按钮较窄、位置偏右。
END_OBSERVATION_TWO_BUTTON_TEMPLATE = "结束观察双按钮"
END_OBSERVATION_TEMPLATES = (END_OBSERVATION_TEMPLATE, END_OBSERVATION_TWO_BUTTON_TEMPLATE)
# 月卡等界面的金色「续订」按钮与结束观察按钮外形相近，只匹配整按钮轮廓会在月卡界面误触发。
# 整按钮命中后再在按钮区域内匹配一次「结束观察」文字，确认确实是要点的按钮。
END_OBSERVATION_TEXT_TEMPLATE = "结束观察文字"
# 即使把 Match Threshold 调得很低，文字确认也不能低于该值，否则月卡界面的误命中仍可能通过。
END_OBSERVATION_TEXT_MIN_THRESHOLD = 0.6
# 只在右下角查找结束按钮：避免其它界面上的同名文字或相似按钮误触发。
END_OBSERVATION_SEARCH_X = 0.70
END_OBSERVATION_SEARCH_Y = 0.80
# 点击后若界面尚未关闭，至少等待这么久再重试，避免连点。
END_OBSERVATION_REARM_SECONDS = 5.0

# 寻找线索时右下角会显示缩放/移动镜头提示；即使界面标题没识别到，也据此确认仍在寻找线索。
SEARCH_PROMPT_TEMPLATE = "寻找线索操作提示"
SEARCH_PROMPT_SEARCH_X = 0.70
SEARCH_PROMPT_SEARCH_Y = 0.80
# 当前没有可点击线索时，短按移动镜头键并等画面稳定后再检查，避免镜头刚转动就截到旧画面。
SEARCH_MOVE_KEY = "s"
SEARCH_MOVE_HOLD_SECONDS = 0.8
SEARCH_MOVE_SETTLE_SECONDS = 0.2

# 同一线索会被多个外观模板命中；归一化中心相距很近或检测框高度重叠时视为同一个线索。
SAME_CLUE_CENTER_DISTANCE = 0.025
SAME_CLUE_IOU = 0.3
# 点击后图标可能还会停留一会儿：期间先跳过它去点其它线索；若它一直没消失，超时后允许重试。
SAME_CLUE_REARM_SECONDS = 5.0
# 扫描整帧期间图标可能随动画继续漂移；点击前必须在新鲜帧中重新找到同一个图标。
# 只有新位置离扫描时的位置足够近才视为同一线索，避免把旧坐标或别处的图标当成它点击。
CLUE_RELOCATE_MAX_DISTANCE = 0.12
# 点击决策只用刚抓到的帧；WGC 正常十几毫秒返回，超时则不点击并在下轮重试。
CLUE_DECISION_FRAME_TIMEOUT_SECONDS = 0.8


def _is_16x9_frame(frame):
    shape = getattr(frame, "shape", None)
    if shape is None or len(shape) < 2:
        return False
    height, width = shape[:2]
    return (
        height > 0
        and width > 0
        and abs(width / height - ASPECT_RATIO) <= ASPECT_TOLERANCE
    )


def _center(box):
    return box.x + box.width / 2, box.y + box.height / 2


def _intersection_over_union(first, second):
    left = max(first.x, second.x)
    top = max(first.y, second.y)
    right = min(first.x + first.width, second.x + second.width)
    bottom = min(first.y + first.height, second.y + second.height)
    if right <= left or bottom <= top:
        return 0.0
    intersection = (right - left) * (bottom - top)
    union = first.width * first.height + second.width * second.height - intersection
    return intersection / union if union > 0 else 0.0


def is_same_clue(first, second, frame_width, frame_height):
    """判断两个检测框是否指向画面上的同一个线索图标。"""
    if _intersection_over_union(first, second) >= SAME_CLUE_IOU:
        return True
    first_x, first_y = _center(first)
    second_x, second_y = _center(second)
    distance = math.hypot(
        (first_x - second_x) / frame_width,
        (first_y - second_y) / frame_height,
    )
    return distance <= SAME_CLUE_CENTER_DISTANCE


def deduplicate_clue_boxes(candidates, frame_width, frame_height):
    """合并多个模板对同一线索的重复命中，并返回按置信度排序的独立线索。"""
    ordered = sorted(
        candidates,
        key=lambda box: (-float(box.confidence), box.y, box.x),
    )
    unique = []
    for candidate in ordered:
        if any(is_same_clue(candidate, kept, frame_width, frame_height) for kept in unique):
            continue
        unique.append(candidate)
    return unique


class AutoCollectCluesTask(ForegroundGuard, GameTriggerTask):
    """Trigger task: collect every clue visible on the clue-collection screen."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("clues")
        self.name = "Auto Collect Clues"
        self.description = (
            "Automatically click visible clue markers while the clue-collection screen is detected and the "
            "game window is foreground; when no clues are visible, hold S to move the camera and keep "
            "searching, then click End Observation once clues are exhausted."
        )
        # 线索图标可能短暂停留，半秒检查一次；点击后进入冷却，避免连点。
        self.trigger_interval = 0.5
        self._last_click_at = 0.0
        # 连续线索之间的额外节拍；None 表示本次运行尚未点过线索。
        # 单独记录而不复用 _last_click_at，长间隔只约束线索到线索，不拖延最后的结束观察。
        self._last_clue_click_at = None
        # None 表示本次运行尚未点过结束观察；点击后按重新允许重试的时间判断是否再次点击。
        self._last_end_click_at = None
        # 近期点击过的线索中心（按画面宽高归一化）及点击时间；不限制画面上可见线索的总数。
        self._recent_clicks = []
        self.default_config.update({
            "_enabled": True,
            "Match Threshold": 0.8,
            "Click Cooldown (s)": 1.0,
            "Clue Click Interval (s)": 1.0,
        })
        self.config_description.update({
            "Match Threshold": (
                "Minimum template-matching confidence (0-1) required to accept the clue-collection screen "
                "or the bottom-right search prompt, clue markers, and the End Observation button."
            ),
            "Click Cooldown (s)": "Minimum seconds between two automatic clue or End Observation clicks.",
            "Clue Click Interval (s)": (
                "Minimum seconds after one automatic clue click before clicking another clue. "
                "Does not delay the End Observation click, which only uses Click Cooldown."
            ),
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
        if key == "Clue Click Interval (s)":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return "Clue Click Interval must be a number between 0 and 60 seconds."
            if not 0 <= value <= 60:
                return "Clue Click Interval must be between 0 and 60 seconds."
            return None
        return None

    def _find_all_clues(self, frame, threshold, *, exclude_recent=False):
        """在整帧内找出全部线索实例，并合并多个模板对同一图标的重复命中。

        先查核心靶心模板：命中后直接返回，不再扫描另外三个旧外观模板。
        只有核心完全没有命中时才回退到旧模板，避免丢失旧截图里的外观。
        exclude_recent 用于点击前重定位：刚点过的残留图标不参与候选，
        若核心只命中这些残留，也继续用旧模板寻找真正还可点击的线索。
        """
        frame_height, frame_width = frame.shape[:2]
        collected = []
        for template in CLUE_PRIORITY_TEMPLATES:
            # 每个模板都搜完整画面且不限制命中数量：线索可能在任意位置，数量也可能多于三个。
            candidates = self.find_feature(
                template,
                threshold=threshold,
                frame=frame,
                x=0,
                y=0,
                to_x=1,
                to_y=1,
                limit=0,
            )
            if not candidates:
                continue
            unique = deduplicate_clue_boxes(candidates, frame_width, frame_height)
            if exclude_recent:
                unique = [
                    box
                    for box in unique
                    if not self._was_recently_clicked(box, frame_width, frame_height)
                ]
                if unique:
                    return unique
                continue
            collected.extend(unique)
            # 首个有命中的模板如果仍有可点击外观，就无需扫描后续旧模板。
            # 若命中的全是刚点过、仍在淡出的图标，则继续找其它外观，避免漏掉同时存在的旧外观线索。
            if any(
                not self._was_recently_clicked(box, frame_width, frame_height)
                for box in collected
            ):
                return deduplicate_clue_boxes(collected, frame_width, frame_height)
        if collected:
            return deduplicate_clue_boxes(collected, frame_width, frame_height)
        return []

    def _capture_decision_frame(self):
        """取一张刚抓到的画面用于本次点击决策，返回 None 表示本轮不操作。"""
        executor = getattr(self, "executor", None)
        next_frame = getattr(executor, "next_frame", None)
        if not callable(next_frame):
            return getattr(executor, "frame", None)
        try:
            return next_frame(time_out=CLUE_DECISION_FRAME_TIMEOUT_SECONDS)
        except Exception as exc:
            record_poll(
                self, "frame_capture_error", interval=0.5,
                error=f"{type(exc).__name__}: {exc}",
            )
            return None

    def _find_nearby_clue(self, candidates, original, frame_width, frame_height):
        """在新帧候选中选出离原识别框最近且在允许漂移范围内的线索。"""
        original_x, original_y = _center(original)
        best = None
        best_distance = None
        for candidate in candidates:
            candidate_x, candidate_y = _center(candidate)
            distance = math.hypot(
                (candidate_x - original_x) / frame_width,
                (candidate_y - original_y) / frame_height,
            )
            if distance > CLUE_RELOCATE_MAX_DISTANCE:
                continue
            if best is None or distance < best_distance or (
                distance == best_distance and float(candidate.confidence) > float(best.confidence)
            ):
                best = candidate
                best_distance = distance
        return best

    def _relocate_before_click(self, original, threshold):
        """用新鲜帧重新定位即将点击的线索，返回 (frame, box)；未找到时 box 为 None。"""
        fresh = self._capture_decision_frame()
        if fresh is None:
            record_poll(
                self, "no_fresh_frame_before_click", interval=0.5,
                box=describe_box(original),
            )
            return None, None
        fresh_height, fresh_width = fresh.shape[:2]
        candidates = self._find_all_clues(fresh, threshold, exclude_recent=True)
        relocated = self._find_nearby_clue(candidates, original, fresh_width, fresh_height) if candidates else None
        if relocated is None:
            record_poll(
                self, "clue_lost_before_click", interval=0.5,
                box=describe_box(original), candidates=len(candidates),
            )
            return fresh, None
        record_diagnostic(
            self, "clue_relocated",
            scanned=describe_box(original), clicked=describe_box(relocated),
            fresh_frame=True,
        )
        return fresh, relocated

    def _hover_before_click(self, box, focus_reason):
        """先把光标移到实时定位框并悬停，再复检前台与用户输入守卫；通过才允许按下。"""
        if not self._is_foreground():
            record_poll(self, focus_reason, interval=0.5, box=describe_box(box))
            return False
        center_x, center_y = _center(box)
        self.move(int(round(center_x)), int(round(center_y)))
        self.sleep(CLICK_HOVER_SECONDS)
        decision = self._input_guard_check()
        if not decision.ok:
            record_poll(
                self, "input_guard_denied", interval=0.5,
                code=getattr(decision, "code", "unknown"),
                detail=getattr(decision, "detail", ""),
                box=describe_box(box),
            )
            return False
        return True

    def _press_ui_box(self, box):
        """在已完成悬停与守卫复检后，以标准按压力度和稳定等待点击目标框中心。"""
        # 光标已由 _hover_before_click 精确定位，这里不再移动，只按住并等待界面响应。
        return self.click_box(
            box,
            move=False,
            down_time=CLICK_HOLD_SECONDS,
            after_sleep=CLICK_AFTER_SLEEP,
        )

    def _was_recently_clicked(self, box, frame_width, frame_height):
        center_x, center_y = _center(box)
        center_x /= frame_width
        center_y /= frame_height
        for clicked_x, clicked_y, _ in self._recent_clicks:
            if math.hypot(center_x - clicked_x, center_y - clicked_y) <= SAME_CLUE_CENTER_DISTANCE:
                return True
        return False

    def run(self):
        # 点击后线索可能还在淡出或等待响应，冷却期内不重复点击。
        cooldown = float(self.config.get("Click Cooldown (s)", 1.0))
        clue_interval = float(self.config.get("Clue Click Interval (s)", 1.0))
        now = time.monotonic()
        if now - self._last_click_at < cooldown:
            record_poll(
                self, "cooldown",
                remaining=round(cooldown - (now - self._last_click_at), 3),
            )
            return False
        # 只在前台输入：后台游戏等待用户呼出窗口，避免抢焦点或误点。
        if not self._is_foreground():
            record_poll(self, "not_foreground")
            return False

        # 触发的轮询帧可能在进入 run 前已缓存；整帧匹配较慢，直接用刚抓到的画面开始决策。
        frame = self._capture_decision_frame()
        if frame is None:
            record_poll(self, "no_frame")
            return False

        threshold = float(self.config.get("Match Threshold", 0.8))
        # 16:9 的界面标题只存在于右上角，定点查找以避免普通探索画面每轮全帧匹配。
        # 旧 16:10 等非 16:9 画面保留整帧查找兼容；标题没识别到时用右下角的寻找线索操作提示兜底。
        if _is_16x9_frame(frame):
            search_x, search_y = CLUE_INTERFACE_SEARCH_X, CLUE_INTERFACE_SEARCH_Y
            search_to_x, search_to_y = CLUE_INTERFACE_SEARCH_TO_X, CLUE_INTERFACE_SEARCH_TO_Y
        else:
            search_x, search_y, search_to_x, search_to_y = 0, 0, 1, 1
        interface_box = self.find_one(
            CLUE_INTERFACE_TEMPLATE,
            threshold=threshold,
            frame=frame,
            x=search_x,
            y=search_y,
            to_x=search_to_x,
            to_y=search_to_y,
        )
        search_prompt_box = None
        if not interface_box:
            search_prompt_box = self.find_one(
                SEARCH_PROMPT_TEMPLATE,
                threshold=threshold,
                frame=frame,
                x=SEARCH_PROMPT_SEARCH_X,
                y=SEARCH_PROMPT_SEARCH_Y,
                to_x=1,
                to_y=1,
            )
        searching_interface = interface_box or search_prompt_box
        if not searching_interface:
            # 已离开线索收集界面，清空记忆；下次进入时同一个位置的新线索仍可点击。
            self._recent_clicks.clear()
        else:
            frame_height, frame_width = frame.shape[:2]
            # 先清理超过重新允许点击时限的旧记录，再据此决定核心命中后是否需要旧模板兜底。
            recent_now = time.monotonic()
            self._recent_clicks = [
                clicked
                for clicked in self._recent_clicks
                if recent_now - clicked[2] < SAME_CLUE_REARM_SECONDS
            ]
            boxes = self._find_all_clues(frame, threshold)
            if boxes:
                now = time.monotonic()
                # 即使上一次点击的图标还在淡出，也先跳过它，点击其它尚未处理的线索。
                available = [
                    box
                    for box in boxes
                    if not self._was_recently_clicked(box, frame_width, frame_height)
                ]
                if not available:
                    record_poll(
                        self, "all_recent", interval=0.5,
                        visible=len(boxes), recently_clicked=len(self._recent_clicks),
                    )
                    return False

                # 多个线索逐个点击时按设置拉开节奏；即使触发轮询已结束冷却也先等待。
                # 这里仅限制“线索→线索”，界面无可用线索时仍可立即按全局冷却点结束观察。
                if self._last_clue_click_at is not None:
                    elapsed = now - self._last_clue_click_at
                    if elapsed < clue_interval:
                        record_poll(
                            self, "clue_interval", interval=0.5,
                            remaining=round(clue_interval - elapsed, 3),
                            visible=len(boxes), available=len(available),
                        )
                        return False

                box = available[0]
                record_diagnostic(
                    self, "match",
                    visible=len(boxes), available=len(available),
                    interface_box=describe_box(searching_interface), box=describe_box(box),
                )
                interface_confidence = float(searching_interface.confidence)
                logger.info(
                    f"{len(boxes)} unique clue(s) visible on clue-collection screen "
                    f"(interface conf={interface_confidence:.2f}): next={box} conf={box.confidence:.2f}"
                )
                if not self._is_foreground():  # 匹配期间切到其他窗口则丢弃结果。
                    record_poll(
                        self, "focus_lost_after_match",
                        box=describe_box(box), visible=len(boxes),
                    )
                    return False  # 不计入冷却，也不记录本次点击。
                # 扫描期间图标会随动画漂移：旧框只用来定位目标，真正点击前必须用新鲜帧重定位。
                fresh_frame, box = self._relocate_before_click(box, threshold)
                if box is None:
                    return False  # 目标已消失或无新鲜画面，不点击旧坐标，也不计入冷却。
                if fresh_frame is not None:
                    frame_height, frame_width = fresh_frame.shape[:2]
                if not self._hover_before_click(box, "focus_lost_before_clue_click"):
                    return False
                self._press_ui_box(box)
                clicked_at = time.monotonic()
                self._last_click_at = clicked_at
                self._last_clue_click_at = clicked_at
                center_x, center_y = _center(box)
                self._recent_clicks.append(
                    (center_x / frame_width, center_y / frame_height, clicked_at)
                )
                record_diagnostic(
                    self, "clue_clicked",
                    box=describe_box(box),
                    visible=len(boxes),
                    after_sleep=CLICK_AFTER_SLEEP,
                    hover_seconds=CLICK_HOVER_SECONDS,
                    hold_seconds=CLICK_HOLD_SECONDS,
                )
                self.info_set("Last Match", f"{box.confidence:.2f}")
                self.log_info(
                    f"Clue at ({int(center_x)}, {int(center_y)}) detected "
                    f"(confidence {box.confidence:.2f}); clicked it to collect the clue.",
                    notify=True,
                )
                return True

            # 界面还在但没有可见线索（或都已收集完），忘掉上一批已消失的图标，
            # 然后检查是否已出现「结束观察」按钮。
            self._recent_clicks.clear()

        now = time.monotonic()
        if (
            self._last_end_click_at is not None
            and now - self._last_end_click_at < END_OBSERVATION_REARM_SECONDS
        ):
            record_poll(
                self, "end_observation_recent", interval=0.5,
                remaining=round(END_OBSERVATION_REARM_SECONDS - (now - self._last_end_click_at), 3),
            )
            return False

        # 结束时界面标题会从「点击收集线索」变为「线索已集齐」，线索收集界面标记可能同时消失；
        # 因此结束观察不依赖该标记，但仍要求画面上没有可见线索，且只在右下角搜索。
        end_box = None
        end_text_box = None
        end_text_threshold = max(threshold, END_OBSERVATION_TEXT_MIN_THRESHOLD)
        for template in END_OBSERVATION_TEMPLATES:
            candidate = self.find_one(
                template,
                threshold=threshold,
                frame=frame,
                x=END_OBSERVATION_SEARCH_X,
                y=END_OBSERVATION_SEARCH_Y,
                to_x=1,
                to_y=1,
            )
            if not candidate:
                continue
            # 整按钮外观可能被「续订」等金色按钮命中；只接受按钮内确实有「结束观察」文字的命中。
            text_box = self.find_one(
                END_OBSERVATION_TEXT_TEMPLATE,
                threshold=end_text_threshold,
                frame=frame,
                box=candidate,
            )
            if not text_box:
                record_poll(
                    self, "end_observation_text_miss", interval=1.0,
                    threshold=end_text_threshold, box=describe_box(candidate),
                )
                continue
            end_box = candidate
            end_text_box = text_box
            break
        if not end_box:
            if searching_interface:
                # 标题或右下提示确认还在寻找线索，但没有可见线索，也未出现结束按钮：按住 S 转动镜头继续找。
                if not self._is_foreground():
                    record_poll(self, "focus_lost_before_search_move")
                    return False
                self.send_key(
                    SEARCH_MOVE_KEY,
                    down_time=SEARCH_MOVE_HOLD_SECONDS,
                    after_sleep=SEARCH_MOVE_SETTLE_SECONDS,
                )
                record_diagnostic(
                    self, "search_move",
                    key=SEARCH_MOVE_KEY,
                    hold_seconds=SEARCH_MOVE_HOLD_SECONDS,
                    settle_seconds=SEARCH_MOVE_SETTLE_SECONDS,
                    interface_source="title" if interface_box else "prompt",
                )
                logger.info(
                    f"No visible clues on the active clue search screen; held '{SEARCH_MOVE_KEY}' for "
                    f"{SEARCH_MOVE_HOLD_SECONDS:.1f}s to move the camera and will scan again."
                )
                return True
            record_poll(self, "interface_miss", interval=1.0, threshold=threshold)
            return False

        record_diagnostic(
            self, "end_observation_ready",
            interface_box=describe_box(interface_box) if interface_box else None,
            box=describe_box(end_box),
            text_box=describe_box(end_text_box),
        )
        logger.info(
            f"Clue collection finished; End Observation button detected "
            f"(confidence {end_box.confidence:.2f}, text confidence {end_text_box.confidence:.2f})."
        )
        if not self._is_foreground():  # 匹配期间切到其他窗口则丢弃结果。
            record_poll(
                self, "focus_lost_after_end_match", box=describe_box(end_box),
            )
            return False
        if not self._hover_before_click(end_box, "focus_lost_before_end_click"):
            return False
        self._press_ui_box(end_box)
        clicked_at = time.monotonic()
        self._last_click_at = clicked_at
        self._last_end_click_at = clicked_at
        self._recent_clicks.clear()
        record_diagnostic(
            self, "end_observation_clicked",
            box=describe_box(end_box), after_sleep=CLICK_AFTER_SLEEP,
            hover_seconds=CLICK_HOVER_SECONDS,
            hold_seconds=CLICK_HOLD_SECONDS,
        )
        self.info_set("Last Match", f"{end_box.confidence:.2f}")
        self.log_info(
            f"End Observation button at ({int(_center(end_box)[0])}, {int(_center(end_box)[1])}) "
            f"detected (confidence {end_box.confidence:.2f}); clicked it to finish collecting clues.",
            notify=True,
        )
        return True
