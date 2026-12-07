"""Per-event-loop objects for async clients that bind to the loop they first ran on.

`ChatGoogleGenerativeAI` keeps one async HTTP client per instance, and that client belongs to the event loop that
first used it. A node that runs in a later loop (a separate `asyncio.run`, or a graph resumed after a HITL gate)
then fails with "RuntimeError: Event loop is closed". `PerLoop` builds one object per running loop and reuses it
within that loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Generic, TypeVar
from weakref import WeakKeyDictionary

T = TypeVar("T")


class PerLoop(Generic[T]):
    def __init__(self, build: Callable[[], T]) -> None:
        self._build = build
        self._by_loop: WeakKeyDictionary[asyncio.AbstractEventLoop, T] = WeakKeyDictionary()

    def get(self) -> T:
        """Return this loop's object, building it on first use. Must be called from a coroutine."""
        loop = asyncio.get_running_loop()
        value = self._by_loop.get(loop)
        if value is None:
            value = self._build()
            self._by_loop[loop] = value
        return value
