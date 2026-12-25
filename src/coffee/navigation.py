"""Fail-closed exit adapter for a Coffee Workshop task re-used by a daily queue.

The manual coffee engine deliberately stops on the receipt page once its claim
limit is reached.  The generic daily page classifier does not know the coffee
receipt or workshop-menu screens, so queued coffee runs need their own page
evidence before the shared recovery driver may send the back key.

This module only classifies pages and delegates every frame read, guard,
action and fresh-frame confirmation to :func:`src.daily_navigation.return_home`.
It never runs or rewrites the coffee engine, never clicks a claim/exit/start
button, and never sleeps or loops on its own.
"""
from __future__ import annotations

from types import MappingProxyType

from src import daily_navigation
from src.coffee import vision
from src.coffee.adapter import reference_frame
from src.coffee.engine import CoffeeExit
from src.task_control import is_task_cancel

COFFEE_RECEIPT = "coffee_receipt"
COFFEE_MENU = "coffee_menu"

# Only these two coffee pages may receive input, and only the semantic back key.
# return_home itself knows the two resting pages (world / main menu) by name;
# they end recovery without any input.  Other default actions are unreachable
# because the classifier below never reports their pages.
WORKSHOP_ACTIONS = MappingProxyType({
    COFFEE_RECEIPT: daily_navigation.BACK,
    COFFEE_MENU: daily_navigation.BACK,
})

# Pages that show an operation is still in progress, a reward is pending, or a
# result/failure overlay is present.  Their calibrated scores are the same ones
# the engine uses for those states.  They must never inherit a menu's back key.
_UNSAFE_MARKERS = (
    ("failed", 0.84),
    ("done", 0.8),
    ("rating", 0.8),
    ("again", 0.78),
    ("claim3", 0.75),
    ("claim", 0.75),
    ("refill", 0.8),
    ("beans", 0.78),
    ("mix", 0.78),
    ("heat", 0.75),
    ("foam", 0.69),
    ("paused", 0.75),
)


def _safe_back_page(scores) -> bool:
    """Return False when an engine-calibrated busy/result marker is present."""
    for key, limit in _UNSAFE_MARKERS:
        if scores(key) > limit:
            return False
    return True


def _receipt(scores) -> bool:
    """The engine's receipt predicate (CoffeeEngine._receipt), unchanged."""
    return (
        scores("exit") > 0.8
        and scores("again") > 0.78
        and scores("claim") <= 0.75
        and scores("claim3") <= 0.75
        and scores("refill") <= 0.8
    )


def _receipt_is_resting(scores) -> bool:
    """Require the receipt predicate and no unrelated busy/result marker.

    ``again`` is part of the receipt itself (it is the exit button), so it is
    the one calibrated marker that cannot also be used as a rejection guard.
    """
    if not _receipt(scores):
        return False
    for key, limit in _UNSAFE_MARKERS:
        if key != "again" and scores(key) > limit:
            return False
    return True


def classify_workshop(frame, *, task=None) -> daily_navigation.PageObservation:
    """Decode one frame into a resting page, a coffee menu/receipt, or unknown.

    Coffee templates need the calibrated 1920x1080 reference, so every frame is
    first converted with the same ``reference_frame`` adapter used by the
    running coffee session.  Invalid frames are unknown.  A frame that matches
    neither a safely backable coffee page nor the shared resting classifier is
    unknown; no default/non-coffee page is accepted as actionable.
    """
    try:
        image = reference_frame(frame)
    except CoffeeExit as error:
        return daily_navigation.PageObservation(daily_navigation.UNKNOWN,
                                                f"invalid_frame: {error}")

    cache = {}

    def scores(key):
        if key not in cache:
            cache[key] = float(vision.match(image, key))
        return cache[key]

    # A receipt is accepted only when it is the engine's receipt and no other
    # busy, reward, result, or failure overlay is readable.  The unsafe loop
    # below then rejects every non-receipt marker before either menu.
    if _receipt_is_resting(scores):
        return daily_navigation.PageObservation(COFFEE_RECEIPT)
    if not _safe_back_page(scores):
        return daily_navigation.PageObservation(daily_navigation.UNKNOWN,
                                                "coffee_busy_or_result")
    if scores("daily") > 0.79:
        return daily_navigation.PageObservation(COFFEE_MENU, "daily")
    if scores("peak") > 0.85 and scores("peakstart") > 0.85:
        return daily_navigation.PageObservation(COFFEE_MENU, "peak")

    # Already home needs no input.  Only the shared resting pages are accepted
    # from the generic classifier; other pages remain unknown here and can
    # never reach a default action through this adapter.
    try:
        observation = daily_navigation.classify_frame(frame, task=task)
    except Exception as error:
        if is_task_cancel(error):
            raise
        return daily_navigation.PageObservation(daily_navigation.UNKNOWN,
                                                "resting_classifier_error")
    page = str(getattr(observation, "page", observation) or "").strip().lower()
    if page in daily_navigation.RESTING_PAGES:
        return daily_navigation.PageObservation(page)
    return daily_navigation.PageObservation(daily_navigation.UNKNOWN)


def leave_workshop(task):
    """Safely back out of the Coffee Workshop using the shared recovery driver.

    Returns the shared ``NavigationResult`` (``returned_home`` and ``reason``
    included).  Success is reported only after the driver observes a fresh
    world/main-menu frame; an unrecognised or busy coffee page receives no
    input.  Task cancellation exceptions propagate unchanged.
    """
    return daily_navigation.return_home(
        task=task,
        classify=lambda image: classify_workshop(image, task=task),
        actions=WORKSHOP_ACTIONS,
    )


__all__ = [
    "COFFEE_RECEIPT",
    "COFFEE_MENU",
    "WORKSHOP_ACTIONS",
    "classify_workshop",
    "leave_workshop",
]
