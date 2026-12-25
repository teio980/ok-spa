"""Shared, bounded page recovery for daily tasks.

The public entry point is :func:`return_home`.  It only *observes* pages and
sends at most two semantic actions: the configured ``back`` key and an empty
area ``dismiss`` click for a reward overlay.  It never presses claim,
exchange, confirm or purchase controls, and it only reports success after a
fresh frame shows the world HUD or the main menu.

Task-specific runners pass their own ``classify`` / ``actions`` (or a session
adapter with ``capture``, ``press``, ``click``, ``sleep``, ``stopped``,
``foreground`` and ``input_ready``).  Unrecognised pages never receive input.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import time
from types import MappingProxyType
from typing import Any, Callable, Mapping

from src import keybindings
from src.daily_rewards_reader import gray, normalize_frame
from src.runtime_clock import wait_while_paused
from src.task_control import is_task_cancel, task_is_disabled

WORLD = "world"
MENU = "menu"
UNKNOWN = "unknown"
RESTING_PAGES = frozenset((WORLD, MENU))

BACK = "back"
DISMISS = "dismiss"
DISMISS_POINT = (640, 661)
DEFAULT_ACTIONS: Mapping[str, str] = MappingProxyType({
    "got": DISMISS,
    "roam": BACK,
    "todo": BACK,
    "plan": BACK,
    "pass_tasks": BACK,
    "pass_track": BACK,
    "pass_up": BACK,
    "training": BACK,
    # The estate assist report is left with Esc only; never press 「一键协助」
    # while cleaning up a failed run.
    "estate_report": BACK,
    # Gift partner profile (侧写): semantic back only, never a gift/leave button.
    "gift_profile": BACK,
})


@dataclass(frozen=True)
class PageObservation:
    """One decoded page.  ``detail`` is diagnostic only and has no control meaning."""

    page: str = UNKNOWN
    detail: str = ""


@dataclass(frozen=True)
class NavigationStep:
    action: str
    page: str
    target: tuple[int, int] | None = None
    observed_after: str = ""


@dataclass(frozen=True)
class NavigationResult:
    returned_home: bool
    start_page: str
    end_page: str
    steps: tuple[NavigationStep, ...] = ()
    reason: str = ""
    detail: str = ""


def _page_name(value: Any) -> str:
    text = ("" if value is None else str(value)).strip().lower()
    if not text or text in {"unknown", "none", "?"}:
        return UNKNOWN
    return text


def _observation(value: Any) -> PageObservation:
    if isinstance(value, PageObservation):
        return PageObservation(_page_name(value.page), str(value.detail or ""))
    if value is None:
        return PageObservation()
    if isinstance(value, str):
        return PageObservation(_page_name(value))
    # Module readers (estate EstateReading.view, gift Page) expose page/kind.
    for attribute in ("page", "kind"):
        candidate = getattr(value, attribute, None)
        if isinstance(candidate, str):
            detail = getattr(value, "detail", "") or getattr(value, "reason", "")
            return PageObservation(_page_name(candidate), str(detail or ""))
    raise TypeError(f"unsupported page observation: {type(value).__name__}")


def _decision(value: Any) -> tuple[bool, str, str]:
    """Normalise the input-guard return forms without treating None as refusal."""
    if value is None:
        return True, "", ""
    if isinstance(value, bool):
        return (value, "" if value else "guard", "" if value else "输入守卫拒绝")
    if isinstance(value, tuple):
        if len(value) == 2:
            value = (value[0], value[1], "")
        if len(value) != 3:
            raise TypeError("guard tuple must contain (ok, reason[, detail])")
        return bool(value[0]), str(value[1] or ""), str(value[2] or "")
    ok = getattr(value, "ok", None)
    if callable(ok):
        ok = ok()
    if ok is not None:
        code = getattr(value, "code", "") or getattr(value, "reason", "") or ""
        detail = getattr(value, "detail", "") or getattr(value, "message", "") or ""
        return bool(ok), str(code), str(detail)
    return bool(value), "" if value else "guard", "" if value else "输入守卫拒绝"


class NavigationBlocked(RuntimeError):
    """A guard callback may raise this to refuse input with its own reason."""

    def __init__(self, code: str = "guard", detail: str = ""):
        super().__init__(detail or code)
        self.code = code or "guard"
        self.detail = detail or ""


def _merge_actions(actions: Mapping[str, str] | None) -> dict[str, str]:
    merged = dict(DEFAULT_ACTIONS)
    for key, value in (actions or {}).items():
        page = _page_name(key)
        if page in RESTING_PAGES or page == UNKNOWN:
            raise ValueError(f"cannot assign an action to page {key!r}")
        action = str(value).strip().lower()
        if action not in (BACK, DISMISS):
            raise ValueError(f"unsupported navigation action {value!r} for {key!r}")
        merged[page] = action
    return merged


def _classify_normalized(image, reader, task) -> PageObservation:
    """Default template classifier; module OCR readers are consulted only as a fallback."""
    state = reader.scene(image)
    if state:
        return PageObservation(_page_name(state))
    gray_image = gray(image)
    if reader.world(gray_image):
        return PageObservation(WORLD)
    if reader.is_menu(gray_image):
        return PageObservation(MENU)
    if task is not None and callable(getattr(task, "ocr", None)):
        try:
            from src.estate import REPORT
            from src.estate_reader import EstateReader

            view = getattr(EstateReader(task).read(frame=image), "view", None)
            if getattr(view, "page", None) == REPORT:
                return PageObservation("estate_report")
        except Exception as error:  # OCR absence is just "not recognised".
            if is_task_cancel(error):
                raise
        try:
            from src.daily_gift_reader import GiftReader

            gift = GiftReader(task).read(image)
            if getattr(gift, "kind", None) == "profile":
                return PageObservation("gift_profile")
        except Exception as error:
            if is_task_cancel(error):
                raise
    return PageObservation()


def classify_frame(frame, *, task=None) -> PageObservation:
    """Classify one raw 16:9 frame with the repository's calibrated templates.

    Callers with better module-specific evidence should pass their own
    ``classify`` to :func:`return_home` instead of relying on this default.
    """
    image = normalize_frame(frame)
    if image is None:
        return PageObservation()
    from src.training_reader import TrainingReader

    return _classify_normalized(image, TrainingReader(task=task), task)


def return_home(
    task=None,
    session=None,
    *,
    classify: Callable[[Any], Any] | None = None,
    actions: Mapping[str, str] | None = None,
    guard: Callable[[], Any] | None = None,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], Any] | None = None,
    timeout: float = 18.0,
    poll: float = 0.25,
    unrecognized_grace: float = 1.5,
    max_attempts: int = 2,
    max_steps: int = 12,
) -> NavigationResult:
    """Back out to the world HUD or main menu with a fresh-frame confirmation.

    Ordinary failures return ``NavigationResult(returned_home=False)`` with a
    stable reason code.  Invalid arguments raise ``ValueError``.  Framework
    cancellation exceptions are re-raised and never converted to a retry.
    """
    if timeout <= 0 or poll <= 0:
        raise ValueError("timeout and poll must be positive")
    if unrecognized_grace < 0:
        raise ValueError("unrecognized_grace must be non-negative")
    if max_attempts < 1 or max_steps < 1:
        raise ValueError("max_attempts and max_steps must be at least one")
    if task is None and session is None:
        raise ValueError("return_home needs a task or a session")
    action_for = _merge_actions(actions)
    now_fn = clock or time.monotonic

    owned_adapter = None

    def adapter():
        nonlocal owned_adapter
        if owned_adapter is None:
            from src.daily_rewards import TaskRewardsSession

            owned_adapter = TaskRewardsSession(task)
        return owned_adapter

    def hook(name: str):
        if session is not None:
            candidate = getattr(session, name, None)
            if callable(candidate):
                return candidate
        return None

    capture = hook("capture")
    if capture is None and task is not None:
        capture = getattr(task, "next_frame", None)
    if not callable(capture):
        raise ValueError("no frame capture source (session.capture / task.next_frame)")

    press = hook("press")
    if press is None and task is not None:
        press = getattr(adapter(), "press", None)

    click = hook("click")
    if click is None and task is not None:
        click = getattr(adapter(), "click", None)

    set_geometry = hook("set_frame_geometry")
    if set_geometry is None and task is not None:
        set_geometry = getattr(adapter(), "set_frame_geometry", None)

    sleep_fn = sleep or hook("sleep")
    if sleep_fn is None and task is not None:
        sleep_fn = getattr(task, "sleep", None)
    if not callable(sleep_fn):
        raise ValueError("no sleep function (argument / session.sleep / task.sleep)")

    if classify is None:
        from src.training_reader import TrainingReader

        reader = TrainingReader(task=task)

        def classify(image):
            return _classify_normalized(image, reader, task)

    if guard is None:
        def guard():
            checked = False
            stopped = hook("stopped")
            if stopped is not None:
                checked = True
                if stopped():
                    return False, "stopped", "任务已停止，未发送输入"
            foreground = hook("foreground")
            if foreground is not None:
                checked = True
                if not foreground():
                    return False, "foreground", "游戏窗口不在前台，未发送输入"
            ready = hook("input_ready")
            if ready is not None:
                checked = True
                ok, code, detail = _decision(ready())
                if not ok:
                    return False, code or "guard", detail or "输入守卫拒绝"
            if checked:
                return True, "", ""
            if task is None:
                return False, "guard_unavailable", "没有可用的停止或输入守卫"
            if task_is_disabled(task):
                return False, "stopped", "任务已停止，未发送输入"
            exit_is_set = getattr(task, "exit_is_set", None)
            if callable(exit_is_set) and bool(exit_is_set()):
                return False, "stopped", "任务已停止，未发送输入"
            probe = getattr(type(task), "_input_guard_check", None)
            if probe is not None:
                ok, code, detail = _decision(probe(task))
                if not ok:
                    return False, code or "guard", detail or "输入守卫拒绝"
            # A foreground pause is temporary: wait for the controller to
            # resume (or stop the task) before asking the input guard again.
            # Timeout stays on the real clock, so pausing never extends the
            # bounded recovery window or permits input while paused.
            if not wait_while_paused(task):
                return False, "stopped", "任务已停止，未发送输入"
            is_foreground = getattr(task, "_is_foreground", None)
            if callable(is_foreground) and not bool(is_foreground()):
                return False, "foreground", "游戏窗口不在前台，未发送输入"
            return True, "", ""

    steps: list[NavigationStep] = []
    start_page = UNKNOWN

    def result(returned_home, end_page, reason="", detail=""):
        return NavigationResult(
            bool(returned_home), start_page, _page_name(end_page),
            tuple(steps), reason, detail,
        )

    def halted() -> bool:
        stopped = hook("stopped")
        if stopped is not None:
            return bool(stopped())
        if task is None:
            return False
        if task_is_disabled(task):
            return True
        exit_is_set = getattr(task, "exit_is_set", None)
        return bool(exit_is_set()) if callable(exit_is_set) else False

    def observe(current_page):
        """Read one fresh frame without sending any input."""
        try:
            raw = capture()
        except Exception as error:
            if is_task_cancel(error):
                raise
            return None, result(False, current_page, "capture_error",
                                f"取帧失败: {type(error).__name__}: {error}")
        if raw is None:
            return None, result(False, current_page, "capture_error", "取帧返回空帧")
        try:
            image = normalize_frame(raw)
        except Exception as error:
            if is_task_cancel(error):
                raise
            return None, result(False, current_page, "capture_error",
                                f"画面归一化失败: {type(error).__name__}: {error}")
        if image is None:
            return None, result(False, current_page, "capture_error", "画面不是有效的 16:9 客户区")
        try:
            if callable(set_geometry):
                from src.frame_geometry import geometry_of

                set_geometry(geometry_of(image))
            observation = _observation(classify(image))
        except Exception as error:
            if is_task_cancel(error):
                raise
            if isinstance(error, NavigationBlocked):
                return None, result(False, current_page, error.code, error.detail or str(error))
            return None, result(False, current_page, "classifier_error",
                                f"页面识别失败: {type(error).__name__}: {error}")
        return observation, None

    observation, failure = observe(UNKNOWN)
    if failure is not None:
        return failure
    start_page = observation.page
    current_page = observation.page
    deadline = now_fn() + timeout
    unknown_since = None
    last_actioned_page = None
    attempts = 1

    while True:
        if current_page in RESTING_PAGES:
            return result(True, current_page)
        now = now_fn()
        if now >= deadline:
            return result(False, current_page, "timeout", f"{timeout:g}s 内未能确认回到大世界或主菜单")
        try:
            stopped = halted()
        except Exception as error:
            if is_task_cancel(error):
                raise
            return result(False, current_page, "guard_error",
                          f"停止状态检查失败: {type(error).__name__}: {error}")
        if stopped:
            return result(False, current_page, "stopped", "任务已停止，未再发送输入")

        action = action_for.get(current_page)
        if action is None:
            if current_page != UNKNOWN:
                return result(False, current_page, "unsupported_page",
                              f"页面 {current_page!r} 未声明可安全回退，未发送输入")
            if unknown_since is None:
                unknown_since = now
            if now - unknown_since >= unrecognized_grace:
                return result(False, UNKNOWN, "unrecognized_page",
                              "页面无法可靠识别，未发送输入")
            sleep_fn(poll)
            observation, failure = observe(current_page)
            if failure is not None:
                return failure
            current_page = observation.page
            if current_page != UNKNOWN:
                unknown_since = None
            continue

        if last_actioned_page == current_page:
            attempts += 1
        else:
            last_actioned_page = current_page
            attempts = 1
        if attempts > max_attempts:
            return result(False, current_page, "no_progress",
                          f"页面 {current_page!r} 连续 {max_attempts} 次动作后仍可读")
        if len(steps) >= max_steps:
            return result(False, current_page, "no_progress", f"已达到 {max_steps} 步动作上限")

        try:
            ok, reason, detail = _decision(guard())
        except NavigationBlocked as error:
            return result(False, current_page, error.code, error.detail or str(error))
        except Exception as error:
            if is_task_cancel(error):
                raise
            return result(False, current_page, "guard_error",
                          f"输入守卫异常: {type(error).__name__}: {error}")
        if not ok:
            return result(False, current_page, reason or "guard", detail or "输入守卫拒绝")
        try:
            stopped = halted()
        except Exception as error:
            if is_task_cancel(error):
                raise
            return result(False, current_page, "guard_error",
                          f"停止状态检查失败: {type(error).__name__}: {error}")
        if stopped:
            return result(False, current_page, "stopped", "任务已停止，未发送输入")

        target = DISMISS_POINT if action == DISMISS else None
        try:
            if action == BACK:
                if not callable(press):
                    raise RuntimeError("没有可用的 back 按键通道")
                key = keybindings.key_for("back")
                if not key:
                    raise RuntimeError("back 按键未配置")
                press(key)
            else:
                if not callable(click):
                    raise RuntimeError("没有可用的 dismiss 点击通道")
                click(*target)
        except Exception as error:
            if is_task_cancel(error):
                raise
            return result(False, current_page, "input_error",
                          f"输入发送失败: {type(error).__name__}: {error}")
        steps.append(NavigationStep(action, current_page, target))
        sleep_fn(poll)
        observation, failure = observe(current_page)
        if failure is not None:
            return failure
        steps[-1] = replace(steps[-1], observed_after=observation.page)
        current_page = observation.page
        if current_page != UNKNOWN:
            unknown_since = None


__all__ = [
    "WORLD", "MENU", "UNKNOWN", "RESTING_PAGES", "BACK", "DISMISS",
    "DISMISS_POINT", "DEFAULT_ACTIONS", "PageObservation", "NavigationStep",
    "NavigationResult", "NavigationBlocked", "classify_frame", "return_home",
]
