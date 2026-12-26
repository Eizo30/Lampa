import json
import logging
import re
from typing import Any, Literal, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.models import (
    Episode,
    MovieResponse,
    MovieVoice,
    SearchResponse,
    Season,
    TvResponse,
    TvVoice,
)
from app.parsers.base import BaseParser
from app.parsers.cdn import extract_from_iframe

logger = logging.getLogger(__name__)

# Matches direct .m3u8 or .mp4 URLs inside HTML/JS player configs
STREAM_URL_RE = re.compile(r"https?://[^\s'\"\\<>]+\.(?:m3u8|mp4)(?:\?[^\s'\"\\<>]*)?", re.IGNORECASE)
# Matches Playerjs file: [...] or file: "..."
PLAYERJS_FILE_START_RE = re.compile(r"file\s*:\s*(\[|['\"][^'\"]+['\"])", re.IGNORECASE)


class UakinoParser(BaseParser):
    """Parser for DLE-based Ukrainian sites (uakino) with configurable domain."""

    name = "uakino"

    @property
    def base_url(self) -> str:
        return self.settings.uakino_domain.rstrip("/")

    async def search(
        self,
        title: str,
        year: Optional[str],
        media_type: Literal["movie", "tv"],
    ) -> SearchResponse:
        page_url = await self._find_best_page_url(title, year)
        if not page_url:
            logger.info("[%s] No matching page found for title=%r year=%r", self.name, title, year)
            return MovieResponse(voices=[]) if media_type == "movie" else TvResponse(voices=[])

        resp = await self._request("GET", page_url, headers={"Referer": self.base_url + "/"})
        if resp is None:
            return MovieResponse(voices=[]) if media_type == "movie" else TvResponse(voices=[])

        soup = BeautifulSoup(resp.text, "html.parser")

        if media_type == "movie":
            voices = await self._extract_movie_voices(soup, page_url)
            return MovieResponse(voices=voices)

        voices_tv = await self._extract_tv_voices(soup, page_url)
        return TvResponse(voices=voices_tv)

    async def _find_best_page_url(self, title: str, year: Optional[str]) -> Optional[str]:
        """Search site via DLE search endpoint and pick the best matching item URL."""
        search_url = f"{self.base_url}/index.php?do=search"
        payload = {
            "do": "search",
            "subaction": "search",
            "story": title,
        }
        resp = await self._request(
            "POST",
            search_url,
            data=payload,
            headers={"Referer": self.base_url + "/"},
        )
        if resp is None:
            return None

        soup = BeautifulSoup(resp.text, "html.parser")
        candidates = soup.select("div.ua-card-wrap, div.movie-item, article.short-story, div.short-item")
        if not candidates:
            # Fallback to any anchor inside search results
            candidates = soup.select("a.movie-title, .short-title a")

        best_url: Optional[str] = None
        best_score = 0

        for item in candidates[:15]:
            link = item if item.name == "a" else item.select_one("a.movie-title, .short-title a, a[href]")
            if not link or not link.get("href"):
                continue

            href = urljoin(self.base_url + "/", str(link["href"]))
            item_text = item.get_text(" ", strip=True)
            title_text = link.get_text(" ", strip=True)
            score = self.score_candidate(title, title_text, item_text, year)

            if score > best_score:
                best_score = score
                best_url = href

        return best_url if best_score > 0 else None

    async def _extract_movie_voices(self, soup: BeautifulSoup, page_url: str) -> list[MovieVoice]:
        """Extract direct stream URLs for a movie from iframes or inline Playerjs scripts."""
        voices: list[MovieVoice] = []
        seen_urls: set[str] = set()

        # 1. Check inline scripts for direct stream URLs
        for match in STREAM_URL_RE.findall(str(soup)):
            if match not in seen_urls:
                seen_urls.add(match)
                voices.append(MovieVoice(name="Українська озвучка", url=match))

        # 2. Check player iframes (e.g. Ashdi / Tortuga / HDVB)
        iframes = self._collect_player_iframes(soup, page_url)
        for label, iframe_url in iframes:
            movie_voices, _ = await extract_from_iframe(
                self._request, iframe_url, page_url, label, "movie"
            )
            for mv in movie_voices:
                if mv.url not in seen_urls:
                    seen_urls.add(mv.url)
                    voices.append(mv)
            if not movie_voices:
                extracted = await self._parse_iframe_streams(iframe_url, page_url)
                for stream_name, stream_url in extracted:
                    if stream_url not in seen_urls:
                        seen_urls.add(stream_url)
                        voice_name = stream_name or label or "Український дубляж"
                        voices.append(MovieVoice(name=voice_name, url=stream_url))

        return voices

    async def _extract_tv_voices(self, soup: BeautifulSoup, page_url: str) -> list[TvVoice]:
        """Extract voices -> seasons -> episodes from DLE playlist or player iframes."""
        voices: list[TvVoice] = []

        # 1. Try DLE / uakino AJAX playlist endpoint if news_id is present
        news_id_el = soup.select_one("[data-id], #news_id, input[name='news_id']")
        if news_id_el:
            news_id = news_id_el.get("data-id") or news_id_el.get("value")
            if news_id:
                ajax_url = f"{self.base_url}/engine/ajax/playlists.php"
                resp = await self._request(
                    "GET",
                    ajax_url,
                    params={"news_id": str(news_id), "xfield": "playlist"},
                    headers={"Referer": page_url, "X-Requested-With": "XMLHttpRequest"},
                )
                if resp is not None:
                    parsed = self._parse_dle_playlist_html(resp.text)
                    if parsed:
                        return parsed

        # 2. Fallback: inspect player iframes via CDN extractor or Playerjs JSON
        iframes = self._collect_player_iframes(soup, page_url)
        for label, iframe_url in iframes:
            _, extracted_tv = await extract_from_iframe(
                self._request, iframe_url, page_url, label or "Українська озвучка", "tv"
            )
            if extracted_tv:
                voices.extend(extracted_tv)
                continue
            resp = await self._request("GET", iframe_url, headers={"Referer": page_url})
            if resp is None:
                continue
            tv_voice = self._parse_playerjs_tv_playlist(resp.text, default_voice=label or "Українська озвучка")
            if tv_voice and tv_voice.seasons:
                voices.append(tv_voice)

        return voices

    def _collect_player_iframes(self, soup: BeautifulSoup, page_url: str) -> list[tuple[str, str]]:
        """Collect (label, absolute_url) pairs for embedded video player iframes."""
        results: list[tuple[str, str]] = []
        seen: set[str] = set()

        for iframe in soup.select("iframe[src], iframe[data-src]"):
            src = iframe.get("src") or iframe.get("data-src")
            if not src:
                continue
            abs_url = urljoin(page_url, str(src))
            lower = abs_url.lower()
            if "youtube.com" in lower or "youtu.be" in lower or "/trailer/" in lower or "tr=1" in lower:
                continue
            if abs_url in seen:
                continue
            seen.add(abs_url)
            label = str(iframe.get("title") or iframe.get("data-voice") or "Озвучка").strip()
            results.append((label, abs_url))

        return results

    async def _parse_iframe_streams(self, iframe_url: str, referer: str) -> list[tuple[str, str]]:
        """Fetch an iframe player page and extract direct .m3u8 / .mp4 URLs."""
        resp = await self._request("GET", iframe_url, headers={"Referer": referer})
        if resp is None:
            return []

        streams: list[tuple[str, str]] = []
        for url in STREAM_URL_RE.findall(resp.text):
            streams.append(("Українська озвучка", url))
        return streams

    def _parse_dle_playlist_html(self, raw_text: str) -> list[TvVoice]:
        """Parse DLE playlist AJAX HTML/JSON response into TvVoice objects."""
        html_fragment = raw_text
        try:
            payload = json.loads(raw_text)
            if isinstance(payload, dict) and payload.get("response"):
                html_fragment = str(payload["response"])
        except (json.JSONDecodeError, TypeError):
            pass

        soup = BeautifulSoup(html_fragment, "html.parser")
        voices_map: dict[str, dict[str, list[Episode]]] = {}

        for item in soup.select("li[data-file], [data-file]"):
            file_url = str(item.get("data-file") or "").strip()
            if not file_url or not STREAM_URL_RE.search(file_url):
                continue

            voice_name = str(item.get("data-voice") or "Українська озвучка").strip()
            season_name = str(item.get("data-season") or "Сезон 1").strip()
            ep_name = item.get_text(" ", strip=True) or "Серія"

            voices_map.setdefault(voice_name, {}).setdefault(season_name, []).append(
                Episode(name=ep_name, url=file_url)
            )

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

    def _parse_playerjs_tv_playlist(self, html_text: str, default_voice: str) -> Optional[TvVoice]:
        """Parse Playerjs JSON playlist structure for TV seasons and episodes."""
        match = PLAYERJS_FILE_START_RE.search(html_text)
        if not match:
            return None

        token = match.group(1).strip()
        if token.startswith(("'", '"')):
            direct_url = token.strip("'\"")
            if STREAM_URL_RE.match(direct_url):
                return TvVoice(
                    name=default_voice,
                    seasons=[Season(name="Сезон 1", episodes=[Episode(name="Серія 1", url=direct_url)])],
                )
            return None

        try:
            data, _ = json.JSONDecoder().raw_decode(html_text, match.start(1))
        except json.JSONDecodeError:
            return None

        if not isinstance(data, list):
            return None

        seasons: list[Season] = []
        loose_episodes: list[Episode] = []

        for entry in data:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title") or "Без назви").strip()
            folder = entry.get("folder")
            file_url = entry.get("file")

            if isinstance(folder, list):
                episodes = [
                    Episode(
                        name=str(ep.get("title") or f"Серія {idx + 1}").strip(),
                        url=str(ep.get("file")).strip(),
                    )
                    for idx, ep in enumerate(folder)
                    if isinstance(ep, dict) and ep.get("file")
                ]
                if episodes:
                    seasons.append(Season(name=title, episodes=episodes))
            elif isinstance(file_url, str) and file_url.strip():
                loose_episodes.append(Episode(name=title, url=file_url.strip()))

        if loose_episodes and not seasons:
            seasons.append(Season(name="Сезон 1", episodes=loose_episodes))

        return TvVoice(name=default_voice, seasons=seasons) if seasons else None
