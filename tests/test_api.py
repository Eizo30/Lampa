import asyncio
import base64
import hashlib
import json
import logging
import time
from types import SimpleNamespace

from bs4 import BeautifulSoup
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from fastapi.testclient import TestClient

from app.cache import PersistentTTLCache
from app.config import Settings, get_settings
from app.history import HistoryStore, slugify_profile_id
import app.main as main_module
from app.main import (
    _enrich_tv_voices_with_metadata,
    _inject_subtitles_into_m3u8,
    _pick_matching_voice,
    app,
    search_cache,
)
from app.models import Episode, MovieResponse, MovieVoice, ProgressPayload, Season, Subtitle, TvVoice
import app.torrents as torrents_module
from app.torrents import (
    extract_quality_and_hdr,
    is_ukrainian_torrent,
    normalize_raw_to_torrent_item,
)
from app.parsers.base import BaseParser
from app.parsers.cdn import (
    decode_playerjs_hash2,
    decode_tortuga,
    normalize_ashdi_url,
    parse_playerjs_file_entries,
    parse_playerjs_movie_voices,
    parse_playerjs_subtitles,
    parse_playerjs_tv_voices,
)
from app.parsers.eneyida import EneyidaParser
from app.parsers.klonua import KlonuaParser
from app.parsers.uaflix import UaflixParser
from app.parsers.uafilms import UafilmsParser
from app.parsers.uakino import UakinoParser
from app.parsers.uaserials import DEFAULT_UASERIALS_KEY, UaserialsParser, decrypt_uaserials_data_tag


def _override_mock_settings() -> Settings:
    return Settings(use_mock=True, cache_ttl_seconds=60)


def test_health() -> None:
    app.dependency_overrides[get_settings] = _override_mock_settings
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["mock"] is True
    app.dependency_overrides.clear()


def test_plugin_js_dynamic_api_url() -> None:
    client = TestClient(app, base_url="http://192.168.1.50:8000")
    resp = client.get("/plugin.js")
    assert resp.status_code == 200
    assert "application/javascript" in resp.headers["content-type"]
    assert "__API_URL__" not in resp.text
    assert "__PLUGIN_TITLE__" not in resp.text
    assert "var API_URL = 'http://192.168.1.50:8000';" in resp.text
    assert "var PLUGIN_TITLE = 'Дивитись UA';" in resp.text
    assert "buildSearchUrl" in resp.text
    assert "prefetchMovie" in resp.text
    assert "var quality = '';" in resp.text
    assert "var releaseType = '';" in resp.text
    assert ": '1080p';" not in resp.text
    assert ": 'BDRip';" not in resp.text
    assert "/proxy/master.m3u8" in resp.text
    assert ".replace(/[_.]+/g, ' ')" in resp.text
    assert "Lampa.Component.add('ua_local'" in resp.text


def test_search_movie_mock() -> None:
    app.dependency_overrides[get_settings] = _override_mock_settings
    client = TestClient(app)
    resp = client.get("/search", params={"title": "Дюна", "year": "2021", "type": "movie"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["type"] == "movie"
    assert len(data["voices"]) >= 1
    assert "name" in data["voices"][0]
    assert data["voices"][0]["url"].startswith("https://")
    app.dependency_overrides.clear()


def test_search_tv_mock_and_cache() -> None:
    app.dependency_overrides[get_settings] = _override_mock_settings
    client = TestClient(app)
    params = {"title": "Чорнобиль", "year": "2019", "type": "tv"}
    resp1 = client.get("/search", params=params)
    resp2 = client.get("/search", params=params)
    assert resp1.status_code == 200
    assert resp2.status_code == 200
    data = resp1.json()
    assert data["type"] == "tv"
    assert len(data["voices"]) >= 1
    assert len(data["voices"][0]["seasons"]) >= 1
    assert len(data["voices"][0]["seasons"][0]["episodes"]) >= 1
    assert resp1.json() == resp2.json()
    app.dependency_overrides.clear()


def test_uakino_playerjs_tv_parser() -> None:
    parser = UakinoParser(Settings())
    sample_html = """
    <script>
    var player = new Playerjs({
        id: "player",
        file: [{"title":"Сезон 1","folder":[{"title":"Серія 1","file":"https://cdn.example.com/s01e01.m3u8"}]}]
    });
    </script>
    """
    tv_voice = parser._parse_playerjs_tv_playlist(sample_html, "Озвучка Тест")
    assert tv_voice is not None
    assert tv_voice.name == "Озвучка Тест"
    assert len(tv_voice.seasons) == 1
    assert tv_voice.seasons[0].name == "Сезон 1"
    assert tv_voice.seasons[0].episodes[0].url == "https://cdn.example.com/s01e01.m3u8"


def test_settings_uakino_domain_default_and_alias(monkeypatch) -> None:
    assert Settings(_env_file=None).uakino_domain == "https://uakino.com.ua"
    assert Settings(_env_file=None).klonua_domain == "https://klonua.com"
    monkeypatch.setenv("UAKINO_BASE_URL", "https://uakino.best")
    assert Settings(_env_file=None).uakino_domain == "https://uakino.best"


def test_klonua_search_and_iframe_extraction() -> None:
    search_html = """
    <div class="short-news__small-card">
      <div class="card-title__block">
        <a href="/serialy/13358-golovnyi-pidozruvanyi.html">Головний підозрюваний</a>
      </div>
    </div>
    <div class="short-news__small-card">
      <div class="card-title__block">
        <a href="/serialy/99999-pidozruvanyi.html">Підозрюваний</a>
      </div>
      <span>2011</span>
    </div>
    """
    page_html = """
    <ul class="finfo"><li>Озвучення: ICTV</li></ul>
    <iframe src="https://www.youtube.com/embed/abc"></iframe>
    <iframe data-src="https://ashdi.vip/serial/3637?multivoice"></iframe>
    """
    soup = BeautifulSoup(page_html, "html.parser")
    voice_label = KlonuaParser._extract_page_voice_label(soup)
    assert voice_label == "ICTV"
    iframes = KlonuaParser._extract_iframes(soup, "https://klonua.com/serialy/99999-pidozruvanyi.html", voice_label)
    assert iframes == [("ICTV", "https://ashdi.vip/serial/3637?multivoice")]

    class FakeSession:
        async def request(self, method, url, **kwargs):
            return SimpleNamespace(status_code=200, headers={}, text=search_html)

    parser = KlonuaParser(Settings(_env_file=None), client=FakeSession())
    found = asyncio.run(parser._find_best_page_url("Підозрюваний", "2011"))
    assert found == "https://klonua.com/serialy/99999-pidozruvanyi.html"


def test_uaserials_extract_page_voice_label_replaces_generic() -> None:
    page_html = """
    <ul class="finfo">
      <li>Рік: 2025</li>
      <li>Переклад: професійний дубльований</li>
    </ul>
    <iframe src="https://ashdi.vip/vod/12345"></iframe>
    """
    soup = BeautifulSoup(page_html, "html.parser")
    assert UaserialsParser._extract_page_voice_label(soup) == "професійний дубльований"
    assert UaserialsParser._is_generic_player_label("Плеєр") is True
    assert UaserialsParser._is_generic_player_label("Плеєр 1") is True
    assert UaserialsParser._is_generic_player_label("ICTV") is False

    parser = UaserialsParser(Settings(_env_file=None))
    players = parser._extract_players(soup, "https://uaserials.com/test.html")
    assert players == [("професійний дубльований", "https://ashdi.vip/vod/12345")]


def test_post_redirect_preserves_body_and_403_logs(caplog) -> None:
    calls: list[tuple[str, str, dict | None]] = []

    class FakeSession:
        async def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs.get("data")))
            if len(calls) == 1:
                return SimpleNamespace(
                    status_code=301,
                    headers={"location": "https://uakino.best/index.php?do=search"},
                    text="",
                )
            return SimpleNamespace(
                status_code=403,
                headers={"server": "cloudflare", "cf-mitigated": "challenge"},
                text="Just a moment... " + ("x" * 400),
            )

    parser = UakinoParser(Settings(_env_file=None), client=FakeSession())
    with caplog.at_level(logging.WARNING):
        result = asyncio.run(
            parser._request("POST", "https://uakino.me/index.php?do=search", data={"story": "Дюна"})
        )

    assert result is None
    assert len(calls) == 2
    assert calls[0] == ("POST", "https://uakino.me/index.php?do=search", {"story": "Дюна"})
    assert calls[1] == ("POST", "https://uakino.best/index.php?do=search", {"story": "Дюна"})
    assert "Blocked/Challenge HTTP 403" in caplog.text
    assert "cf-mitigated" in caplog.text
    assert "Just a moment..." in caplog.text


def test_eneyida_playerjs_tv_3level_and_movie() -> None:
    parser = EneyidaParser(Settings(_env_file=None))

    movie_html = """
    <script>
    var player = new Playerjs({
        id: "player",
        file: "https://s30.hdvbua.pro/media1/hls/films/dune_part_two/index.m3u8",
    });
    </script>
    """
    movie_voices = parse_playerjs_movie_voices(movie_html, "Українська озвучка")
    assert len(movie_voices) == 1
    assert movie_voices[0].url == "https://s30.hdvbua.pro/media1/hls/films/dune_part_two/index.m3u8"

    tv_html = """
    <script>
    var player = new Playerjs({
        id: "player",
        file: '[{"title":"1 сезон","folder":[{"title":"HDrezka Studio","folder":[{"title":"1 серія","file":"https://s30.hdvbua.pro/media3/s01e01/index.m3u8"}]}]}]',
    });
    </script>
    """
    tv_voices = parse_playerjs_tv_voices(tv_html, "Українська озвучка")
    assert len(tv_voices) == 1
    assert tv_voices[0].name == "HDrezka Studio"
    assert len(tv_voices[0].seasons) == 1
    assert tv_voices[0].seasons[0].name == "1 сезон"
    assert tv_voices[0].seasons[0].episodes[0].name == "1 серія"
    assert tv_voices[0].seasons[0].episodes[0].url == "https://s30.hdvbua.pro/media3/s01e01/index.m3u8"

    # Voice -> Season -> Episode (Ashdi format)
    ashdi_tv_html = """
    <script>
    var player = new Playerjs({
        id: "player",
        file: '[{"title":"багатоголосий закадровий","folder":[{"title":"Сезон 1","folder":[{"title":"Серія 1","file":"https://ashdi.vip/s01e01.m3u8"}]},{"title":"Сезон 2","folder":[{"title":"Серія 1","file":"https://ashdi.vip/s02e01.m3u8"}]}]}]'
    });
    </script>
    """
    ashdi_voices = parse_playerjs_tv_voices(ashdi_tv_html, "Ashdi")
    assert len(ashdi_voices) == 1
    assert ashdi_voices[0].name == "багатоголосий закадровий"
    assert [s.name for s in ashdi_voices[0].seasons] == ["Сезон 1", "Сезон 2"]


def test_decode_playerjs_hash2_and_multivoice() -> None:
    trash = base64.b64encode(b"klon_0123456789abcdef01234567").decode("ascii")
    movie_json = json.dumps(
        [{"title": "Postmodern", "file": "https://ashdi.vip/video/movie/index.m3u8"}],
        ensure_ascii=False,
    )
    b64_movie = base64.b64encode(movie_json.encode("utf-8")).decode("ascii").replace("/", "\\/")
    encoded_movie = "#2" + b64_movie[:16] + "//" + trash + b64_movie[16:]
    assert decode_playerjs_hash2(encoded_movie) == movie_json
    mv = parse_playerjs_movie_voices(f'new Playerjs({{id:"p", file:"{encoded_movie}"}})', "Ashdi")
    assert len(mv) == 1
    assert mv[0].name == "Postmodern"
    assert mv[0].url == "https://ashdi.vip/video/movie/index.m3u8"

    tv_json = json.dumps(
        [{
            "title": "DniproFilm",
            "folder": [{
                "title": "Сезон 1",
                "folder": [{"title": "Серія 1", "file": "https://ashdi.vip/video/s01e01/index.m3u8"}],
            }],
        }],
        ensure_ascii=False,
    )
    b64_tv = base64.b64encode(tv_json.encode("utf-8")).decode("ascii")
    encoded_tv = "#2" + b64_tv[:20] + "//" + trash + b64_tv[20:]
    tv = parse_playerjs_tv_voices(f'new Playerjs({{id:"p", file:"{encoded_tv}"}})', "Ashdi")
    assert len(tv) == 1
    assert tv[0].name == "DniproFilm"
    assert tv[0].seasons[0].episodes[0].url == "https://ashdi.vip/video/s01e01/index.m3u8"


def test_ashdi_and_tortuga_cdn_helpers() -> None:
    cleaned = normalize_ashdi_url("//cdn.0yql3tj.com/stream/index.m3u8?geoblock=ua&token=123")
    assert cleaned == "https://cdn.oyql3tj.com/stream/index.m3u8?token=123"

    plain = "https://tortuga.wtf/hls/test.m3u8"
    key = 42
    encrypted_bytes = bytes([key]) + bytes(
        (b ^ ((key + idx * 7 + 13) % 256)) for idx, b in enumerate(plain.encode("utf-8"))
    )
    encoded = base64.b64encode(encrypted_bytes).decode("ascii")
    assert decode_tortuga(encoded) == plain


def test_uaserials_decrypt_data_tag() -> None:
    payload_list = [{"tabName": "Дубляж", "url": "https://ashdi.vip/vod/12345"}]
    raw_json = json.dumps(payload_list).encode("utf-8")
    salt = b"\x01" * 8
    iv = b"\x02" * 16
    key = hashlib.pbkdf2_hmac("sha512", DEFAULT_UASERIALS_KEY.encode("utf-8"), salt, 999, dklen=32)

    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(raw_json) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()

    tag = json.dumps({
        "salt": salt.hex(),
        "iv": iv.hex(),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    })
    assert decrypt_uaserials_data_tag(tag) == payload_list


def test_uaflix_extract_player_tabs() -> None:
    html = """
    <div class="tabs-sel">
      <div class="tabs-link">Трейлер</div>
      <div class="tabs-link">Ashdi</div>
    </div>
    <div class="tabs-b video-box"><iframe src="https://www.youtube.com/embed/abc"></iframe></div>
    <div class="tabs-b video-box"><iframe src="//ashdi.vip/vod/999"></iframe></div>
    """
    soup = BeautifulSoup(html, "html.parser")
    tabs = UaflixParser._extract_player_tabs(soup, "https://uafix.net/film.html")
    assert tabs == [("Ashdi", "https://ashdi.vip/vod/999")]

    meta_html = """
    <meta property="og:video:iframe" content="<iframe src='https://zetvideo.net/vod/45234'></iframe>">
    <div class="tabs-b video-box"><iframe src="https://www.youtube.com/embed/abc"></iframe></div>
    """
    meta_soup = BeautifulSoup(meta_html, "html.parser")
    meta_tabs = UaflixParser._extract_player_tabs(meta_soup, "https://uafix.net/film.html")
    assert meta_tabs == [("ZetVideo / Озвучка", "https://zetvideo.net/vod/45234")]


def test_uafilms_dedup_provider_studio_label() -> None:
    payload = {
        "sources": [
            {
                "url": "https://films.aartzz.pp.ua/ashdi.m3u8",
                "quality": "Auto",
                "studio": {"name": "Ashdi"},
                "provider": {"id": "ashdi", "name": "Ashdi"},
            },
            {
                "url": "https://films.aartzz.pp.ua/post.m3u8",
                "quality": "Auto",
                "studio": {"name": "Postmodern"},
                "provider": {"id": "ashdi", "name": "Ashdi"},
            },
        ]
    }
    voices = UafilmsParser._map_sources_to_voices(payload)
    assert [v.name for v in voices] == ["Ashdi (Auto)", "Ashdi · Postmodern (Auto)"]


def test_uafilms_map_sources_to_voices() -> None:
    payload = {
        "sources": [
            {
                "url": "https://films.aartzz.pp.ua/master.m3u8?cdn=fenix",
                "streamable": True,
                "quality": "FHD",
                "studio": {"name": "Dzuski"},
                "provider": {"id": "fenix", "name": "Fenix"},
            },
            {
                "url": "https://blocked.example.com/nope.m3u8",
                "streamable": False,
                "quality": "HD",
                "provider": {"name": "Broken"},
            },
        ]
    }
    voices = UafilmsParser._map_sources_to_voices(payload)
    assert len(voices) == 1
    assert voices[0].name == "Fenix · Dzuski (FHD)"
    assert voices[0].url == "https://films.aartzz.pp.ua/master.m3u8?cdn=fenix"


def test_score_candidate_token_matching_and_enrich() -> None:
    score = BaseParser.score_candidate(
        "Хижак: Дикі землі",
        "Хижак 6: Дикі землі / Predator: Badlands",
        "2025 Хижак 6: Дикі землі",
        "2025",
    )
    assert score >= 17

    meta_seasons = [
        Season(
            name="Сезон 1",
            episodes=[
                Episode(
                    name="1. Пілот",
                    url="uafilms://tv/1411/1/1",
                    image="https://img.example/still.jpg",
                    runtime=43,
                )
            ],
        )
    ]
    other_voices = [
        TvVoice(
            name="[uaserials] Плеєр",
            seasons=[
                Season(
                    name="Сезон 1",
                    episodes=[Episode(name="1 серія", url="https://cdn.example/s01e01.m3u8")],
                )
            ],
        )
    ]
    _enrich_tv_voices_with_metadata(other_voices, meta_seasons)
    ep = other_voices[0].seasons[0].episodes[0]
    assert ep.name == "1. Пілот"
    assert ep.image == "https://img.example/still.jpg"
    assert ep.runtime == 43


def test_subtitles_extraction_playerjs_and_uafilms() -> None:
    html = """
    <script>
    var player = new Playerjs({
        id: "player",
        file: "https://ashdi.vip/hls/movie.m3u8",
        subtitle: "[Укр]https://ashdi.vip/sub/uk.vtt,[Eng]https://ashdi.vip/sub/en.vtt"
    });
    </script>
    """
    subs = parse_playerjs_subtitles(html)
    assert len(subs) == 2
    assert subs[0].label == "Укр"
    assert subs[0].url == "https://ashdi.vip/sub/uk.vtt"

    uaf_subs = [Subtitle(label="Українські", url="https://films.aartzz.pp.ua/sub/uk.vtt", lang="uk")]
    voices = UafilmsParser._map_sources_to_voices(
        {"sources": [{"url": "https://films.aartzz.pp.ua/m.m3u8", "provider": {"name": "Fenix"}}]},
        subtitles=uaf_subs,
    )
    assert len(voices) == 1
    assert len(voices[0].subtitles) == 1
    assert voices[0].subtitles[0].label == "Українські"


def test_pick_matching_voice() -> None:
    voices = [
        MovieVoice(name="Ashdi · Дубляж (FHD)", url="https://a.m3u8"),
        MovieVoice(name="Fenix · Dzuski (1080p)", url="https://f.m3u8"),
    ]
    assert _pick_matching_voice(voices, "Fenix · Dzuski (1080p)") == [voices[1]]
    assert _pick_matching_voice(voices, "Fenix · Dzuski (720p)") == [voices[1]]
    assert _pick_matching_voice(voices, "Unknown") == [voices[0]]
    assert _pick_matching_voice(voices, None) == voices


def test_uafilms_per_provider_subtitle_attribution() -> None:
    zet_sub = Subtitle(label="Українські", url="https://films.aartzz.pp.ua/subs/zet.vtt")

    # 1. SSE-attached `_subtitles`: only zetvideo should get the subtitle
    sse_sources = [
        {
            "url": "https://films.aartzz.pp.ua/ashdi.m3u8",
            "provider": {"id": "ashdi", "name": "Ashdi"},
            "_subtitles": [],
        },
        {
            "url": "https://films.aartzz.pp.ua/zet.m3u8",
            "provider": {"id": "zetvideo", "name": "ZetVideo"},
            "_subtitles": [zet_sub],
        },
        {
            "url": "https://films.aartzz.pp.ua/sniplyo.mp4",
            "provider": {"id": "sniplyo", "name": "Sniplyo"},
            "_subtitles": [],
        },
    ]
    voices = UafilmsParser._map_sources_to_voices({"sources": sse_sources})
    by_provider = {v.name: v.subtitles for v in voices}
    assert by_provider["Ashdi"] == []
    assert by_provider["Sniplyo"] == []
    assert len(by_provider["ZetVideo"]) == 1
    assert by_provider["ZetVideo"][0].url == zet_sub.url

    # 2. Top-level `payload["subtitles"]` tagged with `provider`
    payload = {
        "sources": [
            {"url": "https://films.aartzz.pp.ua/ashdi.m3u8", "provider": {"id": "ashdi", "name": "Ashdi"}},
            {"url": "https://films.aartzz.pp.ua/zet.m3u8", "provider": {"id": "zetvideo", "name": "ZetVideo"}},
            {"url": "https://films.aartzz.pp.ua/sniplyo.mp4", "provider": {"id": "sniplyo", "name": "Sniplyo"}},
        ],
        "subtitles": [
            {
                "url": zet_sub.url,
                "label": "Українські",
                "provider": {"id": "zetvideo", "name": "ZetVideo"},
            }
        ],
    }
    voices2 = UafilmsParser._map_sources_to_voices(payload)
    by_provider2 = {v.name: v.subtitles for v in voices2}
    assert by_provider2["Ashdi"] == []
    assert by_provider2["Sniplyo"] == []
    assert len(by_provider2["ZetVideo"]) == 1
    assert by_provider2["ZetVideo"][0].url == zet_sub.url


def test_persistent_ttl_cache_disk_persistence_and_expiry(tmp_path) -> None:
    db_file = str(tmp_path / "cache.db")
    cache1 = PersistentTTLCache[MovieResponse](
        namespace="test_ns",
        serializer=lambda v: v.model_dump_json(),
        deserializer=lambda raw: MovieResponse.model_validate_json(raw),
        ttl_seconds=60,
        db_path=db_file,
    )
    sample = MovieResponse(voices=[MovieVoice(name="UA", url="https://example.com/v.m3u8")])
    asyncio.run(cache1.set("k1", sample))

    # Separate instance simulates server restart
    cache2 = PersistentTTLCache[MovieResponse](
        namespace="test_ns",
        serializer=lambda v: v.model_dump_json(),
        deserializer=lambda raw: MovieResponse.model_validate_json(raw),
        ttl_seconds=60,
        db_path=db_file,
    )
    loaded = asyncio.run(cache2.get("k1"))
    assert loaded == sample

    # Verify TTL expiration deletes stale entries
    import sqlite3

    conn = sqlite3.connect(db_file)
    conn.execute("UPDATE cache_entries SET expires_at = ? WHERE key = ?", (time.time() - 10, "k1"))
    conn.commit()
    conn.close()

    cache3 = PersistentTTLCache[MovieResponse](
        namespace="test_ns",
        serializer=lambda v: v.model_dump_json(),
        deserializer=lambda raw: MovieResponse.model_validate_json(raw),
        ttl_seconds=60,
        db_path=db_file,
    )
    assert asyncio.run(cache3.get("k1")) is None


def test_uafilms_sse_grace_window_and_complete_exit() -> None:
    class FakeStreamResp:
        def __init__(self, lines, hang_after_lines: bool = False):
            self.status_code = 200
            self.headers = {"content-type": "text/event-stream"}
            self._lines = lines
            self._hang = hang_after_lines

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            for line in self._lines:
                yield line
            if self._hang:
                await asyncio.sleep(5.0)

    class FakeClient:
        def __init__(self, lines, hang_after_lines: bool = False):
            self._lines = lines
            self._hang = hang_after_lines

        def stream(self, *args, **kwargs):
            return FakeStreamResp(self._lines, hang_after_lines=self._hang)

    # 1. Grace window stops early even when stream hangs after first source
    hang_lines = [
        "event: provider",
        'data: {"provider":"ashdi","sources":[{"url":"https://a.m3u8","provider":{"id":"ashdi","name":"Ashdi"}}]}',
        "",
    ]
    parser_grace = UafilmsParser(
        Settings(_env_file=None, uafilms_api_key="test"),
        client=FakeClient(hang_lines, hang_after_lines=True),
    )
    t0 = time.monotonic()
    sources, _ = asyncio.run(
        parser_grace._api_get_sse_sources("/v1/movies/1", deadline_seconds=3.0, grace_seconds=0.15)
    )
    elapsed = time.monotonic() - t0
    assert len(sources) == 1
    assert elapsed < 1.0

    # 2. Early exit on `event: complete` even if TCP stream stays open
    complete_lines = [
        "event: provider",
        'data: {"provider":"zetvideo","sources":[{"url":"https://z.m3u8","provider":{"id":"zetvideo","name":"ZetVideo"}}]}',
        "",
        "event: complete",
        'data: {"total":1}',
    ]
    parser_done = UafilmsParser(
        Settings(_env_file=None, uafilms_api_key="test"),
        client=FakeClient(complete_lines, hang_after_lines=True),
    )
    t1 = time.monotonic()
    sources2, _ = asyncio.run(
        parser_done._api_get_sse_sources("/v1/movies/1", deadline_seconds=3.0, grace_seconds=2.0)
    )
    elapsed2 = time.monotonic() - t1
    assert len(sources2) == 1
    assert elapsed2 < 0.5


def test_uafilms_duplicate_voice_labels_numbered() -> None:
    payload = {
        "sources": [
            {
                "url": "https://films.aartzz.pp.ua/master.m3u8?cdn=ashdi&id=228551",
                "quality": "Auto",
                "studio": {"name": "Postmodern"},
                "provider": {"id": "ashdi", "name": "Ashdi"},
            },
            {
                "url": "https://films.aartzz.pp.ua/master.m3u8?cdn=ashdi&id=221055",
                "quality": "Auto",
                "studio": {"name": "DniproFilm"},
                "provider": {"id": "ashdi", "name": "Ashdi"},
            },
            {
                "url": "https://films.aartzz.pp.ua/master.m3u8?cdn=ashdi&id=228556",
                "quality": "Auto",
                "studio": {"name": "Postmodern"},
                "provider": {"id": "ashdi", "name": "Ashdi"},
            },
        ]
    }
    voices = UafilmsParser._map_sources_to_voices(payload)
    assert [v.name for v in voices] == [
        "Ashdi · Postmodern (Auto) #1",
        "Ashdi · DniproFilm (Auto)",
        "Ashdi · Postmodern (Auto) #2",
    ]


def test_uafilms_normalize_subtitle_url() -> None:
    raw = [
        {
            "url": "https://films.aartzz.pp.ua/master.m3u8?url=https%3A%2F%2Fzetvideo.net%2Fsub.vtt&sig=abc",
            "label": "Українські",
            "provider": {"id": "zetvideo", "name": "ZetVideo"},
        }
    ]
    parsed = UafilmsParser._parse_subtitle_dicts(raw)
    assert len(parsed) == 1
    assert parsed[0][0] == "zetvideo"
    assert parsed[0][1].url == "https://films.aartzz.pp.ua/subs.vtt?url=https%3A%2F%2Fzetvideo.net%2Fsub.vtt&sig=abc"


def test_proxy_subs_and_inject_subtitles_into_m3u8() -> None:
    client = TestClient(app)
    bad = client.get("/proxy/subs.m3u8", params={"url": "file:///etc/passwd"})
    assert bad.status_code == 400

    sub_url = "https://zetvideo.net/player/subtitle/45234_ua.vtt"
    ok = client.get("/proxy/subs.m3u8", params={"url": sub_url})
    assert ok.status_code == 200
    assert "application/vnd.apple.mpegurl" in ok.headers["content-type"]
    assert sub_url in ok.text
    assert "#EXT-X-PLAYLIST-TYPE:VOD" in ok.text

    master_in = "\n".join([
        "#EXTM3U",
        "#EXT-X-STREAM-INF:RESOLUTION=1920x1080,BANDWIDTH=2128000",
        "1080/index.m3u8",
    ])
    master_out = _inject_subtitles_into_m3u8(
        master_in,
        "https://zetvideo.net/vid/1/hls/index.m3u8",
        [(sub_url, 'Українські "UA"', "uk")],
        "http://192.168.1.5:8000",
    )
    assert '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs"' in master_out
    assert 'NAME="Українські \'UA\'"' in master_out
    assert 'URI="http://192.168.1.5:8000/proxy/subs.m3u8?url=https%3A%2F%2Fzetvideo.net%2Fplayer%2Fsubtitle%2F45234_ua.vtt"' in master_out
    assert '#EXT-X-STREAM-INF:RESOLUTION=1920x1080,BANDWIDTH=2128000,SUBTITLES="subs"' in master_out
    assert "https://zetvideo.net/vid/1/hls/1080/index.m3u8" in master_out

    media_in = "\n".join([
        "#EXTM3U",
        "#EXT-X-TARGETDURATION:6",
        "#EXTINF:6.0,",
        "seg1.ts",
        "#EXT-X-ENDLIST",
    ])
    media_out = _inject_subtitles_into_m3u8(
        media_in,
        "https://cdn.example.com/hls/media.m3u8",
        [(sub_url, "Українські", "uk")],
        "http://192.168.1.5:8000",
    )
    assert '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs"' in media_out
    assert '#EXT-X-STREAM-INF:BANDWIDTH=2500000,SUBTITLES="subs"' in media_out
    assert "https://cdn.example.com/hls/media.m3u8" in media_out


def test_history_store_profiles_and_isolation(tmp_path) -> None:
    assert slugify_profile_id("Віталій") == "vitalii"
    assert slugify_profile_id("Олена") == "olena"
    assert slugify_profile_id("Діти") == "dity"

    store = HistoryStore(db_path=str(tmp_path / "history.db"))
    initial = asyncio.run(store.list_profiles())
    assert len(initial) == 1
    assert initial[0].id == "default"

    p1 = asyncio.run(store.create_profile("Віталій"))
    p2 = asyncio.run(store.create_profile("Віталій"))
    p3 = asyncio.run(store.create_profile("Олена"))
    assert p1.id == "vitalii"
    assert p2.id == "vitalii-2"
    assert p3.id == "olena"

    asyncio.run(
        store.upsert_progress(
            p1.id,
            ProgressPayload(
                media_id="1411",
                media_type="tv",
                item_key="s3e2",
                time=1650.0,
                duration=2580.0,
                percent=64,
                title="Підозрюваний",
                original_title="Person of Interest",
                year="2011",
                last_voice="[uafilms] Ashdi",
                last_season="Сезон 3",
                last_episode="2. Нічого не приховати",
            ),
        )
    )
    asyncio.run(
        store.upsert_progress(
            p3.id,
            ProgressPayload(
                media_id="1411",
                media_type="tv",
                item_key="s1e1",
                time=900.0,
                duration=2580.0,
                percent=35,
                title="Підозрюваний",
                last_voice="[uaflix] ZetVideo",
                last_season="Сезон 1",
                last_episode="1. Пілот",
            ),
        )
    )

    state_p1 = asyncio.run(store.get_media_state(p1.id, "1411"))
    assert state_p1.last_season == "Сезон 3"
    assert state_p1.last_voice == "[uafilms] Ashdi"
    assert state_p1.progress["s3e2"].percent == 64
    assert "s1e1" not in state_p1.progress

    state_p3 = asyncio.run(store.get_media_state(p3.id, "1411"))
    assert state_p3.last_season == "Сезон 1"
    assert state_p3.progress["s1e1"].percent == 35
    assert "s3e2" not in state_p3.progress

    hist_p1 = asyncio.run(store.get_profile_history(p1.id))
    assert hist_p1.profile.id == p1.id
    assert len(hist_p1.items) == 1
    assert hist_p1.items[0].percent == 64
    assert hist_p1.items[0].title == "Підозрюваний"


def test_profiles_history_endpoints_and_plugin_injection(tmp_path, monkeypatch) -> None:
    temp_store = HistoryStore(db_path=str(tmp_path / "api_history.db"))
    monkeypatch.setattr(main_module, "history_store", temp_store)
    client = TestClient(app, base_url="http://192.168.1.5:8000")

    # plugin.js with pinned profile + Variant 1 gold pill + profile/history hooks
    plugin_resp = client.get("/plugin.js", params={"profile": "Олена"})
    assert plugin_resp.status_code == 200
    assert "var DEFAULT_PROFILE = 'olena';" in plugin_resp.text
    assert "#e5a00d" in plugin_resp.text
    assert "openProfileDrawer" in plugin_resp.text
    assert "syncNativeLampaHistory" in plugin_resp.text
    assert "PlayerVideo" in plugin_resp.text
    assert "hover:long" in plugin_resp.text
    assert "isExternalPlayer" not in plugin_resp.text
    assert "createTrackedTimeline" in plugin_resp.text
    assert "Lampa.Timeline.listener" in plugin_resp.text
    assert "activeComponentRefresh" in plugin_resp.text
    assert "✓ Переглянуто" in plugin_resp.text
    assert "getSeasonStats" in plugin_resp.text
    assert "formatTimecode" in plugin_resp.text
    assert "ua-local-continue-btn" in plugin_resp.text
    assert "ua-local-mark-season-btn" not in plugin_resp.text
    assert "ua-local-section-title" in plugin_resp.text
    assert "ua-local-ep-time" in plugin_resp.text
    assert "ua-local-rating" in plugin_resp.text
    assert "ua-local-season-count" in plugin_resp.text
    assert "findResumeTarget" in plugin_resp.text
    assert "view--ua-local-direct" in plugin_resp.text
    assert ".buttons--container" in plugin_resp.text
    assert "mask-image" not in plugin_resp.text
    assert "watchedMapCache" in plugin_resp.text
    assert "contain: layout style paint" in plugin_resp.text
    assert "updateTorrentsButtonLabel" in plugin_resp.text
    assert "mask: false" in plugin_resp.text
    assert "ua-local-split" in plugin_resp.text
    assert "ua-local-sidebar" in plugin_resp.text
    assert "ua-local-ep-row" in plugin_resp.text
    assert "ua-local-voice-row" in plugin_resp.text
    assert "ua-local-row-num-fallback" in plugin_resp.text
    assert "formatRemainingLabel" in plugin_resp.text
    assert "syncSplitHeight" in plugin_resp.text
    assert "#10151e" not in plugin_resp.text
    assert "#141a24" not in plugin_resp.text
    assert "#1e2633" not in plugin_resp.text
    assert "background: transparent" in plugin_resp.text
    assert "ua-local-poster-row" in plugin_resp.text
    assert "ua-local-poster-facts" in plugin_resp.text
    assert "extractMovieFacts" in plugin_resp.text
    assert "currentColor" in plugin_resp.text
    assert "ua-local-row-play" not in plugin_resp.text
    assert ".ua-local-voice-icon svg" in plugin_resp.text
    assert "ua-local-side-overview" in plugin_resp.text
    assert "ua-local-side-divider" in plugin_resp.text
    assert "'Озвучки ('" not in plugin_resp.text
    assert "canRefreshNow" in plugin_resp.text
    assert "sanitizePlayableUrl" in plugin_resp.text
    assert "playablePlaylist" in plugin_resp.text
    assert "openVoiceDrawer" in plugin_resp.text
    assert "getSourceGroups" in plugin_resp.text
    assert "ua-local-voice-btn" in plugin_resp.text
    assert "findMatchingSeasonIndex" in plugin_resp.text
    assert "registerContinueRow" in plugin_resp.text
    assert "ua_local_history_cache_v1" in plugin_resp.text
    assert "fetchProfileHistory" in plugin_resp.text
    assert "newButtons.prepend(directBtn)" in plugin_resp.text
    assert "__TORRSERVER_URL__" not in plugin_resp.text
    assert "var DEFAULT_TORRSERVER_URL = 'http://192.168.1.5:8090';" in plugin_resp.text
    assert "ua-local-torrent-card" in plugin_resp.text
    assert "Lampa.Torrent.start" in plugin_resp.text
    assert "/torrents?" in plugin_resp.text
    assert "internal_torrclient" in plugin_resp.text
    assert "torrent_file" in plugin_resp.text
    assert "poster: posterUrl" in plugin_resp.text
    assert "Lampa.Component.add('ua_local_torrents'" in plugin_resp.text
    assert "UaLocalTorrentsComponent" in plugin_resp.text
    assert "'tfilter:' + fd.key" in plugin_resp.text
    assert "key: 'all'" in plugin_resp.text
    assert "Lampa.ContentRows" in plugin_resp.text
    assert "normalizeVoiceLabel" in plugin_resp.text
    assert "UAFilm" in plugin_resp.text
    assert "full_start" in plugin_resp.text
    assert "head.last" in plugin_resp.text
    assert ".ua-local-season-btn.is-watched" in plugin_resp.text
    assert "Array.isArray(already.history)" in plugin_resp.text
    assert "data-focus-key" in plugin_resp.text
    assert "lastFocusKey" in plugin_resp.text
    assert "ua_local_history_synced_v1" in plugin_resp.text
    assert "Lampa.Favorite.get" in plugin_resp.text
    assert "findElementByFocusKey" in plugin_resp.text
    assert "visibilitychange" in plugin_resp.text

    # Profiles CRUD
    created = client.post("/profiles", json={"name": "Віталій"})
    assert created.status_code == 201
    prof_id = created.json()["id"]
    assert prof_id == "vitalii"

    listed = client.get("/profiles")
    assert listed.status_code == 200
    assert {p["id"] for p in listed.json()["profiles"]} == {"default", "vitalii"}

    # Progress & history readback
    save_resp = client.post(
        f"/history/{prof_id}/progress",
        json={
            "media_id": "1242898",
            "media_type": "movie",
            "item_key": "movie",
            "time": 1200,
            "duration": 3600,
            "percent": 33,
            "title": "Хижак: Дикі землі",
            "year": "2025",
            "movie_card": {"id": 1242898, "title": "Хижак: Дикі землі"},
        },
    )
    assert save_resp.status_code == 200
    assert save_resp.json() == {"status": "ok"}

    media_state = client.get(f"/history/{prof_id}/media/1242898")
    assert media_state.status_code == 200
    assert media_state.json()["progress"]["movie"]["percent"] == 33

    profile_hist = client.get(f"/history/{prof_id}")
    assert profile_hist.status_code == 200
    assert len(profile_hist.json()["items"]) == 1
    assert profile_hist.json()["items"][0]["movie_card"]["id"] == 1242898


def test_ukrainian_torrent_detection_and_normalization() -> None:
    toloka_raw = {
        "Title": "Хижак: Дикі землі / Predator: Badlands (2025) WEB-DL 4K 2160p HDR10 Dolby Vision",
        "Tracker": "toloka, mazepa",
        "MagnetUri": "magnet:?xt=urn:btih:1e1af334448bcad937a6a3cf0e0d8dffee18bed7",
        "Size": 20 * (1024 ** 3),
        "Seeders": 80,
        "Peers": 4,
        "ffprobe": [
            {"codec_type": "video", "width": 3840, "height": 2160},
            {"codec_type": "audio", "codec_name": "eac3", "tags": {"language": "ukr", "title": "5.1 DUB"}},
        ],
    }
    is_uk, tracks = is_ukrainian_torrent(toloka_raw)
    assert is_uk is True
    assert tracks == ["5.1 DUB"]
    assert extract_quality_and_hdr(toloka_raw["Title"], toloka_raw["ffprobe"]) == ("4K", "DV")

    item = normalize_raw_to_torrent_item(toloka_raw)
    assert item is not None
    assert item.ukrainian is True
    assert item.quality == "4K"
    assert item.hdr == "DV"
    assert item.size_text == "20.0 GB"
    assert item.voices == ["5.1 DUB"]

    ru_raw = {
        "Title": "Predator: Badlands (2025) WEBRip 1080p | D | MovieDalen",
        "Tracker": "rutor",
        "MagnetUri": "magnet:?xt=urn:btih:ecfcb51bc8f3dd13cf8d78340c096d801b30dd9f",
        "Size": 6 * (1024 ** 3),
        "Seeders": 500,
    }
    is_uk_ru, _ = is_ukrainian_torrent(ru_raw)
    assert is_uk_ru is False


def test_torrents_and_jackett_endpoints(monkeypatch, tmp_path) -> None:
    sample_raw = [
        {
            "Title": "Хижак: Дикі землі / Predator: Badlands (2025) WEB-DL 1080p Ukr/Eng",
            "Tracker": "toloka",
            "MagnetUri": "magnet:?xt=urn:btih:1111111111111111111111111111111111111111",
            "Size": 6818260582,
            "Seeders": 80,
            "Peers": 4,
            "ffprobe": [{"codec_type": "audio", "tags": {"language": "ukr", "title": "5.1 DUB"}}],
        },
        {
            "Title": "Predator: Badlands (2025) 1080p RUS",
            "Tracker": "rutor",
            "MagnetUri": "magnet:?xt=urn:btih:2222222222222222222222222222222222222222",
            "Size": 5000000000,
            "Seeders": 300,
        },
    ]

    async def fake_query_jacred(**kwargs):
        return sample_raw

    temp_cache = PersistentTTLCache(
        namespace="torrents_test",
        serializer=lambda v: v.model_dump_json(),
        deserializer=lambda raw: main_module.TorrentSearchResponse.model_validate_json(raw),
        ttl_seconds=60,
        db_path=str(tmp_path / "tcache.db"),
    )
    monkeypatch.setattr(torrents_module, "query_jacred", fake_query_jacred)
    monkeypatch.setattr(main_module, "torrent_cache", temp_cache)

    client = TestClient(app)
    resp = client.get(
        "/torrents",
        params={"title": "Хижак: Дикі землі", "original_title": "Predator: Badlands", "year": "2025", "type": "movie"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_found"] == 2
    assert len(data["items"]) == 1
    assert data["items"][0]["tracker"] == "toloka"
    assert data["items"][0]["ukrainian"] is True

    j_resp = client.get(
        "/api/v2.0/indexers/all/results",
        params={"Query": "Predator Badlands", "title_original": "Predator: Badlands", "year": "2025"},
    )
    assert j_resp.status_code == 200
    j_data = j_resp.json()
    assert len(j_data["Results"]) == 1
    assert j_data["Results"][0]["Tracker"] == "toloka"


def test_parse_tortuga_multivoice_and_subtitles() -> None:
    single = "{ICTV}https://calypso.tortuga.tw/t/abc/def/index.m3u8(subtitle:)"
    entries_single = parse_playerjs_file_entries(single, "Default")
    assert entries_single == [("ICTV", "https://calypso.tortuga.tw/t/abc/def/index.m3u8", [])]

    multi = (
        "{HDrezka Studio}https://calypso.tortuga.tw/t/1/2/index.m3u8"
        "(subtitle:[Українські]https://tortuga.tw/player/subtitle/85910_ua.vtt);"
        "{BaibaKoTV}https://calypso.tortuga.tw/t/3/4/index.m3u8(subtitle:)"
    )
    tv_html = f"""
    <script>
    var player = new Playerjs({{
        id: "player",
        file: {json.dumps([{"title": "Сезон 1", "folder": [{"title": "Серія 1", "file": multi}]}], ensure_ascii=False)}
    }});
    </script>
    """
    tv_voices = parse_playerjs_tv_voices(tv_html, "Default")
    assert [v.name for v in tv_voices] == ["HDrezka Studio", "BaibaKoTV"]
    assert tv_voices[0].seasons[0].episodes[0].url == "https://calypso.tortuga.tw/t/1/2/index.m3u8"
    assert len(tv_voices[0].seasons[0].episodes[0].subtitles) == 1
    assert tv_voices[0].seasons[0].episodes[0].subtitles[0].url == "https://tortuga.tw/player/subtitle/85910_ua.vtt"
    assert tv_voices[1].seasons[0].episodes[0].url == "https://calypso.tortuga.tw/t/3/4/index.m3u8"

    multi_q = "[720p]https://cdn.example.com/720.m3u8,[1080p]https://cdn.example.com/1080.m3u8"
    entries_q = parse_playerjs_file_entries(multi_q, "Default")
    assert entries_q == [(None, "https://cdn.example.com/1080.m3u8", [])]


def test_uafilms_normalize_ashdi_stream_url() -> None:
    wrapped_ashdi = (
        "https://films.aartzz.pp.ua/master.m3u8"
        "?url=https%3A%2F%2Fashdi.vip%2Fvideo30%2F2%2Fnew%2Fstrike.s01e01_141542%2Fhls%2FDK2Xi3aNjudfkhH2BA%3D%3D%2Findex.m3u8"
        "&cors=1&sig=abc"
    )
    assert (
        UafilmsParser._normalize_stream_url(wrapped_ashdi)
        == "https://ashdi.vip/video30/2/new/strike.s01e01_141542/hls/DK2Xi3aNjudfkhH2BA==/index.m3u8"
    )

    cdn_ashdi = "https://films.aartzz.pp.ua/master.m3u8?cdn=ashdi&type=vod&id=232462&cors=1"
    assert (
        UafilmsParser._normalize_stream_url(cdn_ashdi)
        == "https://films.aartzz.pp.ua/master.m3u8?cdn=ashdi&type=vod&id=232462"
    )

    zet_url = "https://films.aartzz.pp.ua/master.m3u8?url=https%3A%2F%2Fzetvideo.net%2Fvid%2F1%2Findex.m3u8&sig=abc"
    assert UafilmsParser._normalize_stream_url(zet_url) == zet_url
