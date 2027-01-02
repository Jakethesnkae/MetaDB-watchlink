"""Watchlink's other sources: players and monitors (Tautulli, Tracearr, Kodi, Stremio) and trackers (SIMKL, AniList,
MyAnimeList, Kitsu, MDBList, TMDB, PublicMetaDB, FlickList). Each reads what's new since `since` and returns items for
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

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

VERSION = "1.1.0"
PAGE = 200
URLS = {"simkl": "https://api.simkl.com", "anilist": "https://graphql.anilist.co", "myanimelist": "https://api.myanimelist.net/v2",
        "kitsu": "https://kitsu.app/api/edge", "mdblist": "https://api.mdblist.com", "tmdb": "https://api.themoviedb.org",
        "publicmetadb": "https://publicmetadb.com", "flicklist": "https://flicklist.tv/api/v3"}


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


FETCH = {"tautulli": tautulli, "tracearr": tracearr, "kodi": kodi, "stremio": stremio, "simkl": simkl, "anilist": anilist,
         "myanimelist": myanimelist, "kitsu": kitsu, "mdblist": mdblist, "tmdb": tmdb, "publicmetadb": publicmetadb, "flicklist": flicklist}

# What each needs in config.toml, and where to find it.
NEEDS = {
    "tautulli": {"url": "e.g. http://192.168.1.10:8181", "api_key": "Tautulli → Settings → Web Interface → API key"},
    "tracearr": {"url": "e.g. http://192.168.1.10:3000", "api_key": "Tracearr → Settings → API (trr_pub_…)", "user": "your username in Tracearr"},
    "kodi": {"url": "e.g. http://192.168.1.20:8080 (Settings → Services → Control → Allow remote control via HTTP)"},
    "stremio": {"auth_key": "run: python bot.py connect stremio"},
    "simkl": {"client_id": "simkl.com/settings/developer → your app's client ID", "access_token": "run: python bot.py connect simkl"},
    "anilist": {"user": "your AniList username (a private list also needs token)"},
    "myanimelist": {"user": "your MyAnimeList username (the list must be public)", "client_id": "myanimelist.net/apiconfig → your app's client ID"},
    "kitsu": {"user": "your Kitsu username (the library must be public)"},
    "mdblist": {"api_key": "mdblist.com → Preferences → API key"},
    "tmdb": {"access_token": "run: python bot.py connect tmdb", "account_id": "run: python bot.py connect tmdb"},
    "publicmetadb": {"api_key": "PublicMetaDB → your API key (pm-…)"},
    "flicklist": {"api_key": "flicklist.tv → Settings → Developer → API key with the read scope (fs_live_…)"},
}


# ---------- Signing in once: `python bot.py connect simkl|tmdb|stremio` ; bot.py puts what it returns in config.toml ----------


def connect(service):
    import getpass
    import time
    if service == "simkl":
        cid = input("SIMKL client ID (simkl.com/settings/developer → new app): ").strip()
        pin, _ = call(f"{URLS['simkl']}/oauth/pin", params={"client_id": cid})
        print(f"Open {pin.get('verification_url', 'https://simkl.com/pin')} and enter {pin['user_code']}")
        for _ in range(int(pin.get("expires_in") or 900) // int(pin.get("interval") or 5)):
            time.sleep(int(pin.get("interval") or 5))
            res, _ = call(f"{URLS['simkl']}/oauth/pin/{pin['user_code']}", params={"client_id": cid})
            if (res or {}).get("access_token"):
                return {"type": "simkl", "client_id": cid, "access_token": res["access_token"]}
        raise SystemExit("The code expired before it was entered.")
    if service == "tmdb":
        read = getpass.getpass("TMDB API Read Access Token (themoviedb.org → Settings → API): ").strip()
        req, _ = call(f"{URLS['tmdb']}/4/auth/request_token", {"Authorization": f"Bearer {read}"}, body={})
        input(f"Open https://www.themoviedb.org/auth/access?request_token={req['request_token']} , approve, then press Enter.")
        res, _ = call(f"{URLS['tmdb']}/4/auth/access_token", {"Authorization": f"Bearer {read}"}, body={"request_token": req["request_token"]})
        return {"type": "tmdb", "account_id": res["account_id"], "access_token": res["access_token"]}
    if service == "stremio":
        email = input("Stremio email: ").strip()
        res, _ = call("https://api.strem.io/api/login", body={"type": "Login", "email": email, "password": getpass.getpass("Stremio password (not stored): "), "facebook": False})
        if not (res or {}).get("result", {}).get("authKey"):
            raise SystemExit(f"Stremio refused: {(res or {}).get('error')}")
        return {"type": "stremio", "auth_key": res["result"]["authKey"]}
    raise SystemExit("connect: simkl, tmdb or stremio")
