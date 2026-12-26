import base64
import hashlib
import json
import logging
import re
from typing import Any, Literal, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.models import MovieResponse, MovieVoice, SearchResponse, TvResponse, TvVoice
from app.parsers.base import BaseParser
from app.parsers.cdn import extract_from_iframe

logger = logging.getLogger(__name__)

# Default CryptoJS passphrase from uafilms/core/src/providers/uaserials/decrypt.ts
DEFAULT_UASERIALS_KEY = "297796CCB81D255125"

_GENERIC_PLAYER_LABEL_RE = re.compile(r"^(?:плеєр|плеер|player|озвучка|відео)(?:\s*\d+)?$", re.IGNORECASE)
_VOICE_META_RE = re.compile(r"^(?:озвучення|озвучка|переклад|дубляж)\s*:\s*(.+)$", re.IGNORECASE)


def decrypt_uaserials_data_tag(data_tag: str, passphrase: str = DEFAULT_UASERIALS_KEY) -> list[dict[str, Any]]:
    """Decrypt UASerials `data-tag` JSON (AES-256-CBC with PBKDF2 SHA-512)."""
    if not data_tag or not data_tag.strip():
        return []

    parsed = json.loads(data_tag)
    salt = bytes.fromhex(parsed["salt"])
    iv = bytes.fromhex(parsed["iv"])
    ciphertext = base64.b64decode(parsed["ciphertext"])

    key = hashlib.pbkdf2_hmac("sha512", passphrase.encode("utf-8"), salt, 999, dklen=32)
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    decryptor = cipher.decryptor()
    padded_plain = decryptor.update(ciphertext) + decryptor.finalize()

    unpadder = sym_padding.PKCS7(128).unpadder()
    plain = unpadder.update(padded_plain) + unpadder.finalize()
    plain_text = plain.decode("utf-8")
    try:
        data = json.loads(plain_text)
    except json.JSONDecodeError:
        data = json.loads(plain_text.replace("\\/", "/").replace("\\", ""))
    return data if isinstance(data, list) else []


class UaserialsParser(BaseParser):
    """Parser for uaserials.com (ported from uafilms/core)."""

    name = "uaserials"

    @property
    def base_url(self) -> str:
        return self.settings.uaserials_domain.rstrip("/")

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
        players = self._extract_players(soup, page_url)

        if media_type == "movie":
            voices: list[MovieVoice] = []
            seen_urls: set[str] = set()
            for label, iframe_url in players:
                movie_voices, _ = await extract_from_iframe(
                    self._request, iframe_url, page_url, label, "movie"
                )
                for mv in movie_voices:
                    if mv.url not in seen_urls:
                        seen_urls.add(mv.url)
                        voices.append(mv)
            return MovieResponse(voices=voices)

        tv_voices: list[TvVoice] = []
        for label, iframe_url in players:
            _, extracted_tv = await extract_from_iframe(
                self._request, iframe_url, page_url, label, "tv"
            )
            tv_voices.extend(extracted_tv)
        return TvResponse(voices=tv_voices)

    async def _find_best_page_url(self, title: str, year: Optional[str]) -> Optional[str]:
        hosts = [self.base_url]
        extra_mirrors = [
            m.strip().rstrip("/")
            for m in (self.settings.uaserials_mirrors or "").split(",")
            if m.strip()
        ]
        for mirror in extra_mirrors:
            if mirror not in hosts:
                hosts.append(mirror)

        resp = None
        used_base = self.base_url
        for host in hosts:
            search_url = f"{host}/index.php?do=search"
            resp = await self._request(
                "POST",
                search_url,
                data={"do": "search", "subaction": "search", "story": title},
                headers={"Referer": host + "/"},
            )
            if resp is not None:
                used_base = host
                break

        if resp is None:
            return None

        soup = BeautifulSoup(resp.text, "html.parser")
        best_url: Optional[str] = None
        best_score = 0

        cards = soup.select("a.uas-card, .uas-card a, .short-item a")
        for card in cards[:15]:
            href = card.get("href")
            if not href:
                continue
            abs_url = urljoin(used_base + "/", str(href))
            title_el = card.select_one(".uas-card-title, .short-title, h2")
            title_text = title_el.get_text(" ", strip=True) if title_el else card.get_text(" ", strip=True)
            item_text = card.get_text(" ", strip=True)

            score = self.score_candidate(title, title_text, item_text, year)
            if score > best_score:
                best_score = score
                best_url = abs_url

        return best_url

    @staticmethod
    def _is_generic_player_label(label: str) -> bool:
        return bool(_GENERIC_PLAYER_LABEL_RE.match((label or "").strip()))

    @staticmethod
    def _extract_page_voice_label(soup: BeautifulSoup) -> Optional[str]:
        for el in soup.select("li, .short-list li, .finfo li, .uas-info li, .film-info li, .ftext li"):
            text = el.get_text(" ", strip=True)
            match = _VOICE_META_RE.match(text)
            if match:
                val = match.group(1).strip()
                if val:
                    return val[:60]
        return None

    def _extract_players(self, soup: BeautifulSoup, page_url: str) -> list[tuple[str, str]]:
        """Extract player URLs from encrypted `data-tag*` attributes or fallback iframes."""
        players: list[tuple[str, str]] = []
        seen: set[str] = set()
        page_voice = self._extract_page_voice_label(soup)

        for el in soup.select("player-control, [data-tag], [data-tag1], [data-tag2]"):
            for attr_name, raw_tag in el.attrs.items():
                if not attr_name.startswith("data-tag") or not raw_tag:
                    continue
                try:
                    items = decrypt_uaserials_data_tag(str(raw_tag))
                except Exception as exc:
                    logger.warning("[%s] Failed to decrypt %s: %s", self.name, attr_name, exc)
                    continue

                for idx, item in enumerate(items):
                    if not isinstance(item, dict):
                        continue
                    url = item.get("url")
                    if not url:
                        continue
                    label = str(item.get("tabName") or item.get("name") or f"Плеєр {idx + 1}").strip()
                    if "трейлер" in label.lower():
                        continue
                    if page_voice and self._is_generic_player_label(label):
                        label = page_voice
                    abs_url = urljoin(page_url, str(url))
                    if abs_url in seen:
                        continue
                    seen.add(abs_url)
                    players.append((label, abs_url))

        if not players:
            for idx, iframe in enumerate(soup.select("iframe[src], iframe[data-src]")):
                src = iframe.get("src") or iframe.get("data-src")
                if not src:
                    continue
                abs_url = urljoin(page_url, str(src))
                if "tr=1" in abs_url or "/trailer/" in abs_url or abs_url in seen:
                    continue
                seen.add(abs_url)
                label = page_voice or f"Плеєр {idx + 1}"
                players.append((label, abs_url))

        return players
