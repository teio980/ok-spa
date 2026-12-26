"""One guarded click sequence and its shared timings for game UI clicks.

Every UI click follows the same order: move onto the target, hover, re-check
that the task may still send input, press for a visible game frame, then let
the page settle.  Callers must read the page back afterwards; the click return
value is not proof that it worked.

The former 80/100/350 ms hover/hold/settle timings spent about 0.6 s per click.
The map-travel task showed that a short, guarded click still registers reliably
and feels much more responsive.  The timings now sit between that fast path and
the old heavy-page values.  Hotel reported that a 45 ms press could be lost, so
the hold stays at 80 ms; hover and settle are the parts that were shortened.
Re-calibrate only with real game captures at 2304x1296 (and 1920x1080) if a
particular page starts dropping clicks.

This is a leaf module (no ``src`` imports) so foreground/training/reward click
paths can share the sequence without importing one another.
"""
import time

CLICK_HOVER_SECONDS = 0.03
CLICK_HOLD_SECONDS = 0.08
CLICK_AFTER_SLEEP = 0.06

__all__ = [
    'CLICK_AFTER_SLEEP',
    'CLICK_HOLD_SECONDS',
    'CLICK_HOVER_SECONDS',
    'click_sequence',
    'click_task_relative',
]


def click_sequence(move, sleep, recheck, press, *, after_sleep=None):
    """Run move -> hover -> re-check -> hold -> settle.

    ``move``/``press`` perform the real input; ``press`` receives the shared
    ``down_time`` and ``after_sleep`` keywords.  ``recheck`` runs after the
    hover pause and may raise to abort (foreground guards do) or return a
    decision with ``ok is False`` / literal ``False`` to skip the press.
    Returns whether the press was dispatched.
    """
    move()
    sleep(CLICK_HOVER_SECONDS)
    if recheck is not None:
        decision = recheck()
        if decision is False or getattr(decision, 'ok', True) is False:
            return False
    press(
        down_time=CLICK_HOLD_SECONDS,
        after_sleep=CLICK_AFTER_SLEEP if after_sleep is None else float(after_sleep),
    )
    return True


def click_task_relative(task, x, y, *, recheck=None, after_sleep=None):
    """Guard one relative-coordinate UI click on a task through ok-script APIs.

    The caller remains responsible for any page/OCR read-back after the click.
    ``sleep`` uses the task clock (so it freezes during pause) when available.
    """
    sleep = getattr(task, 'sleep', None)
    if not callable(sleep):
        sleep = time.sleep

    def press(*, down_time, after_sleep):
        task.click_relative(
            x, y, down_time=down_time, after_sleep=after_sleep)

    return click_sequence(
        lambda: task.move_relative(x, y),
        sleep,
        recheck,
        press,
        after_sleep=after_sleep,
    )
