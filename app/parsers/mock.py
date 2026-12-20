from typing import Literal, Optional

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


class MockParser(BaseParser):
    """Mock parser returning valid test streams for quick Lampa UI verification."""

    name = "mock"

    async def search(
        self,
        title: str,
        year: Optional[str],
        media_type: Literal["movie", "tv"],
    ) -> SearchResponse:
        if media_type == "movie":
            return MovieResponse(
                type="movie",
                voices=[
                    MovieVoice(
                        name=f"Український дубляж (1080p) — {title}",
                        url="https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8",
                    ),
                    MovieVoice(
                        name="Багатоголосий закадровий (720p)",
                        url="https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/BigBuckBunny.mp4",
                    ),
                ],
            )

        return TvResponse(
            type="tv",
            voices=[
                TvVoice(
                    name="Український дубляж (1080p)",
                    seasons=[
                        Season(
                            name="Сезон 1",
                            episodes=[
                                Episode(
                                    name="Серія 1",
                                    url="https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8",
                                ),
                                Episode(
                                    name="Серія 2",
                                    url="https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ElephantsDream.mp4",
                                ),
                                Episode(
                                    name="Серія 3",
                                    url="https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ForBiggerBlazes.mp4",
                                ),
                            ],
                        ),
                        Season(
                            name="Сезон 2",
                            episodes=[
                                Episode(
                                    name="Серія 1",
                                    url="https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ForBiggerEscapes.mp4",
                                ),
                                Episode(
                                    name="Серія 2",
                                    url="https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8",
                                ),
                            ],
                        ),
                    ],
                ),
                TvVoice(
                    name="Озвучення НеЗупиняйПродакшн",
                    seasons=[
                        Season(
                            name="Сезон 1",
                            episodes=[
                                Episode(
                                    name="Серія 1",
                                    url="https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/Sintel.mp4",
                                ),
                                Episode(
                                    name="Серія 2",
                                    url="https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8",
                                ),
                            ],
                        ),
                    ],
                ),
            ],
        )
