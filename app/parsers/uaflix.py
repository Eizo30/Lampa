import logging
from typing import Literal, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.models import MovieResponse, MovieVoice, SearchResponse, TvResponse, TvVoice
from app.parsers.base import BaseParser
from app.parsers.cdn import extract_from_iframe

logger = logging.getLogger(__name__)


class UaflixParser(BaseParser):
    """Parser for uafix.net (ported from uafilms/core)."""

    name = "uaflix"

    @property
    def base_url(self) -> str:
        return self.settings.uaflix_domain.rstrip("/")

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
        tabs = self._extract_player_tabs(soup, page_url)

        if media_type == "movie":
            voices: list[MovieVoice] = []
            seen_urls: set[str] = set()
            for label, iframe_url in tabs:
                movie_voices, _ = await extract_from_iframe(
                    self._request, iframe_url, page_url, label, "movie"
                )
                for mv in movie_voices:
                    if mv.url not in seen_urls:
                        seen_urls.add(mv.url)
                        voices.append(mv)
            return MovieResponse(voices=voices)

        tv_voices: list[TvVoice] = []
        for label, iframe_url in tabs:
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

        for card in soup.select("a.sres-wrap")[:15]:
            href = card.get("href")
            if not href:
                continue
            abs_url = urljoin(self.base_url + "/", str(href))
            title_el = card.select_one("h2")
            raw_title = (title_el.get_text(" ", strip=True) if title_el else "") or str(
                card.select_one("img").get("alt") if card.select_one("img") else ""
            )
            item_text = card.get_text(" ", strip=True)
            score = self.score_candidate(title, raw_title, item_text, year)

            if score > best_score:
                best_score = score
                best_url = abs_url

        return best_url

    @staticmethod
    def _extract_player_tabs(soup: BeautifulSoup, page_url: str) -> list[tuple[str, str]]:
        labels = [el.get_text(" ", strip=True) for el in soup.select(".tabs-sel .tabs-link")]
        tabs: list[tuple[str, str]] = []
        seen: set[str] = set()

        for idx, box in enumerate(soup.select(".tabs-b.video-box, .video-box")):
            iframe = box.select_one("iframe")
            if not iframe:
                continue
            src = iframe.get("src") or iframe.get("data-src")
            if not src:
                continue
            abs_url = urljoin(page_url, str(src))
            lower = abs_url.lower()
            if any(skip in lower for skip in ("youtube.com", "youtu.be", "vimeo.com", "tr=1", "/trailer/")):
                continue
            if abs_url in seen:
                continue
            seen.add(abs_url)
            label = labels[idx] if idx < len(labels) and labels[idx] else f"Плеєр {idx + 1}"
            tabs.append((label, abs_url))

        # Fallback/additional: uafix.net sometimes places the real player in <meta property="og:video:iframe">
        og_meta = soup.select_one('meta[property="og:video:iframe"]')
        if og_meta and og_meta.get("content"):
            meta_soup = BeautifulSoup(str(og_meta["content"]), "html.parser")
            meta_iframe = meta_soup.select_one("iframe")
            if meta_iframe:
                src = meta_iframe.get("src") or meta_iframe.get("data-src")
                if src:
                    abs_url = urljoin(page_url, str(src))
                    lower = abs_url.lower()
                    if not any(
                        skip in lower for skip in ("youtube.com", "youtu.be", "vimeo.com", "tr=1", "/trailer/")
                    ) and abs_url not in seen:
                        seen.add(abs_url)
                        tabs.append(("ZetVideo / Озвучка", abs_url))

        return tabs
