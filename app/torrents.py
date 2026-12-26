import asyncio
import logging
import re
from typing import Any, Optional
from urllib.parse import urlencode

from curl_cffi.requests import AsyncSession

from app.models import TorrentItem

logger = logging.getLogger(__name__)

_BTIH_RE = re.compile(r"btih:([a-fA-F0-9]{40}|[a-zA-Z2-7]{32})", re.IGNORECASE)
_UK_TRACKERS = ("toloka", "mazepa", "hurtom")
_UK_LANG_CODES = {"ukr", "uk", "ua"}
_UK_TEXT_RE = re.compile(
    r"(?:\bukr\b|ukrainian|\bукр\b|українськ|dniprofilm|postmodern|le\s*doyen|"
    r"незупиняй|tak\s*treba|цікава\s*ідея|колодій|бабай|суспільне|1\+1|ictv|"
    r"новий\s*канал|toloka|mazepa|hurtom)",
    re.IGNORECASE,
)
_QUALITY_RE = re.compile(r"\b(2160p|4K|UHD|1440p|1080p|720p|480p)\b", re.IGNORECASE)
_HDR_DV_RE = re.compile(r"\b(dolby\s*vision|dovi|dv)\b", re.IGNORECASE)
_HDR10_RE = re.compile(r"\b(hdr10\+?|hdr)\b", re.IGNORECASE)


def format_bytes(size: int) -> str:
    """Format byte size into human-readable MB/GB string."""
    if not size or size <= 0:
        return ""
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(size)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            if unit in ("B", "KB"):
                return f"{int(round(value))} {unit}"
            return f"{value:.1f} {unit}" if value >= 10 else f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{size} B"


def _extract_infohash(raw: dict[str, Any]) -> str:
    magnet = str(raw.get("MagnetUri") or raw.get("Link") or "")
    match = _BTIH_RE.search(magnet)
    if match:
        return match.group(1).lower()
    return magnet.strip().lower() or str(raw.get("Title") or "").strip().lower()


def is_ukrainian_torrent(raw: dict[str, Any]) -> tuple[bool, list[str]]:
    """Detect whether a JacRed/Jackett result contains Ukrainian audio/tracker markers."""
    tracker = str(raw.get("Tracker") or "").lower()
    title = str(raw.get("Title") or "")
    is_uk = any(t in tracker for t in _UK_TRACKERS)
    uk_tracks: list[str] = []

    ffprobe = raw.get("ffprobe")
    if isinstance(ffprobe, list):
        for stream in ffprobe:
            if not isinstance(stream, dict) or stream.get("codec_type") != "audio":
                continue
            tags = stream.get("tags") if isinstance(stream.get("tags"), dict) else {}
            lang = str(tags.get("language") or "").strip().lower()
            track_title = str(tags.get("title") or "").strip()
            if lang in _UK_LANG_CODES or (track_title and _UK_TEXT_RE.search(track_title)):
                is_uk = True
                desc = track_title or str(stream.get("channel_layout") or stream.get("codec_name") or "UKR")
                if desc not in uk_tracks:
                    uk_tracks.append(desc)

    languages = raw.get("languages")
    if isinstance(languages, list):
        for lang_item in languages:
            if str(lang_item).strip().lower() in _UK_LANG_CODES:
                is_uk = True
                break

    info = raw.get("info") if isinstance(raw.get("info"), dict) else {}
    info_voices = info.get("voices") if isinstance(info.get("voices"), list) else []
    combined_voices = " ".join(str(v) for v in info_voices)

    if not is_uk and (_UK_TEXT_RE.search(title) or (combined_voices and _UK_TEXT_RE.search(combined_voices))):
        is_uk = True

    if not uk_tracks and is_uk:
        for v in info_voices:
            sv = str(v).strip()
            if sv and _UK_TEXT_RE.search(sv) and sv not in uk_tracks:
                uk_tracks.append(sv)

    return is_uk, uk_tracks[:4]


def extract_quality_and_hdr(title: str, ffprobe: Optional[list[dict[str, Any]]] = None) -> tuple[str, str]:
    """Extract resolution badge (4K/1080p/720p) and HDR/DV badge."""
    quality = ""
    q_match = _QUALITY_RE.search(title or "")
    if q_match:
        q_raw = q_match.group(1).upper()
        if q_raw in ("2160P", "4K", "UHD"):
            quality = "4K"
        elif q_raw == "1440P":
            quality = "1440p"
        elif q_raw == "1080P":
            quality = "1080p"
        elif q_raw == "720P":
            quality = "720p"
        elif q_raw == "480P":
            quality = "480p"

    if not quality and isinstance(ffprobe, list):
        for stream in ffprobe:
            if isinstance(stream, dict) and stream.get("codec_type") == "video":
                width = int(stream.get("width") or 0)
                height = int(stream.get("height") or 0)
                if width >= 3800 or height >= 2000:
                    quality = "4K"
                elif width >= 1800 or height >= 950:
                    quality = "1080p"
                elif width >= 1200 or height >= 680:
                    quality = "720p"
                elif width >= 700 or height >= 420:
                    quality = "480p"
                break

    hdr = ""
    if _HDR_DV_RE.search(title or ""):
        hdr = "DV"
    else:
        hdr_match = _HDR10_RE.search(title or "")
        if hdr_match:
            hdr = hdr_match.group(1).upper()

    return quality, hdr


def normalize_raw_to_torrent_item(raw: dict[str, Any]) -> Optional[TorrentItem]:
    """Convert a raw JacRed/Jackett dict into a normalized TorrentItem."""
    magnet = str(raw.get("MagnetUri") or raw.get("Link") or "").strip()
    title = str(raw.get("Title") or "").strip()
    if not magnet or not title:
        return None

    ffprobe = raw.get("ffprobe") if isinstance(raw.get("ffprobe"), list) else []
    is_uk, voices = is_ukrainian_torrent(raw)
    quality, hdr = extract_quality_and_hdr(title, ffprobe)
    size = int(raw.get("Size") or 0)
    raw_cats = raw.get("Category")
    categories = [int(c) for c in raw_cats if str(c).isdigit()] if isinstance(raw_cats, list) else []

    return TorrentItem(
        title=title,
        tracker=str(raw.get("Tracker") or "").strip(),
        magnet=magnet,
        size=size,
        size_text=format_bytes(size),
        seeders=int(raw.get("Seeders") or 0),
        peers=int(raw.get("Peers") or 0),
        quality=quality,
        hdr=hdr,
        voices=voices,
        ukrainian=is_uk,
        publish_date=str(raw.get("PublishDate") or "").strip(),
        details=str(raw.get("Details") or "").strip(),
        category=categories,
        ffprobe=ffprobe,
    )


def _rank_key(raw: dict[str, Any]) -> tuple[int, int, int]:
    is_uk, _ = is_ukrainian_torrent(raw)
    tracker = str(raw.get("Tracker") or "").lower()
    is_ua_tracker = 1 if any(t in tracker for t in _UK_TRACKERS) else 0
    seeders = int(raw.get("Seeders") or 0)
    return (1 if is_uk else 0, is_ua_tracker, seeders)


async def _fetch_jacred_once(
    session: AsyncSession,
    jacred_url: str,
    query: str,
    year: Optional[str] = None,
    categories: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"apikey": "", "Query": query}
    if year:
        params["year"] = str(year)
    base = jacred_url.rstrip("/")
    url = f"{base}/api/v2.0/indexers/all/results?{urlencode(params)}"
    if categories:
        for cat in categories:
            url += f"&Category[]={cat}"

    headers = {"Accept-Language": "uk-UA,uk;q=0.9"}
    try:
        resp = await session.get(url, headers=headers, timeout=10.0)
    except Exception as exc:
        if "certificate" in str(exc).lower() or "ssl" in str(exc).lower():
            try:
                resp = await session.get(url, headers=headers, timeout=10.0, verify=False)
            except Exception as exc2:
                logger.warning("[jacred] Request failed for %r: %s", query, exc2)
                return []
        else:
            logger.warning("[jacred] Request failed for %r: %s", query, exc)
            return []

    if resp.status_code != 200:
        logger.warning("[jacred] HTTP %s for query=%r", resp.status_code, query)
        return []

    try:
        payload = resp.json()
    except Exception:
        return []

    results = payload.get("Results") if isinstance(payload, dict) else None
    return results if isinstance(results, list) else []


async def query_jacred(
    client: Optional[AsyncSession],
    jacred_url: str,
    query: str = "",
    title: str = "",
    title_original: str = "",
    year: Optional[str] = None,
    is_serial: Optional[str] = None,
    categories: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    """Query JacRed concurrently by Ukrainian and original titles and deduplicate by infohash."""
    search_terms: list[str] = []
    seen_lower: set[str] = set()
    for term in (title, title_original, query):
        cleaned = (term or "").strip()
        if cleaned and cleaned.lower() not in seen_lower:
            seen_lower.add(cleaned.lower())
            search_terms.append(cleaned)

    if not search_terms:
        return []

    async def _run_with_session(session: AsyncSession) -> list[dict[str, Any]]:
        tasks = [
            _fetch_jacred_once(session, jacred_url, term, year=year, categories=categories)
            for term in search_terms[:2]
        ]
        batches = await asyncio.gather(*tasks, return_exceptions=True)

        merged: dict[str, dict[str, Any]] = {}
        for batch in batches:
            if not isinstance(batch, list):
                continue
            for raw in batch:
                if not isinstance(raw, dict):
                    continue
                if year:
                    t_str = str(raw.get("Title") or "")
                    pub = str(raw.get("PublishDate") or "")
                    # Soft filter: only drop if a clearly different 4-digit year range is absent
                    if t_str and re.search(r"\b(19|20)\d{2}\b", t_str):
                        if str(year) not in t_str and not pub.startswith(str(year)):
                            # Allow multi-year ranges like (2011-2016)
                            continue
                key = _extract_infohash(raw)
                prev = merged.get(key)
                if prev is None:
                    merged[key] = raw
                else:
                    prev_score = (int(bool(prev.get("ffprobe"))), int(prev.get("Seeders") or 0))
                    new_score = (int(bool(raw.get("ffprobe"))), int(raw.get("Seeders") or 0))
                    if new_score > prev_score:
                        merged[key] = raw

        items = list(merged.values())
        items.sort(key=_rank_key, reverse=True)
        return items

    if client is not None:
        return await _run_with_session(client)

    async with AsyncSession(impersonate="chrome") as temp_session:
        return await _run_with_session(temp_session)


async def search_torrents(
    client: Optional[AsyncSession],
    jacred_url: str,
    title: str = "",
    original_title: str = "",
    query: str = "",
    year: Optional[str] = None,
    media_type: Optional[str] = None,
    categories: Optional[list[str]] = None,
    uk_only: bool = True,
) -> tuple[list[TorrentItem], list[dict[str, Any]], int]:
    """Search and rank Ukrainian torrents; returns (items, raw_results, total_found)."""
    raw_all = await query_jacred(
        client=client,
        jacred_url=jacred_url,
        query=query,
        title=title,
        title_original=original_title,
        year=year,
        is_serial="2" if media_type == "tv" else "1" if media_type == "movie" else None,
        categories=categories,
    )
    total_found = len(raw_all)
    uk_raw = [r for r in raw_all if is_ukrainian_torrent(r)[0]]
    chosen_raw = uk_raw if (uk_only or uk_raw) else raw_all

    items: list[TorrentItem] = []
    for raw in chosen_raw:
        item = normalize_raw_to_torrent_item(raw)
        if item is not None:
            items.append(item)

    return items, (uk_raw if uk_raw else raw_all), total_found
