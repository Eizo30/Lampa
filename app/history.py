import asyncio
import json
import logging
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Literal, Optional
import uuid

from app.models import (
    HistoryListItem,
    MediaHistoryState,
    ProfileHistoryResponse,
    ProfileInfo,
    ProgressEntry,
    ProgressPayload,
)

logger = logging.getLogger(__name__)

PROFILE_COLORS = [
    "#0ea5e9",
    "#10b981",
    "#f59e0b",
    "#8b5cf6",
    "#ec4899",
    "#ef4444",
]

DEFAULT_PROFILE_ID = "default"
DEFAULT_PROFILE_NAME = "Основний"
DEFAULT_PROFILE_COLOR = PROFILE_COLORS[0]

_TRANSLIT_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e", "є": "ye",
    "ж": "zh", "з": "z", "и": "y", "і": "i", "ї": "yi", "й": "i", "к": "k", "л": "l",
    "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ь": "", "ю": "yu",
    "я": "ya", "ы": "y", "э": "e", "ё": "yo", "ъ": "",
}


def slugify_profile_id(name: str) -> str:
    """Convert profile name (including Ukrainian/Cyrillic) into a clean URL-safe ID."""
    lowered = (name or "").strip().lower()
    transliterated = "".join(_TRANSLIT_MAP.get(ch, ch) for ch in lowered)
    slug = re.sub(r"[^a-z0-9]+", "-", transliterated).strip("-")
    if slug:
        return slug[:32]
    return f"profile_{uuid.uuid4().hex[:6]}"


class HistoryStore:
    """Async-safe SQLite store for user profiles and cross-device watch history."""

    def __init__(self, db_path: str = "data/history.db") -> None:
        self._db_path = db_path
        self._lock = asyncio.Lock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        path = Path(self._db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        if not self._initialized:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS profiles (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    color TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS watch_progress (
                    profile_id TEXT NOT NULL,
                    media_id TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    time_sec REAL NOT NULL DEFAULT 0,
                    duration_sec REAL NOT NULL DEFAULT 0,
                    percent INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (profile_id, media_id, item_key)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS media_history (
                    profile_id TEXT NOT NULL,
                    media_id TEXT NOT NULL,
                    media_type TEXT NOT NULL DEFAULT 'movie',
                    title TEXT NOT NULL DEFAULT '',
                    original_title TEXT NOT NULL DEFAULT '',
                    year TEXT NOT NULL DEFAULT '',
                    poster_path TEXT NOT NULL DEFAULT '',
                    backdrop_path TEXT NOT NULL DEFAULT '',
                    last_voice TEXT NOT NULL DEFAULT '',
                    last_season TEXT NOT NULL DEFAULT '',
                    last_episode TEXT NOT NULL DEFAULT '',
                    movie_json TEXT NOT NULL DEFAULT '{}',
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (profile_id, media_id)
                )
                """
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO profiles (id, name, color, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (DEFAULT_PROFILE_ID, DEFAULT_PROFILE_NAME, DEFAULT_PROFILE_COLOR, time.time()),
            )
            conn.commit()
            self._initialized = True
        return conn

    def _get_or_create_profile_sync(
        self,
        conn: sqlite3.Connection,
        profile_id: str,
        name: Optional[str] = None,
        color: Optional[str] = None,
    ) -> ProfileInfo:
        clean_id = slugify_profile_id(profile_id)
        row = conn.execute(
            """
            SELECT p.id, p.name, p.color, COUNT(m.media_id) AS history_count
            FROM profiles p
            LEFT JOIN media_history m ON m.profile_id = p.id
            WHERE p.id = ?
            GROUP BY p.id
            """,
            (clean_id,),
        ).fetchone()
        if row is not None:
            return ProfileInfo(
                id=str(row["id"]),
                name=str(row["name"]),
                color=str(row["color"]),
                history_count=int(row["history_count"]),
            )

        count_row = conn.execute("SELECT COUNT(*) FROM profiles").fetchone()
        idx = int(count_row[0]) if count_row else 0
        chosen_color = (color or "").strip() or PROFILE_COLORS[idx % len(PROFILE_COLORS)]
        chosen_name = (name or "").strip() or (
            DEFAULT_PROFILE_NAME if clean_id == DEFAULT_PROFILE_ID else profile_id.strip() or clean_id
        )
        conn.execute(
            "INSERT OR IGNORE INTO profiles (id, name, color, created_at) VALUES (?, ?, ?, ?)",
            (clean_id, chosen_name, chosen_color, time.time()),
        )
        conn.commit()
        return ProfileInfo(id=clean_id, name=chosen_name, color=chosen_color, history_count=0)

    async def list_profiles(self) -> list[ProfileInfo]:
        async with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT p.id, p.name, p.color, COUNT(m.media_id) AS history_count
                    FROM profiles p
                    LEFT JOIN media_history m ON m.profile_id = p.id
                    GROUP BY p.id
                    ORDER BY p.created_at ASC
                    """
                ).fetchall()
                return [
                    ProfileInfo(
                        id=str(r["id"]),
                        name=str(r["name"]),
                        color=str(r["color"]),
                        history_count=int(r["history_count"]),
                    )
                    for r in rows
                ]
            finally:
                conn.close()

    async def ensure_profile(
        self,
        profile_id: str,
        name: Optional[str] = None,
        color: Optional[str] = None,
    ) -> ProfileInfo:
        async with self._lock:
            conn = self._connect()
            try:
                return self._get_or_create_profile_sync(conn, profile_id, name=name, color=color)
            finally:
                conn.close()

    async def create_profile(
        self,
        name: str,
        profile_id: Optional[str] = None,
        color: Optional[str] = None,
    ) -> ProfileInfo:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Profile name cannot be empty")

        base_slug = slugify_profile_id(profile_id or clean_name)

        async with self._lock:
            conn = self._connect()
            try:
                existing_ids = {
                    str(r["id"])
                    for r in conn.execute("SELECT id FROM profiles").fetchall()
                }
                candidate = base_slug
                suffix = 2
                while candidate in existing_ids:
                    candidate = f"{base_slug}-{suffix}"
                    suffix += 1

                chosen_color = (color or "").strip() or PROFILE_COLORS[len(existing_ids) % len(PROFILE_COLORS)]
                conn.execute(
                    "INSERT INTO profiles (id, name, color, created_at) VALUES (?, ?, ?, ?)",
                    (candidate, clean_name, chosen_color, time.time()),
                )
                conn.commit()
                return ProfileInfo(id=candidate, name=clean_name, color=chosen_color, history_count=0)
            finally:
                conn.close()

    async def upsert_progress(self, profile_id: str, payload: ProgressPayload) -> None:
        now = time.time()
        clean_media_id = payload.media_id.strip()
        clean_item_key = (payload.item_key or "movie").strip() or "movie"
        clamped_percent = max(0, min(100, int(payload.percent)))
        time_sec = max(0.0, float(payload.time))
        duration_sec = max(0.0, float(payload.duration))

        if clamped_percent == 0 and duration_sec > 0 and time_sec > 0:
            clamped_percent = max(0, min(100, round((time_sec / duration_sec) * 100)))

        async with self._lock:
            conn = self._connect()
            try:
                profile = self._get_or_create_profile_sync(conn, profile_id)

                conn.execute(
                    """
                    INSERT INTO watch_progress (
                        profile_id, media_id, item_key, time_sec, duration_sec, percent, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(profile_id, media_id, item_key) DO UPDATE SET
                        time_sec = excluded.time_sec,
                        duration_sec = excluded.duration_sec,
                        percent = excluded.percent,
                        updated_at = excluded.updated_at
                    """,
                    (
                        profile.id,
                        clean_media_id,
                        clean_item_key,
                        time_sec,
                        duration_sec,
                        clamped_percent,
                        now,
                    ),
                )

                existing = conn.execute(
                    """
                    SELECT media_type, title, original_title, year, poster_path, backdrop_path,
                           last_voice, last_season, last_episode, movie_json
                    FROM media_history
                    WHERE profile_id = ? AND media_id = ?
                    """,
                    (profile.id, clean_media_id),
                ).fetchone()

                movie_json_in = (
                    json.dumps(payload.movie_card, ensure_ascii=False)
                    if isinstance(payload.movie_card, dict) and payload.movie_card
                    else ""
                )

                if existing is not None:
                    media_type = payload.media_type or str(existing["media_type"])
                    title = payload.title.strip() or str(existing["title"])
                    original_title = payload.original_title.strip() or str(existing["original_title"])
                    year = payload.year.strip() or str(existing["year"])
                    poster_path = payload.poster_path.strip() or str(existing["poster_path"])
                    backdrop_path = payload.backdrop_path.strip() or str(existing["backdrop_path"])
                    last_voice = payload.last_voice.strip() or str(existing["last_voice"])
                    last_season = payload.last_season.strip() or str(existing["last_season"])
                    last_episode = payload.last_episode.strip() or str(existing["last_episode"])
                    movie_json = movie_json_in or str(existing["movie_json"]) or "{}"
                else:
                    media_type = payload.media_type
                    title = payload.title.strip()
                    original_title = payload.original_title.strip()
                    year = payload.year.strip()
                    poster_path = payload.poster_path.strip()
                    backdrop_path = payload.backdrop_path.strip()
                    last_voice = payload.last_voice.strip()
                    last_season = payload.last_season.strip()
                    last_episode = payload.last_episode.strip()
                    movie_json = movie_json_in or "{}"

                conn.execute(
                    """
                    INSERT INTO media_history (
                        profile_id, media_id, media_type, title, original_title, year,
                        poster_path, backdrop_path, last_voice, last_season, last_episode,
                        movie_json, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(profile_id, media_id) DO UPDATE SET
                        media_type = excluded.media_type,
                        title = excluded.title,
                        original_title = excluded.original_title,
                        year = excluded.year,
                        poster_path = excluded.poster_path,
                        backdrop_path = excluded.backdrop_path,
                        last_voice = excluded.last_voice,
                        last_season = excluded.last_season,
                        last_episode = excluded.last_episode,
                        movie_json = excluded.movie_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        profile.id,
                        clean_media_id,
                        media_type,
                        title,
                        original_title,
                        year,
                        poster_path,
                        backdrop_path,
                        last_voice,
                        last_season,
                        last_episode,
                        movie_json,
                        now,
                    ),
                )
                conn.commit()
            finally:
                conn.close()

    async def get_media_state(self, profile_id: str, media_id: str) -> MediaHistoryState:
        clean_id = slugify_profile_id(profile_id)
        clean_media_id = media_id.strip()

        async with self._lock:
            conn = self._connect()
            try:
                hist_row = conn.execute(
                    """
                    SELECT last_voice, last_season, last_episode
                    FROM media_history
                    WHERE profile_id = ? AND media_id = ?
                    """,
                    (clean_id, clean_media_id),
                ).fetchone()

                prog_rows = conn.execute(
                    """
                    SELECT item_key, time_sec, duration_sec, percent, updated_at
                    FROM watch_progress
                    WHERE profile_id = ? AND media_id = ?
                    """,
                    (clean_id, clean_media_id),
                ).fetchall()

                progress_map = {
                    str(r["item_key"]): ProgressEntry(
                        time=float(r["time_sec"]),
                        duration=float(r["duration_sec"]),
                        percent=int(r["percent"]),
                        updated_at=float(r["updated_at"]),
                    )
                    for r in prog_rows
                }

                return MediaHistoryState(
                    profile_id=clean_id,
                    media_id=clean_media_id,
                    last_voice=str(hist_row["last_voice"]) if hist_row else "",
                    last_season=str(hist_row["last_season"]) if hist_row else "",
                    last_episode=str(hist_row["last_episode"]) if hist_row else "",
                    progress=progress_map,
                )
            finally:
                conn.close()

    async def get_profile_history(
        self,
        profile_id: str,
        limit: int = 50,
    ) -> ProfileHistoryResponse:
        async with self._lock:
            conn = self._connect()
            try:
                profile = self._get_or_create_profile_sync(conn, profile_id)
                rows = conn.execute(
                    """
                    SELECT m.media_id, m.media_type, m.title, m.original_title, m.year,
                           m.poster_path, m.backdrop_path, m.last_voice, m.last_season,
                           m.last_episode, m.movie_json, m.updated_at,
                           COALESCE(
                               (
                                   SELECT wp.percent
                                   FROM watch_progress wp
                                   WHERE wp.profile_id = m.profile_id AND wp.media_id = m.media_id
                                   ORDER BY wp.updated_at DESC
                                   LIMIT 1
                               ),
                               0
                           ) AS latest_percent
                    FROM media_history m
                    WHERE m.profile_id = ?
                    ORDER BY m.updated_at DESC
                    LIMIT ?
                    """,
                    (profile.id, limit),
                ).fetchall()

                items: list[HistoryListItem] = []
                for r in rows:
                    try:
                        raw_card = json.loads(str(r["movie_json"] or "{}"))
                        movie_card = raw_card if isinstance(raw_card, dict) else {}
                    except json.JSONDecodeError:
                        movie_card = {}

                    m_type: Literal["movie", "tv"] = "tv" if str(r["media_type"]) == "tv" else "movie"
                    items.append(
                        HistoryListItem(
                            media_id=str(r["media_id"]),
                            media_type=m_type,
                            title=str(r["title"]),
                            original_title=str(r["original_title"]),
                            year=str(r["year"]),
                            poster_path=str(r["poster_path"]),
                            backdrop_path=str(r["backdrop_path"]),
                            last_voice=str(r["last_voice"]),
                            last_season=str(r["last_season"]),
                            last_episode=str(r["last_episode"]),
                            percent=int(r["latest_percent"]),
                            updated_at=float(r["updated_at"]),
                            movie_card=movie_card,
                        )
                    )

                return ProfileHistoryResponse(profile=profile, items=items)
            finally:
                conn.close()
