import base64
import json
import logging
import re
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from app.models import Episode, MovieVoice, Season, Subtitle, TvVoice

logger = logging.getLogger(__name__)

STREAM_URL_RE = re.compile(r"https?://[^\s'\"\\<>]+\.(?:m3u8|mp4)(?:\?[^\s'\"\\<>]*)?", re.IGNORECASE)
PLAYERJS_FILE_START_RE = re.compile(r"file\s*:\s*(['\"]\[|\[|['\"][^'\"]+['\"])", re.IGNORECASE)
PLAYERJS_SUBTITLE_RE = re.compile(r"subtitle\s*:\s*['\"]([^'\"]+)['\"]", re.IGNORECASE)
SUBTITLE_TAG_RE = re.compile(r"^\[([^\]]+)\]\s*(https?://.+)$", re.IGNORECASE)
SEASON_TITLE_RE = re.compile(r"(?:сезон|season|\bs\d+\b)", re.IGNORECASE)

# Tortuga regexes (ported from uafilms/core/src/providers/cdn/tortuga/config.ts)
TORTUGA_FBU_RE = re.compile(r"fbu\s*:\s*['\"]([^'\"]+)['\"]", re.IGNORECASE)
TORTUGA_SIGNED_URL_RE = re.compile(
    r"https?://[^/\s\"'()]+\/t\/[A-Za-z0-9_-]+\/([A-Za-z0-9_-]+)\/[A-Za-z0-9._~%+-]+"
)
TORTUGA_SIGNED_PATH_RE = re.compile(r"/t/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/")

RequestFn = Callable[..., Awaitable[Optional[Any]]]


def normalize_ashdi_url(raw_url: str) -> str:
    """Normalize Ashdi stream URLs (fix obfuscated CDN key and strip geoblock)."""
    if not raw_url:
        return ""
    url = raw_url.strip().replace("0yql3tj", "oyql3tj")
    if url.startswith("//"):
        url = "https:" + url

    if "geoblock=" in url:
        parts = urlsplit(url if url.startswith("http") else f"https://{url}")
        qs = parse_qs(parts.query, keep_blank_values=True)
        qs.pop("geoblock", None)
        new_query = urlencode(qs, doseq=True)
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))

    return url


def decode_tortuga(encoded: Optional[str]) -> Optional[str]:
    """Decode XOR-encrypted Tortuga payload (algorithm from tor.core.v3.min.js)."""
    if not encoded or not isinstance(encoded, str) or not encoded.strip():
        return None

    payload = encoded.strip()
    if payload.startswith(("http://", "https://")):
        return payload

    def _try_decode(b64_str: str) -> Optional[str]:
        padded = b64_str + "=" * (-len(b64_str) % 4)
        raw = base64.b64decode(padded)
        if len(raw) < 2:
            return None
        key = raw[0]
        out_bytes = bytes((b ^ ((key + idx * 7 + 13) % 256)) for idx, b in enumerate(raw[1:]))
        text = out_bytes.decode("utf-8", errors="ignore")
        return text if text else None

    try:
        decoded = _try_decode(payload)
        if decoded and (decoded.startswith(("http", "[", "{")) or len(decoded) > 0):
            return decoded

        if payload.endswith("=="):
            decoded_sliced = _try_decode(payload[:-2])
            if decoded_sliced:
                return decoded_sliced
    except Exception:
        return None

    return None


def _parse_fbu_map(html: str) -> dict[str, str]:
    """Decode Tortuga `fbu:` into hash -> canonical URL map."""
    match = TORTUGA_FBU_RE.search(html)
    decoded = decode_tortuga(match.group(1)) if match else None
    if not decoded:
        return {}

    try:
        parsed = json.loads(decoded)
    except json.JSONDecodeError:
        return {}

    if not isinstance(parsed, dict):
        return {}

    return {
        str(k): str(v)
        for k, v in parsed.items()
        if isinstance(v, str) and v.startswith(("http://", "https://"))
    }


def _resolve_tortuga_url(encoded: Optional[str], fbu_map: dict[str, str]) -> Optional[str]:
    decoded = decode_tortuga(encoded)
    if not decoded:
        return None
    if fbu_map:
        decoded = TORTUGA_SIGNED_URL_RE.sub(lambda m: fbu_map.get(m.group(1), m.group(0)), decoded)
    return decoded


_PLAYERJS_TRASH_RUN_RE = re.compile(r"//([A-Za-z0-9+]+={0,2})")
_PLAYERJS_TRASH_CONTENT_RE = re.compile(r"^[a-z]{2,12}_[0-9a-f]{16,64}$", re.IGNORECASE)


def decode_playerjs_hash2(raw: str) -> Optional[str]:
    """Decode Playerjs `#2...` base64 playlist/URL with injected `//<trash>` markers."""
    if not raw or not raw.startswith("#2"):
        return None

    s = raw[2:].replace("\\/", "/")

    def _is_trash(chunk: str) -> bool:
        try:
            padded = chunk + "=" * (-len(chunk) % 4)
            decoded = base64.b64decode(padded).decode("latin1")
            return bool(_PLAYERJS_TRASH_CONTENT_RE.match(decoded))
        except Exception:
            return False

    def _remove_one() -> bool:
        nonlocal s
        runs: list[tuple[int, str]] = []
        pos = 0
        while True:
            match = _PLAYERJS_TRASH_RUN_RE.search(s, pos)
            if not match:
                break
            runs.append((match.start(), match.group(1)))
            pos = match.start() + 1

        for at, run in runs:
            if run.endswith("=") and _is_trash(run):
                s = s[:at] + s[at + 2 + len(run):]
                return True

        for at, run in runs:
            max_len = len(run) - (len(run) % 4)
            for length in range(max_len, 7, -4):
                if _is_trash(run[:length]):
                    s = s[:at] + s[at + 2 + length:]
                    return True

        return False

    for _ in range(200):
        if not _remove_one():
            break

    try:
        padded = s + "=" * (-len(s) % 4)
        out = base64.b64decode(padded).decode("utf-8")
    except Exception:
        return None

    stripped = out.lstrip()
    if stripped.startswith(("[", "{", "http://", "https://")):
        return out
    return None


def extract_playerjs_payload(html_text: str) -> Optional[Any]:
    """Extract and decode Playerjs `file` field (direct URL, `#2` base64, or JSON array)."""
    match = PLAYERJS_FILE_START_RE.search(html_text)
    if not match:
        return None

    token = match.group(1)
    start_idx = match.start(1)

    if token.startswith(("'", '"')) and token.endswith("["):
        json_start = start_idx + 1
        try:
            data, _ = json.JSONDecoder().raw_decode(html_text, json_start)
            return data
        except json.JSONDecodeError:
            return None

    if token.startswith(("'", '"')):
        raw_str = token.strip("'\"")
        if raw_str.startswith("#2"):
            decoded = decode_playerjs_hash2(raw_str)
            if decoded is None:
                return None
            stripped = decoded.lstrip()
            if stripped.startswith(("[", "{")):
                try:
                    return json.loads(decoded)
                except json.JSONDecodeError:
                    return None
            return decoded
        return raw_str

    try:
        data, _ = json.JSONDecoder().raw_decode(html_text, start_idx)
        return data
    except json.JSONDecodeError:
        return None


def parse_playerjs_subtitles(
    html_text: str,
    url_normalizer: Callable[[str], str] = lambda u: u.strip(),
) -> list[Subtitle]:
    """Parse Playerjs `subtitle: "[Укр]https://...vtt,[Eng]https://...vtt"` string."""
    match = PLAYERJS_SUBTITLE_RE.search(html_text)
    if not match:
        return []

    raw_value = match.group(1).strip()
    if not raw_value:
        return []

    subtitles: list[Subtitle] = []
    seen_urls: set[str] = set()

    for part in raw_value.split(","):
        item = part.strip()
        if not item:
            continue

        tag_match = SUBTITLE_TAG_RE.match(item)
        if tag_match:
            label = tag_match.group(1).strip()
            url = url_normalizer(tag_match.group(2).strip())
        elif item.startswith(("http://", "https://", "//")):
            label = "Субтитри"
            url = url_normalizer(item)
        else:
            continue

        if url and url not in seen_urls and url.startswith(("http://", "https://")):
            seen_urls.add(url)
            subtitles.append(Subtitle(label=label, url=url))

    return subtitles


def parse_playerjs_movie_voices(
    html_text: str,
    default_voice: str,
    url_normalizer: Callable[[str], str] = lambda u: u.strip(),
) -> list[MovieVoice]:
    """Parse movie voices from Playerjs HTML."""
    payload = extract_playerjs_payload(html_text)
    if isinstance(payload, str):
        url = url_normalizer(payload)
        if STREAM_URL_RE.match(url):
            return [MovieVoice(name=default_voice, url=url)]
        return []

    if isinstance(payload, list):
        voices: list[MovieVoice] = []
        for entry in payload:
            if isinstance(entry, dict) and entry.get("file"):
                url = url_normalizer(str(entry["file"]))
                if STREAM_URL_RE.match(url):
                    name = str(entry.get("title") or default_voice).strip()
                    voices.append(MovieVoice(name=name, url=url))
        return voices

    return []


def parse_playerjs_tv_voices(
    html_text: str,
    default_voice: str,
    url_normalizer: Callable[[str], str] = lambda u: u.strip(),
) -> list[TvVoice]:
    """Parse 1-, 2-, or 3-level Playerjs TV playlists into TvVoice objects."""
    payload = extract_playerjs_payload(html_text)
    if isinstance(payload, str):
        url = url_normalizer(payload)
        if STREAM_URL_RE.match(url):
            return [
                TvVoice(
                    name=default_voice,
                    seasons=[Season(name="Сезон 1", episodes=[Episode(name="Серія 1", url=url)])],
                )
            ]
        return []

    if not isinstance(payload, list):
        return []

    voices_map: dict[str, dict[str, list[Episode]]] = {}
    loose_episodes: list[Episode] = []

    for top_idx, top in enumerate(payload):
        if not isinstance(top, dict):
            continue

        top_title = str(top.get("title") or f"Сезон {top_idx + 1}").strip()
        top_folder = top.get("folder")

        if isinstance(top_folder, list):
            for sub_idx, sub in enumerate(top_folder):
                if not isinstance(sub, dict):
                    continue

                sub_folder = sub.get("folder")
                sub_file = sub.get("file")

                # 3-level: either (Season -> Voice -> Episodes) or (Voice -> Season -> Episodes)
                if isinstance(sub_folder, list):
                    sub_title = str(sub.get("title") or default_voice).strip()
                    top_is_season = bool(SEASON_TITLE_RE.search(top_title))
                    sub_is_season = bool(SEASON_TITLE_RE.search(sub_title))

                    if sub_is_season and not top_is_season:
                        # Voice (top) -> Season (sub) -> Episodes (e.g. Ashdi)
                        voice_name, season_name = top_title, sub_title
                    else:
                        # Season (top) -> Voice (sub) -> Episodes (e.g. HDVB)
                        voice_name, season_name = sub_title, top_title

                    for ep_idx, ep in enumerate(sub_folder):
                        if isinstance(ep, dict) and ep.get("file"):
                            ep_url = url_normalizer(str(ep["file"]))
                            if not ep_url:
                                continue
                            ep_name = str(ep.get("title") or f"Серія {ep_idx + 1}").strip()
                            voices_map.setdefault(voice_name, {}).setdefault(season_name, []).append(
                                Episode(name=ep_name, url=ep_url)
                            )
                # 2-level: Season -> Episodes
                elif isinstance(sub_file, str) and sub_file.strip():
                    ep_url = url_normalizer(sub_file)
                    if not ep_url:
                        continue
                    ep_name = str(sub.get("title") or f"Серія {sub_idx + 1}").strip()
                    voices_map.setdefault(default_voice, {}).setdefault(top_title, []).append(
                        Episode(name=ep_name, url=ep_url)
                    )
        elif isinstance(top.get("file"), str) and str(top["file"]).strip():
            ep_url = url_normalizer(str(top["file"]))
            if ep_url:
                loose_episodes.append(Episode(name=top_title, url=ep_url))

    if loose_episodes and not voices_map:
        voices_map[default_voice] = {"Сезон 1": loose_episodes}

    return [
        TvVoice(
            name=voice_name,
            seasons=[
                Season(name=season_name, episodes=episodes)
                for season_name, episodes in seasons_dict.items()
            ],
        )
        for voice_name, seasons_dict in voices_map.items()
    ]


def parse_tortuga_html(
    html_text: str,
    default_voice: str,
    media_type: str,
) -> tuple[list[MovieVoice], list[TvVoice]]:
    """Parse Tortuga player HTML (decodes XOR file payload and resolves fbu map)."""
    fbu_map = _parse_fbu_map(html_text)
    payload = extract_playerjs_payload(html_text)

    if isinstance(payload, str):
        resolved = _resolve_tortuga_url(payload, fbu_map)
        if not resolved:
            return [], []
        if resolved.startswith("["):
            try:
                decoded_json = json.loads(resolved)
                if isinstance(decoded_json, list):
                    # Re-parse decoded JSON structure
                    fake_html = f"file: {json.dumps(decoded_json)}"
                    if media_type == "movie":
                        return parse_playerjs_movie_voices(fake_html, default_voice), []
                    return [], parse_playerjs_tv_voices(fake_html, default_voice)
            except json.JSONDecodeError:
                return [], []
        elif STREAM_URL_RE.match(resolved):
            if media_type == "movie":
                return [MovieVoice(name=default_voice, url=resolved)], []
            return [], [
                TvVoice(
                    name=default_voice,
                    seasons=[Season(name="Сезон 1", episodes=[Episode(name="Серія 1", url=resolved)])],
                )
            ]

    if media_type == "movie":
        return parse_playerjs_movie_voices(
            html_text,
            default_voice,
            url_normalizer=lambda u: _resolve_tortuga_url(u, fbu_map) or "",
        ), []
    return [], parse_playerjs_tv_voices(
        html_text,
        default_voice,
        url_normalizer=lambda u: _resolve_tortuga_url(u, fbu_map) or "",
    )


async def extract_from_iframe(
    request_fn: RequestFn,
    iframe_url: str,
    referer: str,
    default_voice: str,
    media_type: str,
) -> tuple[list[MovieVoice], list[TvVoice]]:
    """Fetch a CDN iframe (Ashdi, Tortuga, HDVB, or generic Playerjs) and extract streams."""
    resp = await request_fn("GET", iframe_url, headers={"Referer": referer})
    if resp is None:
        return [], []

    html_text = resp.text or ""
    lower_url = iframe_url.lower()

    if "tortuga" in lower_url:
        return parse_tortuga_html(html_text, default_voice, media_type)

    normalizer = normalize_ashdi_url if "ashdi" in lower_url else (lambda u: u.strip())
    subtitles = parse_playerjs_subtitles(html_text, url_normalizer=normalizer)

    if media_type == "movie":
        voices = parse_playerjs_movie_voices(html_text, default_voice, url_normalizer=normalizer)
        if not voices:
            for m_url in STREAM_URL_RE.findall(html_text):
                clean = normalizer(m_url)
                if clean:
                    voices.append(MovieVoice(name=default_voice, url=clean))
                    break
        if subtitles:
            for v in voices:
                if not v.subtitles:
                    v.subtitles = list(subtitles)
        return voices, []

    tv_voices = parse_playerjs_tv_voices(html_text, default_voice, url_normalizer=normalizer)
    if subtitles:
        for tv in tv_voices:
            for s in tv.seasons:
                for ep in s.episodes:
                    if not ep.subtitles:
                        ep.subtitles = list(subtitles)
    return [], tv_voices
