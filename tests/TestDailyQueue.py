"""Stable daily-queue verification entry point.

The implementation cases live in ``tests.TestDailyQueueRuntime`` alongside UI
cases in ``tests.TestDailyQueueUi``.  This module exposes the runtime suite
under the contract's module name without duplicating test code.
"""
from tests.TestDailyQueueRuntime import *  # noqa: F401,F403
