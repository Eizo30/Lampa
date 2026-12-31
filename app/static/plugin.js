(function () {
    'use strict';

    if (window.ua_local_plugin) return;
    window.ua_local_plugin = true;

    // Replaced dynamically by FastAPI when serving GET /plugin.js
    var API_URL = '__API_URL__';
    var PLUGIN_TITLE = '__PLUGIN_TITLE__';
    var DEFAULT_PROFILE = '__DEFAULT_PROFILE__';
    var DEFAULT_TORRSERVER_URL = '__TORRSERVER_URL__';
    var STORAGE_WATCHED_KEY = 'ua_local_watched_v1';
    var STORAGE_LAST_KEY = 'ua_local_last_v1';
    var STORAGE_PROFILE_KEY = 'ua_local_profile_v1';
    var STORAGE_SYNCED_TS_KEY = 'ua_local_history_synced_v1';
    var STORAGE_HISTORY_CACHE_KEY = 'ua_local_history_cache_v1';
    var prefetchedUrls = {};
    var profilesCache = [];
    var activePlayback = null;
    var activeComponentRefresh = null;
    var lastProgressPushTs = 0;
    var playerListenerBound = false;
    var historyAutoSyncBound = false;
    var lastHistorySyncTs = 0;
    var lastHistorySyncProfile = '';
    var serverHistoryItems = [];
    var watchedMapCache = null;
    var lastCachedHistorySig = '';

    var SVG_PLAY = '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>';
    var SVG_CHEVRON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>';
    var SVG_CHECK = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';

    var COUNTRY_NAMES_UK = {
        US: 'США',
        GB: 'Велика Британія',
        UK: 'Велика Британія',
        UA: 'Україна',
        CA: 'Канада',
        FR: 'Франція',
        DE: 'Німеччина',
        JP: 'Японія',
        KR: 'Південна Корея',
        ES: 'Іспанія',
        IT: 'Італія',
        AU: 'Австралія',
        PL: 'Польща'
    };

    function extractMovieFacts(movie, currentData, runtimeMinutes) {
        movie = movie || {};
        var rating = (movie.vote_average && Number(movie.vote_average) > 0)
            ? Number(movie.vote_average).toFixed(1)
            : '';
        var year = resolveMovieYear(movie);
        var country = '';
        if (Array.isArray(movie.production_countries) && movie.production_countries.length) {
            var pc = movie.production_countries[0];
            var iso = pc && pc.iso_3166_1 ? String(pc.iso_3166_1).toUpperCase() : '';
            country = COUNTRY_NAMES_UK[iso] || (pc && pc.name) || iso;
        } else if (Array.isArray(movie.origin_country) && movie.origin_country.length) {
            var oc = String(movie.origin_country[0] || '').toUpperCase();
            country = COUNTRY_NAMES_UK[oc] || oc;
        }
        var yearCountry = [year, country].filter(Boolean).join(' · ');
        var runtimeText = runtimeMinutes ? (runtimeMinutes + ' хв') : '';

        var seasonsText = '';
        var isTv = resolveMediaType(movie) === 'tv' || (currentData && currentData.type === 'tv');
        if (isTv) {
            var nSeasons = Number(movie.number_of_seasons || 0);
            var nEpisodes = Number(movie.number_of_episodes || 0);
            if (!nSeasons && currentData && Array.isArray(currentData.voices) && currentData.voices[0] && Array.isArray(currentData.voices[0].seasons)) {
                var vSeasons = currentData.voices[0].seasons;
                nSeasons = vSeasons.length;
                if (!nEpisodes) {
                    for (var i = 0; i < vSeasons.length; i++) {
                        nEpisodes += (vSeasons[i].episodes && vSeasons[i].episodes.length) || 0;
                    }
                }
            }
            var sParts = [];
            if (nSeasons > 0) sParts.push(nSeasons + ' сез.');
            if (nEpisodes > 0) sParts.push(nEpisodes + ' сер.');
            seasonsText = sParts.join(' · ');
        }

        var genresText = '';
        if (Array.isArray(movie.genres) && movie.genres.length) {
            var gNames = [];
            for (var g = 0; g < movie.genres.length && gNames.length < 3; g++) {
                var gn = movie.genres[g] && movie.genres[g].name;
                if (gn) gNames.push(gn);
            }
            genresText = gNames.join(', ');
        }

        return {
            rating: rating,
            yearCountry: yearCountry,
            runtimeText: runtimeText,
            seasonsText: seasonsText,
            genresText: genresText
        };
    }

    function injectStyles() {
        if (document.getElementById('ua-local-styles')) return;

        var style = document.createElement('style');
        style.id = 'ua-local-styles';
        style.textContent = [
            /* 2-column split TV layout — transparent to inherit Lampa theme */
            '.ua-local-split { display: flex; flex-direction: row; width: 100%; height: 100%; overflow: hidden; background: transparent; color: inherit; box-sizing: border-box; }',
            '.ua-local-sidebar { width: 31%; min-width: 17em; max-width: 25em; flex-shrink: 0; background: transparent; border-right: 1px solid rgba(255,255,255,0.08); padding: 1.1em 1.25em 1.4em; display: flex; flex-direction: column; gap: 0.72em; overflow: hidden; box-sizing: border-box; color: inherit; }',
            '.ua-local-main { flex: 1; min-width: 0; height: 100%; overflow: hidden; position: relative; background: transparent; color: inherit; box-sizing: border-box; }',
            '.ua-local-main > .scroll { height: 100%; }',
            '.ua-local-right-inner { padding: 1.1em 1.6em 3em; box-sizing: border-box; }',

            /* Sidebar poster row + facts + full-width title */
            '.ua-local-poster-row { display: flex; align-items: flex-start; gap: 0.85em; flex-shrink: 0; }',
            '.ua-local-poster { width: 6.8em; height: 10.1em; border-radius: 0.5em; object-fit: cover; flex-shrink: 0; background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.1); }',
            '.ua-local-poster-empty { width: 6.8em; height: 10.1em; border-radius: 0.5em; flex-shrink: 0; background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.1); }',
            '.ua-local-poster-facts { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 0.3em; padding-top: 0.1em; font-size: 0.84em; line-height: 1.3; color: inherit; }',
            '.ua-local-fact-line { color: inherit; opacity: 0.72; }',
            '.ua-local-fact-genres { color: inherit; opacity: 0.65; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }',
            '.ua-local-title { font-size: 1.42em; font-weight: 700; line-height: 1.2; color: inherit; flex-shrink: 0; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }',
            '.ua-local-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 0.4em; font-size: 0.85em; color: inherit; opacity: 0.72; }',
            '.ua-local-meta-dot { opacity: 0.5; }',
            '.ua-local-rating { display: inline-flex; align-items: center; gap: 0.2em; font-size: 1.08em; font-weight: 700; color: #fbbf24; }',
            '.ua-local-overview { font-size: 0.88em; line-height: 1.38; color: inherit; opacity: 0.66; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; margin-bottom: 0.85em; }',
            '.ua-local-side-overview { font-size: 0.82em; line-height: 1.38; color: inherit; opacity: 0.68; flex-shrink: 0; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }',
            '.ua-local-side-divider { height: 1px; background: rgba(255,255,255,0.12); margin: 0.15em 0; flex-shrink: 0; }',

            /* Sidebar action buttons — neutral translucent white */
            '.ua-local-side-actions { display: flex; flex-direction: column; gap: 0.5em; margin-top: 0.15em; flex-shrink: 0; }',
            '.ua-local-side-btn, .ua-local-pill-btn { display: flex; align-items: center; gap: 0.55em; width: 100%; padding: 0.6em 0.95em; border-radius: 0.6em; background: rgba(255,255,255,0.10); color: inherit; font-size: 0.9em; font-weight: 600; cursor: pointer; border: 2px solid transparent; box-sizing: border-box; text-align: left; }',
            '.ua-local-pill-btn { display: inline-flex; width: auto; }',
            '.ua-local-side-btn svg, .ua-local-pill-btn svg { width: 1em; height: 1em; min-width: 1em; max-width: 1em; flex-shrink: 0; display: block; }',
            '.ua-local-side-btn.focus, .ua-local-pill-btn.focus { background: #fff; color: #000; border-color: #fff; }',
            '.ua-local-voice-btn { max-width: 100%; }',
            '.ua-local-pill-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; flex: 1; }',
            '.ua-local-continue-btn { font-weight: 700; }',
            '.ua-local-continue-btn.focus { background: #fff; border-color: #fff; color: #000; }',
            '.ua-local-profile-btn { padding: 0.45em 0.85em 0.45em 0.55em; border-color: rgba(255,255,255,0.12); }',
            '.ua-local-avatar { width: 1.5em; height: 1.5em; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center; font-size: 0.8em; font-weight: 800; color: #fff; flex-shrink: 0; }',

            /* Seasons & filter pills row */
            '.ua-local-seasons { display: flex; flex-wrap: wrap; gap: 0.5em; margin-bottom: 0.95em; }',
            '.ua-local-season-btn { padding: 0.4em 0.9em; border-radius: 0.58em; background: rgba(255,255,255,0.08); color: inherit; font-size: 0.88em; font-weight: 600; cursor: pointer; border: 2px solid transparent; }',
            '.ua-local-season-count { opacity: 0.68; font-weight: 500; margin-left: 0.35em; font-size: 0.9em; }',
            '.ua-local-season-btn.is-active { background: rgba(255,255,255,0.20); border-color: rgba(255,255,255,0.45); color: inherit; }',
            '.ua-local-season-btn.is-watched { background: rgba(16, 185, 129, 0.20); border-color: rgba(16, 185, 129, 0.68); color: inherit; }',
            '.ua-local-season-btn.is-watched.is-active { background: rgba(16, 185, 129, 0.34); border-color: rgba(255,255,255,0.65); color: inherit; }',
            '.ua-local-season-btn.focus { background: #fff; border-color: #fff; color: #000; }',
            '.ua-local-season-btn.focus .ua-local-season-count { opacity: 0.78; }',
            '.ua-local-section-title { font-size: 0.9em; font-weight: 700; color: inherit; opacity: 0.72; margin-bottom: 0.6em; }',

            /* Episode & Voice row lists — neutral translucent white */
            '.ua-local-ep-list, .ua-local-voice-list { display: flex; flex-direction: column; gap: 0.6em; }',
            '.ua-local-ep-row, .ua-local-voice-row { display: flex; align-items: center; gap: 0.95em; padding: 0.58em 0.8em; background: rgba(255,255,255,0.07); border: 2px solid transparent; border-radius: 0.72em; cursor: pointer; box-sizing: border-box; color: inherit; contain: layout style paint; }',
            '.ua-local-ep-row.focus, .ua-local-voice-row.focus { background: #fff; border-color: #fff; color: #000; }',
            '.ua-local-ep-row.is-watched .ua-local-row-thumb { opacity: 0.52; }',
            '.ua-local-ep-row.is-watched.focus .ua-local-row-thumb { opacity: 1; }',
            '.ua-local-ep-row.is-watched .ua-local-row-title, .ua-local-voice-row.is-watched .ua-local-row-title { opacity: 0.68; }',
            '.ua-local-ep-row.is-watched.focus .ua-local-row-title, .ua-local-voice-row.is-watched.focus .ua-local-row-title { opacity: 1; }',
            '.ua-local-ep-row.focus .ua-local-row-check, .ua-local-voice-row.focus .ua-local-row-check { color: #059669; }',
            '.ua-local-ep-row.focus .ua-local-voice-icon, .ua-local-voice-row.focus .ua-local-voice-icon { background: rgba(0,0,0,0.08); color: inherit; }',
            '.ua-local-ep-row.focus .ua-local-row-num-fallback { background: rgba(0,0,0,0.08); color: inherit; }',
            '.ua-local-voice-row.focus .ua-local-t-badge { background: rgba(0,0,0,0.08); border-color: rgba(0,0,0,0.18); color: inherit; }',

            /* Row thumbnail & fallback */
            '.ua-local-row-thumb { position: relative; width: 9.2em; aspect-ratio: 16 / 9; flex-shrink: 0; border-radius: 0.48em; overflow: hidden; background: rgba(255,255,255,0.08); background-size: cover; background-position: center; }',
            '.ua-local-row-num-fallback { width: 100%; height: 100%; display: flex; align-items: center; justify-content: center; font-size: 1.55em; font-weight: 800; color: inherit; background: rgba(255,255,255,0.12); }',
            '.ua-local-ep-num { position: absolute; left: 0.38em; bottom: 0.45em; padding: 0.1em 0.42em; border-radius: 0.28em; background: rgba(0,0,0,0.78); font-size: 0.85em; font-weight: 800; line-height: 1.15; color: #fff; z-index: 2; }',
            '.ua-local-progress { position: absolute; left: 0; right: 0; bottom: 0; height: 4px; background: rgba(0,0,0,0.45); z-index: 2; }',
            '.ua-local-progress-fill { height: 100%; background: #e5a00d; }',
            '.ua-local-progress-fill.is-done { background: #10b981; }',

            /* Row text & icons */
            '.ua-local-voice-icon { position: relative; width: 3.4em; height: 2.9em; border-radius: 0.5em; flex-shrink: 0; background: rgba(255,255,255,0.10); color: inherit; display: flex; align-items: center; justify-content: center; overflow: hidden; }',
            '.ua-local-voice-icon svg { width: 1.15em; height: 1.15em; min-width: 1.15em; max-width: 1.15em; display: block; }',
            '.ua-local-row-info { flex: 1; min-width: 0; }',
            '.ua-local-row-title { font-size: 1.02em; font-weight: 700; line-height: 1.25; color: inherit; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }',
            '.ua-local-row-sub { margin-top: 0.25em; font-size: 0.84em; color: inherit; opacity: 0.68; display: flex; flex-wrap: wrap; align-items: center; gap: 0.42em; }',
            '.ua-local-ep-time { font-weight: 600; color: inherit; opacity: 0.82; }',
            '.ua-local-row-right { flex-shrink: 0; padding-right: 0.25em; display: flex; align-items: center; justify-content: center; }',
            '.ua-local-row-check { display: inline-flex; color: #10b981; }',
            '.ua-local-row-check svg { width: 1.2em; height: 1.2em; min-width: 1.2em; max-width: 1.2em; display: block; }',

            /* Torrents view */
            '.ua-local-torrents-btn.is-active { background: rgba(16, 185, 129, 0.20); border-color: rgba(16, 185, 129, 0.68); color: inherit; }',
            '.ua-local-torrents-btn.focus { background: #fff; border-color: #fff; color: #000; }',
            '.ua-local-torrent-list { display: flex; flex-direction: column; gap: 0.6em; }',
            '.ua-local-torrent-card { cursor: pointer; padding: 0.82em 1em; background: rgba(255,255,255,0.07); border: 2px solid transparent; border-radius: 0.7em; box-sizing: border-box; color: inherit; contain: layout style paint; }',
            '.ua-local-torrent-card.focus { border-color: #fff; background: #fff; color: #000; }',
            '.ua-local-torrent-card.focus .ua-local-t-badge { background: rgba(0,0,0,0.08); border-color: rgba(0,0,0,0.18); color: inherit; }',
            '.ua-local-torrent-card.focus .ua-local-t-seeds { color: #059669; }',
            '.ua-local-torrent-card.focus .ua-local-t-seeds.is-low { color: inherit; opacity: 0.55; }',
            '.ua-local-torrent-title { font-size: 0.96em; font-weight: 700; line-height: 1.3; margin-bottom: 0.4em; color: inherit; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }',
            '.ua-local-torrent-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 0.45em; font-size: 0.84em; color: inherit; opacity: 0.72; }',
            '.ua-local-t-badge { display: inline-block; padding: 0.08em 0.45em; border-radius: 0.3em; font-size: 0.84em; font-weight: 600; border: 1px solid rgba(255,255,255,0.18); color: inherit; background: rgba(255,255,255,0.10); }',
            '.ua-local-t-seeds { color: #34d399; font-weight: 700; }',
            '.ua-local-t-seeds.is-low { color: inherit; opacity: 0.5; font-weight: 600; }',

            /* Status / Empty / Error */
            '.ua-local-status { padding: 1.6em 0; font-size: 1.08em; color: inherit; opacity: 0.72; }'
        ].join('\n');

        document.head.appendChild(style);
    }

    function ensureTorrserverUrl() {
        try {
            if (DEFAULT_TORRSERVER_URL && DEFAULT_TORRSERVER_URL !== '__TORRSERVER_URL__') {
                var currentUrl = String(Lampa.Storage.get('torrserver_url', '') || '').trim();
                if (!currentUrl) {
                    Lampa.Storage.set('torrserver_url', DEFAULT_TORRSERVER_URL);
                    currentUrl = DEFAULT_TORRSERVER_URL;
                }
                if (
                    currentUrl.replace(/\/+$/, '') === DEFAULT_TORRSERVER_URL.replace(/\/+$/, '') &&
                    Lampa.Platform &&
                    typeof Lampa.Platform.is === 'function' &&
                    Lampa.Platform.is('android') &&
                    !Lampa.Storage.field('internal_torrclient')
                ) {
                    Lampa.Storage.set('internal_torrclient', true);
                }
            }
        } catch (err) {}
    }

    function getActiveProfileId() {
        if (DEFAULT_PROFILE && DEFAULT_PROFILE !== '__DEFAULT_PROFILE__') {
            return DEFAULT_PROFILE;
        }
        return String(Lampa.Storage.get(STORAGE_PROFILE_KEY, 'default') || 'default');
    }

    function setActiveProfileId(profileId) {
        if (DEFAULT_PROFILE && DEFAULT_PROFILE !== '__DEFAULT_PROFILE__') {
            DEFAULT_PROFILE = profileId;
        }
        Lampa.Storage.set(STORAGE_PROFILE_KEY, profileId);
    }

    function getActiveProfileInfo() {
        var pid = getActiveProfileId();
        for (var i = 0; i < profilesCache.length; i++) {
            if (profilesCache[i].id === pid) return profilesCache[i];
        }
        return {
            id: pid,
            name: pid === 'default' ? 'Основний' : pid,
            color: '#0ea5e9',
            history_count: 0
        };
    }

    function loadProfilesList(cb) {
        var url = API_URL + '/profiles';
        if (typeof window.fetch === 'function') {
            window.fetch(url)
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    if (data && Array.isArray(data.profiles)) {
                        profilesCache = data.profiles;
                    }
                    if (cb) cb(profilesCache);
                })
                .catch(function () {
                    if (cb) cb(profilesCache);
                });
        } else {
            new Lampa.Reguest().silent(
                url,
                function (data) {
                    if (data && Array.isArray(data.profiles)) {
                        profilesCache = data.profiles;
                    }
                    if (cb) cb(profilesCache);
                },
                function () {
                    if (cb) cb(profilesCache);
                }
            );
        }
    }

    function buildCompactMovieCard(movie) {
        if (!movie) return {};
        var isTv = resolveMediaType(movie) === 'tv';
        var card = {
            id: movie.id,
            source: movie.source || 'tmdb',
            poster_path: movie.poster_path || '',
            backdrop_path: movie.backdrop_path || '',
            overview: movie.overview || '',
            vote_average: movie.vote_average || 0
        };
        if (isTv) {
            card.name = movie.name || movie.title || '';
            card.original_name = movie.original_name || movie.original_title || '';
            card.first_air_date = movie.first_air_date || movie.release_date || '';
        } else {
            card.title = movie.title || movie.name || '';
            card.original_title = movie.original_title || movie.original_name || '';
            card.release_date = movie.release_date || movie.first_air_date || '';
        }
        return card;
    }

    function sendProgressToServer(profileId, payload) {
        if (!profileId || !payload || !payload.media_id) return;
        var url = API_URL + '/history/' + encodeURIComponent(profileId) + '/progress';
        if (typeof window.fetch === 'function') {
            window.fetch(url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            }).catch(function () {});
        }
    }

    function getCachedHistoryItems(profileId) {
        try {
            var map = Lampa.Storage.get(STORAGE_HISTORY_CACHE_KEY, {});
            if (map && typeof map === 'object' && Array.isArray(map[profileId])) {
                return map[profileId];
            }
        } catch (err) {}
        return [];
    }

    function saveCachedHistoryItems(profileId, items) {
        if (!profileId || !Array.isArray(items)) return;
        try {
            var sliced = items.slice(0, 30);
            var sig = profileId;
            for (var i = 0; i < sliced.length; i++) {
                var it = sliced[i] || {};
                sig += '|' + (it.media_id || '') + ':' + (it.updated_at || 0) + ':' + (it.percent || 0);
            }
            if (sig === lastCachedHistorySig) return;
            lastCachedHistorySig = sig;
            var map = Lampa.Storage.get(STORAGE_HISTORY_CACHE_KEY, {});
            if (!map || typeof map !== 'object') map = {};
            map[profileId] = sliced;
            Lampa.Storage.set(STORAGE_HISTORY_CACHE_KEY, map);
        } catch (err) {}
    }

    function filterContinueItems(items) {
        if (!Array.isArray(items)) return [];
        return items.filter(function (it) {
            return !(it && it.media_type === 'movie' && Number(it.percent || 0) >= 85);
        });
    }

    function fetchProfileHistory(profileId, onDone) {
        if (!profileId) {
            if (onDone) onDone([]);
            return;
        }
        var url = API_URL + '/history/' + encodeURIComponent(profileId) + '?limit=50';
        var finish = function (data) {
            var items = (data && Array.isArray(data.items)) ? data.items.slice() : [];
            if (items.length || (data && Array.isArray(data.items))) {
                serverHistoryItems = items;
                saveCachedHistoryItems(profileId, items);
            }
            if (onDone) onDone(items);
        };
        if (typeof window.fetch === 'function') {
            window.fetch(url)
                .then(function (r) { return r.json(); })
                .then(finish)
                .catch(function () { if (onDone) onDone([]); });
        } else {
            new Lampa.Reguest().silent(url, finish, function () { if (onDone) onDone([]); });
        }
    }

    function buildLampaCardFromHistoryItem(item) {
        var cardObj = item.movie_card && Object.keys(item.movie_card).length
            ? Object.assign({}, item.movie_card)
            : {};
        if (!cardObj.id) {
            var numericId = Number(item.media_id);
            cardObj.id = isNaN(numericId) ? item.media_id : numericId;
        }
        if (!cardObj.source) cardObj.source = 'tmdb';
        if (item.media_type === 'tv') {
            if (!cardObj.name) cardObj.name = item.title || item.original_title || '';
            if (!cardObj.original_name) cardObj.original_name = item.original_title || '';
            if (!cardObj.first_air_date && item.year) cardObj.first_air_date = item.year + '-01-01';
        } else {
            if (!cardObj.title) cardObj.title = item.title || item.original_title || '';
            if (!cardObj.original_title) cardObj.original_title = item.original_title || '';
            if (!cardObj.release_date && item.year) cardObj.release_date = item.year + '-01-01';
        }
        if (!cardObj.poster_path && item.poster_path) cardObj.poster_path = item.poster_path;
        if (!cardObj.backdrop_path && item.backdrop_path) cardObj.backdrop_path = item.backdrop_path;
        if (!cardObj.img && cardObj.poster_path) cardObj.img = resolveImageUrl(cardObj.poster_path, 'w300');
        return cardObj;
    }

    function registerContinueRow() {
        if (!Lampa.ContentRows || typeof Lampa.ContentRows.add !== 'function') return;
        try {
            Lampa.ContentRows.add({
                index: 0,
                name: 'ua_local_continue',
                title: PLUGIN_TITLE + ' · Продовжити',
                screen: ['main'],
                call: function () {
                    return function (done) {
                        var pid = getActiveProfileId();
                        var cached = serverHistoryItems.length ? serverHistoryItems : getCachedHistoryItems(pid);
                        var cachedFiltered = filterContinueItems(cached);
                        if (cachedFiltered.length) {
                            done({
                                results: cachedFiltered.slice(0, 20).map(buildLampaCardFromHistoryItem),
                                title: PLUGIN_TITLE + ' · Продовжити'
                            });
                            syncNativeLampaHistory(pid, false);
                            return;
                        }
                        fetchProfileHistory(pid, function (items) {
                            var fresh = filterContinueItems(items);
                            done({
                                results: fresh.slice(0, 20).map(buildLampaCardFromHistoryItem),
                                title: PLUGIN_TITLE + ' · Продовжити'
                            });
                        });
                    };
                }
            });
        } catch (err) {}
    }

    function syncNativeLampaHistory(profileId, force) {
        if (!profileId || !Lampa.Favorite || typeof Lampa.Favorite.add !== 'function') return;
        var now = Date.now();
        if (!force && profileId === lastHistorySyncProfile && (now - lastHistorySyncTs) < 10000) {
            return;
        }
        lastHistorySyncTs = now;
        lastHistorySyncProfile = profileId;

        var url = API_URL + '/history/' + encodeURIComponent(profileId) + '?limit=50';
        var handle = function (data) {
            if (!data || !Array.isArray(data.items)) return;
            serverHistoryItems = data.items.slice();
            saveCachedHistoryItems(profileId, serverHistoryItems);

            var syncedMap = Lampa.Storage.get(STORAGE_SYNCED_TS_KEY, {});
            if (!syncedMap || typeof syncedMap !== 'object') syncedMap = {};

            var visibleById = {};
            try {
                var existingCards = (Lampa.Favorite.get && Lampa.Favorite.get({ type: 'history' })) || [];
                if (Array.isArray(existingCards)) {
                    for (var cIdx = 0; cIdx < existingCards.length; cIdx++) {
                        if (existingCards[cIdx] && typeof existingCards[cIdx].id !== 'undefined') {
                            visibleById[String(existingCards[cIdx].id)] = true;
                        }
                    }
                }
            } catch (err) {}

            var changed = false;
            var items = data.items.slice().reverse();
            items.forEach(function (item) {
                try {
                    var cardObj = buildLampaCardFromHistoryItem(item);

                    var idStr = String(cardObj.id);
                    var syncKey = profileId + '::' + idStr;
                    var serverTs = Number(item.updated_at || 0);
                    var prevTs = Number(syncedMap[syncKey] || 0);
                    var inVisible = Boolean(visibleById[idStr]);

                    if (!inVisible || serverTs > prevTs) {
                        if (!inVisible && Lampa.Favorite.check && typeof Lampa.Favorite.remove === 'function') {
                            var already = Lampa.Favorite.check(cardObj);
                            var inHistory = already && Array.isArray(already.history)
                                ? already.history.length > 0
                                : Boolean(already && already.history);
                            if (inHistory) {
                                Lampa.Favorite.remove('history', cardObj);
                            }
                        }
                        Lampa.Favorite.add('history', cardObj, 100);
                        syncedMap[syncKey] = serverTs || (Date.now() / 1000);
                        visibleById[idStr] = true;
                        changed = true;
                    }
                } catch (err) {}
            });

            if (changed) {
                Lampa.Storage.set(STORAGE_SYNCED_TS_KEY, syncedMap);
                try {
                    if (Lampa.Activity && typeof Lampa.Activity.active === 'function') {
                        var act = Lampa.Activity.active();
                        if (
                            act && act.component === 'favorite' && act.type === 'history' &&
                            act.activity && typeof act.activity.refresh === 'function'
                        ) {
                            act.activity.refresh();
                        }
                    }
                } catch (err) {}
            }
        };

        if (typeof window.fetch === 'function') {
            window.fetch(url)
                .then(function (r) { return r.json(); })
                .then(handle)
                .catch(function () {});
        } else {
            new Lampa.Reguest().silent(url, handle, function () {});
        }
    }

    function bindHistoryAutoSync() {
        if (historyAutoSyncBound) return;
        historyAutoSyncBound = true;

        if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
            document.addEventListener('visibilitychange', function () {
                if (!document.hidden) {
                    syncNativeLampaHistory(getActiveProfileId(), false);
                    if (typeof activeComponentRefresh === 'function') {
                        setTimeout(activeComponentRefresh, 250);
                    }
                }
            });
        }
        if (Lampa.Listener && typeof Lampa.Listener.follow === 'function') {
            Lampa.Listener.follow('activity', function (e) {
                if (
                    e && e.type === 'start' &&
                    (e.component === 'bookmarks' || e.component === 'favorite' || e.component === 'history')
                ) {
                    syncNativeLampaHistory(getActiveProfileId(), false);
                }
            });
        }
        setInterval(function () {
            if (typeof document === 'undefined' || !document.hidden) {
                syncNativeLampaHistory(getActiveProfileId(), false);
            }
        }, 180000);
    }

    function flushActivePlayback(data, force) {
        if (!activePlayback) return;
        var now = Date.now();
        if (!force && now - lastProgressPushTs < 15000) return;

        var timeSec = 0;
        var durationSec = 0;
        var percent = activePlayback.percent || 0;

        try {
            if (data && typeof data.current === 'number') timeSec = data.current;
            if (data && typeof data.duration === 'number') durationSec = data.duration;
            if (data && typeof data.percent === 'number' && data.percent > 0) {
                percent = Math.round(data.percent);
            }
            if ((!timeSec || !durationSec) && activePlayback.hash && Lampa.Timeline && typeof Lampa.Timeline.view === 'function') {
                var tl = Lampa.Timeline.view(activePlayback.hash);
                if (tl) {
                    if (!timeSec && typeof tl.time === 'number') timeSec = tl.time;
                    if (!durationSec && typeof tl.duration === 'number') durationSec = tl.duration;
                    if (typeof tl.percent === 'number' && tl.percent > 0) percent = Math.round(tl.percent);
                }
            }
        } catch (err) {}

        if (durationSec > 0 && timeSec > 0) {
            percent = Math.min(100, Math.max(0, Math.round((timeSec / durationSec) * 100)));
        }
        percent = Math.min(100, Math.max(0, Math.round(percent)));

        var sig = Math.round(timeSec) + ':' + Math.round(durationSec) + ':' + percent;
        if (force && activePlayback.lastSentSig === sig && (now - lastProgressPushTs) < 2000) {
            return;
        }
        lastProgressPushTs = now;
        activePlayback.percent = percent;
        activePlayback.lastSentSig = sig;

        if (typeof activePlayback.onProgress === 'function' && (percent > 0 || timeSec > 0)) {
            activePlayback.onProgress(percent, timeSec, durationSec, true);
        }

        var payload = Object.assign({}, activePlayback.meta, {
            time: timeSec,
            duration: durationSec,
            percent: percent
        });
        sendProgressToServer(activePlayback.profileId, payload);
    }

    function bindGlobalPlayerListener() {
        if (playerListenerBound) return;
        if (!Lampa.Player || !Lampa.Player.listener || typeof Lampa.Player.listener.follow !== 'function') return;
        playerListenerBound = true;

        if (Lampa.PlayerVideo && Lampa.PlayerVideo.listener && typeof Lampa.PlayerVideo.listener.follow === 'function') {
            Lampa.PlayerVideo.listener.follow('timeupdate', function (e) {
                flushActivePlayback(e, false);
            });
        }

        if (Lampa.Timeline && Lampa.Timeline.listener && typeof Lampa.Timeline.listener.follow === 'function') {
            Lampa.Timeline.listener.follow('update', function (e) {
                if (!activePlayback || !e || !e.data || e.data.hash !== activePlayback.hash || !e.data.road) {
                    return;
                }
                var road = e.data.road;
                var timeSec = typeof road.time === 'number' ? road.time : 0;
                var durationSec = typeof road.duration === 'number' ? road.duration : 0;
                var pct = typeof road.percent === 'number' ? road.percent : 0;
                if (durationSec > 0 && timeSec > 0 && !pct) {
                    pct = Math.min(100, Math.max(0, Math.round((timeSec / durationSec) * 100)));
                }
                flushActivePlayback({ current: timeSec, duration: durationSec, percent: pct }, true);
                if (typeof activeComponentRefresh === 'function') {
                    setTimeout(activeComponentRefresh, 100);
                }
            });
        }

        if (Lampa.Listener && typeof Lampa.Listener.follow === 'function') {
            Lampa.Listener.follow('torrent_file', function (e) {
                if (!e || e.type !== 'onenter' || !e.element) return;
                var tMovie = (e.params && e.params.movie) || null;
                if (!tMovie) return;
                var tType = resolveMediaType(tMovie);
                var tSeason = Number(e.element.season || 0);
                var tEpisode = Number(e.element.episode || 0);
                var tItemKey = (tType === 'tv' && tEpisode > 0)
                    ? ('s' + (tSeason > 0 ? tSeason : 1) + 'e' + tEpisode)
                    : 'movie';
                var tHash = (e.element.timeline && e.element.timeline.hash) || buildTimelineHash(tMovie, tItemKey);
                var pluginHash = buildTimelineHash(tMovie, tItemKey);
                var pid = getActiveProfileId();
                var tTitle = resolveMovieTitle(tMovie);
                var tOrig = resolveOriginalTitle(tMovie);
                var tYear = resolveMovieYear(tMovie);
                var tMediaId = getShowKey(tMovie);
                var tl = e.element.timeline || getTimelineData(tHash);
                var curPct = (tl && typeof tl.percent === 'number') ? Math.round(tl.percent) : 0;
                var curTime = (tl && typeof tl.time === 'number') ? Math.round(tl.time) : 0;
                var curDur = (tl && typeof tl.duration === 'number') ? Math.round(tl.duration) : 0;

                var meta = {
                    media_id: tMediaId,
                    media_type: tType,
                    item_key: tItemKey,
                    title: tTitle,
                    original_title: tOrig,
                    year: tYear,
                    poster_path: tMovie.poster_path || '',
                    backdrop_path: tMovie.backdrop_path || '',
                    last_voice: '[torrent]',
                    last_season: tType === 'tv' && tSeason > 0 ? ('Сезон ' + tSeason) : '',
                    last_episode: tType === 'tv' ? (e.element.title || ('Серія ' + tEpisode)) : '',
                    movie_card: buildCompactMovieCard(tMovie)
                };
                activePlayback = {
                    profileId: pid,
                    hash: tHash,
                    percent: curPct,
                    meta: meta,
                    lastSentSig: '',
                    onProgress: function (pct, timeSec, durSec) {
                        if (pluginHash && pluginHash !== tHash && Lampa.Timeline && typeof Lampa.Timeline.update === 'function') {
                            try {
                                Lampa.Timeline.update({
                                    hash: pluginHash,
                                    time: Math.round(timeSec || 0),
                                    duration: Math.round(durSec || 0),
                                    percent: pct
                                });
                            } catch (err) {}
                        }
                    }
                };
                lastProgressPushTs = Date.now();
                sendProgressToServer(pid, Object.assign({}, meta, {
                    time: curTime,
                    duration: curDur,
                    percent: curPct
                }));
            });
        }

        Lampa.Player.listener.follow('timeupdate', function (e) {
            flushActivePlayback(e, false);
        });
        Lampa.Player.listener.follow('destroy', function (e) {
            flushActivePlayback(e, true);
            activePlayback = null;
            if (typeof activeComponentRefresh === 'function') {
                setTimeout(activeComponentRefresh, 150);
            }
        });
    }

    function getWatchedMap() {
        if (watchedMapCache !== null) return watchedMapCache;
        var data = Lampa.Storage.get(STORAGE_WATCHED_KEY, {});
        watchedMapCache = (data && typeof data === 'object') ? data : {};
        return watchedMapCache;
    }

    function getShowKey(movie) {
        if (!movie) return 'unknown';
        return String(movie.id || movie.title || movie.name || 'unknown');
    }

    function buildItemKey(mediaType, seasonName, episodeName, epIdx) {
        if (mediaType !== 'tv') return 'movie';
        var sMatch = String(seasonName || '').match(/(\d+)/);
        var sNum = sMatch ? sMatch[1] : '1';
        var eNum = extractEpisodeNumber(episodeName, typeof epIdx === 'number' ? epIdx : 0);
        return 's' + sNum + 'e' + eNum;
    }

    function getEpisodeWatchKey(movie, seasonName, episodeName) {
        return getActiveProfileId() + '::' + getShowKey(movie) + '::' + (seasonName || '') + '::' + (episodeName || '');
    }

    function buildTimelineHash(movie, itemKey) {
        var raw = getActiveProfileId() + '::' + getShowKey(movie) + '::' + (itemKey || 'movie');
        if (Lampa.Utils && typeof Lampa.Utils.hash === 'function') {
            return Lampa.Utils.hash(raw);
        }
        return raw;
    }

    function getTimelineData(hash) {
        if (Lampa.Timeline && typeof Lampa.Timeline.view === 'function') {
            return Lampa.Timeline.view(hash);
        }
        return { hash: hash, percent: 0, time: 0, duration: 0 };
    }

    function createTrackedTimeline(hash, onUpdate) {
        var tl = getTimelineData(hash);
        var origHandler = tl && typeof tl.handler === 'function' ? tl.handler : null;
        var wrapped = Object.assign({}, tl);
        wrapped.hash = hash;
        wrapped.handler = function (percent, time, duration) {
            try {
                if (origHandler) {
                    origHandler(percent, time, duration);
                } else if (Lampa.Timeline && typeof Lampa.Timeline.update === 'function') {
                    Lampa.Timeline.update({
                        hash: hash,
                        percent: percent,
                        time: time,
                        duration: duration
                    });
                }
            } catch (err) {}
            if (typeof onUpdate === 'function') {
                onUpdate(percent, time, duration);
            }
        };
        return wrapped;
    }

    function getWatchProgress(key, timelineHash, remotePercent, legacyKey) {
        var best = typeof remotePercent === 'number' && remotePercent > 0 ? Math.round(remotePercent) : 0;
        if (timelineHash) {
            var tl = getTimelineData(timelineHash);
            if (tl && typeof tl.percent === 'number' && tl.percent > 0) {
                var tlPct = Math.round(tl.percent);
                if (tlPct > best) best = tlPct;
            }
        }
        if (best > 0) return Math.min(100, Math.max(0, best));

        var map = getWatchedMap();
        var entry = map[key];
        if (entry && typeof entry === 'object' && typeof entry.progress === 'number') {
            return entry.progress;
        }
        if (legacyKey && getActiveProfileId() === 'default') {
            var legacyEntry = map[legacyKey];
            if (legacyEntry && typeof legacyEntry === 'object' && typeof legacyEntry.progress === 'number') {
                return legacyEntry.progress;
            }
        }
        return 0;
    }

    function isWatched(key) {
        return getWatchProgress(key) > 0;
    }

    function markWatched(key, progress) {
        var map = getWatchedMap();
        map[key] = {
            ts: Date.now(),
            progress: typeof progress === 'number' ? progress : 100
        };
        Lampa.Storage.set(STORAGE_WATCHED_KEY, map);
    }

    function getLastState(movie) {
        var all = Lampa.Storage.get(STORAGE_LAST_KEY, {});
        if (!all || typeof all !== 'object') return null;
        return all[getActiveProfileId() + '::' + getShowKey(movie)] || null;
    }

    function saveLastState(movie, voiceName, seasonName) {
        var all = Lampa.Storage.get(STORAGE_LAST_KEY, {});
        if (!all || typeof all !== 'object') all = {};
        all[getActiveProfileId() + '::' + getShowKey(movie)] = {
            voiceName: voiceName || '',
            seasonName: seasonName || '',
            ts: Date.now()
        };
        Lampa.Storage.set(STORAGE_LAST_KEY, all);
    }

    function resolveMediaType(movie) {
        if (!movie) return 'movie';
        if (movie.first_air_date || movie.number_of_seasons || movie.name) {
            return 'tv';
        }
        return 'movie';
    }

    function resolveMovieTitle(movie) {
        if (!movie) return '';
        return movie.title || movie.name || movie.original_title || movie.original_name || '';
    }

    function resolveOriginalTitle(movie) {
        if (!movie) return '';
        return movie.original_title || movie.original_name || '';
    }

    function resolveMovieYear(movie) {
        if (!movie) return '';
        var dateStr = movie.release_date || movie.first_air_date || '';
        return dateStr ? String(dateStr).slice(0, 4) : '';
    }

    function buildSearchUrl(movie) {
        var title = resolveMovieTitle(movie);
        if (!title) return '';
        var mType = resolveMediaType(movie);
        var year = resolveMovieYear(movie);
        return (
            API_URL +
            '/search?title=' + encodeURIComponent(title) +
            '&type=' + encodeURIComponent(mType) +
            (year ? '&year=' + encodeURIComponent(year) : '') +
            (movie && movie.id ? '&tmdb_id=' + encodeURIComponent(movie.id) : '') +
            (movie && movie.imdb_id ? '&imdb_id=' + encodeURIComponent(movie.imdb_id) : '')
        );
    }

    function buildTorrentsUrlForMovie(movie) {
        var mTitle = resolveMovieTitle(movie);
        if (!mTitle) return '';
        var mType = resolveMediaType(movie);
        var origTitle = resolveOriginalTitle(movie);
        var mYear = resolveMovieYear(movie);
        return (
            API_URL +
            '/torrents?title=' + encodeURIComponent(mTitle) +
            '&type=' + encodeURIComponent(mType) +
            (origTitle ? '&original_title=' + encodeURIComponent(origTitle) : '') +
            (mYear ? '&year=' + encodeURIComponent(mYear) : '') +
            '&uk_only=true'
        );
    }

    function prefetchMovie(movie) {
        var url = buildSearchUrl(movie);
        if (!url || prefetchedUrls[url]) return;
        prefetchedUrls[url] = true;

        if (typeof window.fetch === 'function') {
            window.fetch(url).catch(function () {});
        } else {
            new Lampa.Reguest().silent(url, function () {}, function () {});
        }
    }

    function resolveImageUrl(path, size) {
        if (!path) return '';
        if (/^https?:\/\//i.test(path)) return path;
        if (Lampa.Api && typeof Lampa.Api.img === 'function') {
            return Lampa.Api.img(path, size || 'w500');
        }
        return 'https://image.tmdb.org/t/p/' + (size || 'w500') + path;
    }

    function mapSourceLabel(tag) {
        var lower = String(tag || '').toLowerCase();
        if (lower === 'uafilms') return 'UAFilms';
        if (lower === 'uaflix') return 'UAFlix';
        if (lower === 'uaserials') return 'UASerials';
        if (lower === 'eneyida') return 'Eneyida';
        if (lower === 'klonua') return 'UAFilm';
        if (lower === 'uakino') return 'UAKino';
        return tag || 'UA Local';
    }

    function normalizeVoiceLabel(name) {
        var s = String(name || '').replace(/\s+/g, ' ').trim();
        s = s.replace(/\s*\((?:ukr|укр)\)\s*$/i, '').trim();
        s = s.replace(/\s*[\/|]\s*Озвучка(?=\s*(?:#\d+)?$)/i, '').trim();
        s = s.replace(/професійний дубльований|український дубляж/gi, 'Дубляж');
        s = s.replace(/професійний багатоголосий|багатоголосий закадровий/gi, 'Багатоголосий');
        s = s.replace(/двоголосий закадровий/gi, 'Двоголосий');
        s = s.replace(/одноголосий закадровий/gi, 'Одноголосий');
        return s.replace(/\s+/g, ' ').trim() || 'Озвучка';
    }

    function extractQualityAndRelease(text) {
        var str = String(text || '').replace(/[_.]+/g, ' ');
        var quality = '';
        var qMatch = str.match(/\b(2160p|4K|QHD|1440p|FHD|1080p|720p|480p|SD)\b/i);
        if (qMatch) {
            var qRaw = qMatch[1].toUpperCase();
            if (qRaw === '2160P' || qRaw === '4K') quality = '4K';
            else if (qRaw === 'QHD' || qRaw === '1440P') quality = '1440p';
            else if (qRaw === 'FHD' || qRaw === '1080P') quality = '1080p';
            else if (qRaw === '720P') quality = '720p';
            else if (qRaw === '480P' || qRaw === 'SD') quality = '480p';
        }

        var releaseType = '';
        var rMatch = str.match(/\b(BDRemux|BDRip|WEB-DL|WEBRip|HDRip|DVDRip|TS)\b/i);
        if (rMatch) {
            var rMap = {
                bdremux: 'BDRemux',
                bdrip: 'BDRip',
                'web-dl': 'WEB-DL',
                webrip: 'WEBRip',
                hdrip: 'HDRip',
                dvdrip: 'DVDRip',
                ts: 'TS'
            };
            releaseType = rMap[rMatch[1].toLowerCase()] || rMatch[1];
        }

        return {
            quality: quality,
            releaseType: releaseType
        };
    }

    function parseVoiceMeta(voice) {
        var rawName = (voice && voice.name) ? String(voice.name) : 'Українська озвучка';
        var tagMatch = rawName.match(/^\[([^\]]+)\]\s*(.*)$/);
        var source = tagMatch ? mapSourceLabel(tagMatch[1]) : 'UA Local';
        var cleanVoice = normalizeVoiceLabel(tagMatch ? (tagMatch[2] || 'Озвучка') : rawName);

        var sampleUrl = '';
        if (voice && voice.url) {
            sampleUrl = voice.url;
        } else if (voice && voice.seasons && voice.seasons[0] && voice.seasons[0].episodes && voice.seasons[0].episodes[0]) {
            sampleUrl = voice.seasons[0].episodes[0].url || '';
        }

        var info = extractQualityAndRelease(rawName + ' ' + sampleUrl);
        return {
            source: source,
            voiceName: cleanVoice,
            quality: info.quality,
            releaseType: info.releaseType
        };
    }

    function cleanSeasonLabel(name) {
        return String(name || '').replace(/\s*\(?\d{4}-\d{2}-\d{2}\)?/g, '').trim();
    }

    function extractEpisodeNumber(epName, fallbackIndex) {
        var match = String(epName || '').match(/(\d+)/);
        return match ? match[1] : String(fallbackIndex + 1);
    }

    function formatTimecode(sec) {
        var total = Math.floor(Number(sec) || 0);
        if (total <= 0) return '';
        var h = Math.floor(total / 3600);
        var m = Math.floor((total % 3600) / 60);
        var s = total % 60;
        var sStr = s < 10 ? '0' + s : String(s);
        if (h > 0) {
            var mStr = m < 10 ? '0' + m : String(m);
            return h + ':' + mStr + ':' + sStr;
        }
        return m + ':' + sStr;
    }

    function formatTimeRange(timeSec, durationSec) {
        var t = formatTimecode(timeSec);
        if (!t) return '';
        var d = formatTimecode(durationSec);
        return d ? (t + ' / ' + d) : t;
    }

    function formatRemainingLabel(timeSec, durationSec) {
        var t = Number(timeSec) || 0;
        var d = Number(durationSec) || 0;
        if (d > 0 && t > 0 && d > t) {
            var remMin = Math.max(1, Math.round((d - t) / 60));
            return 'Залишилось ' + remMin + ' хв';
        }
        return '';
    }

    function hasSubtitles(item) {
        return Boolean(item && item.subtitles && item.subtitles.length);
    }

    function formatPlayerSubtitles(subs) {
        if (!subs || !subs.length) return undefined;
        return subs.map(function (s) {
            var item = {
                label: s.label || 'Субтитри',
                url: s.url
            };
            if (s.lang) item.lang = s.lang;
            return item;
        });
    }

    function sanitizePlayableUrl(rawUrl) {
        var s = String(rawUrl || '').trim();
        if (!s) return '';
        if (s.indexOf('uafilms://') === 0) return '';
        s = s.replace(/\(subtitle:[^)]*\)\s*$/i, '').trim();
        var brace = s.match(/^\{[^}]+\}\s*(.+)$/);
        if (brace) s = brace[1].trim();
        var bracket = s.match(/^\[[^\]]+\]\s*(.+)$/);
        if (bracket) s = bracket[1].trim();
        if (s.indexOf('//') === 0) s = 'https:' + s;
        if (!/^https?:\/\//i.test(s)) return '';
        if (/[\s{}()<>"']/.test(s)) return '';
        if (s.indexOf('films.aartzz.pp.ua') >= 0 && /[?&]cors=1(?:&|$)/i.test(s)) {
            s = s.replace(/([?&])cors=1(&|$)/i, function (_, sep, tail) {
                return tail ? sep : '';
            }).replace(/[?&]$/, '');
        }
        return s;
    }

    function buildPlayUrl(streamUrl, subs) {
        var urlStr = sanitizePlayableUrl(streamUrl);
        if (!urlStr) return '';
        var isHls = urlStr.indexOf('.m3u8') >= 0 || urlStr.indexOf('/master.m3u8') >= 0;
        if (!isHls || !subs || !subs.length) return urlStr;

        var parts = ['url=' + encodeURIComponent(urlStr)];
        subs.forEach(function (s) {
            if (!s || !s.url) return;
            parts.push('sub=' + encodeURIComponent(s.url));
            parts.push('label=' + encodeURIComponent(s.label || 'Українські'));
            if (s.lang) parts.push('lang=' + encodeURIComponent(s.lang));
        });
        return API_URL + '/proxy/master.m3u8?' + parts.join('&');
    }

    function UaLocalComponent(object) {
        var network = new Lampa.Reguest();
        var scroll = new Lampa.Scroll({ mask: false, over: true });
        var rootEl = $('<div class="ua-local-split"></div>');
        var sidebarEl = $('<div class="ua-local-sidebar"></div>');
        var mainColEl = $('<div class="ua-local-main"></div>');
        var rightInnerEl = $('<div class="ua-local-right-inner"></div>');
        var pillsEl = $('<div></div>');
        var bodyEl = $('<div></div>');
        var controlsEl = $('<div class="ua-local-side-actions"></div>');

        var lastFocused = null;
        var lastSidebarFocused = null;
        var lastRightFocused = null;
        var lastFocusKey = '';
        var lastScrollRowY = -9999;
        var needsRenderOnStart = false;
        var isActive = false;
        var currentData = null;
        var remoteHistory = null;
        var selectedVoiceIdx = 0;
        var selectedSeasonIdx = 0;
        var selectedMovieSource = 'all';
        var torrentsData = null;
        var torrentsLoading = false;

        var movie = object.movie || {};
        var mediaType = resolveMediaType(movie);
        var movieTitle = resolveMovieTitle(movie);
        var originalTitle = resolveOriginalTitle(movie);
        var movieYear = resolveMovieYear(movie);
        var mediaId = getShowKey(movie);
        var compactCard = buildCompactMovieCard(movie);
        var posterUrl = resolveImageUrl(movie.poster_path, 'w342') || movie.img || '';
        var runtimeMinutes = (movie.episode_run_time && movie.episode_run_time[0]) || movie.runtime || 0;

        function syncSplitHeight() {
            try {
                var node = rootEl[0];
                if (!node) return;
                var rect = node.getBoundingClientRect();
                var top = rect && rect.top > 0 ? rect.top : 0;
                var avail = Math.max(300, (window.innerHeight || 720) - top);
                rootEl.css('height', avail + 'px');
            } catch (err) {}
            if (typeof scroll.height === 'function') scroll.height();
        }

        function onResize() {
            syncSplitHeight();
        }

        function findElementByFocusKey(key) {
            if (!key) return null;
            var items = rootEl.find('.selector');
            for (var i = 0; i < items.length; i++) {
                if (items[i].getAttribute('data-focus-key') === key) {
                    return items[i];
                }
            }
            return null;
        }

        function focusSidebarFallback() {
            var sideNode = sidebarEl[0];
            var target = (lastSidebarFocused && sideNode && sideNode.contains(lastSidebarFocused))
                ? lastSidebarFocused
                : sidebarEl.find('.selector').first()[0];
            if (target) {
                Lampa.Controller.collectionFocus(target, rootEl);
            } else {
                Lampa.Controller.toggle('menu');
            }
        }

        function updateControllerCollection(focusTarget) {
            syncSplitHeight();
            var domRoot = rootEl[0];
            Lampa.Controller.collectionSet(rootEl);
            var target = focusTarget
                || findElementByFocusKey(lastFocusKey)
                || (lastFocused && domRoot && domRoot.contains(lastFocused) ? lastFocused : null)
                || mainColEl.find('.selector').first()[0]
                || sidebarEl.find('.selector').first()[0]
                || false;
            if (target) {
                lastFocused = target;
                if (sidebarEl[0] && sidebarEl[0].contains(target)) {
                    lastSidebarFocused = target;
                } else {
                    lastRightFocused = target;
                }
                if (target.getAttribute && target.getAttribute('data-focus-key')) {
                    lastFocusKey = target.getAttribute('data-focus-key');
                }
            }
            Lampa.Controller.collectionFocus(target, rootEl);
        }

        function bindSelectorEvents(el, onActivate, focusKey, isSidebar) {
            if (focusKey) el.attr('data-focus-key', focusKey);
            el.on('hover:focus', function () {
                lastFocused = el[0];
                if (focusKey) lastFocusKey = focusKey;
                if (isSidebar) {
                    lastSidebarFocused = el[0];
                    return;
                }
                lastRightFocused = el[0];
                var rowY = el[0] ? el[0].offsetTop : -9999;
                if (lastScrollRowY < -9000 || Math.abs(rowY - lastScrollRowY) > 8) {
                    lastScrollRowY = rowY;
                    scroll.update(el, true);
                }
            });
            el.on('hover:enter click', function () {
                onActivate();
            });
        }

        function renderHero() {
            sidebarEl.empty();

            var posterRow = $('<div class="ua-local-poster-row"></div>');
            if (posterUrl) {
                posterRow.append($('<img class="ua-local-poster" alt="">').attr('src', posterUrl));
            } else {
                posterRow.append('<div class="ua-local-poster-empty"></div>');
            }

            var facts = extractMovieFacts(movie, currentData, runtimeMinutes);
            var factsCol = $('<div class="ua-local-poster-facts"></div>');
            if (facts.rating) {
                factsCol.append($('<div class="ua-local-rating"></div>').text('★ ' + facts.rating));
            }
            if (facts.yearCountry) {
                factsCol.append($('<div class="ua-local-fact-line"></div>').text(facts.yearCountry));
            }
            if (facts.runtimeText) {
                factsCol.append($('<div class="ua-local-fact-line"></div>').text(facts.runtimeText));
            }
            if (facts.seasonsText) {
                factsCol.append($('<div class="ua-local-fact-line"></div>').text(facts.seasonsText));
            }
            if (facts.genresText) {
                factsCol.append($('<div class="ua-local-fact-genres"></div>').text(facts.genresText));
            }
            posterRow.append(factsCol);
            sidebarEl.append(posterRow);

            sidebarEl.append($('<div class="ua-local-title"></div>').text(movieTitle));
            if (movie.overview) {
                sidebarEl.append($('<div class="ua-local-side-overview"></div>').text(movie.overview));
            }
            sidebarEl.append('<div class="ua-local-side-divider"></div>');
            sidebarEl.append(controlsEl);
        }

        function pluralizeVoices(count) {
            var mod10 = count % 10;
            var mod100 = count % 100;
            if (mod10 === 1 && mod100 !== 11) return count + ' озвучка';
            if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return count + ' озвучки';
            return count + ' озвучок';
        }

        function getQualityRank(q) {
            if (q === '4K') return 5;
            if (q === '1440p') return 4;
            if (q === '1080p') return 3;
            if (q === '720p') return 2;
            if (q === '480p') return 1;
            return 0;
        }

        function getSourceGroups() {
            var groups = [];
            var bySource = {};
            var voices = (currentData && currentData.voices) ? currentData.voices : [];
            voices.forEach(function (voice, idx) {
                var meta = parseVoiceMeta(voice);
                var key = meta.source || 'UA Local';
                if (!bySource[key]) {
                    bySource[key] = {
                        source: key,
                        entries: [],
                        bestQuality: '',
                        hasSub: false
                    };
                    groups.push(bySource[key]);
                }
                var group = bySource[key];
                group.entries.push({
                    voice: voice,
                    index: idx,
                    meta: meta
                });
                if (getQualityRank(meta.quality) > getQualityRank(group.bestQuality)) {
                    group.bestQuality = meta.quality;
                }
                if (hasSubtitles(voice)) {
                    group.hasSub = true;
                }
            });
            return groups;
        }

        function formatVoiceButtonLabel(meta) {
            var raw = String((meta && meta.voiceName) || 'Озвучка').trim();
            var cleaned = raw.replace(/\s*\((?:2160p|4K|1440p|QHD|1080p|FHD|720p|HD|480p|SD|Auto)\)(?=\s*(?:#\d+)?$)/i, '').trim();
            return cleaned || raw;
        }

        function findMatchingSeasonIndex(prevSeasonLabel, targetVoice) {
            if (!prevSeasonLabel || !targetVoice || !targetVoice.seasons || !targetVoice.seasons.length) {
                return 0;
            }
            var targetClean = cleanSeasonLabel(prevSeasonLabel);
            var targetNumMatch = targetClean.match(/(\d+)/);
            var targetNum = targetNumMatch ? targetNumMatch[1] : '';

            for (var i = 0; i < targetVoice.seasons.length; i++) {
                var sClean = cleanSeasonLabel(targetVoice.seasons[i].name);
                if (sClean === targetClean) return i;
            }
            if (targetNum) {
                for (var j = 0; j < targetVoice.seasons.length; j++) {
                    var sMatch = cleanSeasonLabel(targetVoice.seasons[j].name).match(/(\d+)/);
                    if (sMatch && sMatch[1] === targetNum) return j;
                }
            }
            return 0;
        }

        function getCurrentSeasonLabel() {
            if (!currentData || currentData.type !== 'tv' || !currentData.voices || !currentData.voices.length) {
                return '';
            }
            var curVoice = currentData.voices[selectedVoiceIdx] || currentData.voices[0];
            var curSeasons = (curVoice && curVoice.seasons) ? curVoice.seasons : [];
            var curSeason = curSeasons[selectedSeasonIdx] || curSeasons[0];
            return curSeason ? cleanSeasonLabel(curSeason.name) : '';
        }

        function openSourceDrawer() {
            if (!currentData || !currentData.voices || !currentData.voices.length) return;
            var activeVoice = currentData.voices[selectedVoiceIdx] || currentData.voices[0];
            var activeSource = parseVoiceMeta(activeVoice).source;
            var groups = getSourceGroups();

            var items = groups.map(function (group) {
                return {
                    title: [
                        group.source,
                        group.bestQuality,
                        group.hasSub ? 'SUB' : ''
                    ].filter(Boolean).join(' · '),
                    subtitle: group.entries.length === 1
                        ? group.entries[0].meta.voiceName
                        : pluralizeVoices(group.entries.length),
                    selected: group.source === activeSource,
                    source: group.source,
                    firstIndex: group.entries[0].index
                };
            });

            Lampa.Select.show({
                title: 'Джерело',
                items: items,
                onSelect: function (item) {
                    if (item.source !== activeSource) {
                        var prevSeasonLabel = getCurrentSeasonLabel();
                        selectedVoiceIdx = item.firstIndex;
                        var newVoice = currentData.voices[selectedVoiceIdx];
                        selectedSeasonIdx = findMatchingSeasonIndex(prevSeasonLabel, newVoice);
                        if (currentData.type === 'tv' && newVoice && newVoice.seasons && newVoice.seasons[selectedSeasonIdx]) {
                            saveLastState(movie, newVoice.name, newVoice.seasons[selectedSeasonIdx].name);
                        }
                    }
                    lastFocusKey = 'source';
                    lastFocused = null;
                    renderContent();
                    Lampa.Controller.toggle('content');
                },
                onBack: function () {
                    Lampa.Controller.toggle('content');
                }
            });
        }

        function openVoiceDrawer() {
            if (!currentData || !currentData.voices || !currentData.voices.length) return;
            var activeVoice = currentData.voices[selectedVoiceIdx] || currentData.voices[0];
            var activeSource = parseVoiceMeta(activeVoice).source;
            var groups = getSourceGroups();
            var activeGroup = null;
            for (var i = 0; i < groups.length; i++) {
                if (groups[i].source === activeSource) {
                    activeGroup = groups[i];
                    break;
                }
            }
            if (!activeGroup || !activeGroup.entries.length) return;

            var items = activeGroup.entries.map(function (entry) {
                var sub = [
                    entry.meta.quality,
                    entry.meta.releaseType,
                    hasSubtitles(entry.voice) ? 'SUB' : ''
                ].filter(Boolean).join(' · ') || movieTitle;
                return {
                    title: entry.meta.voiceName,
                    subtitle: sub,
                    selected: entry.index === selectedVoiceIdx,
                    index: entry.index
                };
            });

            Lampa.Select.show({
                title: 'Озвучка',
                items: items,
                onSelect: function (item) {
                    var prevSeasonLabel = getCurrentSeasonLabel();
                    selectedVoiceIdx = item.index;
                    var newVoice = currentData.voices[selectedVoiceIdx];
                    selectedSeasonIdx = findMatchingSeasonIndex(prevSeasonLabel, newVoice);
                    if (currentData.type === 'tv' && newVoice && newVoice.seasons && newVoice.seasons[selectedSeasonIdx]) {
                        saveLastState(movie, newVoice.name, newVoice.seasons[selectedSeasonIdx].name);
                    }
                    lastFocusKey = 'voice';
                    lastFocused = null;
                    renderContent();
                    Lampa.Controller.toggle('content');
                },
                onBack: function () {
                    Lampa.Controller.toggle('content');
                }
            });
        }

        function openSeasonDrawer() {
            if (!currentData || !currentData.voices || !currentData.voices.length) return;
            var activeVoice = currentData.voices[selectedVoiceIdx] || currentData.voices[0];
            var seasons = activeVoice.seasons || [];
            if (!seasons.length) return;

            var items = seasons.map(function (season, idx) {
                return {
                    title: cleanSeasonLabel(season.name),
                    subtitle: (season.episodes ? season.episodes.length + ' сер.' : ''),
                    selected: idx === selectedSeasonIdx,
                    index: idx
                };
            });

            Lampa.Select.show({
                title: 'Сезон',
                items: items,
                onSelect: function (item) {
                    selectedSeasonIdx = item.index;
                    lastFocusKey = 'season:' + item.index;
                    lastFocused = null;
                    renderContent();
                    Lampa.Controller.toggle('content');
                },
                onBack: function () {
                    Lampa.Controller.toggle('content');
                }
            });
        }

        function applyRemoteTimeline(state) {
            if (!state || !state.progress || !Lampa.Timeline || typeof Lampa.Timeline.update !== 'function') return;
            Object.keys(state.progress).forEach(function (itemKey) {
                var entry = state.progress[itemKey];
                if (!entry) return;
                var entryPct = entry.percent || 0;
                var entryTime = entry.time || 0;
                if (entryPct <= 0 && entryTime <= 0) return;
                try {
                    var hash = buildTimelineHash(movie, itemKey);
                    var currentTl = getTimelineData(hash);
                    var curPct = (currentTl && currentTl.percent) || 0;
                    var curTime = (currentTl && currentTl.time) || 0;
                    if (!currentTl || !curPct || entryPct > curPct || (entryPct === curPct && entryTime > curTime)) {
                        Lampa.Timeline.update({
                            hash: hash,
                            time: entryTime,
                            duration: entry.duration || 0,
                            percent: entryPct
                        });
                    }
                } catch (err) {}
            });
        }

        function applySavedVoiceAndSeason(response) {
            selectedVoiceIdx = 0;
            selectedSeasonIdx = 0;
            if (!response || response.type !== 'tv' || !response.voices || !response.voices.length) return;

            var preferredVoice = (remoteHistory && remoteHistory.last_voice) || '';
            var preferredSeason = (remoteHistory && remoteHistory.last_season) || '';
            var localSaved = getLastState(movie);
            if (!preferredVoice && localSaved && localSaved.voiceName) preferredVoice = localSaved.voiceName;
            if (!preferredSeason && localSaved && localSaved.seasonName) preferredSeason = localSaved.seasonName;

            if (preferredVoice) {
                var vIdx = response.voices.findIndex(function (v) {
                    return v.name === preferredVoice;
                });
                if (vIdx >= 0) selectedVoiceIdx = vIdx;
            }
            var chosenVoice = response.voices[selectedVoiceIdx] || response.voices[0];
            if (preferredSeason && chosenVoice && chosenVoice.seasons) {
                var targetSeason = cleanSeasonLabel(preferredSeason);
                var sIdx = chosenVoice.seasons.findIndex(function (s) {
                    return cleanSeasonLabel(s.name) === targetSeason;
                });
                if (sIdx >= 0) selectedSeasonIdx = sIdx;
            }
        }

        function fetchRemoteMediaHistory(onDone) {
            var pid = getActiveProfileId();
            var url = API_URL + '/history/' + encodeURIComponent(pid) + '/media/' + encodeURIComponent(mediaId);
            var handle = function (state) {
                remoteHistory = state || null;
                applyRemoteTimeline(remoteHistory);
                if (onDone) onDone();
            };
            if (typeof window.fetch === 'function') {
                window.fetch(url)
                    .then(function (r) { return r.json(); })
                    .then(handle)
                    .catch(function () { if (onDone) onDone(); });
            } else {
                new Lampa.Reguest().silent(url, handle, function () { if (onDone) onDone(); });
            }
        }

        function startPlaybackTracking(itemKey, tlHash, voiceName, seasonName, episodeName, initialPercent, onProgress) {
            var pid = getActiveProfileId();
            var meta = {
                media_id: mediaId,
                media_type: mediaType,
                item_key: itemKey,
                title: movieTitle,
                original_title: originalTitle,
                year: movieYear,
                poster_path: movie.poster_path || '',
                backdrop_path: movie.backdrop_path || '',
                last_voice: voiceName || '',
                last_season: seasonName || '',
                last_episode: episodeName || '',
                movie_card: compactCard
            };
            activePlayback = {
                profileId: pid,
                hash: tlHash,
                percent: initialPercent || 0,
                meta: meta,
                onProgress: onProgress || null,
                lastSentSig: ''
            };
            lastProgressPushTs = Date.now();
            var tl = getTimelineData(tlHash);
            sendProgressToServer(pid, Object.assign({}, meta, {
                time: (tl && tl.time) || 0,
                duration: (tl && tl.duration) || 0,
                percent: initialPercent || (tl && tl.percent) || 0
            }));
        }

        function promptCreateProfile() {
            if (!Lampa.Input || typeof Lampa.Input.edit !== 'function') {
                Lampa.Noty.show('Створення профілю доступне через клавіатуру Lampa');
                Lampa.Controller.toggle('content');
                return;
            }
            Lampa.Input.edit(
                {
                    title: 'Назва профілю',
                    value: '',
                    free: true,
                    nosave: true
                },
                function (newName) {
                    var trimmed = String(newName || '').trim();
                    if (!trimmed) {
                        Lampa.Controller.toggle('content');
                        return;
                    }
                    if (typeof window.fetch !== 'function') {
                        Lampa.Controller.toggle('content');
                        return;
                    }
                    window.fetch(API_URL + '/profiles', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ name: trimmed })
                    })
                        .then(function (r) { return r.json(); })
                        .then(function (created) {
                            if (created && created.id) {
                                setActiveProfileId(created.id);
                                loadProfilesList(function () {
                                    syncNativeLampaHistory(created.id, true);
                                    fetchRemoteMediaHistory(function () {
                                        if (currentData) applySavedVoiceAndSeason(currentData);
                                        lastFocusKey = 'profile';
                                        lastFocused = null;
                                        renderContent();
                                        Lampa.Controller.toggle('content');
                                    });
                                });
                            } else {
                                Lampa.Controller.toggle('content');
                            }
                        })
                        .catch(function () {
                            Lampa.Noty.show('Не вдалося створити профіль');
                            Lampa.Controller.toggle('content');
                        });
                }
            );
        }

        function openProfileDrawer() {
            loadProfilesList(function (list) {
                var activeId = getActiveProfileId();
                var profileList = (list && list.length) ? list : [getActiveProfileInfo()];
                var items = profileList.map(function (p) {
                    return {
                        title: p.name,
                        subtitle: (p.history_count || 0) + ' в історії',
                        selected: p.id === activeId,
                        profileId: p.id
                    };
                });
                items.push({
                    title: '+ Створити профіль',
                    subtitle: 'Окрема історія та прогрес перегляду',
                    selected: false,
                    create: true
                });

                Lampa.Select.show({
                    title: 'Профіль',
                    items: items,
                    onSelect: function (item) {
                        if (item.create) {
                            promptCreateProfile();
                            return;
                        }
                        if (!item.profileId) {
                            Lampa.Controller.toggle('content');
                            return;
                        }
                        setActiveProfileId(item.profileId);
                        syncNativeLampaHistory(item.profileId, true);
                        fetchRemoteMediaHistory(function () {
                            if (currentData) applySavedVoiceAndSeason(currentData);
                            lastFocusKey = 'profile';
                            lastFocused = null;
                            renderContent();
                            Lampa.Controller.toggle('content');
                        });
                    },
                    onBack: function () {
                        Lampa.Controller.toggle('content');
                    }
                });
            });
        }

        function getItemProgressDetails(watchKey, tlHash, itemKey, legacyWatchKey) {
            var remoteEntry = (remoteHistory && remoteHistory.progress && remoteHistory.progress[itemKey])
                ? remoteHistory.progress[itemKey]
                : null;
            var tl = tlHash ? getTimelineData(tlHash) : null;
            var percent = getWatchProgress(
                watchKey,
                tlHash,
                remoteEntry ? remoteEntry.percent : 0,
                legacyWatchKey
            );

            var timeSec = 0;
            var durationSec = 0;
            if (percent > 0) {
                var tlTime = (tl && typeof tl.time === 'number' && tl.time > 0) ? tl.time : 0;
                var tlDur = (tl && typeof tl.duration === 'number' && tl.duration > 0) ? tl.duration : 0;
                var remTime = (remoteEntry && typeof remoteEntry.time === 'number' && remoteEntry.time > 0)
                    ? remoteEntry.time
                    : 0;
                var remDur = (remoteEntry && typeof remoteEntry.duration === 'number' && remoteEntry.duration > 0)
                    ? remoteEntry.duration
                    : 0;
                if (remTime > tlTime) {
                    timeSec = remTime;
                    durationSec = remDur || tlDur;
                } else {
                    timeSec = tlTime;
                    durationSec = tlDur || remDur;
                }
            }

            return {
                percent: percent,
                time: timeSec,
                duration: durationSec,
                watched: percent >= 85,
                timeRange: formatTimeRange(timeSec, durationSec),
                updatedAt: (remoteEntry && typeof remoteEntry.updated_at === 'number') ? remoteEntry.updated_at : 0
            };
        }

        function getSeasonStats(season) {
            var eps = (season && season.episodes) ? season.episodes : [];
            var totalCount = eps.length;
            var watchedCount = 0;
            for (var i = 0; i < totalCount; i++) {
                var ep = eps[i];
                var itemKey = buildItemKey('tv', season.name, ep.name, i);
                var watchKey = getEpisodeWatchKey(movie, season.name, ep.name);
                var legacyWatchKey = getShowKey(movie) + '::' + (season.name || '') + '::' + (ep.name || '');
                var epHash = buildTimelineHash(movie, itemKey);
                var epRemotePct = (remoteHistory && remoteHistory.progress && remoteHistory.progress[itemKey])
                    ? remoteHistory.progress[itemKey].percent
                    : 0;
                if (getWatchProgress(watchKey, epHash, epRemotePct, legacyWatchKey) >= 85) {
                    watchedCount++;
                }
            }
            return {
                watchedCount: watchedCount,
                totalCount: totalCount,
                fullyWatched: totalCount > 0 && watchedCount === totalCount
            };
        }

        function makeEpisodeProgressHandler(activeVoice, season, ep, epItemKey, watchKey) {
            return function (pct, timeSec, durSec, skipServer) {
                var p = Math.min(
                    100,
                    Math.max(0, Math.round(pct || (durSec > 0 && timeSec > 0 ? (timeSec / durSec) * 100 : 0)))
                );
                if (p > 0) {
                    markWatched(watchKey, p);
                }
                if (!remoteHistory) remoteHistory = { progress: {} };
                if (!remoteHistory.progress) remoteHistory.progress = {};
                remoteHistory.progress[epItemKey] = {
                    time: Math.round(timeSec || 0),
                    duration: Math.round(durSec || 0),
                    percent: p,
                    updated_at: Date.now() / 1000
                };
                if (!skipServer) {
                    sendProgressToServer(getActiveProfileId(), {
                        media_id: mediaId,
                        media_type: 'tv',
                        item_key: epItemKey,
                        time: Math.round(timeSec || 0),
                        duration: Math.round(durSec || 0),
                        percent: p,
                        title: movieTitle,
                        original_title: originalTitle,
                        year: movieYear,
                        poster_path: movie.poster_path || '',
                        backdrop_path: movie.backdrop_path || '',
                        last_voice: activeVoice.name,
                        last_season: cleanSeasonLabel(season.name),
                        last_episode: ep.name,
                        movie_card: compactCard
                    });
                }
                refreshCurrentView();
            };
        }

        function buildSeasonPlaylist(activeVoice, season) {
            var episodes = (season && season.episodes) ? season.episodes : [];
            return episodes.map(function (ep, idx) {
                var epItemKey = buildItemKey('tv', season.name, ep.name, idx);
                var epWatchKey = getEpisodeWatchKey(movie, season.name, ep.name);
                var epHash = buildTimelineHash(movie, epItemKey);
                var subs = formatPlayerSubtitles(ep.subtitles);
                var item = {
                    title: movieTitle + ' — ' + season.name + ' — ' + ep.name,
                    url: buildPlayUrl(ep.url, subs),
                    timeline: createTrackedTimeline(
                        epHash,
                        makeEpisodeProgressHandler(activeVoice, season, ep, epItemKey, epWatchKey)
                    ),
                    card: compactCard
                };
                if (subs) item.subtitles = subs;
                return item;
            });
        }

        function playMovieVoice(activeVoice) {
            var cleanMovieUrl = sanitizePlayableUrl(activeVoice && activeVoice.url);
            if (!cleanMovieUrl) {
                Lampa.Noty.show('Некоректне посилання на відео');
                return;
            }
            var itemKey = buildItemKey('movie', 'movie', movieTitle, 0);
            var watchKey = getEpisodeWatchKey(movie, 'movie', activeVoice.name);
            var tlHash = buildTimelineHash(movie, itemKey);
            var details = getItemProgressDetails(watchKey, tlHash, itemKey);

            var onMovieProgress = function (pct, timeSec, durSec, skipServer) {
                var p = Math.min(
                    100,
                    Math.max(0, Math.round(pct || (durSec > 0 && timeSec > 0 ? (timeSec / durSec) * 100 : 0)))
                );
                if (p > 0) {
                    markWatched(watchKey, p);
                }
                if (!remoteHistory) remoteHistory = { progress: {} };
                if (!remoteHistory.progress) remoteHistory.progress = {};
                remoteHistory.progress[itemKey] = {
                    time: Math.round(timeSec || 0),
                    duration: Math.round(durSec || 0),
                    percent: p,
                    updated_at: Date.now() / 1000
                };
                if (!skipServer) {
                    sendProgressToServer(getActiveProfileId(), {
                        media_id: mediaId,
                        media_type: 'movie',
                        item_key: itemKey,
                        time: Math.round(timeSec || 0),
                        duration: Math.round(durSec || 0),
                        percent: p,
                        title: movieTitle,
                        original_title: originalTitle,
                        year: movieYear,
                        poster_path: movie.poster_path || '',
                        backdrop_path: movie.backdrop_path || '',
                        last_voice: activeVoice.name,
                        last_season: '',
                        last_episode: '',
                        movie_card: compactCard
                    });
                }
                refreshCurrentView();
            };

            startPlaybackTracking(itemKey, tlHash, activeVoice.name, '', '', details.percent, onMovieProgress);
            var subs = formatPlayerSubtitles(activeVoice.subtitles);
            var trackedTl = createTrackedTimeline(tlHash, onMovieProgress);
            var playPayload = {
                title: movieTitle,
                url: buildPlayUrl(cleanMovieUrl, subs),
                timeline: trackedTl,
                card: compactCard
            };
            if (subs) playPayload.subtitles = subs;
            Lampa.Player.play(playPayload);
        }

        function playTvEpisode(activeVoice, season, ep, epIdx, playlist) {
            var epItemKey = buildItemKey('tv', season.name, ep.name, epIdx);
            var watchKey = getEpisodeWatchKey(movie, season.name, ep.name);
            var legacyWatchKey = getShowKey(movie) + '::' + (season.name || '') + '::' + (ep.name || '');
            var epHash = buildTimelineHash(movie, epItemKey);
            var details = getItemProgressDetails(watchKey, epHash, epItemKey, legacyWatchKey);
            var onEpProgress = makeEpisodeProgressHandler(activeVoice, season, ep, epItemKey, watchKey);

            saveLastState(movie, activeVoice.name, season.name);
            startPlaybackTracking(
                epItemKey,
                epHash,
                activeVoice.name,
                cleanSeasonLabel(season.name),
                ep.name,
                details.percent,
                onEpProgress
            );

            if (String(ep.url || '').indexOf('uafilms://tv/') === 0) {
                var rawUrl = String(ep.url).replace('uafilms://tv/', '');
                var splitIdx = rawUrl.indexOf('?');
                var pathOnly = splitIdx >= 0 ? rawUrl.slice(0, splitIdx) : rawUrl;
                var extraQuery = splitIdx >= 0 ? rawUrl.slice(splitIdx + 1) : '';
                var parts = pathOnly.split('/');
                var resolveUrl =
                    API_URL +
                    '/resolve/tv?media_id=' + encodeURIComponent(parts[0]) +
                    '&season=' + encodeURIComponent(parts[1]) +
                    '&episode=' + encodeURIComponent(parts[2]) +
                    (extraQuery ? '&' + extraQuery : '');

                Lampa.Noty.show('Завантаження джерел серії...');
                network.silent(
                    resolveUrl,
                    function (res) {
                        var epVoices = (res && res.voices) ? res.voices : [];
                        if (!epVoices.length) {
                            Lampa.Noty.show('Джерела для цієї серії не знайдено');
                            return;
                        }
                        if (epVoices.length === 1) {
                            var singleCleanUrl = sanitizePlayableUrl(epVoices[0].url);
                            if (!singleCleanUrl) {
                                Lampa.Noty.show('Некоректне посилання на відео');
                                return;
                            }
                            var singleSubs = formatPlayerSubtitles(epVoices[0].subtitles);
                            var singlePlay = {
                                title: playlist[epIdx].title,
                                url: buildPlayUrl(singleCleanUrl, singleSubs),
                                timeline: createTrackedTimeline(epHash, onEpProgress),
                                card: compactCard
                            };
                            if (singleSubs) singlePlay.subtitles = singleSubs;
                            Lampa.Player.play(singlePlay);
                            return;
                        }
                        Lampa.Select.show({
                            title: 'Озвучка серії',
                            items: epVoices.map(function (v, vIdx) {
                                return {
                                    title: v.name + (hasSubtitles(v) ? ' · SUB' : ''),
                                    index: vIdx
                                };
                            }),
                            onSelect: function (chosen) {
                                var chosenVoice = epVoices[chosen.index];
                                var chosenCleanUrl = sanitizePlayableUrl(chosenVoice && chosenVoice.url);
                                if (!chosenCleanUrl) {
                                    Lampa.Noty.show('Порожнє або некоректне посилання на відео');
                                    Lampa.Controller.toggle('content');
                                    return;
                                }
                                var chosenSubs = formatPlayerSubtitles(chosenVoice.subtitles);
                                var chosenPlay = {
                                    title: playlist[epIdx].title,
                                    url: buildPlayUrl(chosenCleanUrl, chosenSubs),
                                    timeline: createTrackedTimeline(epHash, onEpProgress),
                                    card: compactCard
                                };
                                if (chosenSubs) chosenPlay.subtitles = chosenSubs;
                                Lampa.Player.play(chosenPlay);
                            },
                            onBack: function () {
                                Lampa.Controller.toggle('content');
                            }
                        });
                    },
                    function () {
                        Lampa.Noty.show('Помилка отримання потоку серії');
                    }
                );
                return;
            }

            var currentPlayItem = playlist[epIdx];
            if (!currentPlayItem || !sanitizePlayableUrl(currentPlayItem.url)) {
                Lampa.Noty.show('Некоректне посилання на серію');
                return;
            }
            var playablePlaylist = playlist.filter(function (pItem) {
                return Boolean(pItem && sanitizePlayableUrl(pItem.url));
            });
            Lampa.Player.play(currentPlayItem);
            if (playablePlaylist.length > 1) {
                Lampa.Player.playlist(playablePlaylist);
            }
        }

        function findResumeTarget(activeVoice) {
            if (!activeVoice) return null;
            if (currentData && currentData.type === 'tv') {
                var seasons = activeVoice.seasons || [];
                var bestInProgress = null;
                var lastWatched = null;
                var firstEp = null;

                for (var sIdx = 0; sIdx < seasons.length; sIdx++) {
                    var season = seasons[sIdx];
                    var eps = (season && season.episodes) ? season.episodes : [];
                    var sMatch = String((season && season.name) || '').match(/(\d+)/);
                    var sNum = sMatch ? sMatch[1] : String(sIdx + 1);

                    for (var eIdx = 0; eIdx < eps.length; eIdx++) {
                        var ep = eps[eIdx];
                        var itemKey = buildItemKey('tv', season.name, ep.name, eIdx);
                        var watchKey = getEpisodeWatchKey(movie, season.name, ep.name);
                        var legacyWatchKey = getShowKey(movie) + '::' + (season.name || '') + '::' + (ep.name || '');
                        var epHash = buildTimelineHash(movie, itemKey);
                        var details = getItemProgressDetails(watchKey, epHash, itemKey, legacyWatchKey);
                        var eNum = extractEpisodeNumber(ep.name, eIdx);

                        var candidate = {
                            type: 'tv',
                            mode: 'continue',
                            seasonIdx: sIdx,
                            epIdx: eIdx,
                            season: season,
                            ep: ep,
                            sNum: sNum,
                            eNum: eNum,
                            details: details
                        };

                        if (!firstEp) firstEp = candidate;
                        if (details.percent > 0 && !details.watched) {
                            if (!bestInProgress || details.updatedAt >= bestInProgress.details.updatedAt) {
                                bestInProgress = candidate;
                            }
                        } else if (details.watched) {
                            lastWatched = candidate;
                        }
                    }
                }

                if (bestInProgress) return bestInProgress;
                if (lastWatched) {
                    var curSeason = seasons[lastWatched.seasonIdx];
                    var curEps = (curSeason && curSeason.episodes) ? curSeason.episodes : [];
                    var nextSIdx = lastWatched.seasonIdx;
                    var nextEIdx = lastWatched.epIdx + 1;
                    if (nextEIdx >= curEps.length) {
                        nextSIdx = lastWatched.seasonIdx + 1;
                        nextEIdx = 0;
                    }
                    if (nextSIdx < seasons.length && seasons[nextSIdx].episodes && seasons[nextSIdx].episodes[nextEIdx]) {
                        var nSeason = seasons[nextSIdx];
                        var nEp = nSeason.episodes[nextEIdx];
                        var nSMatch = String(nSeason.name || '').match(/(\d+)/);
                        var nSNum = nSMatch ? nSMatch[1] : String(nextSIdx + 1);
                        var nENum = extractEpisodeNumber(nEp.name, nextEIdx);
                        var nItemKey = buildItemKey('tv', nSeason.name, nEp.name, nextEIdx);
                        var nWatchKey = getEpisodeWatchKey(movie, nSeason.name, nEp.name);
                        var nLegacyKey = getShowKey(movie) + '::' + (nSeason.name || '') + '::' + (nEp.name || '');
                        var nHash = buildTimelineHash(movie, nItemKey);
                        return {
                            type: 'tv',
                            mode: 'continue',
                            seasonIdx: nextSIdx,
                            epIdx: nextEIdx,
                            season: nSeason,
                            ep: nEp,
                            sNum: nSNum,
                            eNum: nENum,
                            details: getItemProgressDetails(nWatchKey, nHash, nItemKey, nLegacyKey)
                        };
                    }
                    return lastWatched;
                }
                if (firstEp) {
                    firstEp.mode = 'start';
                    return firstEp;
                }
                return null;
            }

            var movieItemKey = buildItemKey('movie', 'movie', movieTitle, 0);
            var movieWatchKey = getEpisodeWatchKey(movie, 'movie', activeVoice.name);
            var movieHash = buildTimelineHash(movie, movieItemKey);
            var movieDetails = getItemProgressDetails(movieWatchKey, movieHash, movieItemKey);
            if (movieDetails.percent > 0 && !movieDetails.watched) {
                return {
                    type: 'movie',
                    mode: 'continue',
                    details: movieDetails
                };
            }
            return null;
        }

        function renderControls(activeVoice) {
            controlsEl.empty();
            var isTvMode = Boolean(currentData && currentData.type === 'tv');
            var target = activeVoice ? findResumeTarget(activeVoice) : null;

            if (activeVoice) {
                var continueLabel = '';
                if (target && target.type === 'tv') {
                    if (target.mode === 'continue') {
                        continueLabel = 'Продовжити · С' + target.sNum + 'Е' + target.eNum +
                            (target.details.timeRange ? ' (' + target.details.timeRange + ')' : '');
                    } else {
                        continueLabel = 'Почати · С' + target.sNum + 'Е' + target.eNum;
                    }
                } else if (target && target.type === 'movie') {
                    continueLabel = 'Продовжити' +
                        (target.details.timeRange ? ' (' + target.details.timeRange + ')' : '');
                } else {
                    continueLabel = 'Дивитись';
                }
                var continueBtn = $('<div class="ua-local-side-btn ua-local-continue-btn selector"></div>');
                continueBtn.append(SVG_PLAY);
                continueBtn.append($('<span class="ua-local-pill-label"></span>').text(continueLabel));
                bindSelectorEvents(continueBtn, function () {
                    if (target && target.type === 'tv') {
                        selectedSeasonIdx = target.seasonIdx;
                        var playlist = buildSeasonPlaylist(activeVoice, target.season);
                        playTvEpisode(activeVoice, target.season, target.ep, target.epIdx, playlist);
                    } else {
                        playMovieVoice(activeVoice);
                    }
                }, 'continue', true);
                controlsEl.append(continueBtn);
            }

            if (isTvMode && activeVoice) {
                var meta = parseVoiceMeta(activeVoice);
                var sourceBtn = $('<div class="ua-local-side-btn selector"></div>');
                sourceBtn.append(
                    $('<span class="ua-local-pill-label"></span>').text('Джерело: ' + meta.source)
                );
                sourceBtn.append(SVG_CHEVRON);
                bindSelectorEvents(sourceBtn, openSourceDrawer, 'source', true);
                controlsEl.append(sourceBtn);

                var voiceBtn = $('<div class="ua-local-side-btn ua-local-voice-btn selector"></div>');
                voiceBtn.append(
                    $('<span class="ua-local-pill-label"></span>').text(
                        'Озвучка: ' + formatVoiceButtonLabel(meta)
                    )
                );
                voiceBtn.append(SVG_CHEVRON);
                bindSelectorEvents(voiceBtn, openVoiceDrawer, 'voice', true);
                controlsEl.append(voiceBtn);
            }

            var torrentsCount = (torrentsData && Array.isArray(torrentsData.items)) ? torrentsData.items.length : null;
            var torrentsLabel = 'Торренти' + (torrentsCount !== null && torrentsCount > 0 ? ' (' + torrentsCount + ')' : '');
            var torrentsBtn = $('<div class="ua-local-side-btn ua-local-torrents-btn selector"></div>').text(torrentsLabel);
            bindSelectorEvents(torrentsBtn, function () {
                lastFocusKey = 'torrents';
                Lampa.Activity.push({
                    url: '',
                    title: PLUGIN_TITLE + ' · Торренти',
                    component: 'ua_local_torrents',
                    movie: movie,
                    torrentsData: torrentsData,
                    page: 1
                });
            }, 'torrents', true);
            controlsEl.append(torrentsBtn);

            var prof = getActiveProfileInfo();
            var letter = String(prof.name || 'П').trim().charAt(0).toUpperCase() || 'П';
            var profBtn = $('<div class="ua-local-side-btn ua-local-profile-btn selector"></div>');
            profBtn.append(
                $('<span class="ua-local-avatar"></span>')
                    .css('background-color', prof.color || '#0ea5e9')
                    .text(letter)
            );
            profBtn.append($('<span class="ua-local-profile-label ua-local-pill-label"></span>').text('Профіль: ' + prof.name));
            bindSelectorEvents(profBtn, openProfileDrawer, 'profile', true);
            controlsEl.append(profBtn);
        }

        function updateTorrentsButtonLabel() {
            var btn = controlsEl.find('[data-focus-key="torrents"]');
            if (!btn.length) return;
            var cnt = (torrentsData && Array.isArray(torrentsData.items)) ? torrentsData.items.length : 0;
            btn.text('Торренти' + (cnt > 0 ? ' (' + cnt + ')' : ''));
        }

        function updateProfileButtonView() {
            var btn = controlsEl.find('[data-focus-key="profile"]');
            if (!btn.length) return;
            var prof = getActiveProfileInfo();
            var letter = String(prof.name || 'П').trim().charAt(0).toUpperCase() || 'П';
            btn.find('.ua-local-avatar').css('background-color', prof.color || '#0ea5e9').text(letter);
            btn.find('.ua-local-profile-label').text('Профіль: ' + prof.name);
        }

        function renderMovieView(activeVoice) {
            var groups = getSourceGroups();
            var allVoices = (currentData && currentData.voices) ? currentData.voices : [];

            if (selectedMovieSource !== 'all') {
                var validGroup = groups.some(function (g) { return g.source === selectedMovieSource; });
                if (!validGroup) selectedMovieSource = 'all';
            }

            if (groups.length > 1) {
                var filtersRow = $('<div class="ua-local-seasons"></div>');
                var allBtn = $('<div class="ua-local-season-btn selector"></div>');
                allBtn.append($('<span></span>').text('Усі'));
                allBtn.append($('<span class="ua-local-season-count"></span>').text(allVoices.length));
                if (selectedMovieSource === 'all') allBtn.addClass('is-active');
                bindSelectorEvents(allBtn, function () {
                    selectedMovieSource = 'all';
                    lastFocusKey = 'mfilter:all';
                    lastFocused = null;
                    renderContent();
                }, 'mfilter:all', false);
                filtersRow.append(allBtn);

                groups.forEach(function (g) {
                    var gBtn = $('<div class="ua-local-season-btn selector"></div>');
                    gBtn.append($('<span></span>').text(g.source));
                    gBtn.append($('<span class="ua-local-season-count"></span>').text(g.entries.length));
                    if (selectedMovieSource === g.source) gBtn.addClass('is-active');
                    bindSelectorEvents(gBtn, function () {
                        selectedMovieSource = g.source;
                        lastFocusKey = 'mfilter:' + g.source;
                        lastFocused = null;
                        renderContent();
                    }, 'mfilter:' + g.source, false);
                    filtersRow.append(gBtn);
                });
                pillsEl.append(filtersRow);
            }

            var filteredEntries = [];
            allVoices.forEach(function (v, idx) {
                var meta = parseVoiceMeta(v);
                if (selectedMovieSource === 'all' || meta.source === selectedMovieSource) {
                    filteredEntries.push({ voice: v, index: idx, meta: meta });
                }
            });

            var list = $('<div class="ua-local-voice-list"></div>');
            var firstRowNode = null;
            filteredEntries.forEach(function (entry) {
                var v = entry.voice;
                var meta = entry.meta;
                var itemKey = buildItemKey('movie', 'movie', movieTitle, 0);
                var watchKey = getEpisodeWatchKey(movie, 'movie', v.name);
                var tlHash = buildTimelineHash(movie, itemKey);
                var details = getItemProgressDetails(watchKey, tlHash, itemKey);
                var progress = details.percent;
                var watched = details.watched;

                var row = $('<div class="ua-local-voice-row selector"></div>');
                if (watched) row.addClass('is-watched');
                if (!firstRowNode) firstRowNode = row[0];

                var iconBox = $('<div class="ua-local-voice-icon"></div>').html(SVG_PLAY);
                if (progress > 0) {
                    var movieFillCls = watched ? 'ua-local-progress-fill is-done' : 'ua-local-progress-fill';
                    iconBox.append(
                        '<div class="ua-local-progress"><div class="' + movieFillCls + '" style="width:' +
                            progress +
                            '%"></div></div>'
                    );
                }

                var info = $('<div class="ua-local-row-info"></div>');
                info.append($('<div class="ua-local-row-title"></div>').text(formatVoiceButtonLabel(meta)));

                var sub = $('<div class="ua-local-row-sub"></div>');
                var subParts = [meta.source];
                if (meta.releaseType) subParts.push(meta.releaseType);
                sub.append($('<span></span>').text(subParts.join(' · ')));
                if (meta.quality) {
                    sub.append($('<span class="ua-local-t-badge"></span>').text(meta.quality));
                }
                sub.append($('<span class="ua-local-t-badge"></span>').text('UKR'));
                if (hasSubtitles(v)) {
                    sub.append($('<span class="ua-local-t-badge"></span>').text('SUB'));
                }
                if (watched) {
                    sub.append($('<span class="ua-local-ep-time"></span>').text('✓ Переглянуто'));
                }
                info.append(sub);

                row.append(iconBox, info);
                if (watched) {
                    row.append($('<div class="ua-local-row-right"></div>').append($('<span class="ua-local-row-check"></span>').html(SVG_CHECK)));
                }

                var rowFocusKey = 'mvoice:' + entry.index;
                row.on('hover:long', function () {
                    lastFocusKey = rowFocusKey;
                    var nextPct = watched ? 0 : 100;
                    var actionLabel = watched ? 'Зняти позначку перегляду' : 'Позначити переглянутим ✓';
                    Lampa.Select.show({
                        title: movieTitle,
                        items: [{ title: actionLabel, value: nextPct }],
                        onSelect: function (chosen) {
                            var pct = chosen.value;
                            markWatched(watchKey, pct);
                            if (Lampa.Timeline && typeof Lampa.Timeline.update === 'function') {
                                try {
                                    Lampa.Timeline.update({ hash: tlHash, time: 0, duration: 0, percent: pct });
                                } catch (err) {}
                            }
                            if (!remoteHistory) remoteHistory = { progress: {} };
                            if (!remoteHistory.progress) remoteHistory.progress = {};
                            remoteHistory.progress[itemKey] = {
                                time: 0,
                                duration: 0,
                                percent: pct,
                                updated_at: Date.now() / 1000
                            };
                            sendProgressToServer(getActiveProfileId(), {
                                media_id: mediaId,
                                media_type: 'movie',
                                item_key: itemKey,
                                time: 0,
                                duration: 0,
                                percent: pct,
                                title: movieTitle,
                                original_title: originalTitle,
                                year: movieYear,
                                poster_path: movie.poster_path || '',
                                backdrop_path: movie.backdrop_path || '',
                                last_voice: v.name,
                                last_season: '',
                                last_episode: '',
                                movie_card: compactCard
                            });
                            lastFocusKey = rowFocusKey;
                            lastFocused = null;
                            renderContent();
                            Lampa.Controller.toggle('content');
                        },
                        onBack: function () {
                            Lampa.Controller.toggle('content');
                        }
                    });
                });

                bindSelectorEvents(row, function () {
                    selectedVoiceIdx = entry.index;
                    playMovieVoice(v);
                }, rowFocusKey, false);

                list.append(row);
            });
            bodyEl.append(list);
            return firstRowNode;
        }

        function renderTvView(activeVoice) {
            var meta = parseVoiceMeta(activeVoice);
            var seasons = activeVoice.seasons || [];
            var activeSeason = seasons[selectedSeasonIdx] || seasons[0];

            if (seasons.length) {
                var seasonsRow = $('<div class="ua-local-seasons"></div>');
                seasons.forEach(function (season, sIdx) {
                    var stats = getSeasonStats(season);
                    var sBtn = $('<div class="ua-local-season-btn selector"></div>');
                    sBtn.append($('<span></span>').text(cleanSeasonLabel(season.name)));
                    sBtn.append(
                        $('<span class="ua-local-season-count"></span>').text(
                            stats.watchedCount + '/' + stats.totalCount
                        )
                    );
                    if (stats.fullyWatched) {
                        sBtn.append(' ✓');
                        sBtn.addClass('is-watched');
                    }
                    if (sIdx === selectedSeasonIdx) sBtn.addClass('is-active');

                    bindSelectorEvents(sBtn, function () {
                        selectedSeasonIdx = sIdx;
                        lastFocusKey = 'season:' + sIdx;
                        lastFocused = null;
                        saveLastState(movie, activeVoice.name, season.name);
                        renderContent();
                    }, 'season:' + sIdx, false);

                    seasonsRow.append(sBtn);
                });
                pillsEl.append(seasonsRow);
            }

            var episodes = (activeSeason && activeSeason.episodes) ? activeSeason.episodes : [];
            if (!episodes.length) {
                bodyEl.append('<div class="ua-local-status">У цьому сезоні серій не знайдено.</div>');
                return null;
            }

            var playlist = buildSeasonPlaylist(activeVoice, activeSeason);
            var resumeTarget = findResumeTarget(activeVoice);
            var resumeFocusNode = null;
            var firstEpNode = null;

            bodyEl.append(
                $('<div class="ua-local-section-title"></div>').text('Серії (' + episodes.length + ')')
            );

            var list = $('<div class="ua-local-ep-list"></div>');
            episodes.forEach(function (ep, epIdx) {
                var epItemKey = buildItemKey('tv', activeSeason.name, ep.name, epIdx);
                var watchKey = getEpisodeWatchKey(movie, activeSeason.name, ep.name);
                var legacyWatchKey = getShowKey(movie) + '::' + (activeSeason.name || '') + '::' + (ep.name || '');
                var epHash = buildTimelineHash(movie, epItemKey);
                var details = getItemProgressDetails(watchKey, epHash, epItemKey, legacyWatchKey);
                var progress = details.percent;
                var watched = details.watched;
                var epNum = extractEpisodeNumber(ep.name, epIdx);

                var row = $('<div class="ua-local-ep-row selector"></div>');
                if (watched) row.addClass('is-watched');
                if (!firstEpNode) firstEpNode = row[0];
                if (
                    resumeTarget &&
                    resumeTarget.type === 'tv' &&
                    resumeTarget.seasonIdx === selectedSeasonIdx &&
                    resumeTarget.epIdx === epIdx
                ) {
                    resumeFocusNode = row[0];
                }

                var thumb = $('<div class="ua-local-row-thumb"></div>');
                if (ep.image) {
                    thumb.css('background-image', 'url("' + ep.image + '")');
                    thumb.append($('<div class="ua-local-ep-num"></div>').text(epNum));
                } else {
                    thumb.append($('<div class="ua-local-row-num-fallback"></div>').text(epNum));
                }

                if (progress > 0) {
                    var fillCls = watched ? 'ua-local-progress-fill is-done' : 'ua-local-progress-fill';
                    thumb.append(
                        '<div class="ua-local-progress"><div class="' + fillCls + '" style="width:' +
                            progress +
                            '%"></div></div>'
                    );
                }

                var epRuntime = ep.runtime || runtimeMinutes;
                var info = $('<div class="ua-local-row-info"></div>');
                info.append($('<div class="ua-local-row-title"></div>').text(ep.name));

                var sub = $('<div class="ua-local-row-sub"></div>');
                if (watched) {
                    sub.append($('<span class="ua-local-ep-time"></span>').text('Переглянуто'));
                } else {
                    var subParts = [];
                    if (epRuntime) subParts.push(epRuntime + ' хв');
                    if (meta.voiceName) subParts.push(meta.voiceName);
                    sub.append($('<span></span>').text(subParts.join(' · ')));
                }
                info.append(sub);

                row.append(thumb, info);
                if (watched) {
                    row.append($('<div class="ua-local-row-right"></div>').append($('<span class="ua-local-row-check"></span>').html(SVG_CHECK)));
                }

                var epFocusKey = 'ep:' + epItemKey;
                row.on('hover:long', function () {
                    lastFocusKey = epFocusKey;
                    var nextPct = watched ? 0 : 100;
                    var actionLabel = watched ? 'Зняти позначку перегляду' : 'Позначити переглянутою ✓';
                    Lampa.Select.show({
                        title: ep.name,
                        items: [{ title: actionLabel, value: nextPct }],
                        onSelect: function (chosen) {
                            var pct = chosen.value;
                            markWatched(watchKey, pct);
                            if (Lampa.Timeline && typeof Lampa.Timeline.update === 'function') {
                                try {
                                    Lampa.Timeline.update({ hash: epHash, time: 0, duration: 0, percent: pct });
                                } catch (err) {}
                            }
                            if (!remoteHistory) remoteHistory = { progress: {} };
                            if (!remoteHistory.progress) remoteHistory.progress = {};
                            remoteHistory.progress[epItemKey] = {
                                time: 0,
                                duration: 0,
                                percent: pct,
                                updated_at: Date.now() / 1000
                            };
                            sendProgressToServer(getActiveProfileId(), {
                                media_id: mediaId,
                                media_type: 'tv',
                                item_key: epItemKey,
                                time: 0,
                                duration: 0,
                                percent: pct,
                                title: movieTitle,
                                original_title: originalTitle,
                                year: movieYear,
                                poster_path: movie.poster_path || '',
                                backdrop_path: movie.backdrop_path || '',
                                last_voice: activeVoice.name,
                                last_season: cleanSeasonLabel(activeSeason.name),
                                last_episode: ep.name,
                                movie_card: compactCard
                            });
                            lastFocusKey = epFocusKey;
                            lastFocused = null;
                            renderContent();
                            Lampa.Controller.toggle('content');
                        },
                        onBack: function () {
                            Lampa.Controller.toggle('content');
                        }
                    });
                });

                bindSelectorEvents(row, function () {
                    playTvEpisode(activeVoice, activeSeason, ep, epIdx, playlist);
                }, epFocusKey, false);

                list.append(row);
            });

            bodyEl.append(list);
            return resumeFocusNode || firstEpNode;
        }

        function loadTorrentsData() {
            if (torrentsLoading) return;
            var url = buildTorrentsUrlForMovie(movie);
            if (!url) return;
            torrentsLoading = true;
            var finish = function (data) {
                torrentsLoading = false;
                if (data && Array.isArray(data.items)) {
                    torrentsData = data;
                } else {
                    torrentsData = { items: [], total_found: 0, ukrainian_only: true };
                }
                if (currentData) {
                    updateTorrentsButtonLabel();
                }
            };
            if (typeof window.fetch === 'function') {
                window.fetch(url)
                    .then(function (r) { return r.json(); })
                    .then(finish)
                    .catch(function () { finish(null); });
            } else {
                new Lampa.Reguest().silent(url, finish, function () { finish(null); });
            }
        }

        function renderContent() {
            lastScrollRowY = -9999;
            renderHero();
            controlsEl.empty();
            pillsEl.empty();
            bodyEl.empty();

            var hasVoices = Boolean(currentData && currentData.voices && currentData.voices.length);
            var activeVoice = hasVoices ? (currentData.voices[selectedVoiceIdx] || currentData.voices[0]) : null;

            renderControls(activeVoice);

            if (!hasVoices) {
                var emptyEl = $('<div class="ua-local-status">На жаль, українські онлайн-джерела не знайдено.</div>');
                var retryBtn = $('<div class="ua-local-pill-btn selector">Спробувати ще раз</div>');
                bindSelectorEvents(retryBtn, loadData, 'retry', false);
                bodyEl.append(emptyEl, retryBtn);
                updateControllerCollection(
                    (torrentsData && torrentsData.items && torrentsData.items.length)
                        ? findElementByFocusKey('torrents')
                        : retryBtn[0]
                );
                return;
            }

            var preferredFocus = null;
            if (currentData.type === 'tv') {
                preferredFocus = renderTvView(activeVoice);
            } else {
                preferredFocus = renderMovieView(activeVoice);
            }

            updateControllerCollection(!lastFocusKey ? preferredFocus : null);
        }

        function loadData() {
            renderHero();
            controlsEl.empty();
            pillsEl.empty();
            bodyEl.html('<div class="ua-local-status">Пошук українських джерел...</div>');

            var queryUrl = buildSearchUrl(movie);
            loadTorrentsData();
            loadProfilesList(function () {
                if (currentData) updateProfileButtonView();
            });
            fetchRemoteMediaHistory(function () {
                if (currentData) {
                    var prevVoiceIdx = selectedVoiceIdx;
                    var prevSeasonIdx = selectedSeasonIdx;
                    applySavedVoiceAndSeason(currentData);
                    var hasRemoteProgress = Boolean(
                        remoteHistory && remoteHistory.progress && Object.keys(remoteHistory.progress).length > 0
                    );
                    if (hasRemoteProgress || selectedVoiceIdx !== prevVoiceIdx || selectedSeasonIdx !== prevSeasonIdx) {
                        renderContent();
                    }
                }
            });

            network.silent(
                queryUrl,
                function (response) {
                    currentData = response;
                    applySavedVoiceAndSeason(response);
                    lastFocusKey = '';
                    lastFocused = null;
                    lastRightFocused = null;
                    renderContent();
                },
                function () {
                    controlsEl.empty();
                    pillsEl.empty();
                    bodyEl.empty();
                    var errEl = $('<div class="ua-local-status">Помилка з\'єднання з сервером пошуку.</div>');
                    var retryBtn = $('<div class="ua-local-pill-btn selector">Повторити</div>');
                    bindSelectorEvents(retryBtn, loadData, 'retry', false);
                    bodyEl.append(errEl, retryBtn);
                    updateControllerCollection(retryBtn[0]);
                }
            );
        }

        function canRefreshNow() {
            if (!isActive || !currentData) return false;
            try {
                if (Lampa.Activity && typeof Lampa.Activity.active === 'function') {
                    var act = Lampa.Activity.active();
                    if (act && act.component !== 'ua_local') return false;
                }
                if (Lampa.Controller && typeof Lampa.Controller.enabled === 'function') {
                    var ctrl = Lampa.Controller.enabled();
                    if (ctrl && ctrl.name && ctrl.name !== 'content') return false;
                }
            } catch (err) {}
            return true;
        }

        function refreshCurrentView() {
            if (!canRefreshNow()) {
                needsRenderOnStart = true;
                return;
            }
            renderContent();
        }

        this.create = function () {
            injectStyles();
            activeComponentRefresh = refreshCurrentView;

            rightInnerEl.append(pillsEl, bodyEl);
            scroll.append(rightInnerEl);
            mainColEl.append(scroll.render());
            rootEl.append(sidebarEl, mainColEl);

            if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
                window.addEventListener('resize', onResize);
            }

            loadData();
            return rootEl;
        };

        this.start = function () {
            isActive = true;
            activeComponentRefresh = refreshCurrentView;
            var hadPlayback = Boolean(activePlayback);
            if (activePlayback) {
                flushActivePlayback(null, true);
                activePlayback = null;
            }
            lastScrollRowY = -9999;
            if (currentData && (hadPlayback || needsRenderOnStart)) {
                needsRenderOnStart = false;
                renderContent();
            }
            Lampa.Controller.add('content', {
                toggle: function () {
                    updateControllerCollection();
                },
                left: function () {
                    var activeNode = lastFocused;
                    if (activeNode && sidebarEl[0] && sidebarEl[0].contains(activeNode)) {
                        Lampa.Controller.toggle('menu');
                    } else if (activeNode && pillsEl[0] && pillsEl[0].contains(activeNode)) {
                        if (Navigator.canmove('left')) Navigator.move('left');
                        else focusSidebarFallback();
                    } else {
                        focusSidebarFallback();
                    }
                },
                right: function () {
                    var activeNode = lastFocused;
                    if (activeNode && sidebarEl[0] && sidebarEl[0].contains(activeNode)) {
                        var rightTarget = (lastRightFocused && mainColEl[0] && mainColEl[0].contains(lastRightFocused))
                            ? lastRightFocused
                            : mainColEl.find('.selector').first()[0];
                        if (rightTarget) {
                            Lampa.Controller.collectionFocus(rightTarget, rootEl);
                        }
                    } else if (Navigator.canmove('right')) {
                        Navigator.move('right');
                    }
                },
                up: function () {
                    if (Navigator.canmove('up')) Navigator.move('up');
                    else Lampa.Controller.toggle('head');
                },
                down: function () {
                    if (Navigator.canmove('down')) Navigator.move('down');
                },
                back: function () {
                    Lampa.Activity.backward();
                }
            });

            Lampa.Controller.toggle('content');
        };

        this.pause = function () {
            isActive = false;
            if (activeComponentRefresh === refreshCurrentView) {
                activeComponentRefresh = null;
            }
        };
        this.stop = function () {
            isActive = false;
            if (activeComponentRefresh === refreshCurrentView) {
                activeComponentRefresh = null;
            }
        };

        this.render = function () {
            return rootEl;
        };

        this.destroy = function () {
            isActive = false;
            if (activeComponentRefresh === refreshCurrentView) {
                activeComponentRefresh = null;
            }
            if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
                window.removeEventListener('resize', onResize);
            }
            network.clear();
            scroll.destroy();
            rootEl.remove();
        };
    }

    function UaLocalTorrentsComponent(object) {
        var network = new Lampa.Reguest();
        var scroll = new Lampa.Scroll({ mask: false, over: true });
        var rootEl = $('<div class="ua-local-split"></div>');
        var sidebarEl = $('<div class="ua-local-sidebar"></div>');
        var mainColEl = $('<div class="ua-local-main"></div>');
        var rightInnerEl = $('<div class="ua-local-right-inner"></div>');
        var pillsEl = $('<div></div>');
        var bodyEl = $('<div></div>');

        var lastFocused = null;
        var lastSidebarFocused = null;
        var lastRightFocused = null;
        var lastFocusKey = '';
        var lastScrollRowY = -9999;
        var torrentsData = (object && object.torrentsData && Array.isArray(object.torrentsData.items))
            ? object.torrentsData
            : null;
        var torrentsLoading = false;
        var activeFilter = 'all';

        var movie = (object && object.movie) || {};
        var mediaType = resolveMediaType(movie);
        var movieTitle = resolveMovieTitle(movie);
        var originalTitle = resolveOriginalTitle(movie);
        var movieYear = resolveMovieYear(movie);
        var mediaId = getShowKey(movie);
        var compactCard = buildCompactMovieCard(movie);
        var posterUrl = resolveImageUrl(movie.poster_path, 'w342') || movie.img || '';

        function syncSplitHeight() {
            try {
                var node = rootEl[0];
                if (!node) return;
                var rect = node.getBoundingClientRect();
                var top = rect && rect.top > 0 ? rect.top : 0;
                var avail = Math.max(300, (window.innerHeight || 720) - top);
                rootEl.css('height', avail + 'px');
            } catch (err) {}
            if (typeof scroll.height === 'function') scroll.height();
        }

        function onResize() {
            syncSplitHeight();
        }

        function findElementByFocusKey(key) {
            if (!key) return null;
            var items = rootEl.find('.selector');
            for (var i = 0; i < items.length; i++) {
                if (items[i].getAttribute('data-focus-key') === key) {
                    return items[i];
                }
            }
            return null;
        }

        function focusSidebarFallback() {
            var sideNode = sidebarEl[0];
            var target = (lastSidebarFocused && sideNode && sideNode.contains(lastSidebarFocused))
                ? lastSidebarFocused
                : sidebarEl.find('.selector').first()[0];
            if (target) {
                Lampa.Controller.collectionFocus(target, rootEl);
            } else {
                Lampa.Controller.toggle('menu');
            }
        }

        function updateControllerCollection(focusTarget) {
            syncSplitHeight();
            var domRoot = rootEl[0];
            Lampa.Controller.collectionSet(rootEl);
            var target = focusTarget
                || findElementByFocusKey(lastFocusKey)
                || (lastFocused && domRoot && domRoot.contains(lastFocused) ? lastFocused : null)
                || mainColEl.find('.selector').first()[0]
                || sidebarEl.find('.selector').first()[0]
                || false;
            if (target) {
                lastFocused = target;
                if (sidebarEl[0] && sidebarEl[0].contains(target)) {
                    lastSidebarFocused = target;
                } else {
                    lastRightFocused = target;
                }
                if (target.getAttribute && target.getAttribute('data-focus-key')) {
                    lastFocusKey = target.getAttribute('data-focus-key');
                }
            }
            Lampa.Controller.collectionFocus(target, rootEl);
        }

        function bindSelectorEvents(el, onActivate, focusKey, isSidebar) {
            if (focusKey) el.attr('data-focus-key', focusKey);
            el.on('hover:focus', function () {
                lastFocused = el[0];
                if (focusKey) lastFocusKey = focusKey;
                if (isSidebar) {
                    lastSidebarFocused = el[0];
                    return;
                }
                lastRightFocused = el[0];
                var rowY = el[0] ? el[0].offsetTop : -9999;
                if (lastScrollRowY < -9000 || Math.abs(rowY - lastScrollRowY) > 8) {
                    lastScrollRowY = rowY;
                    scroll.update(el, true);
                }
            });
            el.on('hover:enter click', function () {
                onActivate();
            });
        }

        function renderHero() {
            sidebarEl.empty();

            var posterRow = $('<div class="ua-local-poster-row"></div>');
            if (posterUrl) {
                posterRow.append($('<img class="ua-local-poster" alt="">').attr('src', posterUrl));
            } else {
                posterRow.append('<div class="ua-local-poster-empty"></div>');
            }

            var facts = extractMovieFacts(movie, null, 0);
            var factsCol = $('<div class="ua-local-poster-facts"></div>');
            if (facts.rating) {
                factsCol.append($('<div class="ua-local-rating"></div>').text('★ ' + facts.rating));
            }
            if (facts.yearCountry) {
                factsCol.append($('<div class="ua-local-fact-line"></div>').text(facts.yearCountry));
            }
            factsCol.append($('<div class="ua-local-fact-line"></div>').text('Торренти'));
            if (facts.genresText) {
                factsCol.append($('<div class="ua-local-fact-genres"></div>').text(facts.genresText));
            }
            posterRow.append(factsCol);
            sidebarEl.append(posterRow);

            sidebarEl.append($('<div class="ua-local-title"></div>').text(movieTitle));
            if (movie.overview) {
                sidebarEl.append($('<div class="ua-local-side-overview"></div>').text(movie.overview));
            }
            sidebarEl.append('<div class="ua-local-side-divider"></div>');

            var actions = $('<div class="ua-local-side-actions"></div>');
            var refreshBtn = $('<div class="ua-local-side-btn selector">Оновити</div>');
            bindSelectorEvents(refreshBtn, function () {
                lastFocusKey = 'tfilter:refresh';
                loadTorrents(true);
            }, 'tfilter:refresh', true);
            actions.append(refreshBtn);

            var backBtn = $('<div class="ua-local-side-btn selector">← Назад</div>');
            bindSelectorEvents(backBtn, function () {
                Lampa.Activity.backward();
            }, 'tfilter:back', true);
            actions.append(backBtn);

            sidebarEl.append(actions);
        }

        function matchesFilter(item, filterKey) {
            if (!item) return false;
            if (filterKey === '4k') return item.quality === '4K';
            if (filterKey === '1080p') return item.quality === '1080p';
            if (filterKey === 'toloka') {
                var tr = String(item.tracker || '').toLowerCase();
                return tr.indexOf('toloka') >= 0 || tr.indexOf('mazepa') >= 0;
            }
            return true;
        }

        function renderContent() {
            lastScrollRowY = -9999;
            renderHero();
            pillsEl.empty();
            bodyEl.empty();

            var allItems = (torrentsData && Array.isArray(torrentsData.items)) ? torrentsData.items : [];
            if (torrentsLoading && !allItems.length) {
                bodyEl.append('<div class="ua-local-status">Пошук українських торрентів...</div>');
                updateControllerCollection();
                return;
            }

            if (!allItems.length) {
                bodyEl.append('<div class="ua-local-status">Українські торренти не знайдено.</div>');
                var retryBtn = $('<div class="ua-local-pill-btn selector">Повторити пошук</div>');
                bindSelectorEvents(retryBtn, function () {
                    loadTorrents(true);
                }, 'retry-torrents', false);
                bodyEl.append(retryBtn);
                updateControllerCollection(retryBtn[0]);
                return;
            }

            var count4k = allItems.filter(function (x) { return matchesFilter(x, '4k'); }).length;
            var count1080 = allItems.filter(function (x) { return matchesFilter(x, '1080p'); }).length;
            var countToloka = allItems.filter(function (x) { return matchesFilter(x, 'toloka'); }).length;

            if (
                (activeFilter === '4k' && !count4k) ||
                (activeFilter === '1080p' && !count1080) ||
                (activeFilter === 'toloka' && !countToloka)
            ) {
                activeFilter = 'all';
            }

            var leftFilters = $('<div class="ua-local-seasons"></div>');
            var filterDefs = [
                { key: 'all', label: 'Усі', count: allItems.length }
            ];
            if (count4k > 0) filterDefs.push({ key: '4k', label: '4K', count: count4k });
            if (count1080 > 0) filterDefs.push({ key: '1080p', label: '1080p', count: count1080 });
            if (countToloka > 0) filterDefs.push({ key: 'toloka', label: 'Toloka', count: countToloka });

            filterDefs.forEach(function (fd) {
                var btn = $('<div class="ua-local-season-btn selector"></div>');
                btn.append($('<span></span>').text(fd.label));
                btn.append($('<span class="ua-local-season-count"></span>').text(fd.count));
                if (activeFilter === fd.key) btn.addClass('is-active');
                bindSelectorEvents(btn, function () {
                    activeFilter = fd.key;
                    lastFocusKey = 'tfilter:' + fd.key;
                    lastFocused = null;
                    renderContent();
                }, 'tfilter:' + fd.key, false);
                leftFilters.append(btn);
            });
            pillsEl.append(leftFilters);

            var filtered = allItems.filter(function (x) { return matchesFilter(x, activeFilter); });
            bodyEl.append(
                $('<div class="ua-local-section-title"></div>').text('Українські торренти (' + filtered.length + ')')
            );

            var list = $('<div class="ua-local-torrent-list"></div>');
            var firstTorrentNode = null;
            filtered.forEach(function (item, idx) {
                var card = $('<div class="ua-local-torrent-card selector"></div>');
                if (!firstTorrentNode) firstTorrentNode = card[0];
                card.append($('<div class="ua-local-torrent-title"></div>').text(item.title));

                var metaRow = $('<div class="ua-local-torrent-meta"></div>');
                if (item.quality) {
                    metaRow.append($('<span class="ua-local-t-badge"></span>').text(item.quality));
                }
                if (item.hdr) {
                    metaRow.append($('<span class="ua-local-t-badge is-hdr"></span>').text(item.hdr));
                }
                if (item.ukrainian) {
                    metaRow.append($('<span class="ua-local-t-badge is-uk"></span>').text('UKR'));
                }
                if (item.size_text) {
                    metaRow.append($('<span></span>').text(item.size_text));
                }
                var seeds = Number(item.seeders || 0);
                var seedEl = $('<span class="ua-local-t-seeds"></span>').text('▲ ' + seeds);
                if (seeds < 3) seedEl.addClass('is-low');
                metaRow.append(seedEl);
                if (item.tracker) {
                    metaRow.append($('<span></span>').text(item.tracker));
                }
                if (item.voices && item.voices.length) {
                    metaRow.append($('<span></span>').text('· ' + item.voices.join(', ')));
                }
                card.append(metaRow);

                bindSelectorEvents(card, function () {
                    ensureTorrserverUrl();
                    if (!Lampa.Torrent || typeof Lampa.Torrent.start !== 'function') {
                        Lampa.Noty.show('Модуль торрентів Lampa недоступний');
                        return;
                    }
                    sendProgressToServer(getActiveProfileId(), {
                        media_id: mediaId,
                        media_type: mediaType,
                        item_key: mediaType === 'tv' ? 's1e1' : 'movie',
                        time: 0,
                        duration: 0,
                        percent: 0,
                        title: movieTitle,
                        original_title: originalTitle,
                        year: movieYear,
                        poster_path: movie.poster_path || '',
                        backdrop_path: movie.backdrop_path || '',
                        last_voice: '[torrent]',
                        last_season: mediaType === 'tv' ? 'Сезон 1' : '',
                        last_episode: '',
                        movie_card: compactCard
                    });
                    Lampa.Torrent.start(
                        {
                            Title: item.title,
                            title: item.title,
                            poster: posterUrl,
                            MagnetUri: item.magnet,
                            Size: item.size || 0,
                            Seeders: item.seeders || 0,
                            Peers: item.peers || 0,
                            Tracker: item.tracker || '',
                            PublishDate: item.publish_date || '',
                            ffprobe: item.ffprobe || []
                        },
                        movie
                    );
                }, 'torrent:' + idx, false);

                list.append(card);
            });
            bodyEl.append(list);

            updateControllerCollection(!lastFocusKey ? firstTorrentNode : null);
        }

        function loadTorrents(forceRefresh) {
            if (torrentsLoading) return;
            var url = buildTorrentsUrlForMovie(movie);
            if (!url) return;
            if (forceRefresh) {
                torrentsData = null;
            }
            torrentsLoading = true;
            renderContent();

            var finish = function (data) {
                torrentsLoading = false;
                if (data && Array.isArray(data.items)) {
                    torrentsData = data;
                } else {
                    torrentsData = { items: [], total_found: 0, ukrainian_only: true };
                }
                renderContent();
            };

            if (typeof window.fetch === 'function') {
                window.fetch(url)
                    .then(function (r) { return r.json(); })
                    .then(finish)
                    .catch(function () { finish(null); });
            } else {
                new Lampa.Reguest().silent(url, finish, function () { finish(null); });
            }
        }

        this.create = function () {
            injectStyles();
            rightInnerEl.append(pillsEl, bodyEl);
            scroll.append(rightInnerEl);
            mainColEl.append(scroll.render());
            rootEl.append(sidebarEl, mainColEl);

            if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
                window.addEventListener('resize', onResize);
            }

            if (torrentsData && Array.isArray(torrentsData.items)) {
                renderContent();
            } else {
                loadTorrents(false);
            }
            return rootEl;
        };

        this.start = function () {
            lastScrollRowY = -9999;
            Lampa.Controller.add('content', {
                toggle: function () {
                    updateControllerCollection();
                },
                left: function () {
                    var activeNode = lastFocused;
                    if (activeNode && sidebarEl[0] && sidebarEl[0].contains(activeNode)) {
                        Lampa.Controller.toggle('menu');
                    } else if (activeNode && pillsEl[0] && pillsEl[0].contains(activeNode)) {
                        if (Navigator.canmove('left')) Navigator.move('left');
                        else focusSidebarFallback();
                    } else {
                        focusSidebarFallback();
                    }
                },
                right: function () {
                    var activeNode = lastFocused;
                    if (activeNode && sidebarEl[0] && sidebarEl[0].contains(activeNode)) {
                        var rightTarget = (lastRightFocused && mainColEl[0] && mainColEl[0].contains(lastRightFocused))
                            ? lastRightFocused
                            : mainColEl.find('.selector').first()[0];
                        if (rightTarget) {
                            Lampa.Controller.collectionFocus(rightTarget, rootEl);
                        }
                    } else if (Navigator.canmove('right')) {
                        Navigator.move('right');
                    }
                },
                up: function () {
                    if (Navigator.canmove('up')) Navigator.move('up');
                    else Lampa.Controller.toggle('head');
                },
                down: function () {
                    if (Navigator.canmove('down')) Navigator.move('down');
                },
                back: function () {
                    Lampa.Activity.backward();
                }
            });

            Lampa.Controller.toggle('content');
        };

        this.pause = function () {};
        this.stop = function () {};

        this.render = function () {
            return rootEl;
        };

        this.destroy = function () {
            if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
                window.removeEventListener('resize', onResize);
            }
            network.clear();
            scroll.destroy();
            rootEl.remove();
        };
    }

    function attachMovieCardButton() {
        Lampa.Listener.follow('full', function (e) {
            if (e.type !== 'complite') return;

            var render = e.object.activity.render();
            if (render.find('.view--ua-local').length) return;

            function createCardButton(extraClass) {
                var cls = 'full-start__button selector view--ua-local' + (extraClass ? ' ' + extraClass : '');
                var btn = $(
                    '<div class="' + cls + '">' +
                        '<svg width="24" height="24" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' +
                            '<path d="M8 5v14l11-7z"/>' +
                        '</svg>' +
                        '<span></span>' +
                    '</div>'
                );
                btn.find('span').text(PLUGIN_TITLE);

                btn.on('hover:enter click', function () {
                    Lampa.Activity.push({
                        url: '',
                        title: PLUGIN_TITLE,
                        component: 'ua_local',
                        movie: e.data.movie,
                        page: 1
                    });
                });
                return btn;
            }

            var newButtons = render.find('.full-start-new__buttons').first();
            if (newButtons.length) {
                var hiddenContainer = render.find('.buttons--container').first();
                if (hiddenContainer.length) {
                    var hiddenTorrent = hiddenContainer.find('.view--torrent').first();
                    var menuBtn = createCardButton('');
                    if (hiddenTorrent.length) {
                        hiddenTorrent.after(menuBtn);
                    } else {
                        hiddenContainer.append(menuBtn);
                    }
                }

                var directBtn = createCardButton('view--ua-local-direct');
                directBtn.on('hover:focus', function () {
                    var head = e.link && e.link.items && e.link.items[0];
                    if (head) head.last = directBtn[0];
                });
                newButtons.prepend(directBtn);
                var cardHead = e.link && e.link.items && e.link.items[0];
                if (cardHead) cardHead.last = directBtn[0];
            } else {
                var legacyBtn = createCardButton('');
                var torrentBtn = render.find('.view--torrent');
                if (torrentBtn.length) {
                    torrentBtn.after(legacyBtn);
                } else {
                    var buttonsContainer = render.find('.full-start__buttons').first();
                    if (buttonsContainer.length) {
                        buttonsContainer.prepend(legacyBtn);
                    }
                }
            }

            if (Lampa.Controller && typeof Lampa.Controller.enabled === 'function') {
                var enabledCtrl = Lampa.Controller.enabled();
                if (enabledCtrl && enabledCtrl.name === 'full_start') {
                    Lampa.Controller.toggle('full_start');
                }
            }

            if (e.data && e.data.movie) {
                prefetchMovie(e.data.movie);
            }
        });
    }

    function startPlugin() {
        ensureTorrserverUrl();
        Lampa.Component.add('ua_local', UaLocalComponent);
        Lampa.Component.add('ua_local_torrents', UaLocalTorrentsComponent);
        bindGlobalPlayerListener();
        bindHistoryAutoSync();
        registerContinueRow();
        attachMovieCardButton();
        loadProfilesList(function () {
            syncNativeLampaHistory(getActiveProfileId(), true);
        });
    }

    if (window.appready) {
        startPlugin();
    } else {
        Lampa.Listener.follow('app', function (e) {
            if (e.type === 'ready') startPlugin();
        });
    }
})();
