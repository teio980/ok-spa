import threading
import time

from ok import Logger, communicate
from ok.task.task import VALID_NAMED_KEYS
from ok.util.config import read_json_file
from src.battle_vision import (
    DEFAULT_PROMPT_REGION,
    find_combat_hud,
    find_dodge_prompt,
    find_locked_marker,
    find_resolve_prompt,
    prompt_region_from_config,
)
from src.combat_input import (
    RESOLVE_KEY,
    clear_interrupt_presses,
    combat_input,
    drain_interrupt_presses,
    host_left_button_down,
    mouse_hold_state,
    refresh_mouse_hold,
    send_lock_click,
    supports_mouse_hold_state,
    supports_stationary_click,
)
from src.diagnostic_log import record_diagnostic
from src.held_inputs import register_pause_listener
from src.runtime_clock import active_monotonic
from src.task_diagnostics import describe_box, record_poll
from src.tasks.GameTriggerTask import GameTriggerTask
from src.tasks.fresh_frame import FreshFrameMixin
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.task_control import task_stopped

logger = Logger.get_logger(__name__)

# Combat effects can hide the HUD for a few frames.  Keep an existing hold over
# that gap, but require a fresh HUD observation before ever starting a hold.
_HUD_LOSS_GRACE_SECONDS = 0.35
_DEFAULT_LOCK_THRESHOLD = 0.72
_DEFAULT_HUD_THRESHOLD = 0.55
# A middle-click is issued once per combat session, not once per screenshot.
# Preserve that session over a longer phase gap so returning combat does not
# toggle the game's lock off again.  Five seconds without a HUD starts fresh.
_LOCK_SESSION_GAP_SECONDS = 5.0
# Prompts can be visible only briefly.  The former prompt trigger tasks polled
# at 25 Hz; the merged task keeps that cadence for the attack decision too.
_PROMPT_TRIGGER_INTERVAL_SECONDS = 0.04
_DEFAULT_PROMPT_THRESHOLD = 0.60
_DEFAULT_PROMPT_COOLDOWN_SECONDS = 0.8
_DEFAULT_DODGE_KEY_HOLD_SECONDS = 0.05
_PROMPT_PREFIXES = ("Resolve ", "Dodge ")
_PROMPT_EDGES = ("Left", "Top", "Right", "Bottom")
# The retired standalone prompt tasks and the prefixed settings replacing them.
_LEGACY_PROMPT_CONFIGS = (
    ("AutoResolveTask", (
        ("Left", "Resolve Left"),
        ("Top", "Resolve Top"),
        ("Right", "Resolve Right"),
        ("Bottom", "Resolve Bottom"),
        ("Match Threshold", "Resolve Match Threshold"),
        ("Click Cooldown (s)", "Resolve Cooldown (s)"),
    )),
    ("AutoDodgeTask", (
        ("Dodge Key", "Dodge Key"),
        ("Key Hold (s)", "Dodge Key Hold (s)"),
        ("Left", "Dodge Left"),
        ("Top", "Dodge Top"),
        ("Right", "Dodge Right"),
        ("Bottom", "Dodge Bottom"),
        ("Match Threshold", "Dodge Match Threshold"),
        ("Press Cooldown (s)", "Dodge Cooldown (s)"),
    )),
)


class AutoBattleTask(FreshFrameMixin, ForegroundGuard, GameTriggerTask):
    """Trigger task: lock, hold left click and answer prompts during simplified combat.

    The fixed simplified-combat HUD gates every new attack.  On a new combat
    session the task sends the configured lock-button click once (unless Auto
    Lock is off or a locked reticle is already visible), then holds left for
    combos.  An existing hold survives a short HUD gap caused by effects, while
    an independent deadline releases it if the next screenshot is late or
    combat has ended.  The same 25 Hz poll answers the 化解 (Space) and 闪避
    (Dodge Key) prompt icons when Auto Resolve / Auto Dodge are on: the hold is
    suspended around the key press and chained back from a fresh frame after
    the action ends.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("battle")
        self.name = "Auto Battle"
        self.description = (
            "For in-game simplified combat with offensive assistance enabled: when the combat "
            "HUD appears, press the lock button once (middle by default), then hold the left "
            "button for combos. An already locked target is left alone. Keep the hold through "
            "brief HUD gaps in combat effects, and release it when combat cannot be confirmed. "
            "While the task is enabled, it answers the 化解 prompt with Space and the 闪避 "
            "prompt with the dodge key, chaining the held attack back afterwards."
        )
        self.trigger_interval = _PROMPT_TRIGGER_INTERVAL_SECONDS
        self._state_lock = threading.RLock()
        self._holding_attack = False
        self._last_hud_at = 0.0
        # Monotonic timestamps of the last automatic prompt response: resolve
        # (Space) and dodge (Dodge Key).  Each prompt has its own cooldown.
        self._last_click_at = 0.0
        self._last_press_at = 0.0
        self._lock_session_active = False
        self._grace_timer = None
        self._grace_generation = 0
        self._last_diagnostic_state = None
        self._pause_listener_unregister = None
        self.default_config.update({
            "_enabled": True,
            "Auto Lock": True,
            "Lock Button": "middle",
            "Lock Threshold": _DEFAULT_LOCK_THRESHOLD,
            "Combat HUD Threshold": _DEFAULT_HUD_THRESHOLD,
            "HUD Loss Grace (s)": _HUD_LOSS_GRACE_SECONDS,
            "Lock Session Gap (s)": _LOCK_SESSION_GAP_SECONDS,
            "Auto Resolve": True,
            "Resolve Left": DEFAULT_PROMPT_REGION[0],
            "Resolve Top": DEFAULT_PROMPT_REGION[1],
            "Resolve Right": DEFAULT_PROMPT_REGION[2],
            "Resolve Bottom": DEFAULT_PROMPT_REGION[3],
            "Resolve Match Threshold": _DEFAULT_PROMPT_THRESHOLD,
            "Resolve Cooldown (s)": _DEFAULT_PROMPT_COOLDOWN_SECONDS,
            "Auto Dodge": True,
            "Dodge Key": "shift",
            "Dodge Key Hold (s)": _DEFAULT_DODGE_KEY_HOLD_SECONDS,
            "Dodge Left": DEFAULT_PROMPT_REGION[0],
            "Dodge Top": DEFAULT_PROMPT_REGION[1],
            "Dodge Right": DEFAULT_PROMPT_REGION[2],
            "Dodge Bottom": DEFAULT_PROMPT_REGION[3],
            "Dodge Match Threshold": _DEFAULT_PROMPT_THRESHOLD,
            "Dodge Cooldown (s)": _DEFAULT_PROMPT_COOLDOWN_SECONDS,
        })
        self.config_description.update({
            "Auto Lock": "Automatically click Lock Button when combat starts. Off: hold left "
                         "only after you lock a target manually.",
            "Lock Button": "Mouse button used once to try to lock a target at the start of a fight.",
            "Lock Threshold": "Reticle match score needed to skip the automatic lock click "
                              "(0.30-0.99; default 0.72).",
            "Combat HUD Threshold": "Combat HUD match score required to start or keep attacking "
                                    "(0.30-0.99; default 0.55).",
            "HUD Loss Grace (s)": "Seconds an existing attack hold survives a missing combat HUD "
                                  "(0-10; default 0.35).",
            "Lock Session Gap (s)": "Seconds without the HUD before a new fight gets another "
                                    "automatic lock click (0-60; default 5.0).",
            "Auto Resolve": "Automatically press Space when the 化解 prompt icon appears. "
                            "Off: answer that prompt yourself.",
            "Resolve Left": "Relative X (0-1) of the resolve prompt search region's top-left corner.",
            "Resolve Top": "Relative Y (0-1) of the resolve prompt search region's top-left corner.",
            "Resolve Right": "Relative X (0-1) of the resolve prompt search region's bottom-right corner.",
            "Resolve Bottom": "Relative Y (0-1) of the resolve prompt search region's bottom-right corner.",
            "Resolve Match Threshold": "Minimum icon match score for the resolve prompt "
                                       "(0.30-0.99; default 0.60).",
            "Resolve Cooldown (s)": "Minimum seconds between two automatic Space presses that "
                                    "answer a resolve prompt (0-10; default 0.8).",
            "Auto Dodge": "Automatically press Dodge Key when the Shift + 闪避 prompt icon "
                          "appears. Off: answer that prompt yourself.",
            "Dodge Key": "Key to press when the dodge prompt appears (default: shift).",
            "Dodge Key Hold (s)": "How long to hold the dodge key down, in seconds "
                                  "(0-1; default 0.05).",
            "Dodge Left": "Relative X (0-1) of the dodge prompt search region's top-left corner.",
            "Dodge Top": "Relative Y (0-1) of the dodge prompt search region's top-left corner.",
            "Dodge Right": "Relative X (0-1) of the dodge prompt search region's bottom-right corner.",
            "Dodge Bottom": "Relative Y (0-1) of the dodge prompt search region's bottom-right corner.",
            "Dodge Match Threshold": "Minimum icon match score for the dodge prompt "
                                     "(0.30-0.99; default 0.60).",
            "Dodge Cooldown (s)": "Minimum seconds between two automatic dodge-key presses "
                                  "(0-10; default 0.8).",
        })
        self.config_type.update({
            "Lock Button": {
                "options": ["left", "middle", "right"],
            },
        })

    def load_config(self):
        """Load settings and adopt the retired prompt tasks' values once.

        Before the merge, Auto Resolve and Auto Dodge kept their search regions,
        thresholds, cooldowns, dodge key and key hold in separate config files.
        A config saved before the merge has no prefixed prompt key yet; it
        inherits each legacy value that still passes validation.  Afterwards the
        prefixed keys exist, so later edits are never overwritten by stale files.
        """
        from ok import BaseTask

        raw = read_json_file(f"configs/{self.__class__.__name__}.json")
        migrated_already = isinstance(raw, dict) and any(
            key.startswith(prefix) for prefix in _PROMPT_PREFIXES for key in raw
        )
        BaseTask.load_config(self)
        if migrated_already:
            return
        legacy_values = {}
        for legacy_task, mapping in _LEGACY_PROMPT_CONFIGS:
            legacy = read_json_file(f"configs/{legacy_task}.json")
            if not isinstance(legacy, dict):
                continue
            for legacy_key, new_key in mapping:
                if legacy_key in legacy:
                    legacy_values[new_key] = legacy[legacy_key]
        if legacy_values:
            self._adopt_legacy_prompt_values(legacy_values)

    def _adopt_legacy_prompt_values(self, legacy):
        """Copy validated pre-merge prompt settings into this config."""
        changed = False
        region_keys = {
            f"{prefix}{edge}" for prefix in _PROMPT_PREFIXES for edge in _PROMPT_EDGES
        }
        for prefix in _PROMPT_PREFIXES:
            raw_bounds = tuple(legacy.get(f"{prefix}{edge}") for edge in _PROMPT_EDGES)
            if any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                for value in raw_bounds
            ):
                continue
            left, top, right, bottom = (float(value) for value in raw_bounds)
            if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
                continue
            for edge, value in zip(_PROMPT_EDGES, (left, top, right, bottom)):
                new_key = f"{prefix}{edge}"
                if self.config.get(new_key) != value:
                    dict.__setitem__(self.config, new_key, value)
                    changed = True
        for new_key, value in legacy.items():
            if new_key in region_keys:
                continue
            if self.validate_config(new_key, value) is not None:
                continue
            if self.config.get(new_key) != value:
                dict.__setitem__(self.config, new_key, value)
                changed = True
        if changed:
            self.config.save_file()

    def on_create(self):
        super().on_create()
        combat_input.bind_attacker(self)
        self._pause_listener_unregister = register_pause_listener(
            self, self._on_held_inputs_released)
        communicate.executor_paused.connect(self._on_executor_paused)

    def on_destroy(self):
        if self._pause_listener_unregister is not None:
            self._pause_listener_unregister()
            self._pause_listener_unregister = None
        self._release_inputs("destroy")
        combat_input.unbind_attacker(self)
        try:
            communicate.executor_paused.disconnect(self._on_executor_paused)
        except Exception:
            pass
        super().on_destroy()

    def disable(self):
        self._release_inputs("disable")
        super().disable()

    def _on_executor_paused(self, paused=False):
        if paused:
            self._release_inputs("executor_paused")

    def _on_held_inputs_released(self):
        """Forget the hold after the pause controller released it at OS level."""
        with self._state_lock:
            was_holding = self._holding_attack
            self._cancel_grace_timer_locked()
            self._holding_attack = False
            self._lock_session_active = False
            self._last_hud_at = 0.0
            if was_holding:
                record_diagnostic(
                    self, "attack_hold", action="release", result="ok",
                    reason="pause_raw_release",
                )
            self.info_set("State", "Waiting for Game")
            self._record_state("paused_inputs_released", interval=2.0)

    def validate_config(self, key, value):
        if key in ("Auto Lock", "Auto Resolve", "Auto Dodge"):
            if not isinstance(value, bool):
                return f"{key} must be true or false."
            return None
        if key == "Lock Button":
            if not isinstance(value, str) or value.strip().lower() not in ("left", "middle", "right"):
                return "Lock Button must be left, middle or right."
            return None
        if key in ("Lock Threshold", "Combat HUD Threshold"):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.30 <= value <= 0.99:
                return f"{key} must be a number between 0.30 and 0.99."
            return None
        if key == "HUD Loss Grace (s)":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 10:
                return "HUD Loss Grace must be between 0 and 10 seconds."
            return None
        if key == "Lock Session Gap (s)":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 60:
                return "Lock Session Gap must be between 0 and 60 seconds."
            return None
        if key == "Dodge Key":
            if not isinstance(value, str) or not value.strip():
                return "Dodge Key must be a non-empty key name."
            normalized = value.strip().lower()
            if len(normalized) != 1 and normalized not in VALID_NAMED_KEYS:
                return "Dodge Key must be a single character or a supported key name (e.g. shift)."
            return None
        prefix = next((candidate for candidate in _PROMPT_PREFIXES if key.startswith(candidate)), None)
        if prefix is not None:
            field = key[len(prefix):]
            if field in _PROMPT_EDGES:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                    return f"{key} must be between 0 and 1."
                # 配置初始化已有用户配置时会先调用校验，此时 self.config 可能还没赋值
                current = self.config if getattr(self, "config", None) is not None else self.default_config
                if field in ("Left", "Right"):
                    left = value if field == "Left" else current.get(f"{prefix}Left", DEFAULT_PROMPT_REGION[0])
                    right = value if field == "Right" else current.get(f"{prefix}Right", DEFAULT_PROMPT_REGION[2])
                    if left >= right:
                        return f"{prefix}Left must be smaller than {prefix}Right."
                if field in ("Top", "Bottom"):
                    top = value if field == "Top" else current.get(f"{prefix}Top", DEFAULT_PROMPT_REGION[1])
                    bottom = value if field == "Bottom" else current.get(f"{prefix}Bottom", DEFAULT_PROMPT_REGION[3])
                    if top >= bottom:
                        return f"{prefix}Top must be smaller than {prefix}Bottom."
                return None
            if field == "Match Threshold":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    return f"{key} must be a number between 0.30 and 0.99."
                if not 0.30 <= value <= 0.99:
                    return f"{key} must be between 0.30 and 0.99."
                return None
            if field == "Cooldown (s)":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    return f"{prefix}Cooldown must be a number between 0 and 10 seconds."
                if not 0 <= value <= 10:
                    return f"{prefix}Cooldown must be between 0 and 10 seconds."
                return None
            if prefix == "Dodge " and field == "Key Hold (s)":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    return "Dodge Key Hold must be a number between 0 and 1 seconds."
                if not 0 <= value <= 1:
                    return "Dodge Key Hold must be between 0 and 1 seconds."
                return None
        return None

    def _detect_combat_hud(self, frame):
        threshold = float(self.config.get("Combat HUD Threshold", _DEFAULT_HUD_THRESHOLD))
        return find_combat_hud(frame, threshold=threshold)

    def _session_gap(self):
        return float(self.config.get("Lock Session Gap (s)", _LOCK_SESSION_GAP_SECONDS))

    def _hud_loss_grace(self):
        return float(self.config.get("HUD Loss Grace (s)", _HUD_LOSS_GRACE_SECONDS))

    def _release_inputs(self, reason="release_inputs"):
        """Release the hold and forget the lock session (pause/disable/focus)."""
        with self._state_lock:
            self._release_attack(reason)
            self._lock_session_active = False
            self._last_hud_at = 0.0

    def _cancel_grace_timer_locked(self):
        self._grace_generation += 1
        timer = self._grace_timer
        self._grace_timer = None
        if timer is not None:
            timer.cancel()

    def _release_attack(self, reason="release_attack"):
        """Release only the held left button; keep the target-lock session."""
        with self._state_lock:
            self._cancel_grace_timer_locked()
            if not self._holding_attack:
                return
            interaction = self._interaction()
            try:
                released = self.mouse_up(key="left")
            except Exception as exc:
                record_diagnostic(
                    self, "attack_hold", action="release",
                    result="error", reason=reason,
                    error_type=type(exc).__name__, error=str(exc),
                )
                logger.exception("failed to release attack button")
                # A backend that keeps a failed release owned must be retried;
                # forgetting our flag here would orphan that real/posted hold.
                return
            else:
                # BaseTask.mouse_up discards the backend's return value.  For a
                # backend that can attest ownership, the ledger is the result.
                still_owned = (
                    supports_mouse_hold_state(interaction)
                    and mouse_hold_state(interaction, "left") is not None
                )
                record_diagnostic(
                    self, "attack_hold", action="release",
                    result="failed" if released is False or still_owned else "ok",
                    reason=reason,
                )
                if released is False or still_owned:
                    return
            self._holding_attack = False

    def _hold_attack(self, reason="combat_hud"):
        with self._state_lock:
            if not self._holding_attack:
                interaction = self._interaction()
                try:
                    pressed = self.mouse_down(key="left")
                except Exception as exc:
                    record_diagnostic(
                        self, "attack_hold", action="press", result="error",
                        reason=reason, error_type=type(exc).__name__, error=str(exc),
                    )
                    logger.exception("failed to hold attack button")
                    return
                if pressed is False:
                    record_diagnostic(
                        self, "attack_hold", action="press",
                        result="failed", reason=reason,
                    )
                    return
                # ok-script's BaseTask wrappers return None even when
                # CursorSyncBackground refused the press.  Its ownership
                # attestation is therefore the authoritative result for this
                # backend; legacy backends keep the existing contract.
                state_supported = supports_mouse_hold_state(interaction)
                state = (
                    mouse_hold_state(interaction, "left")
                    if state_supported else None
                )
                if state_supported and state is None:
                    record_diagnostic(
                        self, "attack_hold", action="press",
                        result="failed", reason=reason,
                    )
                    return
                self._holding_attack = True
                if self._uses_host_pointer():
                    # Our own lock click / prompt input must not be mistaken
                    # for a manual dodge or resolve on the next poll.
                    clear_interrupt_presses()
                if state is not None and not getattr(state, "current", False):
                    # The route changed between our press and recording it.
                    # The backend owns the button, so ask it to lift that hold;
                    # a failed lift keeps _holding_attack set for the next frame.
                    record_diagnostic(
                        self, "attack_hold", action="route_lost",
                        result="stale", reason=reason,
                        mode=getattr(state, "mode", "unknown"),
                    )
                    self._release_attack("route_changed_during_press")
                    return
                record_diagnostic(
                    self, "attack_hold", action="press",
                    result="ok", reason=reason,
                )

    def _interaction(self):
        return getattr(getattr(self, "executor", None), "interaction", None)

    def _refresh_background_attack(self):
        """Re-post a background hold after a fresh HUD; the backend bounds it."""
        if not refresh_mouse_hold(self._interaction(), "left"):
            return False
        record_diagnostic(
            self, "attack_hold", action="refresh", result="posted",
            reason="combat_hud",
        )
        return True

    def _uses_host_pointer(self):
        """Whether the hold is real OS input whose state can be probed."""
        return supports_stationary_click(self._interaction())

    def _attack_hold_lost(self):
        """Why a hold the task still tracks is gone, or None if it is intact.

        A manual left click releases the OS button behind the task's back, and
        a manual Shift / Space (dodge / resolve) makes the game drop the
        combo while the button stays down.  Neither passes through the task's
        release paths, so without this probe the hold stays "held" forever
        until a prompt response happens to release and resume it.
        """
        interaction = self._interaction()
        if supports_mouse_hold_state(interaction):
            state = mouse_hold_state(interaction, "left")
            if state is not None and not getattr(state, "current", False):
                # CursorSyncBackground sends real holds when the game is in
                # front and posted holds otherwise.  A foreground switch (or a
                # rebound target window) changes that route; the button may
                # still be physically/message held, but the game has dropped
                # the combo.  The caller releases and re-presses on this frame.
                return str(getattr(state, "mode", "backend")) + "_route_stale"
        if not self._uses_host_pointer():
            return None
        down = host_left_button_down()
        if down is None:
            return None
        if not down:
            return "left_button_released"
        foreign = drain_interrupt_presses()
        if foreign:
            return "foreign_" + "_".join(foreign)
        return None

    def _record_state(self, state, *, interval=2.0, **fields):
        """Log state changes immediately and heartbeats at a bounded rate."""
        with self._state_lock:
            previous = self._last_diagnostic_state
            if state != previous:
                self._last_diagnostic_state = state
                record_diagnostic(
                    self, "battle_state", state=state,
                    previous=previous, transition=True, **fields,
                )
            else:
                record_diagnostic(
                    self, "battle_state", throttle_key=state, interval=interval,
                    state=state, **fields,
                )

    def _try_lock_target(self, frame):
        """Click the lock button once for a new fight, unless disabled or already locked."""
        if not self.config.get("Auto Lock", True):
            record_diagnostic(self, "target_lock", action="skip", result="ok", reason="auto_lock_off")
            return False
        threshold = float(self.config.get("Lock Threshold", _DEFAULT_LOCK_THRESHOLD))
        button = str(self.config.get("Lock Button", "middle")).strip().lower()
        try:
            already_locked = find_locked_marker(frame, threshold=threshold) is not None
        except Exception as exc:
            # Reticle detection is only an optimisation; failing to inspect it
            # must not prevent the normal auto-lock attempt.
            already_locked = False
            record_diagnostic(
                self, "target_lock", action="check", result="error",
                error_type=type(exc).__name__, error=str(exc),
            )
        else:
            if already_locked:
                record_diagnostic(
                    self, "target_lock", action="skip", result="ok",
                    reason="already_locked",
                )
                return False
        try:
            sent = send_lock_click(
                button,
                interaction=getattr(self.executor, "interaction", None),
                stopped=lambda: task_stopped(self),
            )
        except Exception as exc:
            # The left-button hold itself may still work with the game's
            # offensive assistance, so do not abort the attack on lock failure.
            record_diagnostic(
                self, "target_lock", action="press", result="error",
                reason="combat_start", error_type=type(exc).__name__, error=str(exc),
            )
            logger.exception("failed to send the automatic target-lock click")
            return False
        if sent is False:
            # 输入守卫拒绝或前台后端发送失败：不把这次锁定记为已发送。
            record_diagnostic(
                self, "target_lock", action="press", result="refused",
                reason="input_guard", button=button,
            )
            return False
        record_diagnostic(
            self, "target_lock", action="press", result="ok",
            reason="combat_start", button=button,
        )
        return True

    def _arm_grace_timer_locked(self, deadline):
        """Release independently of task polling if the HUD stays absent."""
        self._cancel_grace_timer_locked()
        token = self._grace_generation
        delay = max(0.0, deadline - active_monotonic(self))
        timer = threading.Timer(delay, self._on_hud_grace_deadline, args=(token, deadline))
        timer.daemon = True
        self._grace_timer = timer
        timer.start()

    def _on_hud_grace_deadline(self, token, deadline):
        with self._state_lock:
            if token != self._grace_generation or not self._holding_attack:
                return
            now = active_monotonic(self)
            if now < deadline:
                # Timers are allowed to wake a little early. Never shorten the
                # configured grace or release before its actual deadline.
                self._arm_grace_timer_locked(deadline)
                return
            self._release_attack("hud_grace_expired")
            self.info_set("State", "Waiting for Combat HUD")
            self._record_state("waiting_combat_hud", interval=2.0)

    def _on_hud_present_locked(self, frame, hud, now):
        previous_hud = self._last_hud_at
        continuing_session = (
            self._lock_session_active
            and previous_hud > 0.0
            and now - previous_hud <= self._session_gap()
        )
        was_holding = self._holding_attack
        if was_holding:
            lost_reason = self._attack_hold_lost()
            if lost_reason is not None:
                # The real button state says the combo was interrupted outside
                # this task.  Drop the stale hold and press again below rather
                # than waiting for a prompt response to reset the flag.
                record_diagnostic(
                    self, "attack_hold", action="lost", result="ok",
                    reason=lost_reason,
                )
                self._release_attack("attack_hold_lost")
                was_holding = False
        if was_holding and not continuing_session:
            # The trigger loop may have been paused without a missing-HUD
            # tick. Do not carry a stale hold into a later, separate fight.
            self._release_attack("lock_session_expired")
            was_holding = False
        self._lock_session_active = True
        self._last_hud_at = now
        # A visible HUD invalidates any pending release deadline.  A fresh one
        # is armed if the next frame stops confirming combat.
        self._cancel_grace_timer_locked()
        locked_now = False
        if not was_holding:
            if not continuing_session:
                locked_now = self._try_lock_target(frame)
            self._hold_attack("combat_hud")
        else:
            self._refresh_background_attack()
        self.info_set("State", "Attacking")
        self._record_state(
            "attacking_hud", interval=2.0,
            holding=self._holding_attack,
            hud_confidence=round(hud.confidence, 3),
            preprocess=getattr(hud, "preprocess", "normal"),
            locked_now=locked_now,
        )
        return self._holding_attack

    def _on_hud_missing_locked(self, now):
        if self._holding_attack:
            has_timestamp = self._last_hud_at > 0.0
            elapsed = now - self._last_hud_at if has_timestamp else float("inf")
            grace = self._hud_loss_grace()
            if elapsed <= grace:
                # Only an already-held attack can bridge a missing HUD.  This
                # covers ultimate/effect animations which hide the fixed HUD;
                # an attack can never start from this branch.
                self._arm_grace_timer_locked(self._last_hud_at + grace)
                self.info_set("State", "Attacking")
                self._record_state(
                    "attacking_hud_brief_gap", interval=2.0,
                    holding=True, hud_confidence=0.0,
                )
                return True
            self._release_attack("hud_grace_expired")
        if self._lock_session_active:
            if self._last_hud_at <= 0.0 or now - self._last_hud_at > self._session_gap():
                self._lock_session_active = False
        self.info_set("State", "Waiting for Combat HUD")
        self._record_state("waiting_combat_hud", interval=2.0)
        return False

    def suspend_attack_for_prompt(self):
        """Called by the coordinator right before a dodge / resolve action."""
        with self._state_lock:
            if not self._holding_attack:
                record_diagnostic(self, "attack_suspend", result=False, reason="not_holding")
                return False
            self._release_attack("prompt_suspend")
            record_diagnostic(self, "attack_suspend", result=True, reason="prompt_response")
            return True

    def resume_attack_after_prompt(self):
        """Press and hold left again as soon as the prompt action finishes."""
        reason = None
        if combat_input.is_prompt_response_active():
            reason = "prompt_response_active"
        elif not combat_input.can_drive(self):
            reason = "training_owns_combat"
        elif not self.enabled:
            reason = "disabled"
        elif not self._is_foreground():
            reason = "not_foreground"
        if reason is not None:
            self._release_attack(f"resume_{reason}")
            record_diagnostic(self, "attack_resume", result=False, reason=reason)
            return False
        frame = getattr(self, "frame", None)
        if frame is None:
            self._release_attack("resume_no_frame")
            record_diagnostic(self, "attack_resume", result=False, reason="no_frame")
            return False
        if self._detect_combat_hud(frame) is None:
            self._release_attack("resume_hud_absent")
            record_diagnostic(self, "attack_resume", result=False, reason="hud_absent")
            return False
        now = active_monotonic(self)
        with self._state_lock:
            self._last_hud_at = now
            self._lock_session_active = True
            self._cancel_grace_timer_locked()
            self._hold_attack("prompt_resumed")
        if self._holding_attack:
            self.info_set("State", "Attacking")
        record_diagnostic(
            self, "attack_resume", result=self._holding_attack,
            reason="resumed" if self._holding_attack else "not_holding",
        )
        return self._holding_attack

    def _prompt_response_enabled(self, kind):
        setting = "Auto Resolve" if kind == "resolve" else "Auto Dodge"
        return bool(self.config.get(setting, True))

    def _ready_prompt(self, frame, now):
        """Return the first enabled prompt ready to answer on this frame.

        Checks resolve first, then dodge.  A disabled prompt is not looked for;
        one still cooling down does not block the other prompt or the combo
        hold.  Poll diagnostics keep the fields the retired prompt tasks used.
        """
        for kind, cooldown_key, last_at, finder in (
            ("resolve", "Resolve Cooldown (s)", self._last_click_at, find_resolve_prompt),
            ("dodge", "Dodge Cooldown (s)", self._last_press_at, find_dodge_prompt),
        ):
            if not self._prompt_response_enabled(kind):
                continue
            cooldown = float(self.config.get(cooldown_key, _DEFAULT_PROMPT_COOLDOWN_SECONDS))
            elapsed = now - last_at
            if elapsed < cooldown:
                record_poll(
                    self, "cooldown",
                    remaining=round(cooldown - elapsed, 3),
                )
                continue
            prefix = "Resolve " if kind == "resolve" else "Dodge "
            region = prompt_region_from_config(self.config, prefix=prefix)
            threshold = float(self.config.get(
                f"{prefix}Match Threshold", _DEFAULT_PROMPT_THRESHOLD))
            match = finder(frame, threshold=threshold, region=region)
            if match is None:
                record_poll(
                    self, "no_prompt", interval=1.0,
                    threshold=threshold, region=region,
                )
                continue
            record_diagnostic(
                self, "match", prompt=kind,
                threshold=threshold, region=region, box=describe_box(match),
            )
            logger.info(
                f"Prompt icon detected: kind={kind} conf={match.confidence:.2f} "
                f"at ({match.x}, {match.y}) size={match.width}x{match.height}"
            )
            return kind, match, threshold, region
        return None

    def _answer_prompt(self, kind, match):
        """Press the key answering one matched prompt and chain the attack back.

        Called outside ``combat_input.guard()``: ``prompt_response()`` owns the
        handoff, suspending the held attack before the key press and letting
        ``resume_attack_after_prompt()`` press it again from a fresh frame.
        """
        box = describe_box(match)
        if kind == "resolve":
            with combat_input.prompt_response():
                # Space resolves without moving the cursor away from the held
                # attack; keep the press short and release it deterministically.
                self.send_key(RESOLVE_KEY, down_time=0.045, after_sleep=0.05)
                self._last_click_at = time.monotonic()
                self.info_set("Last Prompt", "化解")
                self.log_info("Resolve prompt icon detected; pressed Space to counter.", notify=True)
            record_diagnostic(
                self, "acted", prompt="resolve", action="send_key", key=RESOLVE_KEY,
                box=box, down_time=0.045, after_sleep=0.05,
            )
            return True
        key = str(self.config.get("Dodge Key", "shift")).strip()
        hold = float(self.config.get("Dodge Key Hold (s)", _DEFAULT_DODGE_KEY_HOLD_SECONDS))
        with combat_input.prompt_response():
            self.send_key(key, down_time=hold, after_sleep=0.05)
            self._last_press_at = time.monotonic()
            self.info_set("Last Prompt", "闪避")
            self.log_info(f"Dodge prompt icon detected; pressed {key} to dodge.", notify=True)
        record_diagnostic(
            self, "acted", prompt="dodge", action="send_key",
            key=key, hold=hold, box=box, after_sleep=0.05,
        )
        return True

    def run(self):
        if not combat_input.can_drive(self):
            # Auto Training/Auto Daily own the whole simplified-combat fight
            # (including lock, skills and prompt responses) in this window.
            # Yield instead of racing it with another held left button.
            self._release_attack("training_owns_combat")
            self.info_set("State", "Auto Training Controls Combat")
            self._record_state("yielded_to_training", interval=2.0)
            return False
        if not self._is_foreground():
            self._release_inputs("not_foreground")
            self.info_set("State", "Waiting for Game")
            self._record_state("waiting_game", interval=2.0)
            return False
        if combat_input.is_prompt_response_active():
            # A dodge / resolve action is using the mouse or Shift.  Do not
            # fight it by re-pressing left during the response itself.
            self._release_attack("prompt_response_active")
            self._record_state("prompt_response", interval=1.0)
            return False

        frame = getattr(self, "frame", None)
        if frame is None:
            now = active_monotonic(self)
            with self._state_lock:
                self._release_attack("no_frame")
                if self._lock_session_active and (
                    self._last_hud_at <= 0.0
                    or now - self._last_hud_at > self._session_gap()
                ):
                    self._lock_session_active = False
                self.info_set("State", "Waiting for Combat HUD")
                self._record_state("waiting_combat_hud", interval=2.0)
            return False

        # Vision can take several milliseconds. Do it outside the input guard
        # so a prompt response is never delayed by screenshot matching.  A
        # ready prompt takes priority over the attack decision on this tick;
        # its response suspends the hold and resume_attack_after_prompt()
        # chains it back from a fresh frame.  Without a prompt, the attack
        # hold is decided exactly as before.
        prompt = self._ready_prompt(frame, time.monotonic())
        hud = None if prompt is not None else self._detect_combat_hud(frame)
        with combat_input.guard():
            # Recheck immediately before any input: the window or prompt may
            # have changed while this frame was being matched.
            if not self._is_foreground():
                if prompt is not None:  # 检测期间切到其他窗口则丢弃结果，也不计入冷却。
                    record_poll(
                        self, "focus_lost_after_match", prompt=prompt[0],
                        box=describe_box(prompt[1]),
                    )
                self._release_inputs("not_foreground")
                self.info_set("State", "Waiting for Game")
                self._record_state("waiting_game", interval=2.0)
                return False
            if combat_input.is_prompt_response_active():
                self._release_attack("prompt_response_active")
                self._record_state("prompt_response", interval=1.0)
                return False
            if prompt is None:
                now = active_monotonic(self)
                with self._state_lock:
                    if hud is None:
                        return self._on_hud_missing_locked(now)
                    return self._on_hud_present_locked(frame, hud, now)
        kind, match, _threshold, _region = prompt
        return self._answer_prompt(kind, match)
