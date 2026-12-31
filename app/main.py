import asyncio
from contextlib import asynccontextmanager
import logging
from pathlib import Path
import re
import time
from typing import Literal, Optional
from urllib.parse import quote, urljoin, urlsplit

from curl_cffi.requests import AsyncSession
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
import httpx
from pydantic import TypeAdapter

from app.cache import PersistentTTLCache
from app.config import Settings, get_settings
from app.history import HistoryStore, slugify_profile_id
from app.models import (
    MediaHistoryState,
    MovieResponse,
    MovieVoice,
    ProfileCreate,
    ProfileHistoryResponse,
    ProfileInfo,
    ProfileListResponse,
    ProgressPayload,
    SearchResponse,
    Season,
    TorrentItem,
    TorrentSearchResponse,
    TvResponse,
    TvVoice,
)
from app.torrents import query_jacred, search_torrents
from app.parsers import (
    BaseParser,
    EneyidaParser,
    KlonuaParser,
    MockParser,
    UaflixParser,
    UafilmsParser,
    UakinoParser,
    UaserialsParser,
)

settings = get_settings()

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("lampa_ua_local")

STATIC_DIR = Path(__file__).resolve().parent / "static"
PLUGIN_JS_PATH = STATIC_DIR / "plugin.js"

_search_response_adapter: TypeAdapter[SearchResponse] = TypeAdapter(SearchResponse)
_seasons_list_adapter: TypeAdapter[list[Season]] = TypeAdapter(list[Season])

search_cache: PersistentTTLCache[SearchResponse] = PersistentTTLCache(
    namespace="search_v5",
    serializer=lambda value: _search_response_adapter.dump_json(value).decode("utf-8"),
    deserializer=lambda raw: _search_response_adapter.validate_json(raw),
    ttl_seconds=settings.cache_ttl_seconds,
    max_items=settings.cache_max_items,
    db_path=settings.cache_db_path,
)
episode_cache: PersistentTTLCache[MovieResponse] = PersistentTTLCache(
    namespace="episode_v2",
    serializer=lambda value: value.model_dump_json(),
    deserializer=lambda raw: MovieResponse.model_validate_json(raw),
    ttl_seconds=settings.cache_ttl_seconds,
    max_items=settings.cache_max_items,
    db_path=settings.cache_db_path,
)
tv_meta_cache: PersistentTTLCache[list[Season]] = PersistentTTLCache(
    namespace="tv_meta",
    serializer=lambda value: _seasons_list_adapter.dump_json(value).decode("utf-8"),
    deserializer=lambda raw: _seasons_list_adapter.validate_json(raw),
    ttl_seconds=settings.meta_cache_ttl_seconds,
    max_items=settings.cache_max_items,
    db_path=settings.cache_db_path,
)
torrent_cache: PersistentTTLCache[TorrentSearchResponse] = PersistentTTLCache(
    namespace="torrents_v1",
    serializer=lambda value: value.model_dump_json(),
    deserializer=lambda raw: TorrentSearchResponse.model_validate_json(raw),
    ttl_seconds=settings.torrent_cache_ttl_seconds,
    max_items=settings.cache_max_items,
    db_path=settings.cache_db_path,
)
history_store = HistoryStore(db_path=settings.history_db_path)
_search_locks: dict[str, asyncio.Lock] = {}

_shared_curl_session: Optional[AsyncSession] = None
_shared_httpx_client: Optional[httpx.AsyncClient] = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize and cleanly shut down pooled HTTP clients."""
    global _shared_curl_session, _shared_httpx_client
    _shared_curl_session = AsyncSession(impersonate="chrome")
    _shared_httpx_client = httpx.AsyncClient(
        follow_redirects=True,
        limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
    )
    try:
        yield
    finally:
        if _shared_curl_session is not None:
            await _shared_curl_session.close()
            _shared_curl_session = None
        if _shared_httpx_client is not None:
            await _shared_httpx_client.aclose()
            _shared_httpx_client = None


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="Self-hosted Ukrainian media search backend and Lampa plugin.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests(request: Request, call_next) -> Response:
    """Log incoming HTTP requests with execution duration."""
    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000
    logger.info(
        "%s %s?%s -> %s (%.1f ms)",
        request.method,
        request.url.path,
        request.url.query,
        response.status_code,
        elapsed_ms,
    )
    return response


def _resolve_base_url(request: Request) -> str:
    """Build external base URL from request, respecting reverse-proxy headers."""
    forwarded_proto = request.headers.get("x-forwarded-proto")
    forwarded_host = request.headers.get("x-forwarded-host")
    if forwarded_proto and forwarded_host:
        return f"{forwarded_proto}://{forwarded_host}".rstrip("/")
    return str(request.base_url).rstrip("/")


@app.get("/health")
async def health(cfg: Settings = Depends(get_settings)) -> dict[str, object]:
    """Healthcheck endpoint for Docker / Proxmox monitoring."""
    return {
        "status": "ok",
        "mock": cfg.use_mock,
        "cache_ttl_seconds": cfg.cache_ttl_seconds,
    }


@app.get("/plugin.js")
async def get_plugin_js(
    request: Request,
    profile: Optional[str] = Query(default=None, description="Optional pinned profile ID"),
    cfg: Settings = Depends(get_settings),
) -> Response:
    """Serve Lampa JS plugin with dynamically injected API_URL, PLUGIN_TITLE, and optional DEFAULT_PROFILE."""
    if not PLUGIN_JS_PATH.exists():
        raise HTTPException(status_code=404, detail="plugin.js not found")

    api_url = _resolve_base_url(request)
    parsed_api = urlsplit(api_url)
    derived_torrserver = (
        f"http://{parsed_api.hostname}:8090" if parsed_api.hostname else ""
    )
    torrserver_url = (cfg.torrserver_url or "").strip().rstrip("/") or derived_torrserver
    default_profile = slugify_profile_id(profile) if profile and profile.strip() else ""
    js_template = PLUGIN_JS_PATH.read_text(encoding="utf-8")
    js_rendered = (
        js_template
        .replace("__API_URL__", api_url)
        .replace("__PLUGIN_TITLE__", cfg.plugin_title.replace("'", "\\'"))
        .replace("__DEFAULT_PROFILE__", default_profile.replace("'", "\\'"))
        .replace("__TORRSERVER_URL__", torrserver_url.replace("'", "\\'"))
    )

    return Response(
        content=js_rendered,
        media_type="application/javascript; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


def _extract_first_int(text: str, fallback: int) -> int:
    match = re.search(r"(\d+)", text or "")
    return int(match.group(1)) if match else fallback


def _enrich_tv_voices_with_metadata(
    voices: list[TvVoice],
    uafilms_seasons: list,
) -> None:
    """Enrich episodes from all providers with TMDB titles, stills, and runtimes."""
    if not uafilms_seasons:
        return

    meta_map: dict[tuple[int, int], tuple[str, Optional[str], Optional[int]]] = {}
    for s_idx, season in enumerate(uafilms_seasons):
        s_num = _extract_first_int(season.name, s_idx + 1)
        for e_idx, ep in enumerate(season.episodes):
            e_num = _extract_first_int(ep.name, e_idx + 1)
            meta_map[(s_num, e_num)] = (ep.name, ep.image, ep.runtime)

    for voice in voices:
        for s_idx, season in enumerate(voice.seasons):
            s_num = _extract_first_int(season.name, s_idx + 1)
            for e_idx, ep in enumerate(season.episodes):
                e_num = _extract_first_int(ep.name, e_idx + 1)
                meta = meta_map.get((s_num, e_num))
                if meta is None:
                    continue
                ep_name, ep_image, ep_runtime = meta
                ep.name = ep_name
                if ep.image is None and ep_image:
                    ep.image = ep_image
                if ep.runtime is None and ep_runtime:
                    ep.runtime = ep_runtime


def _disambiguate_voice_names(voices: list) -> None:
    """Append #1, #2, ... to duplicate voice labels while leaving unique names unchanged."""
    counts: dict[str, int] = {}
    for v in voices:
        counts[v.name] = counts.get(v.name, 0) + 1

    seen_idx: dict[str, int] = {}
    for v in voices:
        if counts[v.name] > 1:
            idx = seen_idx.get(v.name, 0) + 1
            seen_idx[v.name] = idx
            v.name = f"{v.name} #{idx}"


async def _run_provider_with_timeout(
    parser: BaseParser,
    coro,
    timeout_seconds: float,
) -> SearchResponse | BaseException:
    try:
        return await asyncio.wait_for(coro, timeout=timeout_seconds)
    except asyncio.TimeoutError:
        logger.warning("Provider %s timed out after %.1fs", parser.name, timeout_seconds)
        return asyncio.TimeoutError(f"{parser.name} exceeded {timeout_seconds:.1f}s")
    except Exception as exc:
        logger.warning("Provider %s failed: %s", parser.name, exc)
        return exc


async def _search_all_providers(
    cfg: Settings,
    title: str,
    year: Optional[str],
    media_type: Literal["movie", "tv"],
    tmdb_id: Optional[str] = None,
    imdb_id: Optional[str] = None,
) -> SearchResponse:
    """Query UAFilms (if key configured) and local providers concurrently with hard timeouts."""
    parsers: list[BaseParser] = []
    if cfg.uafilms_api_key:
        parsers.append(
            UafilmsParser(cfg, client=_shared_httpx_client, meta_cache=tv_meta_cache)
        )
    parsers.extend([
        EneyidaParser(cfg, client=_shared_curl_session),
        UaflixParser(cfg, client=_shared_curl_session),
        UaserialsParser(cfg, client=_shared_curl_session),
        KlonuaParser(cfg, client=_shared_curl_session),
        UakinoParser(cfg, client=_shared_curl_session),
    ])

    tasks = []
    for p in parsers:
        if isinstance(p, UafilmsParser):
            coro = p.search(title, year, media_type, tmdb_id=tmdb_id, imdb_id=imdb_id)
            timeout_s = cfg.uafilms_sse_deadline_seconds + 3.0
        else:
            coro = p.search(title, year, media_type)
            timeout_s = cfg.provider_timeout_seconds
        tasks.append(_run_provider_with_timeout(p, coro, timeout_s))

    responses = await asyncio.gather(*tasks)

    if media_type == "movie":
        merged_movie: list[MovieVoice] = []
        seen_urls: set[str] = set()
        for parser, resp in zip(parsers, responses):
            if isinstance(resp, BaseException) or not isinstance(resp, MovieResponse):
                continue
            for v in resp.voices:
                if v.url not in seen_urls:
                    seen_urls.add(v.url)
                    merged_movie.append(
                        MovieVoice(name=f"[{parser.name}] {v.name}", url=v.url, subtitles=v.subtitles)
                    )
        _disambiguate_voice_names(merged_movie)
        return MovieResponse(voices=merged_movie)

    merged_tv: list[TvVoice] = []
    uafilms_seasons = []
    for parser, resp in zip(parsers, responses):
        if isinstance(resp, BaseException) or not isinstance(resp, TvResponse):
            continue
        if isinstance(parser, UafilmsParser) and resp.voices:
            uafilms_seasons = resp.voices[0].seasons
        for v in resp.voices:
            merged_tv.append(TvVoice(name=f"[{parser.name}] {v.name}", seasons=v.seasons))

    _disambiguate_voice_names(merged_tv)
    if uafilms_seasons:
        _enrich_tv_voices_with_metadata(merged_tv, uafilms_seasons)

    return TvResponse(voices=merged_tv)


def _build_single_parser(cfg: Settings) -> BaseParser:
    if cfg.parser_provider == "uafilms":
        return UafilmsParser(cfg, client=_shared_httpx_client, meta_cache=tv_meta_cache)
    mapping: dict[str, type[BaseParser]] = {
        "eneyida": EneyidaParser,
        "uaflix": UaflixParser,
        "uaserials": UaserialsParser,
        "uakino": UakinoParser,
        "klonua": KlonuaParser,
    }
    parser_cls = mapping.get(cfg.parser_provider, EneyidaParser)
    return parser_cls(cfg, client=_shared_curl_session)


@app.get("/search", response_model=SearchResponse)
async def search_media(
    title: str = Query(..., min_length=1, description="Movie or TV show title"),
    year: Optional[str] = Query(default=None, description="Release year (optional)"),
    type: Literal["movie", "tv"] = Query(..., description="Media type: movie or tv"),
    tmdb_id: Optional[str] = Query(default=None, description="TMDB ID (optional)"),
    imdb_id: Optional[str] = Query(default=None, description="IMDB ID (optional)"),
    cfg: Settings = Depends(get_settings),
) -> SearchResponse:
    """Search Ukrainian streams for a movie or TV series with TTL caching."""
    clean_title = title.strip()
    clean_year = year.strip() if year else None
    clean_tmdb = tmdb_id.strip() if tmdb_id else None
    clean_imdb = imdb_id.strip() if imdb_id else None
    cache_key = f"{type}:{clean_title.lower()}:{clean_year or ''}:{clean_tmdb or ''}"

    cached = await search_cache.get(cache_key)
    if cached is not None:
        logger.info("Cache hit for key=%s", cache_key)
        return cached

    lock = _search_locks.setdefault(cache_key, asyncio.Lock())
    async with lock:
        cached = await search_cache.get(cache_key)
        if cached is not None:
            logger.info("Cache hit (after lock) for key=%s", cache_key)
            return cached

        logger.info("Cache miss for key=%s (mock=%s, provider=%s)", cache_key, cfg.use_mock, cfg.parser_provider)

        try:
            if cfg.use_mock:
                result = await MockParser(cfg).search(clean_title, clean_year, type)
            elif cfg.parser_provider == "auto":
                result = await _search_all_providers(
                    cfg, clean_title, clean_year, type, tmdb_id=clean_tmdb, imdb_id=clean_imdb
                )
            else:
                single = _build_single_parser(cfg)
                if isinstance(single, UafilmsParser):
                    result = await single.search(
                        clean_title, clean_year, type, tmdb_id=clean_tmdb, imdb_id=clean_imdb
                    )
                else:
                    result = await single.search(clean_title, clean_year, type)

            if not result.voices and cfg.mock_fallback_on_empty and not cfg.use_mock:
                logger.info("Empty parser result; falling back to MockParser for key=%s", cache_key)
                result = await MockParser(cfg).search(clean_title, clean_year, type)
        except Exception as exc:
            logger.exception("Unhandled error during search for key=%s: %s", cache_key, exc)
            raise HTTPException(status_code=502, detail="Failed to fetch media sources") from exc

        if result.voices:
            await search_cache.set(cache_key, result)
        return result


def _pick_matching_voice(voices: list[MovieVoice], target_voice: Optional[str]) -> list[MovieVoice]:
    """Return a single matching voice when `target_voice` is specified, with fallback."""
    if not target_voice or not voices:
        return voices

    target_clean = target_voice.strip().lower()
    # 1. Exact match
    for v in voices:
        if v.name.strip().lower() == target_clean:
            return [v]

    # 2. Match by provider/studio prefix (before quality parens)
    target_base = target_clean.split("(")[0].strip()
    for v in voices:
        if target_base and target_base in v.name.strip().lower():
            return [v]

    # 3. Fallback to first available voice so playback still starts in 1 click
    return [voices[0]]


@app.get("/resolve/tv", response_model=MovieResponse)
async def resolve_tv_episode(
    media_id: str = Query(..., min_length=1, description="UAFilms TMDB/IMDB ID"),
    season: int = Query(..., ge=1),
    episode: int = Query(..., ge=1),
    voice: Optional[str] = Query(default=None, description="Preferred voice/source name"),
    cfg: Settings = Depends(get_settings),
) -> MovieResponse:
    """Resolve stream sources for a specific UAFilms TV episode on demand."""
    cache_key = f"uafilms_ep:{media_id}:{season}:{episode}"
    cached = await episode_cache.get(cache_key)
    if cached is not None:
        return MovieResponse(voices=_pick_matching_voice(cached.voices, voice))

    voices = await UafilmsParser(
        cfg, client=_shared_httpx_client, meta_cache=tv_meta_cache
    ).resolve_tv_episode(media_id, season, episode)
    resp = MovieResponse(voices=voices)
    if voices:
        await episode_cache.set(cache_key, resp)
    return MovieResponse(voices=_pick_matching_voice(voices, voice))


def _is_http_url(value: str) -> bool:
    return value.startswith(("http://", "https://"))


def _inject_subtitles_into_m3u8(
    manifest: str,
    base_manifest_url: str,
    sub_entries: list[tuple[str, str, str]],
    proxy_base_url: str,
) -> str:
    """Inject external WebVTT subtitle tracks as #EXT-X-MEDIA:TYPE=SUBTITLES into an HLS manifest."""
    raw_lines = manifest.splitlines()
    resolved_lines: list[str] = []
    for line in raw_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            resolved_lines.append(urljoin(base_manifest_url, stripped))
        else:
            resolved_lines.append(line)

    if not sub_entries:
        return "\n".join(resolved_lines) + "\n"

    if any("TYPE=SUBTITLES" in line.upper() for line in resolved_lines):
        return "\n".join(resolved_lines) + "\n"

    media_lines: list[str] = []
    for idx, (sub_url, sub_label, sub_lang) in enumerate(sub_entries):
        safe_label = sub_label.replace('"', "'").replace("\n", " ").replace("\r", " ").strip() or "Українські"
        safe_lang = sub_lang.replace('"', "").strip() or "uk"
        default_flag = "YES" if idx == 0 else "NO"
        sub_playlist_uri = f"{proxy_base_url}/proxy/subs.m3u8?url={quote(sub_url, safe='')}"
        media_lines.append(
            f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="{safe_label}",'
            f'DEFAULT={default_flag},AUTOSELECT=YES,LANGUAGE="{safe_lang}",URI="{sub_playlist_uri}"'
        )

    is_master = any(line.strip().startswith("#EXT-X-STREAM-INF:") for line in resolved_lines)
    if not is_master:
        wrapped = [
            "#EXTM3U",
            *media_lines,
            '#EXT-X-STREAM-INF:BANDWIDTH=2500000,SUBTITLES="subs"',
            base_manifest_url,
        ]
        return "\n".join(wrapped) + "\n"

    output_lines: list[str] = []
    inserted_media = False
    for line in resolved_lines:
        stripped = line.strip()
        if stripped.startswith("#EXT-X-STREAM-INF:") and "SUBTITLES=" not in stripped.upper():
            output_lines.append(f'{line},SUBTITLES="subs"')
        else:
            output_lines.append(line)

        if not inserted_media and stripped == "#EXTM3U":
            output_lines.extend(media_lines)
            inserted_media = True

    if not inserted_media:
        output_lines = ["#EXTM3U", *media_lines, *output_lines]

    return "\n".join(output_lines) + "\n"


@app.get("/proxy/subs.m3u8")
async def proxy_subs_m3u8(
    url: str = Query(..., min_length=1, description="Direct WebVTT subtitle URL"),
) -> Response:
    """Wrap a single WebVTT subtitle file as a VOD HLS subtitle playlist."""
    clean_url = url.strip()
    if not _is_http_url(clean_url):
        raise HTTPException(status_code=400, detail="Subtitle URL must use http or https")

    playlist = "\n".join([
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        "#EXT-X-TARGETDURATION:10800",
        "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-PLAYLIST-TYPE:VOD",
        "#EXTINF:10800.0,",
        clean_url,
        "#EXT-X-ENDLIST",
        "",
    ])
    return Response(
        content=playlist,
        media_type="application/vnd.apple.mpegurl",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/proxy/master.m3u8")
async def proxy_master_m3u8(
    request: Request,
    url: str = Query(..., min_length=1, description="Source HLS manifest URL"),
    sub: list[str] = Query(default=[], description="External subtitle URLs"),
    label: list[str] = Query(default=[], description="Subtitle display labels"),
    lang: list[str] = Query(default=[], description="Subtitle ISO language codes"),
    cfg: Settings = Depends(get_settings),
) -> Response:
    """Fetch an HLS manifest and inject external WebVTT subtitle tracks for external players."""
    clean_url = url.strip()
    if not _is_http_url(clean_url):
        raise HTTPException(status_code=400, detail="Stream URL must use http or https")

    parsed = urlsplit(clean_url)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    req_headers = {"User-Agent": cfg.user_agent}
    if origin:
        req_headers["Referer"] = f"{origin}/"

    try:
        if _shared_httpx_client is not None:
            resp = await _shared_httpx_client.get(clean_url, headers=req_headers, timeout=12.0)
        else:
            async with httpx.AsyncClient(follow_redirects=True, timeout=12.0) as client:
                resp = await client.get(clean_url, headers=req_headers)
        resp.raise_for_status()
    except Exception as exc:
        logger.warning("Proxy master.m3u8 fetch failed for %s: %s", clean_url, exc)
        raise HTTPException(status_code=502, detail="Failed to fetch source HLS manifest") from exc

    sub_entries: list[tuple[str, str, str]] = []
    for idx, sub_url in enumerate(sub):
        clean_sub = sub_url.strip()
        if not _is_http_url(clean_sub):
            continue
        sub_label = label[idx] if idx < len(label) and label[idx].strip() else "Українські"
        sub_lang = lang[idx] if idx < len(lang) and lang[idx].strip() else "uk"
        sub_entries.append((clean_sub, sub_label, sub_lang))

    rewritten = _inject_subtitles_into_m3u8(
        resp.text,
        str(resp.url),
        sub_entries,
        _resolve_base_url(request),
    )
    return Response(
        content=rewritten,
        media_type="application/vnd.apple.mpegurl",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/profiles", response_model=ProfileListResponse)
async def list_profiles() -> ProfileListResponse:
    """List all watch profiles with history counts."""
    profiles = await history_store.list_profiles()
    return ProfileListResponse(profiles=profiles)


@app.post("/profiles", response_model=ProfileInfo, status_code=201)
async def create_profile(body: ProfileCreate) -> ProfileInfo:
    """Create a new watch profile."""
    try:
        return await history_store.create_profile(
            name=body.name,
            profile_id=body.id,
            color=body.color,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/history/{profile_id}", response_model=ProfileHistoryResponse)
async def get_profile_history(
    profile_id: str,
    limit: int = Query(default=50, ge=1, le=200),
) -> ProfileHistoryResponse:
    """Return recent watch history for a profile (used to sync native Lampa History)."""
    return await history_store.get_profile_history(profile_id, limit=limit)


@app.get("/history/{profile_id}/media/{media_id}", response_model=MediaHistoryState)
async def get_media_history_state(profile_id: str, media_id: str) -> MediaHistoryState:
    """Return synced progress and last voice/season for a single movie or TV show."""
    return await history_store.get_media_state(profile_id, media_id)


@app.post("/history/{profile_id}/progress")
async def save_watch_progress(
    profile_id: str,
    payload: ProgressPayload,
) -> dict[str, str]:
    """Persist playback progress and last selected voice/season for a profile."""
    await history_store.upsert_progress(profile_id, payload)
    return {"status": "ok"}


@app.get("/torrents", response_model=TorrentSearchResponse)
async def get_torrents(
    title: str = Query(..., min_length=1, description="Movie or TV show title"),
    original_title: Optional[str] = Query(default=None, description="Original title (optional)"),
    year: Optional[str] = Query(default=None, description="Release year (optional)"),
    type: Literal["movie", "tv"] = Query(default="movie", description="Media type: movie or tv"),
    uk_only: bool = Query(default=True, description="Filter to Ukrainian releases only"),
    cfg: Settings = Depends(get_settings),
) -> TorrentSearchResponse:
    """Search Ukrainian torrent releases via JacRed with persistent TTL caching."""
    clean_title = title.strip()
    clean_orig = (original_title or "").strip()
    clean_year = (year or "").strip() or None
    cache_key = f"{type}:{clean_title.lower()}:{clean_orig.lower()}:{clean_year or ''}:{int(uk_only)}"

    cached = await torrent_cache.get(cache_key)
    if cached is not None:
        return cached

    items, _, total_found = await search_torrents(
        client=_shared_curl_session,
        jacred_url=cfg.jacred_url,
        title=clean_title,
        original_title=clean_orig,
        year=clean_year,
        media_type=type,
        uk_only=uk_only,
    )
    response = TorrentSearchResponse(
        items=items,
        total_found=total_found,
        ukrainian_only=uk_only,
    )
    if items:
        await torrent_cache.set(cache_key, response)
    return response


@app.get("/api/v2.0/indexers/all/results")
@app.get("/api/v2.0/indexers/status:healthy/results")
async def jackett_results(
    request: Request,
    Query: str = "",
    title: str = "",
    title_original: str = "",
    year: Optional[str] = None,
    is_serial: Optional[str] = None,
    apikey: str = "",
    cfg: Settings = Depends(get_settings),
) -> dict[str, list[dict]]:
    """Jackett-compatible endpoint for Lampa's native Torrents parser (Ukrainian releases prioritized)."""
    categories = request.query_params.getlist("Category[]")
    clean_year = (year or "").strip() or None
    media_type = "tv" if is_serial == "2" else ("movie" if is_serial == "1" else None)

    _, raw_results, _ = await search_torrents(
        client=_shared_curl_session,
        jacred_url=cfg.jacred_url,
        title=title.strip(),
        original_title=title_original.strip(),
        query=Query.strip(),
        year=clean_year,
        media_type=media_type,
        categories=categories or None,
        uk_only=False,
    )
    return {"Results": raw_results}
