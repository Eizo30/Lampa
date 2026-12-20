import logging
from typing import Literal, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.models import MovieResponse, MovieVoice, SearchResponse, TvResponse, TvVoice
from app.parsers.base import BaseParser
from app.parsers.cdn import extract_from_iframe

logger = logging.getLogger(__name__)


class EneyidaParser(BaseParser):
    """Parser for eneyida.tv and its hdvbua.pro / Playerjs embeds."""

    name = "eneyida"

    @property
    def base_url(self) -> str:
        return self.settings.eneyida_domain.rstrip("/")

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
        iframes = self._collect_player_iframes(soup, page_url)

        if media_type == "movie":
            voices: list[MovieVoice] = []
            seen_urls: set[str] = set()
            for label, iframe_url in iframes:
                extracted_movie, _ = await extract_from_iframe(
                    self._request, iframe_url, page_url, label, "movie"
                )
                for mv in extracted_movie:
                    if mv.url not in seen_urls:
                        seen_urls.add(mv.url)
                        voices.append(mv)
            return MovieResponse(voices=voices)

        voices_tv: list[TvVoice] = []
        for label, iframe_url in iframes:
            _, extracted_tv = await extract_from_iframe(
                self._request, iframe_url, page_url, label, "tv"
            )
            voices_tv.extend(extracted_tv)
        return TvResponse(voices=voices_tv)

    async def _find_best_page_url(self, title: str, year: Optional[str]) -> Optional[str]:
        """Search eneyida via DLE search endpoint and select best matching page URL."""
        search_url = f"{self.base_url}/index.php?do=search"
        resp = await self._request(
            "POST",
            search_url,
            data={"do": "search", "subaction": "search", "story": title},
            headers={"Referer": self.base_url + "/"},
        )
        if resp is None:
            return None

        soup = BeautifulSoup(resp.text, "html.parser")
        candidates = soup.select("article.short, div.short, article.short-story, div.movie-item")
        if not candidates:
            candidates = soup.select("a.short_title, .short_title a")

        best_url: Optional[str] = None
        best_score = 0

        for item in candidates[:15]:
            if item.name == "a":
                link = item
                item_text = item.get_text(" ", strip=True)
            else:
                link = item.select_one("a.short_title, .short_title a, h2 a, a[href$='.html']")
                item_text = item.get_text(" ", strip=True)

            if not link or not link.get("href"):
                continue

            href = urljoin(self.base_url + "/", str(link["href"]))
            if "/xfsearch/" in href:
                continue

            title_text = link.get_text(" ", strip=True)
            score = self.score_candidate(title, title_text, item_text, year)

            if score > best_score:
                best_score = score
                best_url = href

        return best_url

    @staticmethod
    def _collect_player_iframes(soup: BeautifulSoup, page_url: str) -> list[tuple[str, str]]:
        """Collect non-trailer player iframe URLs from the media page."""
        results: list[tuple[str, str]] = []
        seen: set[str] = set()

        for iframe in soup.select("iframe[src], iframe[data-src]"):
            src = iframe.get("src") or iframe.get("data-src")
            if not src:
                continue
            abs_url = urljoin(page_url, str(src))
            if "tr=1" in abs_url or "/trailer/" in abs_url or abs_url in seen:
                continue
            seen.add(abs_url)
            label = str(iframe.get("title") or iframe.get("data-voice") or "Українська озвучка").strip()
            results.append((label, abs_url))

        return results
