import asyncio
import time
from typing import Generic, Optional, TypeVar

T = TypeVar("T")


class TTLCache(Generic[T]):
    """Simple async-safe in-memory TTL cache with max size eviction."""

    def __init__(self, ttl_seconds: int = 1200, max_items: int = 512) -> None:
        self._ttl_seconds = max(1, ttl_seconds)
        self._max_items = max(1, max_items)
        self._store: dict[str, tuple[float, T]] = {}
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> Optional[T]:
        """Return cached value if present and not expired, else None."""
        async with self._lock:
            item = self._store.get(key)
            if item is None:
                return None

            expires_at, value = item
            if time.monotonic() >= expires_at:
                del self._store[key]
                return None
            return value

    async def set(self, key: str, value: T) -> None:
        """Store a value with TTL expiration and evict oldest if full."""
        async with self._lock:
            now = time.monotonic()
            # Purge expired entries first
            expired_keys = [k for k, (exp, _) in self._store.items() if now >= exp]
            for k in expired_keys:
                del self._store[k]

            if key not in self._store and len(self._store) >= self._max_items:
                # Evict the entry closest to expiration
                oldest_key = min(self._store.items(), key=lambda item: item[1][0])[0]
                del self._store[oldest_key]

            self._store[key] = (now + self._ttl_seconds, value)

    async def clear(self) -> None:
        """Clear all cached items."""
        async with self._lock:
            self._store.clear()
