"""MetaDB Watchlink server: saves plays sent by Watchlink bots into a MetaDB account.

Runs on the MetaDB server, next to MetaDB's containers, and changes nothing in MetaDB's code. It checks the
MetaDB API key the bot sends against MetaDB's own `apikey` table, reads the title through MetaDB's public API,
and logs the play in MetaDB's watch tracking tables (`library_entry`, `watch_event`) the way the site's
"episodes watched" does.

    POST /api/watched/{movie|tv}/{id}   Authorization: Bearer <MetaDB API key>
         {"season": 2, "episode": 5, "watched_at": "2026-12-10T21:30:00Z",   (all optional for a movie)
          "aired": "2012-04-15", "episode_title": "The Night Lands",          (to find the TMDB episode)
          "span": 0, "name": "Game of Thrones", "year": 2011,                 (more episodes in the file; to find the title)
          "numbering": "tvdb-default",                                         (how the server numbers: see tmdb_episode)
          "ids": {"tmdb": 1399, "tvdb": 121361}}                               (the show's ids, for the anime fallback)
    {id} can be "search": the title is then found by name and year (see identify).
    GET  /health
"""

import base64
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg

DATABASE_URL = os.environ.get("DATABASE_URL", "")
METADB_API_URL = os.environ.get("METADB_API_URL", "http://api:8080").rstrip("/")
PORT = int(os.environ.get("PORT", "8090"))

MAX_STEP = 2000  # episodes logged by one play, as on the site
PATH_RE = re.compile(r"^/api/watched/(movie|tv)/([^/?]+)$")
ID_RE = re.compile(r"^([mt]\d{1,15}|\d{1,9}|(tvdb|anidb)-\d{1,9}|imdb-tt\d{1,10}|search)$")  # MetaDB's API's ids, or search


class Fail(Exception):
    def __init__(self, status, code, message, retry_after=None):
        super().__init__(message)
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after


# ---------- Who is calling ----------


def key_hash(key):
    """How MetaDB stores API keys: base64url SHA-256, no padding."""
    return base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()).rstrip(b"=").decode()


def user_for(conn, key):
    """The key owner's user id, with the same rules as MetaDB's API: unknown, off or expired keys and suspended
    accounts are refused."""
    row = conn.execute(
        """SELECT k."referenceId",
                  coalesce(k.enabled, true) AND (k."expiresAt" IS NULL OR k."expiresAt" > now()),
                  coalesce(u.banned, false) AND (u."banExpires" IS NULL OR u."banExpires" > now())
           FROM apikey k JOIN "user" u ON u.id = k."referenceId" WHERE k.key = %s""",
        (key_hash(key),),
    ).fetchone()
    if not row or not row[1]:
        raise Fail(401, "invalid_api_key", "That API key is invalid, revoked or expired.")
    if row[2]:
        raise Fail(403, "account_suspended", "The account that owns this API key is suspended.")
    conn.execute('UPDATE apikey SET "lastRequest" = now() WHERE key = %s', (key_hash(key),))  # "last used" on Settings
    return row[0]


# ---------- Titles, through MetaDB's public API ----------

_titles, _titles_lock = {}, threading.Lock()
TITLE_TTL = 6 * 3600  # TMDB data; an import of one show's 500 episodes then costs one API call, not 500


def api_get(path, key):
    """GET from MetaDB's API with the caller's key; MetaDB's refusals are passed on."""
    req = urllib.request.Request(f"{METADB_API_URL}{path}", headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return json.load(res)
    except urllib.error.HTTPError as e:
        try:
            err = json.load(e).get("error", {})
        except ValueError:
            err = {}
        if e.code in (401, 403, 404, 429):
            raise Fail(e.code, err.get("code", "error"), err.get("message", "MetaDB refused the request."), e.headers.get("Retry-After"))
        raise Fail(502, "metadb_unavailable", f"MetaDB's API answered {e.code}.")
    except (OSError, ValueError) as e:
        raise Fail(502, "metadb_unavailable", f"MetaDB's API can't be reached: {e}")


def title(media, ref, key):
    with _titles_lock:
        hit = _titles.get((media, ref))
    if hit and hit[0] > time.time():
        return hit[1]
    d = api_get(f"/api/v1/{media}/{ref}", key)
    keep = {k: d.get(k) for k in ("id", "tmdb_id", "title", "name", "poster_path", "release_date", "first_air_date", "runtime",
                                  "number_of_episodes", "episode_run_time", "last_episode_to_air", "seasons", "genres",
                                  "original_language", "origin_country")}
    with _titles_lock:
        if len(_titles) > 20000:  # a rough cap; the entries are small
            _titles.clear()
        _titles[(media, ref)] = (time.time() + TITLE_TTL, keep)
    return keep


def is_anime(d):
    """Animation made in Japan, by TMDB's genres, original language and country of origin."""
    animated = any(g.get("id") == 16 or str(g.get("name", "")).casefold() == "animation" for g in d.get("genres") or [] if isinstance(g, dict))
    return animated and (d.get("original_language") == "ja" or "JP" in (d.get("origin_country") or []))


def about(d):
    """What a bot shows about the title it logged a play for."""
    return {"title": d.get("title") or d.get("name") or "", "poster_path": d.get("poster_path"), "anime": is_anime(d),
            "episodes": d.get("number_of_episodes"), "year": (d.get("release_date") or d.get("first_air_date") or "")[:4] or None}


def episode_number(show, season, episode):
    """Season s, episode e as the show's nth episode (1 = first), the count the site's "episodes watched" uses.
    Specials (season 0) aren't counted: 0."""
    if season < 1 or episode < 1:
        return 0
    return episode + sum(s.get("episode_count") or 0 for s in show.get("seasons") or [] if 1 <= (s.get("season_number") or 0) < season)


def facts(media, d, season, episode, span=0):
    """(nth episode, episodes in total or 0 if unknown, minutes per episode) for a play; nth is 0 if TMDB doesn't
    list that episode (a special, or not on TMDB yet), so nothing is counted rather than a guess. `span`: more
    episodes in the same file (S01E01-E02 is episode 1, span 1)."""
    if media == "movie":
        return 1, 1, d.get("runtime") or 0
    total = d.get("number_of_episodes") or 0
    runs = d.get("episode_run_time") or []
    minutes = (runs[0] if runs else 0) or (d.get("last_episode_to_air") or {}).get("runtime") or 0
    counts = {s.get("season_number"): s.get("episode_count") or 0 for s in d.get("seasons") or []}
    if season >= 1 and episode <= counts.get(season, 0):
        n = episode_number(d, season, episode)
    elif season == 1 and episode <= total:
        n = episode  # numbered from the start (one long season on the server, several on TMDB)
    else:
        n = 0
    if n and span:
        n = min(n + span, total) if total else n + span
    return n, total, minutes


# ---------- Matching episodes by air date ----------
# Media servers number episodes their own way: AniDB lists each anime season as its own entry numbered from 1,
# TheTVDB (and Sonarr's file names) often splits seasons differently from TMDB, some files are numbered absolutely.
# MetaDB counts by TMDB's seasons. The day an episode first aired is the same everywhere, so a play that comes with
# its air date is matched to the TMDB episode that aired that day, in MetaDB's own season lists.

_episodes, _episodes_lock = {}, threading.Lock()


def episodes(d, key):
    """[(air date, season, episode, name)] of every TMDB episode of the show, through MetaDB's API (cached)."""
    tmdb_id = d.get("tmdb_id")
    with _episodes_lock:
        hit = _episodes.get(tmdb_id)
    if hit and hit[0] > time.time():
        return hit[1]
    eps = []
    for s in d.get("seasons") or []:
        n = s.get("season_number")
        if isinstance(n, int) and s.get("episode_count"):
            try:
                season = api_get(f"/api/v1/tv/{tmdb_id}/season/{n}", key)
            except Fail as f:
                if f.status != 404:
                    raise
                continue  # listed in the show but not found: TMDB sometimes lags
            eps += [(e.get("air_date") or "", n, e.get("episode_number"), e.get("name") or "") for e in season.get("episodes") or []
                    if isinstance(e.get("episode_number"), int)]
    eps.sort(key=lambda e: (e[1] == 0, e[1], e[2]))  # regular seasons first: on a tie, a special loses
    with _episodes_lock:
        if len(_episodes) > 5000:  # a rough cap
            _episodes.clear()
        _episodes[tmdb_id] = (time.time() + TITLE_TTL, eps)
    return eps


# TheTVDB's numbering (Sonarr's file names, Plex set to a TheTVDB order) through MetaDB's own episode orders, which
# match every TheTVDB episode to its TMDB season and episode. They exist when MetaDB has TheTVDB switched on.

NUMBERINGS = ("tmdb", "tvdb-default", "tvdb-dvd", "tvdb-absolute", "anidb")  # tvdb-default: TheTVDB's aired order
_orders, _orders_lock = {}, threading.Lock()


def order_map(groups, absolute):
    """{(season, episode) in an order: TMDB's (season, episode)}. An absolute order is one long season 1; others are
    grouped by season ("Season 2", "Specials"), numbered by position. Episodes not matched to TMDB are left out."""
    out = {}
    if absolute:
        groups = [{"name": "Season 1", "episodes": [e for g in groups for e in g.get("episodes") or []]}]
    for g in groups:
        name = (g.get("name") or "").strip()
        number = re.search(r"(\d+)$", name)
        season = 0 if re.fullmatch(r"(?i)specials?", name) else int(number[1]) if number else None
        if season is None:
            continue  # a group that isn't a season: no numbers to map from
        for i, e in enumerate(g.get("episodes") or [], 1):
            if isinstance(e.get("season"), int) and isinstance(e.get("episode"), int):
                out[(season, i)] = (e["season"], e["episode"])
    return out


def tvdb_order(d, order, key):
    """order_map of the show's TheTVDB `order` (cached); {} if MetaDB doesn't have it."""
    tmdb_id = d.get("tmdb_id")
    with _orders_lock:
        hit = _orders.get((tmdb_id, order))
    if hit and hit[0] > time.time():
        return hit[1]
    try:
        groups = (api_get(f"/api/v1/tv/{tmdb_id}/orders/{order}", key).get("order") or {}).get("groups") or []
    except Fail as f:
        if f.status != 404:
            raise
        groups = []  # MetaDB without TheTVDB, or a show TheTVDB doesn't have
    found = order_map(groups, order == "tvdb-absolute")
    with _orders_lock:
        if len(_orders) > 5000:
            _orders.clear()
        _orders[(tmdb_id, order)] = (time.time() + TITLE_TTL, found)
    return found


def tmdb_episode(d, key, season, episode, aired, ep_title, numbering):
    """TMDB's (season, episode) for a play. Numbered by a TheTVDB order: that order first, then the air date. Otherwise
    the air date first, then TheTVDB's aired order (most files are named by Sonarr, which uses it), unless the server
    said it numbers by TMDB. Numbered by AniDB (every season from 1): the air date only. None: not placed."""
    by_date = lambda: match_aired(episodes(d, key), aired, ep_title, season, episode) if aired else None  # noqa: E731
    by_order = lambda order: tvdb_order(d, order, key).get((season, episode))  # noqa: E731
    if numbering == "anidb":
        return by_date()
    if numbering and numbering.startswith("tvdb"):
        return by_order(numbering) or by_date()
    return by_date() or (None if numbering == "tmdb" else by_order("tvdb-default"))


def _plain(name):
    return re.sub(r"[^0-9a-z]+", "", name.casefold())


def match_aired(eps, aired, name, season, episode):
    """TMDB's (season, episode) for the episode that first aired on `aired` (YYYY-MM-DD); a day either side if none
    did that day (time zones: anime often airs past midnight in Japan). Several the same day (a double premiere, a
    whole season released at once): the one with the same title, else the same numbers, else the first. None if
    nothing aired then."""
    day = date.fromisoformat(aired)
    for slack in (0, 1):
        found = [e for e in eps if e[0] and abs((date.fromisoformat(e[0]) - day).days) <= slack]
        if found:
            break
    else:
        return None
    plain = _plain(name)
    best = ([e for e in found if plain and _plain(e[3]) == plain] or [e for e in found if (e[1], e[2]) == (season, episode)]
            or [e for e in found if e[2] == episode] or found)
    return best[0][1], best[0][2]


# ---------- Finding a title with no ids: MetaDB's own search, proven by air dates ----------
# Plex, Emby, Jellyfin and Silo usually know a title's TMDB, TheTVDB or IMDb id from their built-in metadata. When
# they don't (a local agent, an unmatched item), the title is looked up by name and year, and a show is only taken if
# the episode's air date is one of its own; otherwise the play is skipped rather than given to the wrong show.

_found, _found_lock = {}, threading.Lock()


def _year(r):
    y = (r.get("first_air_date") or r.get("release_date") or "")[:4]
    return int(y) if y.isdigit() else 0


def identify(media, name, year, aired, key):
    """The MetaDB id of the movie or show called `name` (from `year`, if known), or a Fail 404."""
    name = re.sub(r"\s*\([^)]*\)\s*$", "", name).strip() or name  # "The Office (US)", "Doctor Who (2005)": search without it
    plain = _plain(name)
    if not plain:
        raise Fail(400, "invalid_request", "name: the movie's or show's title, to look it up by")
    proven = lambda ref: not (media == "tv" and aired) or match_aired(episodes(title("tv", ref, key), key), aired, "", 0, 0)  # noqa: E731
    cached = (media, plain, year)
    with _found_lock:
        hit = _found.get(cached)
    if hit and hit[0] > time.time() and proven(hit[1]):  # each play proves its own air date, even for a show found before
        return hit[1]
    results = api_get(f"/api/v1/search/{media}?" + urllib.parse.urlencode({"q": name[:100]}), key).get("results") or []
    named = lambda r: plain in {_plain(r.get(k) or "") for k in ("name", "title", "original_name", "original_title")}  # noqa: E731
    near = [r for r in results[:10] if r.get("tmdb_id") and r.get("id") and (not year or abs(_year(r) - year) <= 1)]
    near.sort(key=lambda r: (not named(r), bool(year) and _year(r) != year))  # same name, then same year, first
    found = None
    if media == "tv" and aired:  # proof: this show aired an episode that day
        for r in near[:3]:
            if proven(r["id"]):
                found = r["id"]
                break
    else:  # no air date to check: only a single exact name and year will do
        exact = [r for r in near if named(r) and (_year(r) == year if year else True)]
        if len(exact) == 1 and (year or media == "movie"):
            found = exact[0]["id"]
    if not found:
        raise Fail(404, "not_identified", f"No {'show' if media == 'tv' else 'movie'} on MetaDB matches {name!r}"
                   + (f" ({year})" if year else "") + (" with an episode that aired then" if media == "tv" and aired else "")
                   + ". Fix the match on your media server, or add the title on MetaDB.")
    with _found_lock:
        if len(_found) > 20000:
            _found.clear()
        _found[cached] = (time.time() + TITLE_TTL, found)
    return found


# ---------- Anime fallback: AniBridge's mappings ----------
# Only for anime, and only when MetaDB's own matching (TheTVDB orders, air dates) can't place an episode. AniBridge's
# open mappings (MIT, github.com/anibridge/anibridge-mappings) say which TMDB season and episode an AniDB, TheTVDB or
# TMDB episode of an anime is: "anidb:123:R" {"tmdb_show:1399:s2": {"1-12": "1-12"}}.

MAPPINGS_URL = os.environ.get("MAPPINGS_URL", "https://github.com/anibridge/anibridge-mappings/releases/download/v3/mappings.min.json")
_mappings = {}


class _Targets(dict):
    pass


def _keep(pairs):
    """json.load hook that keeps only what's needed while parsing (the whole file is hundreds of MB as objects):
    sources numbered by AniDB, TheTVDB or TMDB, and their TMDB targets."""
    if any(isinstance(v, _Targets) for _, v in pairs):  # the top level: {source: targets}
        return {k: v for k, v in pairs if isinstance(v, _Targets) and v and k.split(":")[0] in ("anidb", "anilist", "mal", "tvdb_show", "tmdb_show")}
    if pairs and all(isinstance(v, dict) and ":" in k for k, v in pairs):  # targets: {target: {range: range}}
        return _Targets((k, v) for k, v in pairs if k.startswith(("tmdb_show:", "tmdb_movie:")))
    return dict(pairs)


def load_mappings(data):  # shortcut: a pure-Python parse holds up requests for a while once a day; parse in a subprocess if that shows
    global _mappings
    _mappings = json.loads(data, object_pairs_hook=_keep)


# animeApi (github.com/nattadasu/animeApi, AGPL-3.0, downloaded while running, not copied here) links anime sites'
# ids to each other and to TMDB's show or movie: the way in for Kitsu and SIMKL, which AniBridge doesn't cover.
ANIMEAPI_URL = os.environ.get("ANIMEAPI_URL", "https://animeapi.my.id/animeApi.json")
ANIME_SITES = {"anilist": "anilist", "mal": "myanimelist", "kitsu": "kitsu", "simkl": "simkl"}  # our key: animeApi's
_animeapi = {}


def load_animeapi(data):
    """Indexes animeApi's records by "site:id", keeping only the ids used here."""
    global _animeapi
    records = json.loads(data)
    records = records.values() if isinstance(records, dict) else records
    index = {}
    for r in records:
        if not isinstance(r, dict):
            continue
        keep = {"tmdb": r.get("themoviedb"), "type": r.get("themoviedb_type"), "anidb": r.get("anidb"),
                "anilist": r.get("anilist"), "mal": r.get("myanimelist")}
        for ours, theirs in ANIME_SITES.items():
            if isinstance(r.get(theirs), int):
                index[f"{ours}:{r[theirs]}"] = keep
    _animeapi = index


def refresh_mappings():
    """Fetches AniBridge's mappings and animeApi now and once a day. Until the first fetch, and if one fails, that
    one isn't used."""
    while MAPPINGS_URL or ANIMEAPI_URL:
        for url, load, what in ((MAPPINGS_URL, load_mappings, "AniBridge mappings"), (ANIMEAPI_URL, load_animeapi, "animeApi")):
            if not url:
                continue
            try:
                with urllib.request.urlopen(url, timeout=300) as res:
                    load(res.read())
                print(f"{what}: {len(_mappings if load is load_mappings else _animeapi)} entries", flush=True)
            except (OSError, ValueError) as e:
                print(f"{what}: can't fetch them ({e}); trying again in a day", flush=True)
        time.sleep(24 * 3600)


def from_anime_sites(media, ids):
    """(TMDB id, the ids with any AniDB, AniList and MyAnimeList ids animeApi adds) for a title known by AniList,
    MyAnimeList, Kitsu or SIMKL ids; TMDB id None if neither AniBridge nor animeApi knows it."""
    ids = dict(ids or {})
    want = "tmdb_movie" if media == "movie" else "tmdb_show"
    found = None
    for site in ANIME_SITES:  # AniBridge's mappings first: it checks them by hand
        if site in ("anilist", "mal") and str(ids.get(site, "")).isdigit():
            found = next((int(t.split(":")[1]) for t in _mappings.get(f"{site}:{ids[site]}", {}) if t.startswith(want + ":")), None)
            if found:
                break
    for site in ANIME_SITES:
        r = _animeapi.get(f"{site}:{ids.get(site)}")
        if r:
            ids.update({k: str(r[k]) for k in ("anidb", "anilist", "mal") if isinstance(r.get(k), int) and k not in ids})
            if not found and isinstance(r.get("tmdb"), int) and r.get("type") == media:
                found = r["tmdb"]
    return found, ids


def _span(r):
    """'5' -> (5, 5), '1-12' -> (1, 12), '13-' -> (13, None)."""
    lo, dash, hi = r.partition("-")
    return int(lo), int(hi) if hi else (None if dash else int(lo))


def target_episode(target, offset):
    """The target episode for the source episode `offset` places into its range. Targets can skip ('1-6,8-13') and
    weigh ('|2': each source episode is two target episodes, so the second counts as watched; '|-2': two source
    episodes make one)."""
    spec, _, ratio = target.partition("|")
    n = int(ratio or 1)
    i = offset * n + n - 1 if n > 0 else offset // -n
    for lo, hi in map(_span, spec.split(",")):
        size = hi - lo + 1 if hi else i + 1
        if i < size:
            return lo + i
        i -= size
    return None


def map_numbering(media, numbering, episode):
    """(tmdb id, season, episode) for a play numbered by the first descriptor in `numbering` the mappings know.
    ("skip", ...) if they say the episode has no TMDB counterpart; None if they don't know any."""
    for desc in numbering:
        for target, ranges in _mappings.get(desc, {}).items():
            kind, tmdb_id, *scope = target.split(":")
            if kind != ("tmdb_movie" if media == "movie" else "tmdb_show"):
                continue
            for src, tgt in ranges.items():
                lo, hi = _span(src)
                if media == "movie" or lo <= episode and (hi is None or episode <= hi):
                    if tgt is None:
                        return ("skip", 0, 0)
                    e = target_episode(tgt, episode - lo) if media == "tv" else 0
                    if media == "movie" or e:
                        return (int(tmdb_id), int(scope[0][1:]) if scope else 0, e)
    return None


def descriptors(media, ids, season, numbering):
    """The show's numbering as AniBridge describes it, from the ids the media server has and how it numbers."""
    i = {k: str(v) for k, v in (ids or {}).items() if str(v).isdigit()}
    if media == "movie":
        return [f"anidb:{i['anidb']}:R"] if "anidb" in i else []
    if numbering == "anidb":  # numbered per entry, every season from 1: AniDB's, AniList's or MyAnimeList's entry
        entries = [f"anidb:{i['anidb']}:{'S' if season == 0 else 'R'}"] if "anidb" in i else []
        return entries + ([f"{site}:{i[site]}" for site in ("anilist", "mal") if site in i] if season else [])
    by = {"tvdb": f"tvdb_show:{i.get('tvdb')}:s{season}", "tmdb": f"tmdb_show:{i.get('tmdb')}:s{season}"}
    order = {"tmdb": ["tmdb"], "tvdb-default": ["tvdb"], None: ["tvdb", "tmdb"]}.get(numbering, [])
    return [by[p] for p in order if p in i]


# ---------- Saving ----------


def mark_watched(conn, user_id, media, d, season, episode, at, span=0):
    """Logs a play. Progress only moves forward, so a rewatch or a play sent twice changes nothing; reaching the
    last episode completes the show. New log rows get `at`, so imported history lands on the day it was watched.
    Returns the progress after the play."""
    if not re.fullmatch(r"[mt]\d+", str(d.get("id") or "")):
        raise Fail(502, "metadb_unavailable", "MetaDB's API returned no id for that title.")
    entity = int(d["id"][1:])
    if media == "tv" and not d.get("tmdb_id"):
        raise Fail(422, "no_episode_list", "This show has no TMDB record, so its episodes can't be counted.")
    n, total, minutes = facts(media, d, season, episode, span)
    if n == 0:
        return None  # a special, or an episode TMDB doesn't list
    with conn.transaction():
        row = conn.execute("SELECT progress FROM library_entry WHERE user_id = %s AND entity_id = %s FOR UPDATE", (user_id, entity)).fetchone()
        was = row[0] if row else 0
        to = min(n, was + MAX_STEP)
        if to <= was:
            return was  # already counted
        status = "completed" if total and to >= total else "watching"
        # The snapshot lists and profiles show (MetaDB fills it in the same way when someone rates or lists a title).
        conn.execute(
            "UPDATE entity SET name = %s, image_path = %s, release_date = %s, updated_at = now() WHERE id = %s",
            (d.get("title") or d.get("name") or "", d.get("poster_path") or None, d.get("release_date") or d.get("first_air_date") or None, entity),
        )
        conn.execute(
            """INSERT INTO library_entry (user_id, entity_id, status, progress) VALUES (%s, %s, %s, %s)
               ON CONFLICT (user_id, entity_id) DO UPDATE SET status = EXCLUDED.status, progress = EXCLUDED.progress, updated_at = now()""",
            (user_id, entity, status, to),
        )
        conn.execute(
            """INSERT INTO watch_event (user_id, entity_id, episode, minutes, watched_at)
               SELECT %s, %s, CASE WHEN %s THEN NULL ELSE n END, %s, %s FROM generate_series(%s::int + 1, %s::int) n""",
            (user_id, entity, media == "movie", minutes, at, was, to),
        )
        # Watching or watched: it's no longer just "want to watch".
        conn.execute("DELETE FROM watchlist WHERE user_id = %s AND entity_id = %s", (user_id, entity))
    return to


# ---------- Input ----------


def read_play(media, body):
    """(season, episode, watched_at) from a request body, checked."""
    problems = []

    def whole(key, lo, hi):
        v = body.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi or v != int(v):  # range first: NaN fails it
            problems.append(f"{key}: expected a whole number from {lo} to {hi}")
            return 0
        return int(v)

    season = episode = 0
    if media == "tv":
        season, episode = whole("season", 0, 9999), whole("episode", 1, 99999)
    now = datetime.now(timezone.utc)
    at = now
    if body.get("watched_at") is not None:
        try:
            at = datetime.fromisoformat(str(body["watched_at"]).replace("Z", "+00:00"))
            if at.tzinfo is None:
                raise ValueError
            if at.year < 1900:
                problems.append("watched_at: expected a date from 1900 on")
            at = min(at, now)  # a server clock running fast counts as now
        except ValueError:
            problems.append("watched_at: use ISO 8601 with a time zone, e.g. 2026-12-10T21:30:00Z")
    if problems:
        raise Fail(400, "invalid_request", "; ".join(problems))
    return season, episode, at


class Handler(BaseHTTPRequestHandler):
    server_version = "metadb-watchlink"

    def answer(self, status, body=None, headers=None):
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if data:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != "/health":
            return self.answer(404, {"error": {"code": "not_found", "message": "No such endpoint."}})
        try:
            with psycopg.connect(DATABASE_URL, connect_timeout=5) as conn:
                conn.execute("SELECT 1 FROM watch_event LIMIT 1")  # also confirms MetaDB's tracking tables exist
            self.answer(200, {"status": "ok"})
        except psycopg.Error:
            self.answer(503, {"error": {"code": "db_unavailable", "message": "MetaDB's database can't be reached."}})

    def do_POST(self):
        try:
            m = PATH_RE.match(self.path)
            if not m:
                raise Fail(404, "not_found", "No such endpoint.")
            media, ref = m.groups()
            if not ID_RE.match(ref):
                raise Fail(400, "invalid_request", "id: use a MetaDB id (m1042, t87), a TMDB id, or imdb-tt…, tvdb-…, anidb-…")
            auth = re.match(r"(?i)^Bearer\s+(\S+)\s*$", self.headers.get("Authorization", ""))
            if not auth:
                raise Fail(401, "unauthorized", "Send your MetaDB API key: `Authorization: Bearer <key>`.")
            size = int(self.headers.get("Content-Length") or 0)
            if size > 65536:
                raise Fail(400, "invalid_request", "Request body too large.")
            try:
                body = json.loads(self.rfile.read(size) or b"{}")
            except ValueError:
                raise Fail(400, "invalid_request", "Malformed JSON in request body.")
            if not isinstance(body, dict):
                raise Fail(400, "invalid_request", "Expected a JSON object.")
            season, episode, at = read_play(media, body)
            aired, ep_title, name, year, span, numbering, ids = (body.get(k) for k in ("aired", "episode_title", "name", "year", "span", "numbering", "ids"))
            try:
                assert aired is None or re.fullmatch(r"\d{4}-\d{2}-\d{2}", aired) and date.fromisoformat(aired)
                assert all(v is None or isinstance(v, str) and len(v) <= 500 for v in (ep_title, name))
                assert year is None or type(year) is int and 1870 <= year <= 2100
                assert span is None or type(span) is int and 0 <= span <= 50
                assert numbering is None or numbering in NUMBERINGS
                assert ids is None or isinstance(ids, dict) and all(k in ("tmdb", "tvdb", "anidb", *ANIME_SITES) and re.fullmatch(r"\d{1,9}", str(v))
                                                                    for k, v in ids.items())
            except (AssertionError, TypeError, ValueError):
                raise Fail(400, "invalid_request", "aired: a date like 2012-04-15; episode_title, name: text; year: like 2011; span: 0 to 50; "
                           "numbering: " + ", ".join(NUMBERINGS) + "; ids: {tmdb, tvdb, anidb, anilist, mal, kitsu, simkl: digits}")
            with psycopg.connect(DATABASE_URL, connect_timeout=5) as conn:  # shortcut: a connection per play; add a pool if one server takes many bots
                user_id = user_for(conn, auth[1])
                conn.commit()
                if ref == "search":  # no TMDB, IMDb, TheTVDB or AniDB id: anime sites' ids, else the title
                    tmdb_id, ids = from_anime_sites(media, ids)
                    ref = str(tmdb_id) if tmdb_id else identify(media, name or "", year, aired, auth[1])
                try:
                    d = title(media, ref, auth[1])
                except Fail as f:  # an anime MetaDB doesn't link to that AniDB id: AniBridge may know its TMDB id
                    hit = map_numbering(media, descriptors(media, ids, 1, "anidb"), 1) if f.status == 404 else None
                    if not hit or hit[0] == "skip":
                        raise
                    d = title(media, str(hit[0]), auth[1])
                unplaced = None
                if media == "tv" and d.get("tmdb_id"):
                    placed = tmdb_episode(d, auth[1], season, episode, aired, ep_title or "", numbering)
                    if not placed and is_anime(d):  # MetaDB's own matching couldn't: AniBridge, for anime only
                        hit = map_numbering("tv", descriptors("tv", ids, season, numbering), episode)
                        if hit and hit[0] == "skip":
                            unplaced = "AniBridge's mappings say it has no TMDB counterpart"
                        elif hit:
                            if hit[0] != d["tmdb_id"]:
                                d = title("tv", str(hit[0]), auth[1])
                            placed = hit[1:]
                    if placed:
                        season, episode = placed
                    elif numbering == "anidb" and not unplaced:
                        unplaced = "it's numbered by AniDB (every season from 1) and nothing placed it on TMDB: no air date, no mapping"
                if unplaced:
                    return self.answer(200, {"id": d["id"], "progress": None, **about(d), "note": unplaced})
                progress = mark_watched(conn, user_id, media, d, season, episode, at, span or 0)
            note = "specials aren't counted on MetaDB" if season == 0 else "TMDB doesn't list that episode (yet), so it isn't counted"
            self.answer(200, {"id": d["id"], "progress": progress, **about(d), **({"note": note} if progress is None else {})})
        except Fail as f:
            headers = {"Retry-After": f.retry_after} if f.retry_after else None
            self.answer(f.status, {"error": {"code": f.code, "message": f.message}}, headers)
        except psycopg.Error as e:
            self.log_message("database error: %s", e)
            self.answer(503, {"error": {"code": "db_unavailable", "message": "MetaDB's database had a problem. Try again."}})

    def log_message(self, fmt, *args):  # no API keys in logs: only the request line, which has none
        print(f"{self.log_date_time_string()} {fmt % args}", flush=True)


def main():
    if not DATABASE_URL:
        raise SystemExit("Set DATABASE_URL to MetaDB's database (the same one MetaDB's api container uses).")
    print(f"MetaDB Watchlink server on port {PORT}, MetaDB API at {METADB_API_URL}", flush=True)
    threading.Thread(target=refresh_mappings, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
