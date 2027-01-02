"""Watchlink's other sources: players and monitors (Tofa, Tautulli, Tracearr, Kodi, Stremio, Nuvio) and trackers (SIMKL, AniList,
MyAnimeList, Kitsu, MDBList, TMDB, PublicMetaDB, FlickList, Floppy, Scrob, PunchPlay). Each reads what's new since `since` and returns items for
bot.py to send, oldest first:

  watched:   {"kind": "watched", "media", "ids", "name", "year", "at", "label", and for an episode "season", "episode",
              "numbering", "aired"}
  rating:    {"kind": "rating", ..., "score": 0.5 to 10}
  watchlist: {"kind": "watchlist", ...}

A watched item with "progress" says how far someone is, not that they watched it just now: its date also moves for other
reasons, so bot.py sends each episode once.

An item a source gives no date for carries "key" and "value": bot.py sends it once, and again only if the value
changes (a new score). Trakt isn't here: MetaDB connects to Trakt itself (Settings → Trakt).
"""

import hashlib
import http.client
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

VERSION = "1.1.0"
PAGE = 200
URLS = {"simkl": "https://api.simkl.com", "anilist": "https://graphql.anilist.co", "myanimelist": "https://api.myanimelist.net/v2",
        "kitsu": "https://kitsu.app/api/edge", "mdblist": "https://api.mdblist.com", "tmdb": "https://api.themoviedb.org",
        "publicmetadb": "https://publicmetadb.com", "flicklist": "https://flicklist.tv/api/v3",
        "punchplay": "https://punchplay.tv/api/platform/v1", "nuvio": "https://api.nuvio.tv"}


def call(url, headers=None, params=None, body=None, method=None):
    """JSON from url, and the reply's headers."""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"),
                                 headers={"Accept": "application/json", "User-Agent": f"metadb-watchlink/{VERSION}",
                                          **({"Content-Type": "application/json"} if data else {}), **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as res:
        raw = res.read()
        return (json.loads(raw) if raw.strip() else None), res.headers


def when(v):
    """A date as the services write it (ISO 8601, with a space or a T; or Unix seconds) in UTC, or None. To the second, as
    the sync remembers where it's up to: with its fraction, the newest play would look new every time."""
    if v in (None, "", 0) or str(v).startswith("0000"):
        return None
    try:
        if isinstance(v, (int, float)) or str(v).isdigit():
            return datetime.fromtimestamp(int(v), timezone.utc)
        t = datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", str(v).strip()).replace("Z", "+00:00"))
        return t.replace(microsecond=0, tzinfo=t.tzinfo or timezone.utc)  # shortcut: dates without a zone (Kodi) are taken as UTC
    except ValueError:
        return None


def score(v, out_of=10):
    """A rating on MetaDB's scale, 0.5 to 10 in halves; None if unrated."""
    try:
        s = round(float(v) * 10 / out_of * 2) / 2
    except (TypeError, ValueError):
        return None
    return s if 0.5 <= s <= 10 else None


def year_of(v):
    m = re.match(r"\d{4}", str(v or ""))
    return int(m[0]) if m else None


def ids_of(raw):
    """A service's ids, keyed as the Watchlink server names them."""
    out = {}
    for k, v in (raw or {}).items():
        k = {"themoviedb": "tmdb", "tmdb_id": "tmdb", "imdb_id": "imdb", "tvdb_id": "tvdb", "thetvdb": "tvdb", "myanimelist": "mal"}.get(k.lower(), k.lower())
        v = str(v or "").strip()
        if (k == "imdb" and re.fullmatch(r"tt\d{1,10}", v)) or (k in ("tmdb", "tvdb", "anidb", "anilist", "mal", "kitsu", "simkl") and re.fullmatch(r"\d{1,9}", v)):
            out[k] = v
    return out


def watched(media, ids, name, year, at, season=None, episode=None, numbering=None, aired=None):
    item = {"kind": "watched", "media": media, "ids": ids, "name": name, "year": year, "at": at,
            "label": (name or "?") if media == "movie" else f"{name or '?'} S{season:02}E{episode:02}"}
    if media == "tv":
        item.update(season=season, episode=episode, numbering=numbering, aired=aired)
    return item


def rating(media, ids, name, year, value, at, key=None):
    return {"kind": "rating", "media": media, "ids": ids, "name": name, "year": year, "at": at, "score": value,
            "label": f"{name or '?'} rated {value:g}", **({"key": key, "value": value} if key else {})}


def listed(media, ids, name, year, at, key=None):
    return {"kind": "watchlist", "media": media, "ids": ids, "name": name, "year": year, "at": at,
            "label": f"{name or '?'} to watchlist", **({"key": key, "value": True} if key else {})}


def newer(items, since):
    return [i for i in items if i["at"] is None or i["at"] > since]


# ---------- Tautulli (Plex) ----------


def tautulli(src, since, undated):
    url = src["url"].rstrip("/") + "/api/v2"
    meta = {}

    def api(cmd, **params):
        res, _ = call(url, params={"apikey": src["api_key"], "cmd": cmd, **params})
        return (res or {}).get("response", {}).get("data") or {}

    def item(key):
        if key and key not in meta:
            meta[key] = api("get_metadata", rating_key=key)  # {} once Plex has dropped it: found by name then
        return meta.get(key) or {}

    def guids(m):
        return ids_of(dict(g.split("://", 1) for g in m.get("guids") or [] if "://" in g))

    who = str(src.get("user") or "").casefold()
    out, start = [], 0
    while True:
        rows = api("get_history", order_column="date", order_dir="desc", start=start, length=PAGE).get("data") or []
        for r in rows:
            began, at = when(r.get("date")), when(r.get("stopped") or r.get("date"))
            if began and began <= since - timedelta(days=1):
                return out
            if not at or at <= since:
                continue  # listed by start: one that started earlier can have ended later
            if r.get("watched_status") != 1 or who and who not in (str(r.get("user")).casefold(), str(r.get("friendly_name")).casefold()):
                continue
            if r.get("media_type") == "movie":
                m = item(r.get("rating_key"))
                out.append(watched("movie", guids(m), r.get("title"), year_of(m.get("year") or r.get("year")), at))
            elif r.get("media_type") == "episode" and str(r.get("media_index")).isdigit() and str(r.get("parent_media_index")).isdigit():
                show = item(r.get("grandparent_rating_key"))
                out.append(watched("tv", guids(show), r.get("grandparent_title"), year_of(show.get("year")), at,
                                   int(r["parent_media_index"]), int(r["media_index"]),
                                   aired=item(r.get("rating_key")).get("originally_available_at") or None))
        if len(rows) < PAGE:
            return out
        start += PAGE


# ---------- Tracearr (Plex, Jellyfin, Emby) ----------


def tracearr(src, since, undated):
    url, headers = src["url"].rstrip("/") + "/api/v2/public", {"Authorization": f"Bearer {src['api_key']}"}
    shows, who, out = {}, str(src["user"]).casefold(), []
    params = {"watched": "true", "pageSize": 100, **({"since": since.isoformat()} if since.year > 1970 else {})}
    while True:
        res, _ = call(url + "/history", headers, params)
        for r in res.get("data") or []:
            at = when(r.get("stopped_at") or r.get("started_at"))
            if not at or at <= since or str((r.get("user") or {}).get("username")).casefold() != who:
                continue
            if r.get("media_type") == "movie":
                out.append(watched("movie", ids_of(r), r.get("media_title"), r.get("year"), at))
            elif r.get("media_type") == "episode" and r.get("season_number") is not None and r.get("episode_number"):
                sid = r.get("show_media_id")
                if sid and sid not in shows:
                    try:
                        show, _ = call(f"{url}/media/{urllib.parse.quote(sid)}", headers)
                    except urllib.error.HTTPError as e:
                        if e.code != 404:
                            raise
                        show = None  # deleted: found by name, and the rest still comes in
                    shows[sid] = (show or {}).get("data", show) or {}
                out.append(watched("tv", ids_of(shows.get(sid)), r.get("show_title"), (shows.get(sid) or {}).get("year"), at,
                                   r["season_number"], r["episode_number"]))
        cursor = (res.get("meta") or {}).get("nextCursor")
        if not cursor:
            return sorted(out, key=lambda i: i["at"])
        params["cursor"] = cursor


# ---------- Kodi ----------


def kodi(src, since, undated):
    url = src["url"].rstrip("/") + "/jsonrpc"
    headers = {}
    if src.get("user"):
        import base64
        headers["Authorization"] = "Basic " + base64.b64encode(f"{src['user']}:{src.get('password', '')}".encode()).decode()

    def rpc(method, **params):
        res, _ = call(url, headers, body={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if res.get("error"):
            raise ValueError(f"Kodi: {res['error'].get('message')}")
        return res.get("result") or {}

    played = {"field": "playcount", "operator": "greaterthan", "value": "0"}
    out = []
    for m in rpc("VideoLibrary.GetMovies", properties=["title", "year", "lastplayed", "uniqueid", "userrating", "playcount"]).get("movies") or []:
        ids = ids_of(m.get("uniqueid"))
        if m.get("playcount"):
            out.append(watched("movie", ids, m.get("title"), m.get("year"), when(m.get("lastplayed"))))
        if score(m.get("userrating")):
            out.append(rating("movie", ids, m.get("title"), m.get("year"), score(m["userrating"]), None, key=f"movie:{m.get('movieid')}"))
    shows = {s["tvshowid"]: s for s in rpc("VideoLibrary.GetTVShows", properties=["title", "year", "uniqueid", "userrating"]).get("tvshows") or []}
    for s in shows.values():
        if score(s.get("userrating")):
            out.append(rating("tv", ids_of(s.get("uniqueid")), s.get("title"), s.get("year"), score(s["userrating"]), None, key=f"tv:{s['tvshowid']}"))
    for e in rpc("VideoLibrary.GetEpisodes", properties=["tvshowid", "season", "episode", "lastplayed", "firstaired", "title"], filter=played).get("episodes") or []:
        s = shows.get(e.get("tvshowid")) or {}
        if e.get("episode"):
            item = watched("tv", ids_of(s.get("uniqueid")), s.get("title"), s.get("year"), when(e.get("lastplayed")), e.get("season", 1), e["episode"],
                           aired=e.get("firstaired") or None)
            item["episode_title"] = e.get("title")
            out.append(item)
    # Kodi keeps no date for a play marked by hand: those are taken in a full import only.
    return [i for i in newer(out, since) if i["at"] or i["kind"] != "watched" or undated]


# ---------- Stremio ----------


def stremio_ids(sid):
    """Stremio's id for a title: IMDb's (tt…), or an addon's (tmdb:…, kitsu:…)."""
    m = re.match(r"(tt\d+)|(tmdb|kitsu):(\d+)", sid or "")
    return {} if not m else {"imdb": m[1]} if m[1] else {m[2]: m[3]}


def stremio(src, since, undated):
    res, _ = call("https://api.strem.io/api/datastoreGet", body={"authKey": src["auth_key"], "collection": "libraryItem", "all": True, "ids": []})
    if not isinstance(res, dict) or res.get("error"):
        raise ValueError(f"Stremio: {(res or {}).get('error')}")
    out = []
    for it in res.get("result") or []:
        st, media = it.get("state") or {}, {"movie": "movie", "series": "tv"}.get(it.get("type"))
        ids, name, year = stremio_ids(it.get("_id")), it.get("name"), year_of(it.get("year"))
        if not media:
            continue
        last = when(st.get("lastWatched"))
        if media == "movie" and (st.get("timesWatched") or st.get("flaggedWatched")) and last:
            out.append(watched("movie", ids, name, year, last))
        elif media == "tv" and last:
            # The furthest episode watched: the server logs every episode up to it. "watched" is "<its id>:<count>:<bits>";
            # video_id is the one to play next, so it only says something while that one is flagged as watched.
            furthest = (st.get("watched") or "").rsplit(":", 2)[0] or (st.get("video_id") if st.get("flaggedWatched") else "")
            m = re.fullmatch(r"(?:tt\d+|tmdb:\d+):(\d+):(\d+)|kitsu:\d+:(\d+)", furthest or "")
            if m and m[3]:
                out.append(watched("tv", ids, name, year, last, 1, int(m[3]), numbering="anidb") | {"progress": True})  # Kitsu numbers each entry from 1
            elif m and int(m[2]):
                out.append(watched("tv", ids, name, year, last, int(m[1]), int(m[2])) | {"progress": True})
        # Added and not watched. Stremio dates lastWatched when a title is added too; "temp": played, but not added.
        if not it.get("removed") and not it.get("temp") and not st.get("timesWatched") and not st.get("flaggedWatched") and not st.get("watched"):
            out.append(listed(media, ids, name, year, when(it.get("_ctime"))))
    return newer(out, since)


# ---------- SIMKL ----------


def simkl(src, since, undated):
    headers = {"Authorization": f"Bearer {src['access_token']}"}
    base = {"client_id": src["client_id"], "app-name": "metadb-watchlink", "app-version": VERSION}
    out = []
    for kind in ("movies", "shows", "anime"):  # one type at a time: SIMKL refuses answers that are too big
        params = {**base, "extended": "full", "episode_watched_at": "yes", "include_all_episodes": "original"}
        if since.year > 1970:
            params["date_from"] = since.strftime("%Y-%m-%dT%H:%M:%SZ")
        res, _ = call(f"{URLS['simkl']}/sync/all-items/{kind}", headers, params)
        for it in (res or {}).get(kind) or []:
            t = it.get("movie") or it.get("show") or {}
            media = "movie" if kind == "movies" or it.get("anime_type") == "movie" else "tv"
            ids, name, year = ids_of(t.get("ids")), t.get("title"), t.get("year")
            if media == "movie" and it.get("status") == "completed":
                out.append(watched("movie", ids, name, year, when(it.get("last_watched_at"))))
            for s in it.get("seasons") or [] if media == "tv" else []:
                for e in s.get("episodes") or []:
                    if e.get("number"):  # anime: numbered as AniDB numbers them
                        out.append(watched("tv", ids, name, year, when(e.get("watched_at")), s.get("number", 1), e["number"],
                                           numbering="anidb" if kind == "anime" else None))
            if score(it.get("user_rating")):
                out.append(rating(media, ids, name, year, score(it["user_rating"]), when(it.get("user_rated_at"))))
            if it.get("status") == "plantowatch":
                out.append(listed(media, ids, name, year, when(it.get("added_to_watchlist_at"))))
    return [i for i in newer(out, since) if i["at"] or undated]


# ---------- AniList, MyAnimeList, Kitsu: one entry per season, with episodes watched (progress) ----------


def anime_entry(out, media, ids, name, year, status, progress, value, at, added, edited=None):
    """Progress N becomes "episode N of this entry", which the server places on TMDB (AniBridge's mappings)."""
    if media == "movie" and status == "completed" or media == "tv" and progress:
        out.append(watched(media, ids, name, year, at, 1, progress, numbering="anidb") | {"progress": True} if media == "tv" else watched("movie", ids, name, year, at))
    key = ":".join(f"{k}{v}" for k, v in sorted(ids.items()))
    if value:  # these sites date the entry, not the rating: sent when the score changes
        out.append(rating(media, ids, name, year, value, edited or at, key=key))
    if status == "planned":
        out.append(listed(media, ids, name, year, added))


ANILIST_QUERY = """query ($name: String) { MediaListCollection(userName: $name, type: ANIME) { lists { entries {
  status progress score(format: POINT_10_DECIMAL) updatedAt createdAt
  media { id idMal format seasonYear startDate { year } title { romaji english } } } } } }"""
ANILIST_STATUS = {"COMPLETED": "completed", "PLANNING": "planned"}


def anilist(src, since, undated):
    headers = {"Authorization": f"Bearer {src['token']}"} if src.get("token") else {}
    res, _ = call(URLS["anilist"], headers, body={"query": ANILIST_QUERY, "variables": {"name": src["user"]}})
    if (res or {}).get("errors"):
        raise ValueError(f"AniList: {res['errors'][0].get('message')}")
    out = []
    for lst in (((res or {}).get("data") or {}).get("MediaListCollection") or {}).get("lists") or []:
        for e in lst.get("entries") or []:
            m = e.get("media") or {}
            ids = ids_of({"anilist": m.get("id"), "mal": m.get("idMal")})
            title = m.get("title") or {}
            anime_entry(out, "movie" if m.get("format") == "MOVIE" else "tv", ids, title.get("english") or title.get("romaji"),
                        m.get("seasonYear") or (m.get("startDate") or {}).get("year"), ANILIST_STATUS.get(e.get("status")),
                        e.get("progress") or 0, score(e.get("score")), when(e.get("updatedAt")), when(e.get("createdAt")))
    return [i for i in newer(out, since) if i.get("key") or i["at"]]


def myanimelist(src, since, undated):
    headers, out = {"X-MAL-CLIENT-ID": src["client_id"]}, []
    url = f"{URLS['myanimelist']}/users/{urllib.parse.quote(src['user'])}/animelist"
    params = {"fields": "list_status,media_type,start_season,alternative_titles", "limit": 1000, "nsfw": "true"}
    while url:
        res, _ = call(url, headers, params)
        for d in (res or {}).get("data") or []:
            n, ls = d.get("node") or {}, d.get("list_status") or {}
            name = (n.get("alternative_titles") or {}).get("en") or n.get("title")
            status = {"completed": "completed", "plan_to_watch": "planned"}.get(ls.get("status"))
            at = when(ls.get("updated_at"))
            anime_entry(out, "movie" if n.get("media_type") == "movie" else "tv", ids_of({"mal": n.get("id")}), name,
                        (n.get("start_season") or {}).get("year"), status, ls.get("num_episodes_watched") or 0, score(ls.get("score")), at, at)
        url, params = ((res or {}).get("paging") or {}).get("next"), None
    return [i for i in newer(out, since) if i.get("key") or i["at"]]


def kitsu(src, since, undated):
    headers = {"Accept": "application/vnd.api+json"}
    user = None
    for f in ("slug", "name"):
        res, _ = call(f"{URLS['kitsu']}/users", headers, {f"filter[{f}]": src["user"]})
        user = ((res or {}).get("data") or [None])[0]
        if user:
            break
    if not user:
        raise ValueError(f"no Kitsu user {src['user']!r}")
    out = []
    url, params = f"{URLS['kitsu']}/library-entries", {"filter[userId]": user["id"], "filter[kind]": "anime", "include": "anime", "page[limit]": 500}
    while url:
        res, _ = call(url, headers, params)
        anime = {a["id"]: a.get("attributes") or {} for a in (res or {}).get("included") or [] if a.get("type") == "anime"}
        for e in (res or {}).get("data") or []:
            a = e.get("attributes") or {}
            aid = (((e.get("relationships") or {}).get("anime") or {}).get("data") or {}).get("id")
            info = anime.get(aid) or {}
            status = {"completed": "completed", "planned": "planned"}.get(a.get("status"))
            anime_entry(out, "movie" if info.get("subtype") == "movie" else "tv", ids_of({"kitsu": aid}),
                        (info.get("titles") or {}).get("en") or info.get("canonicalTitle"), year_of(info.get("startDate")), status,
                        a.get("progress") or 0, score(a.get("ratingTwenty"), 20), when(a.get("progressedAt") or a.get("updatedAt")), when(a.get("createdAt")), when(a.get("updatedAt")))
        url, params = ((res or {}).get("links") or {}).get("next"), None
    return [i for i in newer(out, since) if i.get("key") or i["at"]]


# ---------- MDBList ----------


def mdblist(src, since, undated):
    key, out = {"apikey": src["api_key"]}, []

    def pages(path, extra):
        offset = 0
        while True:
            res, _ = call(URLS["mdblist"] + path, params={**key, **extra, "limit": 1000, "offset": offset})
            yield res or {}
            if not ((res or {}).get("pagination") or {}).get("has_more"):
                return
            offset += 1000

    from_ = {"since": since.strftime("%Y-%m-%dT%H:%M:%SZ")} if since.year > 1970 else {}
    for page in pages("/sync/watched", from_):
        for m in page.get("movies") or []:
            t = m.get("movie") or {}
            if m.get("last_watched_at"):  # MDBList keeps a title taken off the history, without its date
                out.append(watched("movie", ids_of(t.get("ids")), t.get("title"), t.get("year"), when(m["last_watched_at"])))
        for e in page.get("episodes") or []:
            ep = e.get("episode") or {}
            show = ep.get("show") or {}
            if e.get("last_watched_at") and ep.get("number"):
                out.append(watched("tv", ids_of(show.get("ids")), show.get("title"), show.get("year"), when(e["last_watched_at"]), ep.get("season", 1), ep["number"]))
    for page in pages("/sync/ratings", from_):
        for media, kind in (("movie", "movies"), ("tv", "shows")):
            for r in page.get(kind) or []:
                t = r.get("movie" if media == "movie" else "show") or {}
                value = score(r.get("rating_precise") if r.get("rating_precise") is not None else r.get("rating"))
                if value:
                    out.append(rating(media, ids_of(t.get("ids")), t.get("title"), t.get("year"), value, when(r.get("rated_at"))))
    params = {**key, "limit": 1000, "sort": "added", "order": "asc"}
    while True:  # no dates here: each title is sent once
        res, _ = call(URLS["mdblist"] + "/watchlist/items", params=params)
        res = res or {}
        for media, kind in (("movie", "movies"), ("tv", "shows")):
            for t in res.get(kind) or []:
                ids = ids_of({**{k: t.get(k) for k in ("imdb_id", "tvdb_id")}, "tmdb": t.get("id"), **(t.get("ids") or {})})
                out.append(listed(media, ids, t.get("title"), year_of(t.get("release_year") or t.get("year")), None,
                                  key=f"{media}:{ids.get('tmdb') or ids.get('imdb') or t.get('title')}"))
        nxt = (res.get("pagination") or {}).get("next_cursor") or res.get("next_cursor")
        if not nxt or nxt == params.get("cursor") or not (res.get("movies") or res.get("shows")):
            break
        params["cursor"] = nxt
    return newer(out, since)


# ---------- TMDB: ratings and watchlist (TMDB keeps no watch history) ----------


def tmdb(src, since, undated):
    headers, out = {"Authorization": f"Bearer {src['access_token']}"}, []
    for media in ("movie", "tv"):
        for what in ("rated", "watchlist"):
            page = 1
            while True:
                res, _ = call(f"{URLS['tmdb']}/4/account/{src['account_id']}/{media}/{what}", headers, {"page": page})
                for t in (res or {}).get("results") or []:
                    ids, name = {"tmdb": str(t.get("id"))}, t.get("title") or t.get("name")
                    year = year_of(t.get("release_date") or t.get("first_air_date"))
                    if what == "rated" and score((t.get("account_rating") or {}).get("value")):
                        r = t["account_rating"]
                        out.append(rating(media, ids, name, year, score(r["value"]), when(r.get("created_at")), key=f"{media}:{t.get('id')}"))
                    elif what == "watchlist":
                        out.append(listed(media, ids, name, year, None, key=f"{media}:{t.get('id')}"))
                if page >= int((res or {}).get("total_pages") or 1):
                    break
                page += 1
    return [i for i in out if i["kind"] == "watchlist" or not i["at"] or i["at"] > since]


# ---------- PublicMetaDB ----------


def publicmetadb(src, since, undated):
    headers, base, out = {"Authorization": f"Bearer {src['api_key']}"}, src.get("url") or URLS["publicmetadb"], []

    def pages(path):
        page = 1
        while True:
            res, _ = call(base + path, headers, {"page": page, "perPage": 500})
            items = (res or {}).get("items") or []
            yield from items
            if not items or page >= int((res or {}).get("totalPages") or 1):
                return
            page += 1

    for i in pages("/api/external/watched"):  # keyed by TMDB: its seasons and episodes
        ids, at = ids_of({"tmdb": i.get("tmdb_id")}), when(i.get("watched_at"))
        if i.get("media_type") == "movie":
            out.append(watched("movie", ids, None, None, at) | {"label": f"TMDB movie {ids.get('tmdb')}"})
        elif i.get("media_type") == "tv" and i.get("episode"):
            out.append(watched("tv", ids, None, None, at, i.get("season", 1), i["episode"], numbering="tmdb")
                       | {"label": f"TMDB show {ids.get('tmdb')} S{i.get('season', 1):02}E{i['episode']:02}"})
    lists = [lst for lst in pages("/api/external/lists") if lst.get("type") == "watchlist" and lst.get("id")]
    for i in pages(f"/api/external/lists/{urllib.parse.quote(str(lists[0]['id']))}/items") if lists else []:
        if i.get("media_type") in ("movie", "tv"):
            out.append(listed(i["media_type"], ids_of({"tmdb": i.get("tmdb_id")}), None, None, when(i.get("created_at")))
                       | {"label": f"TMDB {i['media_type']} {i.get('tmdb_id')} to watchlist"})
    return [i for i in newer(out, since) if i["at"] or undated]


# ---------- FlickList (Trakt-shaped) ----------


def flicklist(src, since, undated):
    headers, base, out = {"Authorization": f"Bearer {src['api_key']}"}, URLS["flicklist"], []

    def title(it):
        """(media, the title) of an entry, whether nested under movie/show or flat."""
        if it.get("movie") or it.get("show"):
            return ("movie", it["movie"]) if it.get("movie") else ("tv", it["show"])
        return ({"movie": "movie", "show": "tv"}.get(it.get("type")), it)

    movies, _ = call(base + "/sync/watched/movies", headers)
    for m in movies or []:
        _, t = title(m)
        out.append(watched("movie", ids_of(t.get("ids")), t.get("title"), t.get("year"), when(m.get("last_watched_at"))))
    shows, _ = call(base + "/sync/watched/shows", headers)
    for s in shows or []:
        t = s.get("show") or {}
        for season in s.get("seasons") or []:
            for e in season.get("episodes") or []:
                if e.get("number"):
                    out.append(watched("tv", ids_of(t.get("ids")), t.get("title"), t.get("year"), when(e.get("last_watched_at")), season.get("number", 1), e["number"]))
    rated, _ = call(base + "/sync/ratings", headers)
    for r in rated or []:
        media, t = title(r)
        if media and score(r.get("rating")):
            out.append(rating(media, ids_of(t.get("ids")), t.get("title"), t.get("year"), score(r["rating"]), when(r.get("rated_at"))))
    wanted, _ = call(base + "/sync/watchlist", headers)
    for w in wanted or []:
        media, t = title(w)
        if media:
            out.append(listed(media, ids_of(t.get("ids")), t.get("title"), t.get("year"), when(w.get("listed_at"))))
    return [i for i in newer(out, since) if i["at"] or undated]


# ---------- Tofa (a media server) ----------


def tofa(src, since, undated):
    base = src["url"].rstrip("/") + "/api/v1"
    headers = {"Authorization": f"Bearer {src['api_key']}", **({"X-Profile-Id": src["profile"]} if src.get("profile") else {})}

    def pages(path, **params):
        params["limit"] = 1000
        while True:
            res, _ = call(base + path, headers, params)
            yield from res["items"]
            if not res.get("next_after"):
                return
            params["after"] = res["next_after"]

    seen = {}  # a file → when it was finished; only files, so the libraries say what each one is
    for s in pages("/users/me/watch-state", completed_only="true"):
        at = when(s.get("completed_at") or s.get("last_watched_at"))
        if s.get("completed") and (at > since if at else undated):
            seen[s["media_file_id"]] = at
    out = []
    for lib in call(base + "/libraries", headers)[0] if seen else []:
        if lib.get("media_type") not in ("movie", "tv"):
            continue
        for f in pages("/media/files", library_id=lib["id"]):
            if f["media_file_id"] not in seen:
                continue
            at = seen[f["media_file_id"]]
            if f.get("media_type") == "movie":
                out.append(watched("movie", ids_of(f), f.get("title"), None, at))
            elif f.get("media_type") == "tv" and f.get("season_number") is not None and f.get("episode_number"):
                out.append(watched("tv", ids_of(f), f.get("title"), None, at, f["season_number"], f["episode_number"],
                                   numbering="tmdb" if f.get("tmdb_episode_id") else None))
    page = 1
    while True:
        res, _ = call(base + "/users/me/watchlist", headers, {"page": page, "per_page": 100})
        out += [listed(w["media_type"], ids_of(w), w.get("title"), w.get("year"), when(w.get("added_at")))
                for w in res["items"] if w.get("media_type") in ("movie", "tv")]
        if page >= int(res.get("total_pages") or 1):
            return [i for i in newer(out, since) if i["at"] or undated]
        page += 1


# ---------- Floppy ----------


def floppy(src, since, undated):
    root, headers, out = src["url"].rstrip("/"), {"Authorization": f"Bearer {src['api_key']}"}, []
    numbering = {"tmdb": "tmdb", "tvdb": "tvdb-default"}

    def ids(i):  # an episode's are its show's
        return ids_of({i.get("source") or "": i.get("media_id"), **(i.get("ids") or {})})

    start, _ = call(root + "/api/v1/sync/bootstrap/", headers, body={})
    params = {"limit": 500}
    while True:  # shortcut: every watched title each time; its change feed would do if a library gets too big for that
        res, _ = call(root + start["snapshots"]["watched"], headers, params)
        for w in res["results"]:
            at, name = when(w.get("watched_at")), f"{w.get('source')} {w.get('media_id')}"
            if not w.get("watched"):
                continue
            if w.get("media_type") == "movie":
                out.append(watched("movie", ids(w), None, None, at) | {"label": f"{name} (movie)"})
            elif w.get("media_type") == "episode" and w.get("season_number") is not None and w.get("episode_number") and w.get("source") in numbering:
                out.append(watched("tv", ids(w), None, None, at, w["season_number"], w["episode_number"], numbering=numbering[w["source"]])
                           | {"label": f"{name} S{w['season_number']:02}E{w['episode_number']:02}"})
        if not res.get("has_more"):
            break
        params["after"] = res["after"]

    def library(**params):
        params.update(limit=200, offset=0)
        while True:
            res, _ = call(root + "/api/v1/media/", headers, params)
            for m in res["results"]:
                i = m.get("item") or {}
                if i.get("media_type") in ("movie", "tv") or i.get("media_type") == "anime" and i.get("source") in numbering:
                    yield ("movie" if i["media_type"] == "movie" else "tv"), i, m
            params["offset"] += 200
            if not (res.get("pagination") or {}).get("next"):
                return

    for media, i, m in library(rating="rated"):
        value = score(m.get("score"))
        if value:
            key = f"rating:{i.get('source')}:{media}:{i.get('media_id')}"
            at = when(m.get("scored_at"))
            out.append(rating(media, ids(i), i.get("title"), None, value, at, None if at else key))
    for media, i, m in library(status=0):  # Planning
        out.append(listed(media, ids(i), i.get("title"), None, when(m.get("created_at"))))
    return [i for i in newer(out, since) if i["at"] or undated or i.get("key")]


# ---------- Scrob ----------


def scrob(src, since, undated):
    base, headers, out, page = src["url"].rstrip("/") + "/api/proxy", {"X-Api-Key": src["api_key"]}, [], 1
    while True:  # newest first, the undated ones last
        res, _ = call(base + "/history", headers, {"page": page, "page_size": 100})
        dates = []
        for e in res["results"]:
            m, at = e["media"], when(e.get("watched_at"))
            dates.append(at)
            if m.get("type") == "movie":
                out.append(watched("movie", ids_of(m), m.get("title"), year_of(m.get("release_date")), at))
            elif m.get("type") == "episode" and m.get("season_number") is not None and m.get("episode_number"):
                out.append(watched("tv", ids_of({"tmdb": m.get("show_tmdb_id"), "tvdb": m.get("show_tvdb_id")}), m.get("show_title"), None, at,
                                   m["season_number"], m["episode_number"], "tvdb-default" if m.get("tvdb_sourced") else "tmdb", m.get("release_date") or None))
        if page >= int(res.get("total_pages") or 1) or not undated and dates and (dates[-1] is None or dates[-1] <= since):
            break
        page += 1
    kinds = {"movie": "movie", "series": "tv"}
    for r in call(base + "/ratings", headers)[0]["results"]:
        m = r["media"]
        if m.get("type") in kinds and r.get("season_number") is None and r.get("episode_order") is None and score(r.get("rating")):
            out.append(rating(kinds[m["type"]], ids_of(m), m.get("title"), year_of(m.get("release_date")), score(r["rating"]), when(r.get("rated_at"))))
    wanted, _ = call(base + "/lists/watchlist", headers)
    for w in call(f"{base}/lists/{wanted['id']}", headers)[0]["items"]:
        m = w["media"]
        if m.get("type") in kinds and m.get("season_number") is None:
            out.append(listed(kinds[m["type"]], ids_of(m), m.get("title"), year_of(m.get("release_date")), when(w.get("added_at"))))
    return [i for i in newer(out, since) if i["at"] or undated]


# ---------- Sign-ins that change (PunchPlay, Nuvio) ----------


TOKENS_FILE = None  # bot.py: next to state.json. Each refresh gives a new sign-in, so config.toml can't hold it.
ACCESS = {}  # the sign-in in config.toml → (access token, when it runs out)
TOKENS = threading.Lock()  # the sync and the web UI's own try may both want to change tokens.json


def access_token(src, name, refresh):
    """An access token that works now. Each refresh replaces the last one for good, so it's saved before it's used."""
    first, now = src["refresh_token"], datetime.now(timezone.utc).timestamp()
    with TOKENS:
        if ACCESS.get(first, ("", 0))[1] > now + 60:
            return ACCESS[first][0]
        try:
            with open(TOKENS_FILE) as f:
                saved = json.load(f)
        except (FileNotFoundError, ValueError):
            saved = {}
        key = hashlib.sha256(first.encode()).hexdigest()
        try:
            res = refresh(saved.get(key, first))
        except urllib.error.HTTPError as e:
            if e.code in (400, 401):
                raise RuntimeError(f"{name}'s sign-in ran out. Connect it again under Settings → Apps.") from None
            raise
        with open(os.open(TOKENS_FILE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump({**saved, key: res["refresh_token"]}, f)
        os.replace(TOKENS_FILE + ".tmp", TOKENS_FILE)
        ACCESS[first] = (res["access_token"], now + int(res.get("expires_in") or 3600))
        return ACCESS[first][0]


# ---------- PunchPlay ----------


def punchplay(src, since, undated):
    token = access_token(src, "PunchPlay", lambda t: call(URLS["punchplay"] + "/auth/refresh", body={"client_id": src["client_id"], "refresh_token": t})[0])
    base, headers, out = URLS["punchplay"] + "/me", {"Authorization": f"Bearer {token}"}, []
    params = {"limit": 100}
    while True:
        res, _ = call(base + "/history", headers, params)
        dates = []
        for h in res["items"]:
            at = None if h.get("dateUnknown") else when(h.get("watchedAt"))
            if at:
                dates.append(at)
            if h.get("type") == "movie":
                out.append(watched("movie", ids_of({"tmdb": h.get("tmdbId")}), h.get("title"), h.get("year"), at))
            elif h.get("type") == "episode" and h.get("showTmdbId") and h.get("sourceSeason") is not None and h.get("sourceEpisode"):  # TMDB's numbers
                out.append(watched("tv", ids_of({"tmdb": h.get("showTmdbId")}), h.get("title"), None, at, h["sourceSeason"], h["sourceEpisode"], "tmdb"))
        older = dates and dates == sorted(dates, reverse=True) and dates[-1] <= since  # newest first, and past what's new
        if not res.get("nextCursor") or older and not undated:
            break
        params["cursor"] = res["nextCursor"]

    def library(path, **params):
        params.update(page=1, pageSize=100)
        while True:
            res, _ = call(base + path, headers, params)
            yield from (i for i in res["items"] if i.get("scope", "title") == "title")
            if not res.get("hasMore"):
                return
            params["page"] += 1

    def media(i):
        return "movie" if i["kind"] == "movie" else "tv"

    for i in library("/ratings", scope="title"):
        if score(i.get("rating")):
            out.append(rating(media(i), ids_of({"tmdb": i.get("tmdbId")}), i.get("title"), i.get("year"), score(i["rating"]), when(i.get("ratedAt") or i.get("updatedAt"))))
    for i in library("/watch-status", status="PLANNING"):
        out.append(listed(media(i), ids_of({"tmdb": i.get("tmdbId")}), i.get("title"), i.get("year"), when(i.get("updatedAt"))))
    return [i for i in newer(out, since) if i["at"] or undated]


# ---------- Nuvio ----------


NUVIO_KEY = {"apikey": "sb_publishable_1Clq8rlTVACkdcZuqr6_AD__xUUC_EN"}  # public: the one nuvio.tv/docs/server-api gives every app


def nuvio(src, since, undated):
    token = access_token(src, "Nuvio", lambda t: call(f"{URLS['nuvio']}/auth/v1/token?grant_type=refresh_token", NUVIO_KEY, body={"refresh_token": t})[0])

    def pages(name, size, paging):
        page = 0
        while True:
            rows, _ = call(f"{URLS['nuvio']}/rest/v1/rpc/{name}", {**NUVIO_KEY, "Authorization": f"Bearer {token}"}, body={"p_profile_id": int(src.get("profile") or 1), **paging(page)})
            yield from rows or []
            if len(rows or []) < size:
                return
            page += 1

    def ms(v):
        return when(int(v or 0) // 1000)

    kinds, out = {"movie": "movie", "series": "tv", "show": "tv"}, []
    for w in pages("sync_pull_watched_items", 500, lambda n: {"p_page": n + 1, "p_page_size": 500}):
        media, ids, at = kinds.get(w.get("content_type")), stremio_ids(w.get("content_id")), ms(w.get("watched_at"))
        name = re.sub(r"(^|\s+-\s+)S\d+E\d+$", "", w.get("title") or "") or None
        if media == "movie":
            out.append(watched("movie", ids, name, None, at))
        elif media == "tv" and w.get("episode") and (w.get("season") is not None or "kitsu" in ids):  # a row without one marks the whole show
            out.append(watched("tv", ids, name, None, at, 1, w["episode"], "anidb") if "kitsu" in ids else watched("tv", ids, name, None, at, w["season"], w["episode"]))
    for i in pages("sync_pull_library", 500, lambda n: {"p_limit": 500, "p_offset": n * 500}):
        if kinds.get(i.get("content_type")) and (i.get("status") or "plantowatch").lower() == "plantowatch":
            out.append(listed(kinds[i["content_type"]], stremio_ids(i.get("content_id")), i.get("name"), year_of(i.get("release_info")), ms(i.get("added_at"))))
    return [i for i in newer(out, since) if i["at"] or undated]


FETCH = {"tautulli": tautulli, "tracearr": tracearr, "kodi": kodi, "stremio": stremio, "simkl": simkl, "anilist": anilist,
         "myanimelist": myanimelist, "kitsu": kitsu, "mdblist": mdblist, "tmdb": tmdb, "publicmetadb": publicmetadb, "flicklist": flicklist,
         "tofa": tofa, "floppy": floppy, "scrob": scrob, "punchplay": punchplay, "nuvio": nuvio}

# What each needs in config.toml, and where to find it.
NEEDS = {
    "tautulli": {"url": "e.g. http://192.168.1.10:8181", "api_key": "Tautulli → Settings → Web Interface → API key"},
    "tracearr": {"url": "e.g. http://192.168.1.10:3000", "api_key": "Tracearr → Settings → API (trr_pub_…)", "user": "your username in Tracearr"},
    "kodi": {"url": "e.g. http://192.168.1.20:8080 (Settings → Services → Control → Allow remote control via HTTP)"},
    "stremio": {"auth_key": "connect it in the web UI: Settings → Apps"},
    "simkl": {"client_id": "simkl.com/settings/developer → your app's client ID", "access_token": "connect it in the web UI: Settings → Apps"},
    "anilist": {"user": "your AniList username (a private list also needs token)"},
    "myanimelist": {"user": "your MyAnimeList username (the list must be public)", "client_id": "myanimelist.net/apiconfig → your app's client ID"},
    "kitsu": {"user": "your Kitsu username (the library must be public)"},
    "mdblist": {"api_key": "mdblist.com → Preferences → API key"},
    "tmdb": {"access_token": "connect it in the web UI: Settings → Apps", "account_id": "connect it in the web UI: Settings → Apps"},
    "publicmetadb": {"api_key": "PublicMetaDB → your API key (pm-…)"},
    "flicklist": {"api_key": "flicklist.tv → Settings → Developer → API key with the read scope (fs_live_…)"},
    "tofa": {"url": "your Tofa server's own address, not tofa.tv", "api_key": "Tofa → Admin → Settings → API → a key, Read only"},
    "floppy": {"url": "your Floppy's address", "api_key": "Floppy → Settings → Access & Tokens → API Token"},
    "scrob": {"url": "e.g. http://192.168.1.10:7330", "api_key": "Scrob → Connections → API Key"},
    "punchplay": {"client_id": "punchplay.tv/developers → your app's client ID", "refresh_token": "connect it in the web UI: Settings → Apps"},
    "nuvio": {"refresh_token": "connect it in the web UI: Settings → Apps"},
}


# ---------- Connecting one, from the web UI (wizard.py) or with `python bot.py connect <type>` ----------

NAMES = {"tautulli": "Tautulli", "tracearr": "Tracearr", "kodi": "Kodi", "stremio": "Stremio", "simkl": "SIMKL", "anilist": "AniList", "myanimelist": "MyAnimeList",
         "kitsu": "Kitsu", "mdblist": "MDBList", "tmdb": "TMDB", "publicmetadb": "PublicMetaDB", "flicklist": "FlickList", "tofa": "Tofa", "floppy": "Floppy",
         "scrob": "Scrob", "punchplay": "PunchPlay", "nuvio": "Nuvio"}
LABELS = {"url": "Address", "api_key": "API key", "user": "User name", "password": "Password", "token": "Token", "client_id": "Client ID", "email": "Email",
          "profile": "Profile ID", "read_token": "API Read Access Token"}
LOGIN = {"email": "", "password": "used once, not kept"}
TYPED = {"simkl": {"client_id": "make a free app there, with any redirect URL"}, "tmdb": {"read_token": "themoviedb.org → Settings → API"}, "stremio": LOGIN,
         "punchplay": {"client_id": "make a free app there, a public one"}, "nuvio": LOGIN}  # to sign in; the others: what NEEDS says
EXTRA = {"tautulli": {"user": "your Plex user name, if others use the server too"}, "kodi": {"user": "if Kodi's web server has one", "password": "if Kodi's web server has one; kept in config.toml"},
         "anilist": {"token": "only for a private list"}, "tofa": {"profile": "only for another household profile"}}  # may be left empty
PAGES = {"simkl": "https://simkl.com/settings/developer", "myanimelist": "https://myanimelist.net/apiconfig", "mdblist": "https://mdblist.com/preferences",
         "tmdb": "https://www.themoviedb.org/settings/api", "punchplay": "https://punchplay.tv/developers"}  # where to get what's asked


def form(service):
    """What a person types in to connect it."""
    must, extra = TYPED.get(service) or NEEDS[service], EXTRA.get(service, {})
    return [{"key": k, "label": LABELS[k], "hint": hint, "required": k in must} for k, hint in {**must, **extra}.items()]


def server_address(url):
    u = urllib.parse.urlsplit(url.strip()) if isinstance(url, str) else None
    if not u or u.scheme not in ("http", "https") or not u.hostname or u.username or u.query or u.fragment:
        raise ValueError("The address looks like http://192.168.1.10:8096.")
    return url.strip().rstrip("/")


def connect(service, given, show, pick, wait):
    """Its settings for config.toml, tried out once, from what was typed in; ValueError says what's wrong. While signing in,
    show(url, code) has the person open a page, pick(question, {id: name}, url) has them choose, and wait(seconds) waits."""
    name, typed = NAMES[service], {}
    for f in form(service):
        v = str(given.get(f["key"]) or "")
        typed[f["key"]] = v = v if f["key"] == "password" else v.strip()
        if f["required"] and not v:
            raise ValueError(f"Fill in: {f['label']}.")
    if "url" in typed:
        typed["url"] = server_address(typed["url"])
    try:
        src = {"type": service, **(SIGN_IN[service](typed, show, pick, wait) if service in SIGN_IN else typed)}
        FETCH[service](src, datetime.now(timezone.utc), False)
    except urllib.error.HTTPError as e:
        raise ValueError(f"{name} didn't accept that. Check what you typed." if e.code in (400, 401, 403, 404, 422) else
                         f"{name} is busy. Try again in a minute." if e.code == 429 else f"{name} answered with an error ({e.code}).") from e
    except (json.JSONDecodeError, UnicodeDecodeError, LookupError, TypeError, AttributeError) as e:
        raise ValueError(f"That didn't answer like {name}. Check the address." if "url" in typed else f"{name} gave an answer Watchlink doesn't understand.") from e
    except (OSError, http.client.HTTPException) as e:
        raise ValueError(f"Can't reach {name}. " + ("Check the address." if "url" in typed else "Try again in a minute.")) from e
    except RuntimeError as e:
        raise ValueError(str(e)) from e
    return {k: v for k, v in src.items() if v or k in EXTRA.get(service, {})}


def sign_in_simkl(typed, show, pick, wait):
    pin, _ = call(f"{URLS['simkl']}/oauth/pin", params=typed)
    show(pin.get("verification_url") or "https://simkl.com/pin", pin["user_code"])
    every = int(pin.get("interval") or 5)
    for _ in range(int(pin.get("expires_in") or 900) // every):
        wait(every)
        res, _ = call(f"{URLS['simkl']}/oauth/pin/{pin['user_code']}", params=typed)
        if (res or {}).get("access_token"):
            return {**typed, "access_token": res["access_token"]}
    raise ValueError("The code ran out before it was entered. Try again.")


def sign_in_tmdb(typed, show, pick, wait):
    headers = {"Authorization": f"Bearer {typed['read_token']}"}
    req, _ = call(f"{URLS['tmdb']}/4/auth/request_token", headers, body={})
    pick("Approve it on TMDB first", {"ok": "I've approved it"}, f"https://www.themoviedb.org/auth/access?request_token={req['request_token']}")
    res, _ = call(f"{URLS['tmdb']}/4/auth/access_token", headers, body={"request_token": req["request_token"]})
    return {"account_id": res["account_id"], "access_token": res["access_token"]}


def sign_in_stremio(typed, show, pick, wait):
    res, _ = call("https://api.strem.io/api/login", body={"type": "Login", **typed, "facebook": False})
    if not ((res or {}).get("result") or {}).get("authKey"):
        raise ValueError("Stremio didn't accept that email and password.")
    return {"auth_key": res["result"]["authKey"]}


def sign_in_punchplay(typed, show, pick, wait):
    code, _ = call(f"{URLS['punchplay']}/auth/device/code", body={**typed, "scope": "history:read ratings:read"})
    show(code.get("verification_uri_complete") or code["verification_uri"], code["user_code"])
    for _ in range(int(code.get("expires_in") or 900) // 5):
        wait(5)
        try:
            res, _ = call(f"{URLS['punchplay']}/auth/device/token", body={**typed, "device_code": code["device_code"], "device_name": "MetaDB Watchlink"})
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait(int(e.headers.get("Retry-After") or 5))
            elif e.code != 400 or json.loads(e.read() or b"{}").get("error") != "authorization_pending":
                raise
            continue
        return {**typed, "refresh_token": res["refresh_token"]}
    raise ValueError("The code ran out before it was approved. Try again.")


def sign_in_nuvio(typed, show, pick, wait):
    res, _ = call(f"{URLS['nuvio']}/auth/v1/token?grant_type=password", NUVIO_KEY, body=typed)
    profiles, _ = call(f"{URLS['nuvio']}/rest/v1/rpc/sync_pull_profiles", {**NUVIO_KEY, "Authorization": f"Bearer {res['access_token']}"}, body={})
    ids = {str(p["profile_index"]): p.get("name") or f"Profile {p['profile_index']}" for p in profiles or []} or {"1": ""}
    return {"profile": pick("Which Nuvio profile?", ids) if len(ids) > 1 else next(iter(ids)), "refresh_token": res["refresh_token"]}


SIGN_IN = {"simkl": sign_in_simkl, "tmdb": sign_in_tmdb, "stremio": sign_in_stremio, "punchplay": sign_in_punchplay, "nuvio": sign_in_nuvio}
