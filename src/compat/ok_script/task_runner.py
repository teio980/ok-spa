"""Run one task instance under the current one-time lifecycle.

ok-script 3.0.31 owns the one-time lifecycle inside
``ok.task.TaskExecutor.execute()`` (``ok/task/TaskExecutor.py:802-863``): it
takes the task from ``next_task()``, sets ``start_time`` / ``running`` /
``current_task``, emits ``communicate.task``, calls ``_prepare_task_for_run``
(which runs ``interaction.on_run()`` for a one-time task), calls ``run()`` and
finally ``disable()`` plus ``task_done``.

There is no public API to run *another* task instance under that lifecycle:

* ``TaskExecutor.submit()`` runs its callable on the executor thread *after*
  the current task finishes, so awaiting it from inside a running task
  deadlocks.
* ``enqueue_onetime_task()`` only appends to the scheduler queue; it runs after
  the task that is queued right now, which is the one asking.
* ``TaskExecutor.next_task()`` picks from ``onetime_tasks`` / ``trigger_tasks``
  and has no "run this task now" form.

A profile step therefore borrows the lifecycle of the task that is already
running: the profile task keeps ``current_task`` (so pause, stop and the
MCP guard keep checking it), while the step reuses its executor thread. The
two framework surfaces that are not public are collected here:

``app_of``
    ``BaseTask.__init__`` stores the app on the private ``_app`` attribute
    with no accessor. ``BaseTask.tr()`` needs it, so a child instance has to be
    built with the same app.

``prepare_foreground``
    ``TaskExecutor._prepare_task_for_run`` is private, but the only thing it
    does for a one-time task is call the public ``executor.interaction.on_run()``;
    that property is used directly so a step starts from a foreground window.

Everything else the step needs (``running``, ``config``, ``info``,
``check_enabled``) is a plain attribute or public method. Contract guards in
``tests/TestCompatTaskRunner.py`` fail if ok-script changes these surfaces.
"""

from __future__ import annotations

from copy import deepcopy


def app_of(task):
    """Return the ok-script app object bound to ``task``.

    ``BaseTask.__init__`` keeps it in ``_app`` (``ok/task/task.py:59-61``) and
    offers no public accessor. Returns ``None`` when the task was built without
    one, which is what the task tests do.
    """

    return getattr(task, "_app", None)


def prepare_foreground(executor) -> bool:
    """Bring the game window forward the way a one-time task run does.

    ``TaskExecutor._prepare_task_for_run`` (``ok/task/TaskExecutor.py:802-812``)
    calls ``interaction.on_run()`` before the first frame so foreground input
    backends such as Pynput can capture. Returns whether the call was possible.
    """

    interaction = getattr(executor, "interaction", None)
    on_run = getattr(interaction, "on_run", None)
    if not callable(on_run):
        return False
    on_run()
    return True


def borrowed_child(parent, original, *, name: str | None = None):
    """Build a dormant child of an already-registered manual task instance.

    The child is not registered, enabled or enqueued.  It borrows the parent's
    executor thread and pause/stop ownership, exactly like a profile step.
    ``original`` must be an idle, disabled registered instance: the child gets
    a deep-copied config snapshot and never edits the manual task's settings.
    The dynamic class keeps the original task's recognisable class name so
    stats and failure diagnostics do not collapse into a generic ``Step``.
    """
    executor = getattr(parent, "executor", None)
    if executor is None or original is None:
        raise ValueError("a borrowed child needs both parent and registered task")
    if getattr(original, "enabled", True) or getattr(original, "running", True):
        raise ValueError("the registered manual task must be idle and disabled")
    method = executor.method

    class Borrowed(type(original)):
        @property
        def enabled(self):
            return bool(parent.enabled) and parent.executor.method is method

    Borrowed.__name__ = name or type(original).__name__
    Borrowed.__qualname__ = Borrowed.__name__
    child = Borrowed(executor, app_of(parent))
    child.config = deepcopy(dict(original.config))
    child.info = parent.info
    child._borrowed_parent = parent
    return child


def run_borrowed_child(parent, child) -> bool | None:
    """Bring the game forward, recheck ownership, then run the borrowed child.

    The parent remains ``executor.current_task`` and owns stop/pause.  A
    disabled parent or a changed input method is rejected before any run;
    cancellation exceptions from the framework propagate to the parent.
    Returns ``None`` when the child was not started (no foreground preparation
    or ownership changed), otherwise the child's own return value unchanged so
    the caller can distinguish "not run" from a task that ran and returned
    ``False``.
    """
    if child is None or getattr(child, "_borrowed_parent", None) is not parent:
        raise ValueError("child was not borrowed from this parent")
    executor = parent.executor
    if not prepare_foreground(executor):
        return None
    if not child.enabled:
        return None
    return child.run()
