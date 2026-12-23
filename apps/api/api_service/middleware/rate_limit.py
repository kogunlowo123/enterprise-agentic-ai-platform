"""Fixed-window rate limiter keyed by tenant and principal.

State is in process memory, which is correct for a single API replica. With
several replicas each enforces the limit independently; the production profile
moves this to the ingress or a shared store.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable


class RateLimiter:
    def __init__(self, limit: int, window_seconds: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._windows: dict[str, tuple[int, int]] = {}

    def check(self, key: str) -> int | None:
        """Count one request. Returns ``None`` if allowed, else seconds to wait."""
        now = self._clock()
        window = int(now // self._window)
        with self._lock:
            current, count = self._windows.get(key, (window, 0))
            if current != window:
                current, count = window, 0
            if count >= self._limit:
                return max(1, int((current + 1) * self._window - now))
            self._windows[key] = (current, count + 1)
            if len(self._windows) > 10_000:
                self._windows = {k: v for k, v in self._windows.items() if v[0] == window}
        return None
