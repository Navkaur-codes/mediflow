"""Tiny in-memory sliding-window rate limiter (per client key), plus client-IP resolution.

Good enough for a single instance; swap for Redis when scaling horizontally.
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from threading import Lock

from fastapi import Request


class RateLimiter:
    """Sliding-window limiter. ``allow`` is amortised O(1); memory is bounded by ``max_clients``.

    When the client table is full, the least-recently-seen client is evicted (LRU),
    so a flood of spoofed or fresh addresses can never reset everyone else's quota.
    """

    def __init__(self, limit: int, window_seconds: float = 60.0, max_clients: int = 10_000) -> None:
        self._limit = limit
        self._window = window_seconds
        self._max_clients = max_clients
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                while len(self._hits) >= self._max_clients:
                    self._hits.popitem(last=False)
                hits = self._hits[key] = deque()
            self._hits.move_to_end(key)
            while hits and now - hits[0] >= self._window:
                hits.popleft()
            if len(hits) >= self._limit:
                return False
            hits.append(now)
            return True


def client_ip(request: Request, trust_proxy_headers: bool) -> str:
    """Best-effort client address for rate limiting.

    The socket peer is used unless the app is explicitly configured to sit behind a
    reverse proxy. Even then only the *last* X-Forwarded-For entry is trusted: it was
    appended by our own proxy, whereas earlier entries are client-controlled.
    """
    if trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "")
        last = forwarded.rsplit(",", 1)[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "anonymous"
