"""Persistent, ordered rows for the Daily Automation task queue.

The queue mixes the built-in daily reward steps with a small, explicit
allow-list of standalone manual tasks.  This module is deliberately free of
Qt, ok-script and device imports so the UI and the runner validate the same
data.  Existing installations are migrated in memory from the legacy
``Daily Plan Order`` and per-step switches on first read.  Reading never writes
the configuration; only an explicit ``save_rows`` persists the new queue.
"""
from __future__ import annotations

from dataclasses import dataclass
import copy

from src.daily_plan import DAILY_STEPS, STEP_BY_ID, normalize_order, ORDER_KEY

QUEUE_KEY = "Daily Task Queue"
QUEUE_VERSION_KEY = "Daily Task Queue Version"
QUEUE_VERSION = 1
BUILTIN_PREFIX = "builtin:"
TASK_PREFIX = "task:"
_ROW_FIELDS = {"key", "kind", "target", "enabled"}


@dataclass(frozen=True)
class TaskOption:
    """A manually runnable task that the queue may instantiate."""

    task_id: str
    title_zh: str
    title_en: str

    @property
    def key(self) -> str:
        return TASK_PREFIX + self.task_id


# Only tasks with a verified, reusable run/exit boundary belong here.  Coffee
# is followed by the dedicated workshop exit in the queue runtime.  Training
# and estate already verify their own completion and safe-page exit.  Card and
# hotel currently have no verified contract for leaving their final page, so
# they are deliberately not offered rather than reported as false failures.
TASK_OPTIONS = (
    TaskOption("AutoCoffeeTask", "咖啡工坊", "Coffee Workshop"),
    TaskOption("AutoTrainingTask", "自动历练", "Auto Training"),
    TaskOption("AutoEstateTask", "城市地产收益", "City Estate Income"),
)
TASK_BY_ID = {option.task_id: option for option in TASK_OPTIONS}


def builtin_row(step_id: str, enabled: bool = True) -> dict:
    if step_id not in STEP_BY_ID:
        raise ValueError(f"unknown daily step: {step_id!r}")
    if type(enabled) is not bool:
        raise ValueError("enabled must be a boolean")
    return {"key": BUILTIN_PREFIX + step_id, "kind": "builtin",
            "target": step_id, "enabled": enabled}


def task_row(task_id: str, enabled: bool = True) -> dict:
    if task_id not in TASK_BY_ID:
        raise ValueError(f"unsupported queue task: {task_id!r}")
    if type(enabled) is not bool:
        raise ValueError("enabled must be a boolean")
    return {"key": TASK_PREFIX + task_id, "kind": "task",
            "target": task_id, "enabled": enabled}


def _legacy_bool(value, name: str) -> bool:
    """Read an old persisted switch without treating ``"false"`` as true."""
    if type(value) is bool:
        return value
    if type(value) is str and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    if type(value) is int and value in (0, 1):
        return bool(value)
    raise ValueError(f"legacy switch {name!r} is not a boolean")


def _legacy_rows(config) -> list[dict]:
    order = normalize_order(config.get(ORDER_KEY))
    return [builtin_row(step.id, _legacy_bool(config.get(step.config_key, step.default_enabled),
                                               step.config_key))
            for step in (STEP_BY_ID[step_id] for step_id in order)]


def state_key(row: dict) -> str:
    """Stable row identity, and the suffix used for per-row progress info.

    This is **not** itself an info dictionary key.  The runtime publishes
    ``step_state_key(state_key(row))`` for progress and
    ``step_reason_key(state_key(row))`` for its reason.  Built-in rows thus
    keep historical ``Daily Plan State: <step_id>`` entries; tasks use
    ``Daily Plan State: task:<TaskId>``.
    """
    return row["target"] if row["kind"] == "builtin" else row["key"]


def normalize_rows(value, *, config=None) -> list[dict]:
    """Validate a persisted queue and return fresh dicts; raise ``ValueError``.

    Rows have exactly ``key``, ``kind``, ``target`` and a real boolean
    ``enabled``.  Unknown targets, mismatched keys, duplicate rows and loose
    truthy values are rejected instead of guessed.  ``config`` is accepted
    only for callers of the earlier draft; validation never mutates it.
    """
    if type(value) not in (list, tuple):
        raise ValueError("daily queue must be a list")
    rows, seen = [], set()
    for item in value:
        if type(item) is not dict:
            raise ValueError("queue row must be an object")
        if set(item) != _ROW_FIELDS:
            raise ValueError("queue row must contain only key, kind, target and enabled")
        kind, target, key, enabled = item["kind"], item["target"], item["key"], item["enabled"]
        if type(enabled) is not bool:
            raise ValueError(f"queue row enabled must be a boolean: {key!r}")
        if type(target) is not str or type(key) is not str:
            raise ValueError("queue row key and target must be strings")
        if kind == "builtin" and target in STEP_BY_ID:
            row = builtin_row(target, enabled)
        elif kind == "task" and target in TASK_BY_ID:
            row = task_row(target, enabled)
        else:
            raise ValueError(f"unsupported queue row: {kind!r}/{target!r}")
        if key != row["key"]:
            raise ValueError(f"queue row key does not match its target: {key!r}")
        if row["key"] in seen:
            raise ValueError(f"duplicate queue row: {row['key']}")
        seen.add(row["key"])
        rows.append(row)
    return rows


def load_rows(config) -> tuple[list[dict], str]:
    """Return ``(rows, error)``.  Version 0 is migrated from the legacy plan."""
    raw_version = config.get(QUEUE_VERSION_KEY, 0)
    if type(raw_version) is bool or not isinstance(raw_version, (int, str)):
        return [], "Daily Task Queue Version is invalid."
    try:
        version = int(raw_version)
    except (TypeError, ValueError):
        return [], "Daily Task Queue Version is invalid."
    if version < QUEUE_VERSION:
        try:
            return _legacy_rows(config), ""
        except ValueError as exc:
            return [], str(exc)
    if version > QUEUE_VERSION:
        return [], "Daily Task Queue was saved by a newer version."
    try:
        return normalize_rows(copy.deepcopy(config.get(QUEUE_KEY, []))), ""
    except ValueError as exc:
        return [], str(exc)


def save_rows(config, rows) -> str | None:
    """Validate and persist rows through ok-script's Config ``__setitem__``."""
    try:
        clean = normalize_rows(rows)
    except ValueError as exc:
        return str(exc)
    config[QUEUE_KEY] = clean
    config[QUEUE_VERSION_KEY] = QUEUE_VERSION
    return None


def add_task(rows, task_id: str) -> list[dict]:
    """Append an enabled task row; adding an existing task is a no-op."""
    result = copy.deepcopy(list(rows))
    key = TASK_PREFIX + task_id
    if not any(row["key"] == key for row in result):
        result.append(task_row(task_id))
    return result


def add_builtin(rows, step_id: str) -> list[dict]:
    """Append an enabled built-in row when removed; an existing row is kept."""
    result = copy.deepcopy(list(rows))
    key = BUILTIN_PREFIX + step_id
    if not any(row["key"] == key for row in result):
        result.append(builtin_row(step_id))
    return result


def remove_row(rows, key: str) -> list[dict]:
    return [copy.deepcopy(row) for row in rows if row["key"] != key]


def set_enabled(rows, key: str, enabled: bool) -> list[dict]:
    if type(enabled) is not bool:
        raise ValueError("enabled must be a boolean")
    result = copy.deepcopy(list(rows))
    for row in result:
        if row["key"] == key:
            row["enabled"] = enabled
    return result


def shift_row(rows, key: str, offset: int) -> list[dict]:
    """Move one row by ``offset`` positions, preserving all other rows."""
    if type(offset) is not int:
        raise ValueError("offset must be an integer")
    result = copy.deepcopy(list(rows))
    index = next((i for i, row in enumerate(result) if row["key"] == key), None)
    if index is None:
        return result
    target = max(0, min(len(result) - 1, index + offset))
    if target != index:
        result.insert(target, result.pop(index))
    return result


# Explicit read name shared with the UI.  The tuple layout is identical to
# load_rows: (fresh rows, error text).  Neither function mutates the config.
read_rows = load_rows
