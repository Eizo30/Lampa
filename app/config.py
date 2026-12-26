from functools import lru_cache
from typing import Literal
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Lampa UA Local"
    plugin_title: str = "Дивитись UA"
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"

    # Mock mode for quick UI testing without hitting external sites
    use_mock: bool = False
    mock_fallback_on_empty: bool = False
    parser_provider: Literal["auto", "uafilms", "eneyida", "uaflix", "uaserials", "uakino", "klonua"] = "auto"

    # UAFilms API (optional; when UAFILMS_API_KEY is set, enables all UAFilms providers)
    uafilms_api_url: str = "https://films.aartzz.pp.ua"
    uafilms_api_key: str = ""

    # HTTP client & caching settings
    http_timeout_seconds: float = 12.0
    provider_timeout_seconds: float = 7.0
    uafilms_sse_deadline_seconds: float = 8.0
    uafilms_sse_grace_seconds: float = 2.0
    cache_ttl_seconds: int = 3600  # 1 hour
    meta_cache_ttl_seconds: int = 86400  # 24 hours
    cache_max_items: int = 512
    cache_db_path: str = "data/cache.db"
    history_db_path: str = "data/history.db"

    # Torrents / JacRed / TorrServer
    jacred_url: str = "https://jac.red"
    torrserver_url: str = ""
    torrent_cache_ttl_seconds: int = 1800

    # Configurable parser domains (easy to update when mirrors change)
    uakino_domain: str = Field(
        default="https://uakino.com.ua",
        validation_alias=AliasChoices("UAKINO_DOMAIN", "UAKINO_BASE_URL"),
    )
    uaserials_domain: str = "https://uaserials.com"
    uaserials_mirrors: str = "https://uaserials.my,https://uaserials.fm,https://uaserials.pro"
    eneyida_domain: str = "https://eneyida.tv"
    uaflix_domain: str = "https://uafix.net"
    klonua_domain: str = "https://klonua.com"

    # Optional custom User-Agent
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
