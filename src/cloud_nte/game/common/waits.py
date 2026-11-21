"""Bounded state-waiting helper shared across browser automation stages."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")


async def wait_until(
    probe: Callable[[], Awaitable[T | None]],
    *,
    timeout: float,
    interval: float = 0.2,
    checkpoint: Callable[[], Awaitable[object]] | None = None,
) -> T | None:
    """Poll `probe` until it returns a non-None value or the bounded timeout expires."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if checkpoint is not None:
            await checkpoint()
        result = await probe()
        if result is not None:
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        await asyncio.sleep(min(interval, remaining))
