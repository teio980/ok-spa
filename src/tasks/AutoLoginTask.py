import time

from ok import Logger
from src.account_rotation import ROTATION_HALT, ROTATION_IDLE
from src.click_timing import CLICK_AFTER_SLEEP, click_task_relative
from src.diagnostic_log import record_diagnostic
from src.task_diagnostics import describe_box, record_poll
from src.tasks.GameTriggerTask import GameTriggerTask
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard

logger = Logger.get_logger(__name__)

# 由 ok_templates/coco_annotations.json 标注、generate_templates 导出的模板名。
LOGIN_TEMPLATE = "login_title"
# 登录截图里底部「CLICK TO START」提示的中心（1920x1080 的 957,761），相对整幅画面。
LOGIN_CLICK_POINT = (0.5, 0.705)


class AutoLoginTask(ForegroundGuard, GameTriggerTask):
    """Trigger task: click the screen when the game login screen appears."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("login")
        self.name = "Auto Login"
        self.description = (
            "Click the screen automatically when the game login screen is detected after launch."
        )
        # 登录界面是静态画面，1 秒轮询一次即可；不占用 OCR，只做一次模板匹配。
        # 点击冷却默认同样为 1 秒：如果登录画面短暂停留，下一次轮询即可补点。
        self.trigger_interval = 1.0
        self._last_click_at = 0.0
        self._missing_template_warned = False
        # 多账号轮换（默认关闭，configs/accounts.json 里 enabled 才启用）。
        self._rotation = None
        self._rotation_checked = False
        self._rotation_stamp = None
        self._rotation_notified = False
        self.default_config.update({
            "_enabled": True,
            "_cooldown_default_v2": False,
            "Match Threshold": 0.8,
            "Click Cooldown (s)": 1,
        })
        self.config_description.update({
            "Match Threshold": "Minimum template-matching confidence (0-1) required to accept the login screen.",
            "Click Cooldown (s)": "Minimum seconds between two automatic login clicks.",
        })

    def on_create(self):
        super().on_create()
        # 旧版本会把默认的 10 秒写进已有配置；只迁移一次，之后用户仍可手动改回任意合法值。
        if not self.config.get("_cooldown_default_v2"):
            if self.config.get("Click Cooldown (s)") == 10:
                self.config["Click Cooldown (s)"] = 1
            self.config["_cooldown_default_v2"] = True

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
        return None

    def run(self):
        # 点击后登录界面可能还要停留片刻，冷却期内不重复点击。
        cooldown = float(self.config.get("Click Cooldown (s)", 1))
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

        # 轮换进行期间不能用登录标题门控：切换成功后是「大世界」画面，
        # 那里没有登录模板，门控会让 UID 核对永远不可达。停止后也不得继续
        # 发送登录点击，所以只有 IDLE 才走正常登录流程。
        if self._advance_rotation() != ROTATION_IDLE:
            return False

        threshold = float(self.config.get("Match Threshold", 0.8))
        try:
            box = self.find_one(LOGIN_TEMPLATE, threshold=threshold)
        except (KeyError, ValueError) as exc:
            # 模板重新导出或安装包缺少资源时只提示一次；后续帧继续重试，
            # 新模板落盘后 FeatureSet 会按源目录签名自动重新加载。
            if not self._missing_template_warned:
                logger.warning(
                    f"Auto login is waiting for template '{LOGIN_TEMPLATE}': {exc}"
                )
                self._missing_template_warned = True
            record_poll(self, "template_missing", interval=1.0, template=LOGIN_TEMPLATE)
            return False
        self._missing_template_warned = False
        if not box:
            record_poll(self, "no_match", interval=1.0, threshold=threshold)
            return False

        record_diagnostic(self, "match", box=describe_box(box))
        logger.info(f"Login screen detected: {box} conf={box.confidence:.2f}")
        if not self._is_foreground():  # 匹配期间切到其他窗口则丢弃结果。
            record_poll(self, "focus_lost_after_match", box=describe_box(box))
            return False  # 不计入冷却。
        # 用户提供的登录界面截图：悬停后先复查焦点和输入守卫，再点底部
        # 「CLICK TO START」；点击返回值不能证明生效，后续轮询继续识别画面。
        if not click_task_relative(
                self, *LOGIN_CLICK_POINT, recheck=self._confirm_login_click):
            record_poll(self, "guard_blocked_after_hover", box=describe_box(box))
            return False
        clicked_at = time.monotonic()
        self._last_click_at = clicked_at
        record_diagnostic(
            self, "login_clicked",
            box=describe_box(box),
            click_point=LOGIN_CLICK_POINT,
            after_sleep=CLICK_AFTER_SLEEP,
        )
        self.info_set("Last Match", f"{box.confidence:.2f}")
        self.log_info(
            f"Login screen detected (confidence {box.confidence:.2f}); clicked the screen to enter the game.",
            notify=True,
        )
        return True

    def _confirm_login_click(self):
        if not self._is_foreground():
            return False
        check = getattr(self, "_input_guard_check", None)
        if not callable(check):
            return True
        return check()

    def _advance_rotation(self):
        """Advance the optional account rotation; report what the frame may do.

        The rotation is opt-in and off unless ``configs/accounts.json`` says
        otherwise.  Every foreground frame advances it by one step, so a switch
        that spans the list, the dialog and the open world fits the normal
        trigger cadence.  A stop is logged once and then *no* input is sent —
        the run is left to the user instead of clicking blindly.
        """
        self._refresh_rotation()
        rotation = self._rotation
        if rotation is None or rotation.done:
            return ROTATION_IDLE
        if rotation.last_stop:
            if not self._rotation_notified:
                self._rotation_notified = True
                self.log_info(f"多账号轮换已停止：{rotation.last_stop}", notify=True)
            return ROTATION_HALT
        state = rotation.advance(self)
        if state == ROTATION_IDLE and rotation.done:
            decision = getattr(rotation, "decision", None)
            entry = getattr(decision, "entry", None)
            label = getattr(entry, "label", "")
            if not self._rotation_notified:
                self._rotation_notified = True
                self.log_info(f"已切换到账号 {label}，正在进入游戏", notify=True)
        return state

    def _refresh_rotation(self):
        """(Re)load the account book when ``accounts.json`` changed on disk."""
        try:
            from src.accounts import default_book_path

            path = default_book_path()
            stamp = path.stat().st_mtime_ns if path.exists() else 0
        except Exception:  # noqa: BLE001 - an unknown path just keeps the current book
            stamp = None
        if self._rotation_checked and stamp == self._rotation_stamp:
            return
        self._rotation_checked = True
        self._rotation_stamp = stamp
        self._rotation_notified = False
        try:
            from src.account_rotation import LoginRotation

            self._rotation = LoginRotation.from_disk()
        except Exception as error:  # noqa: BLE001 - a broken book must not stop login
            logger.warning(f"account rotation unavailable: {error}")
            self._rotation = None
