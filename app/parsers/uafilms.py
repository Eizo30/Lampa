import asyncio
import json
import logging
import time
from typing import Any, Literal, Optional
from urllib.parse import parse_qs, quote, urlencode, urlsplit, urlunsplit

import httpx

from app.config import Settings
from app.models import (
    Episode,
    MovieResponse,
    MovieVoice,
    SearchResponse,
    Season,
    Subtitle,
    TvResponse,
    TvVoice,
)
from app.parsers.base import BaseParser
from app.parsers.cdn import normalize_ashdi_url

logger = logging.getLogger(__name__)


class UafilmsParser(BaseParser):
    """Client for UAFilms OMSS API (https://films.aartzz.pp.ua)."""

    name = "uafilms"

    def __init__(
        self,
        settings: Settings,
        client: Optional[httpx.AsyncClient] = None,
        meta_cache: Optional[Any] = None,
    ) -> None:
        super().__init__(settings, client=None)
        self._httpx_client = client
        self._meta_cache = meta_cache

    @property
    def api_base(self) -> str:
        return self.settings.uafilms_api_url.rstrip("/")

    def _api_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.settings.uafilms_api_key:
            headers["x-api-key"] = self.settings.uafilms_api_key
        return headers

    async def _api_get(
        self,
        path: str,
        params: Optional[dict[str, Any]] = None,
        timeout_seconds: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        url = f"{self.api_base}{path}"
        effective_timeout = timeout_seconds if timeout_seconds is not None else max(self.settings.http_timeout_seconds, 20.0)
        timeout = httpx.Timeout(effective_timeout)

        try:
            if self._httpx_client is not None:
                resp = await self._httpx_client.get(
                    url,
                    headers=self._api_headers(),
                    params=params,
                    timeout=timeout,
                )
            else:
                async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                    resp = await client.get(
                        url,
                        headers=self._api_headers(),
                        params=params,
                    )

            if resp.status_code >= 400:
                logger.warning("[%s] HTTP %s for %s", self.name, resp.status_code, path)
                return None

            data = resp.json()
            return data if isinstance(data, dict) else None
        except httpx.TimeoutException:
            logger.warning("[%s] Timeout requesting %s", self.name, path)
        except Exception as exc:
            logger.warning("[%s] Error requesting %s: %s", self.name, path, exc)
        return None

    @staticmethod
    def _normalize_subtitle_url(url: str) -> str:
        """Replace UAFilms /master.m3u8? subtitle proxy path with direct /subs.vtt?."""
        if "/master.m3u8?" in url:
            return url.replace("/master.m3u8?", "/subs.vtt?", 1)
        return url

    @staticmethod
    def _normalize_stream_url(url: str) -> str:
        """Unwrap direct Ashdi URLs and strip `cors=1` (avoids cors.bwa.workers.dev 429)."""
        clean = (url or "").strip()
        if not clean:
            return ""

        parts = urlsplit(clean)
        netloc_lower = parts.netloc.lower()
        if "films.aartzz.pp.ua" in netloc_lower or ("/master.m3u8" in parts.path and "cors=" in parts.query.lower()):
            qs = parse_qs(parts.query, keep_blank_values=True)
            wrapped_list = qs.get("url")
            if wrapped_list:
                wrapped = wrapped_list[0].strip()
                if wrapped.startswith(("http://", "https://")) and "ashdi.vip" in wrapped.lower():
                    return normalize_ashdi_url(wrapped)
            if "cors" in qs:
                qs.pop("cors", None)
                return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(qs, doseq=True), parts.fragment))

        return clean

    @staticmethod
    def _parse_subtitle_dicts(raw_subs: Any) -> list[tuple[Optional[str], Subtitle]]:
        """Parse raw UAFilms subtitle dicts into (provider_key, Subtitle) tuples."""
        if not isinstance(raw_subs, list):
            return []

        parsed: list[tuple[Optional[str], Subtitle]] = []
        seen_urls: set[str] = set()

        for sub in raw_subs:
            if not isinstance(sub, dict):
                continue
            raw_url = str(sub.get("url") or "").strip()
            sub_url = UafilmsParser._normalize_subtitle_url(raw_url)
            if not sub_url or sub_url in seen_urls:
                continue
            seen_urls.add(sub_url)

            prov = sub.get("provider")
            if isinstance(prov, dict):
                raw_key = prov.get("id") or prov.get("name")
                provider_key = str(raw_key).strip().lower() if raw_key else None
            else:
                provider_key = None

            sub_label = str(sub.get("label") or sub.get("lang") or "Субтитри").strip()
            sub_lang = str(sub.get("lang") or "").strip() or None
            parsed.append((provider_key, Subtitle(label=sub_label, url=sub_url, lang=sub_lang)))

        return parsed

    @staticmethod
    def _source_provider_keys(src: dict[str, Any]) -> set[str]:
        prov = src.get("provider")
        if not isinstance(prov, dict):
            return set()
        keys: set[str] = set()
        for field in ("id", "name"):
            val = prov.get(field)
            if val:
                keys.add(str(val).strip().lower())
        return keys

    @staticmethod
    def _map_sources_to_voices(
        payload: dict[str, Any],
        subtitles: Optional[list[Subtitle]] = None,
    ) -> list[MovieVoice]:
        """Convert UAFilms OMSS `sources` array into MovieVoice entries with per-source subtitles."""
        sources = payload.get("sources")
        if not isinstance(sources, list):
            return []

        payload_subs = UafilmsParser._parse_subtitle_dicts(payload.get("subtitles"))
        fallback_subs = list(subtitles or [])
        voices: list[MovieVoice] = []
        seen_urls: set[str] = set()

        for src in sources:
            if not isinstance(src, dict):
                continue
            if src.get("streamable") is False:
                continue
            url = UafilmsParser._normalize_stream_url(str(src.get("url") or ""))
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)

            provider_name = str((src.get("provider") or {}).get("name") or "UAFilms").strip()
            studio_name = str((src.get("studio") or {}).get("name") or "").strip()
            quality = str(src.get("quality") or "").strip()

            audio_tracks = src.get("audioTracks")
            if not studio_name and isinstance(audio_tracks, list) and audio_tracks:
                studio_name = ", ".join(str(t) for t in audio_tracks[:3])

            parts = [provider_name]
            if studio_name and studio_name.lower() != provider_name.lower():
                parts.append(studio_name)
            label = " · ".join(parts)
            if quality:
                label = f"{label} ({quality})"

            src_keys = UafilmsParser._source_provider_keys(src)
            src_subs: list[Subtitle] = []
            seen_sub_urls: set[str] = set()

            def _add_sub(sub: Subtitle) -> None:
                if sub.url not in seen_sub_urls:
                    seen_sub_urls.add(sub.url)
                    src_subs.append(sub)

            attached = src.get("_subtitles")
            if isinstance(attached, list):
                for sub in attached:
                    if isinstance(sub, Subtitle):
                        _add_sub(sub)

            for _, sub in UafilmsParser._parse_subtitle_dicts(src.get("subtitles")):
                _add_sub(sub)

            for p_key, sub in payload_subs:
                if p_key is None or p_key in src_keys:
                    _add_sub(sub)

            for sub in fallback_subs:
                _add_sub(sub)

            voices.append(MovieVoice(name=label, url=url, subtitles=src_subs))

        counts: dict[str, int] = {}
        for v in voices:
            counts[v.name] = counts.get(v.name, 0) + 1

        seen_idx: dict[str, int] = {}
        for v in voices:
            if counts[v.name] > 1:
                idx = seen_idx.get(v.name, 0) + 1
                seen_idx[v.name] = idx
                v.name = f"{v.name} #{idx}"

        return voices

    async def _resolve_media_id(
        self,
        title: str,
        year: Optional[str],
        media_type: Literal["movie", "tv"],
        tmdb_id: Optional[str] = None,
        imdb_id: Optional[str] = None,
    ) -> Optional[str]:
        if tmdb_id:
            return str(tmdb_id).strip()
        if imdb_id:
            return str(imdb_id).strip()

        data = await self._api_get("/api/search", params={"q": title})
        if not data:
            return None

        items = data.get("results") or data.get("items") or []
        if not isinstance(items, list):
            return None

        target_norm = self.normalize_title(title)
        best_id: Optional[str] = None
        best_score = -1

        for item in items[:15]:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type") or item.get("mediaType")
            if item_type and item_type != media_type:
                continue

            item_id = item.get("id")
            if not item_id:
                continue

            cand_title = str(item.get("title") or item.get("name") or "")
            norm_cand = self.normalize_title(cand_title)
            score = 0
            if norm_cand == target_norm:
                score += 10
            elif target_norm and target_norm in norm_cand:
                score += 5
            if year and str(item.get("year") or "") == str(year):
                score += 4

            if score > best_score:
                best_score = score
                best_id = str(item_id)

        return best_id

    async def _api_get_sse_sources(
        self,
        path: str,
        params: Optional[dict[str, Any]] = None,
        deadline_seconds: Optional[float] = None,
        grace_seconds: Optional[float] = None,
    ) -> tuple[list[dict[str, Any]], list[Subtitle]]:
        """Stream SSE events with a smart grace window after the first source arrives."""
        effective_deadline = (
            deadline_seconds
            if deadline_seconds is not None
            else self.settings.uafilms_sse_deadline_seconds
        )
        effective_grace = (
            grace_seconds
            if grace_seconds is not None
            else self.settings.uafilms_sse_grace_seconds
        )

        url = f"{self.api_base}{path}"
        merged_params = dict(params or {})
        merged_params["sse"] = "1"
        collected: list[dict[str, Any]] = []
        subtitles: list[Subtitle] = []
        seen_sub_urls: set[str] = set()
        deadline = time.monotonic() + effective_deadline
        grace_started = False

        def _append_untagged_subtitle(sub: Subtitle) -> None:
            if sub.url not in seen_sub_urls:
                seen_sub_urls.add(sub.url)
                subtitles.append(sub)

        async def _consume(client: httpx.AsyncClient) -> None:
            nonlocal deadline, grace_started
            async with client.stream(
                "GET",
                url,
                headers=self._api_headers(),
                params=merged_params,
                timeout=httpx.Timeout(effective_deadline + 2.0, read=effective_deadline),
            ) as resp:
                if resp.status_code >= 400:
                    logger.warning("[%s] SSE HTTP %s for %s", self.name, resp.status_code, path)
                    return

                content_type = (resp.headers.get("content-type") or "").lower()
                if "application/json" in content_type:
                    body = await resp.aread()
                    data = json.loads(body)
                    if isinstance(data, dict):
                        parsed_subs = self._parse_subtitle_dicts(data.get("subtitles"))
                        if isinstance(data.get("sources"), list):
                            for raw_src in data["sources"]:
                                if not isinstance(raw_src, dict):
                                    continue
                                src_copy = dict(raw_src)
                                src_keys = self._source_provider_keys(src_copy)
                                src_copy["_subtitles"] = [
                                    sub
                                    for p_key, sub in parsed_subs
                                    if p_key is not None and p_key in src_keys
                                ]
                                collected.append(src_copy)
                        for p_key, sub in parsed_subs:
                            if p_key is None:
                                _append_untagged_subtitle(sub)
                    return

                current_event = ""
                line_iter = resp.aiter_lines()
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        logger.info(
                            "[%s] SSE %s window reached for %s (collected %d sources)",
                            self.name,
                            "grace" if grace_started else "deadline",
                            path,
                            len(collected),
                        )
                        break

                    try:
                        line = await asyncio.wait_for(anext(line_iter), timeout=remaining)
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError:
                        logger.info(
                            "[%s] SSE %s window reached for %s (collected %d sources)",
                            self.name,
                            "grace" if grace_started else "deadline",
                            path,
                            len(collected),
                        )
                        break

                    if not line:
                        current_event = ""
                        continue
                    if line.startswith("event:"):
                        current_event = line[6:].strip().lower()
                        continue
                    if not line.startswith("data:"):
                        continue

                    raw_json = line[5:].strip()
                    if current_event == "complete":
                        break
                    if not raw_json or raw_json == "[DONE]":
                        continue
                    try:
                        event_data = json.loads(raw_json)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(event_data, dict):
                        continue

                    parsed_event_subs = self._parse_subtitle_dicts(event_data.get("subtitles"))
                    event_subs = [sub for _, sub in parsed_event_subs]

                    event_sources: list[dict[str, Any]] = []
                    if isinstance(event_data.get("sources"), list):
                        event_sources = [s for s in event_data["sources"] if isinstance(s, dict)]
                    elif isinstance(event_data.get("source"), dict):
                        event_sources = [event_data["source"]]
                    elif event_data.get("url"):
                        event_sources = [event_data]

                    if event_sources:
                        for raw_src in event_sources:
                            src_copy = dict(raw_src)
                            src_copy["_subtitles"] = list(event_subs)
                            collected.append(src_copy)
                        if not grace_started:
                            grace_started = True
                            deadline = min(deadline, time.monotonic() + effective_grace)
                    elif event_subs:
                        for sub in event_subs:
                            _append_untagged_subtitle(sub)

        try:
            if self._httpx_client is not None:
                await asyncio.wait_for(_consume(self._httpx_client), timeout=effective_deadline + 0.5)
            else:
                async with httpx.AsyncClient(follow_redirects=True) as client:
                    await asyncio.wait_for(_consume(client), timeout=effective_deadline + 0.5)
        except asyncio.TimeoutError:
            logger.info(
                "[%s] SSE deadline %.1fs reached for %s (collected %d sources)",
                self.name,
                effective_deadline,
                path,
                len(collected),
            )
        except Exception as exc:
            logger.warning("[%s] SSE error for %s: %s", self.name, path, exc)

        return collected, subtitles

    async def fetch_tv_metadata(
        self,
        media_id: str,
    ) -> list[Season]:
        """Fetch TMDB-backed seasons and episode metadata (cached 24h when meta_cache is set)."""
        cache_key = f"tv_meta:{media_id}"
        if self._meta_cache is not None:
            cached = await self._meta_cache.get(cache_key)
            if cached is not None:
                return cached

        details = await self._api_get("/api/details", params={"id": media_id, "type": "tv"})
        seasons_meta = (details or {}).get("seasons")
        raw_total = (
            (details or {}).get("numberOfSeasons")
            or (details or {}).get("totalSeasons")
            or (len(seasons_meta) if isinstance(seasons_meta, list) else 0)
            or 1
        )
        total_seasons = max(1, min(int(raw_total), 25))

        season_payloads = await asyncio.gather(
            *(
                self._api_get("/api/season", params={"id": media_id, "season": s_num})
                for s_num in range(1, total_seasons + 1)
            ),
            return_exceptions=True,
        )

        seasons: list[Season] = []
        for s_num, s_data in enumerate(season_payloads, start=1):
            if isinstance(s_data, Exception) or not isinstance(s_data, dict):
                continue
            ep_list = s_data.get("episodes")
            if not isinstance(ep_list, list) or not ep_list:
                continue

            season_title = str(s_data.get("name") or s_data.get("title") or f"Сезон {s_num}").strip()
            episodes: list[Episode] = []
            for ep in ep_list:
                if not isinstance(ep, dict):
                    continue
                ep_num = int(ep.get("episodeNumber") or len(episodes) + 1)
                ep_title = str(ep.get("name") or ep.get("title") or "").strip()
                if ep_title and ep_title.lower() not in (f"серія {ep_num}", f"episode {ep_num}"):
                    formatted_name = (
                        ep_title if ep_title.startswith(f"{ep_num}.") else f"{ep_num}. {ep_title}"
                    )
                else:
                    formatted_name = f"Серія {ep_num}"

                still_url = str(ep.get("stillUrl") or "").strip() or None
                ep_runtime = ep.get("runtime") if isinstance(ep.get("runtime"), int) else None

                episodes.append(
                    Episode(
                        name=formatted_name,
                        url=f"uafilms://tv/{media_id}/{s_num}/{ep_num}",
                        image=still_url,
                        runtime=ep_runtime,
                    )
                )

            if episodes:
                seasons.append(Season(name=season_title, episodes=episodes))

        if seasons and self._meta_cache is not None:
            await self._meta_cache.set(cache_key, seasons)

        return seasons

    async def search(
        self,
        title: str,
        year: Optional[str],
        media_type: Literal["movie", "tv"],
        *,
        tmdb_id: Optional[str] = None,
        imdb_id: Optional[str] = None,
    ) -> SearchResponse:
        if not self.settings.uafilms_api_key:
            return MovieResponse(voices=[]) if media_type == "movie" else TvResponse(voices=[])

        media_id = await self._resolve_media_id(title, year, media_type, tmdb_id=tmdb_id, imdb_id=imdb_id)
        if not media_id:
            logger.info("[%s] Could not resolve media ID for title=%r", self.name, title)
            return MovieResponse(voices=[]) if media_type == "movie" else TvResponse(voices=[])

        if media_type == "movie":
            sources, subtitles = await self._api_get_sse_sources(
                f"/v1/movies/{media_id}",
                params={"platform": "web"},
                deadline_seconds=self.settings.uafilms_sse_deadline_seconds,
                grace_seconds=self.settings.uafilms_sse_grace_seconds,
            )
            return MovieResponse(voices=self._map_sources_to_voices({"sources": sources}, subtitles=subtitles))

        seasons, first_ep_voices = await asyncio.gather(
            self.fetch_tv_metadata(media_id),
            self.resolve_tv_episode(
                media_id,
                1,
                1,
                deadline_seconds=self.settings.uafilms_sse_deadline_seconds,
            ),
        )
        if not seasons:
            return TvResponse(voices=[])

        if not first_ep_voices:
            return TvResponse(
                voices=[TvVoice(name="UAFilms (всі джерела)", seasons=seasons)]
            )

        tv_voices: list[TvVoice] = []
        for voice in first_ep_voices:
            cloned_seasons: list[Season] = []
            for s_idx, season in enumerate(seasons):
                cloned_eps: list[Episode] = []
                for e_idx, ep in enumerate(season.episodes):
                    if s_idx == 0 and e_idx == 0:
                        cloned_eps.append(
                            Episode(
                                name=ep.name,
                                url=voice.url,
                                image=ep.image,
                                runtime=ep.runtime,
                                subtitles=voice.subtitles,
                            )
                        )
                    else:
                        cloned_eps.append(
                            Episode(
                                name=ep.name,
                                url=f"{ep.url}?voice={quote(voice.name, safe='')}",
                                image=ep.image,
                                runtime=ep.runtime,
                                subtitles=ep.subtitles,
                            )
                        )
                cloned_seasons.append(Season(name=season.name, episodes=cloned_eps))
            tv_voices.append(TvVoice(name=voice.name, seasons=cloned_seasons))

        return TvResponse(voices=tv_voices)

    async def resolve_tv_episode(
        self,
        media_id: str,
        season: int,
        episode: int,
        deadline_seconds: Optional[float] = None,
        grace_seconds: Optional[float] = None,
    ) -> list[MovieVoice]:
        """Resolve stream sources for a specific TV episode on demand via SSE."""
        if not self.settings.uafilms_api_key:
            return []
        sources, subtitles = await self._api_get_sse_sources(
            f"/v1/tv/{media_id}/seasons/{season}/episodes/{episode}",
            params={"platform": "web"},
            deadline_seconds=deadline_seconds,
            grace_seconds=grace_seconds,
        )
        return self._map_sources_to_voices({"sources": sources}, subtitles=subtitles)
