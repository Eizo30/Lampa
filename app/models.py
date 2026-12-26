from typing import Any, Literal, Optional, Union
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


class ProfileCreate(BaseModel):
    """Request body to create a new watch profile."""

    name: str = Field(..., min_length=1, max_length=40)
    id: Optional[str] = None
    color: Optional[str] = None


class ProfileInfo(BaseModel):
    """Profile metadata returned by the API."""

    id: str
    name: str
    color: str
    history_count: int = 0


class ProfileListResponse(BaseModel):
    """Response containing all available profiles."""

    profiles: list[ProfileInfo] = Field(default_factory=list)


class ProgressPayload(BaseModel):
    """Playback progress update sent from Lampa."""

    media_id: str = Field(..., min_length=1)
    media_type: Literal["movie", "tv"] = "movie"
    item_key: str = "movie"
    time: float = 0.0
    duration: float = 0.0
    percent: int = 0
    title: str = ""
    original_title: str = ""
    year: str = ""
    poster_path: str = ""
    backdrop_path: str = ""
    last_voice: str = ""
    last_season: str = ""
    last_episode: str = ""
    movie_card: Optional[dict[str, Any]] = None


class ProgressEntry(BaseModel):
    """Stored watch progress for a single movie or episode."""

    time: float = 0.0
    duration: float = 0.0
    percent: int = 0
    updated_at: float = 0.0


class MediaHistoryState(BaseModel):
    """Synced state for one movie or TV show within a profile."""

    profile_id: str
    media_id: str
    last_voice: str = ""
    last_season: str = ""
    last_episode: str = ""
    progress: dict[str, ProgressEntry] = Field(default_factory=dict)


class HistoryListItem(BaseModel):
    """Item shown in the profile's synced Lampa History list."""

    media_id: str
    media_type: Literal["movie", "tv"] = "movie"
    title: str = ""
    original_title: str = ""
    year: str = ""
    poster_path: str = ""
    backdrop_path: str = ""
    last_voice: str = ""
    last_season: str = ""
    last_episode: str = ""
    percent: int = 0
    updated_at: float = 0.0
    movie_card: dict[str, Any] = Field(default_factory=dict)


class ProfileHistoryResponse(BaseModel):
    """Full history list for a single profile."""

    profile: ProfileInfo
    items: list[HistoryListItem] = Field(default_factory=list)


class TorrentItem(BaseModel):
    """Normalized Ukrainian torrent release item."""

    title: str
    tracker: str = ""
    magnet: str
    size: int = 0
    size_text: str = ""
    seeders: int = 0
    peers: int = 0
    quality: str = ""
    hdr: str = ""
    voices: list[str] = Field(default_factory=list)
    ukrainian: bool = False
    publish_date: str = ""
    details: str = ""
    category: list[int] = Field(default_factory=list)
    ffprobe: list[dict[str, Any]] = Field(default_factory=list)


class TorrentSearchResponse(BaseModel):
    """Response for GET /torrents."""

    items: list[TorrentItem] = Field(default_factory=list)
    total_found: int = 0
    ukrainian_only: bool = True
