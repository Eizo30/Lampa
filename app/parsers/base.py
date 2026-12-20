from abc import ABC, abstractmethod
import logging
import re
from typing import Any, Literal, Optional
from urllib.parse import urljoin, urlsplit

from curl_cffi.requests import AsyncSession, Response as CurlResponse

from app.config import Settings
from app.models import SearchResponse

logger = logging.getLogger(__name__)

MAX_REDIRECTS = 5
REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class BaseParser(ABC):
    """Abstract base class for Ukrainian media site parsers."""

    name: str = "base"

    def __init__(self, settings: Settings, client: Optional[AsyncSession] = None) -> None:
        self.settings = settings
        self._external_client = client

    def _default_headers(self, url: str) -> dict[str, str]:
        parsed = urlsplit(url)
        origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
        headers = {
            "User-Agent": self.settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "uk-UA,uk;q=0.9",
        }
        if origin:
            headers["Referer"] = f"{origin}/"
        return headers

    @staticmethod
    def _is_challenge_response(response: CurlResponse) -> bool:
        """Detect Cloudflare or anti-bot challenge responses."""
        if response.status_code == 403:
            return True
        if response.headers.get("cf-mitigated"):
            return True
        snippet = (response.text or "")[:500].lower()
        return "just a moment" in snippet or "cf-challenge" in snippet or "turnstile" in snippet

    def _log_blocked_response(self, response: CurlResponse, url: str) -> None:
        """Log status, response headers, and first 300 chars of body for 403/challenge diagnostics."""
        body_preview = (response.text or "")[:300].replace("\n", " ").replace("\r", " ")
        logger.warning(
            "[%s] Blocked/Challenge HTTP %s for %s | headers=%s | body_preview=%r",
            self.name,
            response.status_code,
            url,
            dict(response.headers),
            body_preview,
        )

    async def _send_with_redirects(
        self,
        session: AsyncSession,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        params: Optional[dict[str, str]] = None,
        data: Optional[dict[str, str]] = None,
    ) -> Optional[CurlResponse]:
        """Execute request and follow redirects while preserving POST body on 301/302/307/308."""
        current_method = method.upper()
        current_url = url
        current_params = params
        current_data = data

        for _ in range(MAX_REDIRECTS + 1):
            response = await session.request(
                current_method,
                current_url,
                headers=headers,
                params=current_params,
                data=current_data,
                allow_redirects=False,
                timeout=self.settings.http_timeout_seconds,
            )

            if response.status_code in REDIRECT_STATUSES:
                location = response.headers.get("location")
                if not location:
                    break
                next_url = urljoin(current_url, location)
                logger.info(
                    "[%s] Redirect %s %s -> %s (%s)",
                    self.name,
                    current_method,
                    current_url,
                    next_url,
                    response.status_code,
                )
                if response.status_code == 303:
                    current_method = "GET"
                    current_data = None
                # For 301/302/307/308 on POST, keep current_method="POST" and current_data
                current_url = next_url
                current_params = None
                continue

            if self._is_challenge_response(response):
                self._log_blocked_response(response, current_url)
                return None

            if response.status_code >= 400:
                body_preview = (response.text or "")[:300].replace("\n", " ").replace("\r", " ")
                logger.warning(
                    "[%s] HTTP %s requesting %s | body_preview=%r",
                    self.name,
                    response.status_code,
                    current_url,
                    body_preview,
                )
                return None

            return response

        logger.warning("[%s] Too many redirects requesting %s", self.name, url)
        return None

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        params: Optional[dict[str, str]] = None,
        data: Optional[dict[str, str]] = None,
    ) -> Optional[Any]:
        """Perform an HTTP request using curl_cffi Chrome impersonation with safe error handling."""
        merged_headers = self._default_headers(url)
        if headers:
            merged_headers.update(headers)

        try:
            if self._external_client is not None:
                return await self._send_with_redirects(
                    self._external_client,
                    method,
                    url,
                    headers=merged_headers,
                    params=params,
                    data=data,
                )

            async with AsyncSession(impersonate="chrome") as session:
                return await self._send_with_redirects(
                    session,
                    method,
                    url,
                    headers=merged_headers,
                    params=params,
                    data=data,
                )
        except TimeoutError:
            logger.warning("[%s] Timeout requesting %s", self.name, url)
        except Exception as exc:
            logger.warning("[%s] Request error for %s: %s", self.name, url, exc)
        return None

    @staticmethod
    def normalize_title(text: str) -> str:
        """Normalize title for fuzzy comparison."""
        cleaned = re.sub(r"[^\w\sа-яА-ЯіІїЇєЄґҐ]", " ", text.lower())
        return re.sub(r"\s+", " ", cleaned).strip()

    @classmethod
    def score_candidate(
        cls,
        target_title: str,
        candidate_title: str,
        card_text: str,
        year: Optional[str],
    ) -> int:
        """Score a search result card using exact/token matching and strict year checks."""
        target_norm = cls.normalize_title(target_title)
        cand_norm = cls.normalize_title(candidate_title)

        score = 0
        if cand_norm == target_norm:
            score += 10
        elif target_norm and target_norm in cand_norm:
            score += 6
        else:
            target_tokens = [t for t in target_norm.split() if len(t) >= 2]
            cand_tokens = set(cand_norm.split())
            if target_tokens and all(t in cand_tokens for t in target_tokens):
                score += 5

        if year:
            years_in_card = re.findall(r"\b(?:19|20)\d{2}\b", card_text)
            if year in years_in_card:
                score += 12
            elif years_in_card:
                # Card explicitly belongs to a different release year
                score -= 12

        return score

    @abstractmethod
    async def search(
        self,
        title: str,
        year: Optional[str],
        media_type: Literal["movie", "tv"],
    ) -> SearchResponse:
        """Search for streams by title, optional year, and media type ('movie' or 'tv')."""
