import asyncio
import logging
from pathlib import Path
import sqlite3
import time
from typing import Callable, Generic, Optional, TypeVar

logger = logging.getLogger(__name__)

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


class PersistentTTLCache(Generic[T]):
    """Async-safe L1 in-memory TTL cache backed by SQLite (L2) across restarts."""

    def __init__(
        self,
        namespace: str,
        serializer: Callable[[T], str],
        deserializer: Callable[[str], T],
        ttl_seconds: int = 3600,
        max_items: int = 512,
        db_path: Optional[str] = None,
    ) -> None:
        self._namespace = namespace
        self._serializer = serializer
        self._deserializer = deserializer
        self._ttl_seconds = max(1, ttl_seconds)
        self._max_items = max(1, max_items)
        self._db_path = (db_path or "").strip() or None
        self._store: dict[str, tuple[float, T]] = {}
        self._lock = asyncio.Lock()
        self._initialized = False

    def _ensure_db(self) -> Optional[sqlite3.Connection]:
        if not self._db_path:
            return None
        try:
            path = Path(self._db_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(path), timeout=5.0)
            if not self._initialized:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS cache_entries (
                        namespace TEXT NOT NULL,
                        key TEXT NOT NULL,
                        expires_at REAL NOT NULL,
                        payload TEXT NOT NULL,
                        PRIMARY KEY (namespace, key)
                    )
                    """
                )
                conn.commit()
                self._initialized = True
            return conn
        except Exception as exc:
            logger.warning("SQLite cache init failed (%s): %s", self._db_path, exc)
            return None

    async def get(self, key: str) -> Optional[T]:
        """Return cached value from L1 memory or L2 SQLite if unexpired."""
        async with self._lock:
            now = time.time()
            item = self._store.get(key)
            if item is not None:
                expires_at, value = item
                if now < expires_at:
                    return value
                del self._store[key]

            if not self._db_path:
                return None

            conn = self._ensure_db()
            if conn is None:
                return None

            try:
                row = conn.execute(
                    "SELECT expires_at, payload FROM cache_entries WHERE namespace = ? AND key = ?",
                    (self._namespace, key),
                ).fetchone()
                if row is None:
                    return None

                expires_at, payload = float(row[0]), str(row[1])
                if now >= expires_at:
                    conn.execute(
                        "DELETE FROM cache_entries WHERE namespace = ? AND key = ?",
                        (self._namespace, key),
                    )
                    conn.commit()
                    return None

                value = self._deserializer(payload)
                self._evict_l1_if_needed(now, incoming_key=key)
                self._store[key] = (expires_at, value)
                return value
            except Exception as exc:
                logger.warning("SQLite cache get failed for %s:%s: %s", self._namespace, key, exc)
                return None
            finally:
                conn.close()

    def _evict_l1_if_needed(self, now: float, incoming_key: str) -> None:
        expired_keys = [k for k, (exp, _) in self._store.items() if now >= exp]
        for k in expired_keys:
            del self._store[k]
        if incoming_key not in self._store and len(self._store) >= self._max_items:
            oldest_key = min(self._store.items(), key=lambda item: item[1][0])[0]
            del self._store[oldest_key]

    async def set(self, key: str, value: T) -> None:
        """Store a value in L1 memory and persist to L2 SQLite with wall-clock TTL."""
        async with self._lock:
            now = time.time()
            expires_at = now + self._ttl_seconds
            self._evict_l1_if_needed(now, incoming_key=key)
            self._store[key] = (expires_at, value)

            if not self._db_path:
                return

            conn = self._ensure_db()
            if conn is None:
                return

            try:
                payload = self._serializer(value)
                conn.execute(
                    "DELETE FROM cache_entries WHERE namespace = ? AND expires_at <= ?",
                    (self._namespace, now),
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO cache_entries (namespace, key, expires_at, payload)
                    VALUES (?, ?, ?, ?)
                    """,
                    (self._namespace, key, expires_at, payload),
                )
                conn.commit()
            except Exception as exc:
                logger.warning("SQLite cache set failed for %s:%s: %s", self._namespace, key, exc)
            finally:
                conn.close()

    async def clear(self) -> None:
        """Clear L1 memory and delete this namespace from SQLite."""
        async with self._lock:
            self._store.clear()
            if not self._db_path:
                return
            conn = self._ensure_db()
            if conn is None:
                return
            try:
                conn.execute("DELETE FROM cache_entries WHERE namespace = ?", (self._namespace,))
                conn.commit()
            except Exception as exc:
                logger.warning("SQLite cache clear failed for %s: %s", self._namespace, exc)
            finally:
                conn.close()
