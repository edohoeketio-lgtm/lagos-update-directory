"""
Thread-safe, bounded sliding-window in-memory rate limiter.
Protects POST /api/submissions and sensitive endpoints from spam flooding.
"""
import threading
import time
from collections import defaultdict
from .config import RATE_LIMIT_SUBMISSIONS_PER_HOUR


class RateLimiter:
    def __init__(self, limit: int = 10, window_seconds: int = 3600, max_keys: int = 10000):
        self.limit = max(1, int(limit or 10))
        self.window = max(1, int(window_seconds or 3600))
        self.max_keys = max(1, int(max_keys or 10000))
        self.requests = defaultdict(list)
        self.lock = threading.Lock()
        self._ops = 0

    def _cleanup_stale_locked(self, now: float) -> None:
        cutoff = now - self.window
        stale_keys = []
        for k, timestamps in self.requests.items():
            fresh = [ts for ts in timestamps if ts > cutoff]
            if fresh:
                self.requests[k] = fresh
            else:
                stale_keys.append(k)
        for k in stale_keys:
            del self.requests[k]

        # Enforce hard max_keys bound by evicting oldest-active entries if needed
        if len(self.requests) >= self.max_keys:
            excess = len(self.requests) - self.max_keys + 1
            ordered = sorted(
                self.requests.items(),
                key=lambda item: item[1][-1] if item[1] else 0.0,
            )
            for k, _ in ordered[:excess]:
                del self.requests[k]

    def is_allowed(self, ip: str) -> bool:
        key = str(ip or "unknown")
        now = time.time()
        cutoff = now - self.window

        with self.lock:
            self._ops += 1
            if self._ops % 100 == 0 or (key not in self.requests and len(self.requests) >= self.max_keys):
                self._cleanup_stale_locked(now)

            timestamps = [ts for ts in self.requests.get(key, []) if ts > cutoff]
            if len(timestamps) >= self.limit:
                self.requests[key] = timestamps
                return False

            timestamps.append(now)
            self.requests[key] = timestamps
            return True

    def clear(self) -> None:
        with self.lock:
            self.requests.clear()


limiter = RateLimiter(limit=RATE_LIMIT_SUBMISSIONS_PER_HOUR, window_seconds=3600)

