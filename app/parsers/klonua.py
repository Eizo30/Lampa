import logging
import re
from typing import Literal, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.models import MovieResponse, MovieVoice, SearchResponse, TvResponse, TvVoice
from app.parsers.base import BaseParser
from app.parsers.cdn import extract_from_iframe

logger = logging.getLogger(__name__)

_PLAYER_URL_RE = re.compile(
    r"(?:https?:)?//(?:[a-z0-9-]+\.)*(?:ashdi\.vip|tortuga\.[a-z]+|zetvideo\.net|[a-z0-9-]*hdvb[a-z0-9-]*\.[a-z]+)/[^\"'\s<>\\]+",
    re.IGNORECASE,
)
_VOICE_META_RE = re.compile(r"^(?:озвучення|озвучка|переклад|дубляж)\s*:\s*(.+)$", re.IGNORECASE)


class KlonuaParser(BaseParser):
    """Parser for klonua.com (UAFilm / DLE-based)."""

    name = "klonua"

    @property
    def base_url(self) -> str:
        return self.settings.klonua_domain.rstrip("/")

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
        default_label = self._extract_page_voice_label(soup) or "Озвучка"
        iframes = self._extract_iframes(soup, page_url, default_label)

        if media_type == "movie":
            voices: list[MovieVoice] = []
            seen_urls: set[str] = set()
            for label, iframe_url in iframes:
                movie_voices, _ = await extract_from_iframe(
                    self._request, iframe_url, page_url, label, "movie"
                )
                for mv in movie_voices:
                    if mv.url not in seen_urls:
                        seen_urls.add(mv.url)
                        voices.append(mv)
            return MovieResponse(voices=voices)

        tv_voices: list[TvVoice] = []
        for label, iframe_url in iframes:
            _, extracted_tv = await extract_from_iframe(
                self._request, iframe_url, page_url, label, "tv"
            )
            tv_voices.extend(extracted_tv)
        return TvResponse(voices=tv_voices)

    async def _find_best_page_url(self, title: str, year: Optional[str]) -> Optional[str]:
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
        best_url: Optional[str] = None
        best_score = 0

        cards = soup.select(".short-news__small-card, div.short-item, article.short-story, div.movie-item")
        for card in cards[:15]:
            link = card.select_one(".card-title__block a[href], a.short-title, .short-title a, a[href]")
            if not link or not link.get("href"):
                continue
            href = urljoin(self.base_url + "/", str(link["href"]))
            title_text = link.get_text(" ", strip=True)
            item_text = card.get_text(" ", strip=True)

            score = self.score_candidate(title, title_text, item_text, year)
            if score > best_score:
                best_score = score
                best_url = href

        return best_url if best_score > 0 else None

    @staticmethod
    def _extract_page_voice_label(soup: BeautifulSoup) -> Optional[str]:
        for el in soup.select("li, .short-list li, .finfo li, .film-info li"):
            text = el.get_text(" ", strip=True)
            match = _VOICE_META_RE.match(text)
            if match:
                val = match.group(1).strip()
                if val:
                    return val[:60]
        return None

    @staticmethod
    def _extract_iframes(soup: BeautifulSoup, page_url: str, default_label: str) -> list[tuple[str, str]]:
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
            results.append((default_label, abs_url))

        if not results:
            html = str(soup)
            for match in _PLAYER_URL_RE.findall(html):
                abs_url = urljoin(page_url, match)
                lower = abs_url.lower()
                if "/trailer/" in lower or "tr=1" in lower or abs_url in seen:
                    continue
                seen.add(abs_url)
                results.append((default_label, abs_url))

        return results
