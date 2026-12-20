from typing import Literal, Optional, Union
from pydantic import BaseModel, Field


class Subtitle(BaseModel):
    """Subtitle track for a video stream."""

    label: str
    url: str
    lang: Optional[str] = None


class MovieVoice(BaseModel):
    """Single voice/quality stream option for a movie."""

    name: str
    url: str
    subtitles: list[Subtitle] = Field(default_factory=list)


class MovieResponse(BaseModel):
    """API response schema for a movie."""

    type: Literal["movie"] = "movie"
    voices: list[MovieVoice] = Field(default_factory=list)


class Episode(BaseModel):
    """Single episode entry inside a season."""

    name: str
    url: str
    image: Optional[str] = None
    runtime: Optional[int] = None
    subtitles: list[Subtitle] = Field(default_factory=list)


class Season(BaseModel):
    """Season containing a list of episodes."""

    name: str
    episodes: list[Episode] = Field(default_factory=list)


class TvVoice(BaseModel):
    """Voiceover track containing seasons for a TV show."""

    name: str
    seasons: list[Season] = Field(default_factory=list)


class TvResponse(BaseModel):
    """API response schema for a TV series."""

    type: Literal["tv"] = "tv"
    voices: list[TvVoice] = Field(default_factory=list)


SearchResponse = Union[MovieResponse, TvResponse]
