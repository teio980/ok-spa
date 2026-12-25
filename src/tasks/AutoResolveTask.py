import time

from ok import Logger
from src.battle_vision import (
    DEFAULT_PROMPT_REGION,
    find_resolve_prompt,
    prompt_region_from_config,
)
from src.combat_input import RESOLVE_KEY, combat_input
from src.diagnostic_log import record_diagnostic
from src.task_diagnostics import describe_box, record_poll
from src.tasks.GameTriggerTask import GameTriggerTask
from src.tasks.fresh_frame import FreshFrameMixin
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard

logger = Logger.get_logger(__name__)


class AutoResolveTask(FreshFrameMixin, ForegroundGuard, GameTriggerTask):
    """Trigger task: press Space when the central 化解/prompt icon is visible."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("resolve")
        self.name = "Auto Resolve"
        self.description = (
            "Press Space automatically when the 化解 prompt icon appears. "
            "The prompt is recognised by its icon inside the central region, not by OCR, "
            "and the held light attack is chained back after the key press. No cursor "
            "movement or mouse click is needed."
        )
        self.trigger_branch = "Combat Assist"
        # Prompts can be visible only briefly: poll at 25 Hz; the old 0.12 s
        # interval added up to ~120 ms of avoidable detection lag.
        self.trigger_interval = 0.04
        self._last_click_at = 0.0
        self.default_config.update({
            "_enabled": True,
            "Left": DEFAULT_PROMPT_REGION[0],
            "Top": DEFAULT_PROMPT_REGION[1],
            "Right": DEFAULT_PROMPT_REGION[2],
            "Bottom": DEFAULT_PROMPT_REGION[3],
            "Match Threshold": 0.60,
            "Click Cooldown (s)": 0.8,
        })
        self.config_description.update({
            "Left": "Relative X (0-1) of the prompt search region's top-left corner.",
            "Top": "Relative Y (0-1) of the prompt search region's top-left corner.",
            "Right": "Relative X (0-1) of the prompt search region's bottom-right corner.",
            "Bottom": "Relative Y (0-1) of the prompt search region's bottom-right corner.",
            "Match Threshold": "Minimum icon match score (0.3-0.99; default 0.60).",
            "Click Cooldown (s)": "Minimum seconds between two automatic Space presses that answer a prompt.",
        })

    def validate_config(self, key, value):
        if key in ("Left", "Top", "Right", "Bottom"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return f"{key} must be a number between 0 and 1."
            if not 0 <= value <= 1:
                return f"{key} must be between 0 and 1."
            # 配置初始化已有用户配置时会先调用校验，此时 self.config 可能还没赋值
            current = self.config if getattr(self, "config", None) is not None else self.default_config
            if key in ("Left", "Right"):
                left = value if key == "Left" else current.get("Left", DEFAULT_PROMPT_REGION[0])
                right = value if key == "Right" else current.get("Right", DEFAULT_PROMPT_REGION[2])
                if left >= right:
                    return "Left must be smaller than Right."
            if key in ("Top", "Bottom"):
                top = value if key == "Top" else current.get("Top", DEFAULT_PROMPT_REGION[1])
                bottom = value if key == "Bottom" else current.get("Bottom", DEFAULT_PROMPT_REGION[3])
                if top >= bottom:
                    return "Top must be smaller than Bottom."
            return None
        if key == "Match Threshold":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return "Match Threshold must be a number between 0.3 and 0.99."
            if not 0.3 <= value <= 0.99:
                return "Match Threshold must be between 0.3 and 0.99."
            return None
        if key == "Click Cooldown (s)":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return "Click Cooldown must be a number between 0 and 10 seconds."
            if not 0 <= value <= 10:
                return "Click Cooldown must be between 0 and 10 seconds."
            return None
        return None

    def run(self):
        if not combat_input.can_drive(self):
            # The one-shot training flow answers this prompt itself.
            return False
        # Avoid repeated Space presses while the prompt is still fading out after a successful response.
        cooldown = float(self.config.get("Click Cooldown (s)", 0.8))
        now = time.monotonic()
        if now - self._last_click_at < cooldown:
            record_poll(
                self, "cooldown",
                remaining=round(cooldown - (now - self._last_click_at), 3),
            )
            return False
        # Foreground-only input: skip when the game is not the active window.
        if not self._is_foreground():
            record_poll(self, "not_foreground")
            return False

        frame = getattr(self, "frame", None)
        if frame is None:
            record_poll(self, "no_frame")
            return False
        region = prompt_region_from_config(self.config)
        threshold = float(self.config.get("Match Threshold", 0.60))
        match = find_resolve_prompt(frame, threshold=threshold, region=region)
        if match is None:
            record_poll(
                self, "no_prompt", interval=1.0,
                threshold=threshold, region=region,
            )
            return False

        record_diagnostic(
            self, "match", prompt="resolve",
            threshold=threshold, region=region, box=describe_box(match),
        )
        logger.info(
            f"Resolve prompt icon detected: conf={match.confidence:.2f} "
            f"at ({match.x}, {match.y}) size={match.width}x{match.height}"
        )
        if not self._is_foreground():  # 检测期间切到其他窗口则丢弃结果，也不计入冷却。
            record_poll(
                self, "focus_lost_after_match", prompt="resolve",
                box=describe_box(match),
            )
            return False
        with combat_input.prompt_response():
            # Space resolves without moving the cursor away from Auto Battle's
            # held attack; keep the press short and release it deterministically.
            self.send_key(RESOLVE_KEY, down_time=0.045, after_sleep=0.05)
            self._last_click_at = time.monotonic()
            self.info_set("Last Prompt", "化解")
            self.log_info("Resolve prompt icon detected; pressed Space to counter.", notify=True)
        record_diagnostic(
            self, "acted", prompt="resolve", action="send_key", key=RESOLVE_KEY,
            box=describe_box(match), down_time=0.045, after_sleep=0.05,
        )
        return True
