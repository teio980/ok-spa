"""Ordered queue execution for :class:`AutoDailyTask`.

The pure row contract lives in :mod:`src.daily_queue`.  This module owns the
runtime side of that contract: each enabled row is attempted in user order,
built-ins keep their existing module runners, and an allow-listed manual task
is borrowed as a dormant child of its registered instance.  A manual task is
followed by exactly one verified return to a safe page.  Failure to confirm
that return never hides the task's own outcome and prevents any later row
that could send input from starting.

No real frames or input are created here: the task supplies its runners and
``_queue_leave_page``; tests can inject deterministic outcomes at those same
seams.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
import time

from ok import Logger

from src.compat.ok_script.task_runner import borrowed_child, run_borrowed_child
from src.daily import ModuleResult
from src.daily_plan import GROUP_BY_ID, STEP_BY_ID, PROGRESS_CURRENT_KEY, PROGRESS_DONE_KEY, PROGRESS_TOTAL_KEY
from src.daily_queue import BUILTIN_PREFIX, TASK_BY_ID, state_key
from src.task_control import is_task_cancel, task_is_disabled
from src.task_failure_diagnostics import _recently_captured_by_task

logger = Logger.get_logger(__name__)

READ_ONLY_REASON = "Read Only (No Claim) is on; this step was not run."
DISABLED_REASON = "Disabled in the Daily Task Queue."
STOPPED_BEFORE_REASON = "The task was stopped before this step started."


class ConfigOverrides(Mapping):
    """Read-only view of a task config with a few authoritative overrides.

    Used for the gift built-in: its legacy runner still checks the old switch
    and read-only keys.  A queue row is authoritative without mutating the
    user's saved config or causing ok-script to persist transient switches.
    """

    def __init__(self, base, overrides):
        self._base = base
        self._overrides = dict(overrides)

    def __getitem__(self, key):
        if key in self._overrides:
            return self._overrides[key]
        return self._base[key]

    def get(self, key, default=None):
        if key in self._overrides:
            return self._overrides[key]
        return self._base.get(key, default)

    def __contains__(self, key):
        return key in self._overrides or key in self._base

    def __iter__(self):
        yield from dict.fromkeys([*self._base.keys(), *self._overrides.keys()])

    def __len__(self):
        return len(set(self._base.keys()) | set(self._overrides.keys()))


@dataclass
class QueueRun:
    """Observable result of one queue pass, consumed by the task report."""

    results: list[ModuleResult]
    records: list[dict]
    notices: list[str]
    cancelled: bool = False
    cleanup_failed: bool = False
    cleanup_reason: str = ""
    completed: int = 0
    total: int = 0


class QueueRuntime:
    """Execute rows against a task-like host (the real AutoDailyTask in production)."""

    def __init__(self, task):
        self.task = task
        self.info = task.info
        self._cancelled = False
        self._cleanup_failed = False
        self._cleanup_reason = ""
        self._total = 0
        self._completed = 0

    # ------------------------------------------------------------------
    # Progress / row records
    # ------------------------------------------------------------------
    def _publish(self, row, state, reason=""):
        self.task._publish_plan_step(state_key(row), state, reason)

    @staticmethod
    def _record(row, status, reason="", returned_home=None):
        return {
            "key": row["key"],
            "kind": row["kind"],
            "target": row["target"],
            "status": status,
            "reason": str(reason or "").strip(),
            "returned_home": returned_home if type(returned_home) is bool else None,
        }

    def _sync_progress(self):
        self.task.info_set(PROGRESS_DONE_KEY, self._completed)
        self.task.info_set(PROGRESS_TOTAL_KEY, self._total)

    def _set_current(self, row=None):
        self.task.info_set(PROGRESS_CURRENT_KEY, state_key(row) if row is not None else "")

    # ------------------------------------------------------------------
    # Public pass
    # ------------------------------------------------------------------
    def run(self, rows) -> QueueRun:
        read_only = bool(self.task.config.get("Read Only (No Claim)", True))
        records = [None] * len(rows)
        results = []
        notices = []
        self._total = sum(
            1 for row in rows if row["enabled"]
            and not (read_only and not (row["kind"] == "builtin" and row["target"] == "estate"))
        )
        self._completed = 0
        self.task.info_set(PROGRESS_DONE_KEY, 0)
        self.task.info_set(PROGRESS_TOTAL_KEY, self._total)
        self.task.info_set(PROGRESS_CURRENT_KEY, "")
        for index, row in enumerate(rows):
            if row["enabled"]:
                self._publish(row, "pending")
            else:
                reason = DISABLED_REASON
                self._publish(row, "off", reason)
                records[index] = self._record(row, "skipped", reason)

        read_only_skipped = []
        for index, row in enumerate(rows):
            if not row["enabled"]:
                continue
            if self._cancelled:
                self._publish(row, "stopped", STOPPED_BEFORE_REASON)
                records[index] = self._record(row, "stopped", STOPPED_BEFORE_REASON)
                continue
            if self._cleanup_failed:
                reason = ("Not started because the previous task did not confirm a safe page: "
                          + self._cleanup_reason)
                self._publish(row, "blocked", reason)
                records[index] = self._record(row, "blocked", reason)
                continue
            if read_only and not (row["kind"] == "builtin" and row["target"] == "estate"):
                reason = READ_ONLY_REASON
                self._publish(row, "skipped", reason)
                records[index] = self._record(row, "skipped", reason)
                read_only_skipped.append(state_key(row))
                continue
            if task_is_disabled(self.task):
                self._cancelled = True
                self._publish(row, "stopped", STOPPED_BEFORE_REASON)
                records[index] = self._record(row, "stopped", STOPPED_BEFORE_REASON)
                continue

            self._publish(row, "running")
            self._set_current(row)
            if row["kind"] == "builtin":
                result, notices_before = self._run_builtin(row)
                notices.extend(notices_before)
            else:
                result = self._run_external(row)

            if result is None:
                # The row was visible as running and became a non-applicable
                # skip or a precondition block; its record was already filled.
                records[index] = self._last_record
                self._set_current()
                continue
            results.append(result)
            state, reason, returned_home = self._outcome(row, result)
            self._publish(row, state, reason)
            records[index] = self._record(row, state, reason, returned_home)
            if state == "completed":
                self._completed += 1
            self._sync_progress()
            self._set_current()
            if result.status == "stopped" or task_is_disabled(self.task):
                self._cancelled = True

        self.task.info_set(PROGRESS_DONE_KEY, self._completed)
        self.task.info_set(PROGRESS_CURRENT_KEY, "")
        if read_only_skipped:
            notices.append("Daily rewards were skipped because Read Only (No Claim) is on. "
                           f"Skipped steps: {', '.join(read_only_skipped)}.")
        return QueueRun(
            results=results, records=records, notices=notices,
            cancelled=self._cancelled, cleanup_failed=self._cleanup_failed,
            cleanup_reason=self._cleanup_reason,
            completed=self._completed, total=self._total,
        )

    # ------------------------------------------------------------------
    # Built-in rows
    # ------------------------------------------------------------------
    def _run_builtin(self, row):
        target = row["target"]
        step = STEP_BY_ID[target]
        module = GROUP_BY_ID[step.group].module
        label = GROUP_BY_ID[step.group].label
        notices = []
        self._last_record = self._record(row, "failed")
        try:
            result = self.task._run_plan_group(step.group, (target,))
        except Exception as error:
            if is_task_cancel(error) or task_is_disabled(self.task):
                self._cancelled = True
                result = self.task._stopped_group_result(module, label, (target,))
            else:
                logger.exception(error)
                reason = f"{type(error).__name__}: {error}"
                result = ModuleResult(
                    module=module, status="failed", success=False, outcome="error",
                    report=(f"{label} stopped after {type(error).__name__}. No retry was made."),
                    reasons={target: reason},
                )
        if result.status != "stopped" and task_is_disabled(self.task):
            self._cancelled = True
            result = self.task._stopped_group_result(module, label, (target,))
        if result.status == "not_applicable":
            reason = ((getattr(result, "reasons", None) or {}).get(target)
                      or result.report or f"{label} was not applicable.")
            self._publish(row, "skipped", reason)
            self._last_record = self._record(row, "skipped", reason, result.returned_home)
            self._total = max(0, self._total - 1)
            self._sync_progress()
            notices.append(result.report or f"{label} was not applicable.")
            return None, notices

        # A runner can say completed without a confirmed safe return.  Keep
        # that as a failed/partial outcome rather than aggregating a false win.
        if result.status == "completed" and (not result.success or result.returned_home is False):
            detail = str(result.report or "").strip()
            reason = "Return to a safe page was not confirmed."
            if detail:
                reason = f"{reason} {detail}"
            result = replace(result, status="failed", success=False, outcome="return_unconfirmed",
                             report=reason, reasons={**dict(result.reasons or {}), target: reason})
        if (result.status in ("failed", "partial", "blocked")
                and not task_is_disabled(self.task)
                and _recently_captured_by_task(self.task) is None):
            reasons = getattr(result, "reasons", None) or {}
            error_text = "; ".join(
                f"{key}: {value}" for key, value in reasons.items() if str(value).strip()
            ) or str(result.report or result.outcome or result.status)
            self.task.capture_failure(
                str(result.report or error_text),
                code=f"daily_{result.module}_{result.status}", error=error_text,
                details={"module": result.module, "status": result.status,
                         "outcome": result.outcome, "reasons": dict(reasons),
                         "report": result.report},
            )
        return result, notices

    @staticmethod
    def _outcome(row, result):
        target = row["target"]
        steps = getattr(result, "steps", None) or {}
        if result.status == "completed" and result.success:
            state = steps.get(target, "completed")
            if state not in ("completed", "partial", "failed", "blocked", "stopped"):
                state = "completed"
        elif result.status == "completed":
            state = "failed"
        else:
            state = steps.get(target, result.status)
            if state == "completed" and result.status != "completed":
                state = result.status
        reasons = getattr(result, "reasons", None) or {}
        reason = str(reasons.get(state_key(row), reasons.get(target, "")) or "").strip()
        if state in ("failed", "blocked", "partial", "stopped") and not reason:
            reason = str(result.report or "").strip() or str(result.outcome or "")
        if state == "completed":
            reason = ""
        return state, reason, result.returned_home

    # ------------------------------------------------------------------
    # External manual tasks
    # ------------------------------------------------------------------
    def _registered(self, task_id):
        executor = getattr(self.task, "executor", None)
        candidates = getattr(executor, "onetime_tasks", None) or []
        return next((item for item in candidates if type(item).__name__ == task_id), None)

    def _external_result(self, row, *, status, success, returned_home, reason, report,
                         outcome="", notes=None):
        key = state_key(row)
        return ModuleResult(
            module=key, status=status, success=success, outcome=outcome or status,
            returned_home=returned_home, claim_confirmed=False,
            notes=list(notes or []), report=report,
            reasons=({key: reason} if reason and status != "completed" else {}),
        )

    def _run_external(self, row):
        target = row["target"]
        title = TASK_BY_ID[target].title_en
        key = state_key(row)
        original = self._registered(target)
        if original is None:
            reason = f"No registered idle manual task {target} is available to reuse."
            return self._external_result(
                row, status="blocked", success=False, returned_home=None,
                reason=reason, report=reason, outcome="not_started",
            )
        if getattr(original, "enabled", True) or getattr(original, "running", True):
            reason = f"The registered manual task {target} is enabled or running; it was not reused."
            return self._external_result(
                row, status="blocked", success=False, returned_home=None,
                reason=reason, report=reason, outcome="not_started",
            )

        parent_info = self.task.info
        snapshot = dict(parent_info) if isinstance(parent_info, dict) else None

        def restore():
            if snapshot is not None:
                parent_info.clear()
                parent_info.update(snapshot)

        def changed_message():
            if isinstance(parent_info, dict):
                return str(parent_info.get("Task Result", "") or "").strip()
            return ""

        try:
            child = borrowed_child(self.task, original)
        except Exception as error:
            restore()
            reason = f"{title} could not be borrowed ({type(error).__name__}: {error})."
            result = self._external_result(row, status="blocked", success=False,
                                           returned_home=None, reason=reason,
                                           report=reason, outcome="not_started")
            return result

        # The borrowed child writes into the parent's info dict.  Remove the
        # previous run's result before it starts so a silent failure can never
        # be attributed the stale text from an earlier execution; the snapshot
        # is restored immediately afterwards.
        if isinstance(parent_info, dict):
            parent_info.pop("Task Result", None)
        value = None
        failure = None
        cancelled_during_child = False
        try:
            value = run_borrowed_child(self.task, child)
        except Exception as error:
            if is_task_cancel(error) or task_is_disabled(self.task):
                cancelled_during_child = True
                failure = ("stopped", "The task was stopped; no further input was sent.")
            else:
                failure = ("error", f"{type(error).__name__}: {error}")
        child_message = changed_message()
        restore()

        if value is None and failure is None:
            if task_is_disabled(self.task) or cancelled_during_child:
                self._cancelled = True
                reason = "The task was stopped before this manual task started."
                result = self._external_result(row, status="stopped", success=False,
                                               returned_home=None, reason=reason,
                                               report=reason, outcome="stopped")
                return result
            reason = f"{title} was not started because foreground preparation or parent ownership was unavailable."
            result = self._external_result(row, status="blocked", success=False,
                                           returned_home=None, reason=reason,
                                           report=reason, outcome="not_started")
            return result
        if cancelled_during_child:
            self._cancelled = True
            state, reason = failure
            result = self._external_result(row, status="stopped", success=False,
                                           returned_home=None, reason=reason,
                                           report=reason, outcome="stopped")
            return result
        if task_is_disabled(self.task):
            self._cancelled = True
            reason = "The task was stopped; no further input was sent."
            result = self._external_result(row, status="stopped", success=False,
                                           returned_home=None, reason=reason,
                                           report=reason, outcome="stopped")
            return result

        if failure is None:
            if value is True:
                original_status, success, outcome = "completed", True, "completed"
                original_reason = ""
                base = f"{title} completed. " + (child_message or "The manual task reported success.")
            else:
                original_status, success, outcome = "failed", False, "failed"
                original_reason = child_message or f"{title} returned {value!r} without a confirmed success."
                base = f"{title} failed: {original_reason}"
        else:
            _, original_reason = failure
            original_status, success, outcome = "failed", False, "error"
            base = f"{title} raised an exception: {original_reason}"

        # Exactly one post-run recovery attempt for a non-stopped manual task,
        # whether the child succeeded or failed.
        try:
            recovery = self.task._queue_leave_page(target)
            home = getattr(recovery, "returned_home", None) is True
            recovery_reason = str(getattr(recovery, "reason", "") or
                                  getattr(recovery, "detail", "") or "").strip()
            if not home and not recovery_reason:
                recovery_reason = "page recovery returned no confirmed safe page."
        except Exception as error:
            if is_task_cancel(error) or task_is_disabled(self.task):
                self._cancelled = True
                reason = "The task was stopped while confirming a safe page; no further input was sent."
                result = self._external_result(row, status="stopped", success=False,
                                               returned_home=False, reason=reason,
                                               report=base + " " + reason, outcome="stopped")
                return result
            home = False
            recovery_reason = f"{type(error).__name__}: {error}"

        if task_is_disabled(self.task):
            # A stop pressed during the recovery attempt must not be reported
            # as a completed row, even if recovery happened to return true.
            self._cancelled = True
            stop_reason = "The task was stopped while confirming a safe page; no further input was sent."
            result = self._external_result(
                row, status="stopped", success=False, returned_home=home,
                reason=original_reason or stop_reason,
                report=base + " " + stop_reason, outcome="stopped",
                notes=[child_message] if child_message else [],
            )
            return result

        if home:
            if success:
                report = base + " Returned to a safe page."
                return self._external_result(row, status="completed", success=True,
                                             returned_home=True, reason="", report=report,
                                             outcome=outcome, notes=[child_message] if child_message else [])
            return self._external_result(row, status="failed", success=False,
                                         returned_home=True, reason=original_reason, report=base,
                                         outcome=outcome, notes=[child_message] if child_message else [])

        self._cleanup_failed = True
        self._cleanup_reason = recovery_reason or "safe page was not confirmed."
        if success and not original_reason:
            original_reason = child_message or f"{title} reported success."
        combined = f"{original_reason} | Return-home not confirmed: {self._cleanup_reason}".strip(" |")
        report = base + f" Return-home was not confirmed: {self._cleanup_reason} No later row was started."
        status = "failed" if success else ("failed" if original_status != "stopped" else "failed")
        return self._external_result(row, status="failed", success=False,
                                     returned_home=False, reason=combined, report=report,
                                     outcome="return_unconfirmed" if success else outcome,
                                     notes=[child_message] if child_message else [])
