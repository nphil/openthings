"""Helpers for tests that wait on the event loop."""

from __future__ import annotations

import asyncio
from collections.abc import Callable


async def until(condition: Callable[[], object], timeout: float = 5.0) -> None:
    """Wait for what a test expects to happen (the timeout only guards against a hang)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    turns = 0
    while not condition():
        if loop.time() > deadline:
            raise AssertionError("the expected event never happened")
        # What only needs the event loop is there after a few turns. After that, work in another thread is
        # what counts, and a loop that never sleeps would take the interpreter away from it.
        turns += 1
        await asyncio.sleep(0 if turns < 200 else 0.005)
