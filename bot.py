"""MetaDB Watchlink: copies what you watch on Plex, Emby, Jellyfin and Silo to your MetaDB account, and your history,
ratings and watchlist from players and trackers (sources.py).

Reads each media server's watch history and sends each play to the matcher (server/, a Go program this starts in the
same container), which finds the MetaDB title and TMDB episode and logs it through MetaDB's public API. Only
what the media server has out of the box is used, nothing to install on it: the title's TMDB, TheTVDB or IMDb id
from its built-in metadata, else the title and year; and each episode's air date, which finds the TMDB episode
whatever the server's numbering. The first run imports your history (all of it, from a
date, or none); after that it checks for new plays every few minutes. Settings: config.toml (see
config.example.toml). `--once` runs one pass and exits; `--dry-run` shows what would be sent and sends nothing;
`connect simkl` (or any other app) asks for what it needs and puts it in config.toml, as the web UI's Settings do.
"""

import contextlib
import http.client
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import sources

CONFIG = os.environ.get("WATCHLINK_CONFIG", "/config/config.toml")
STATE = os.environ.get("WATCHLINK_STATE", os.path.join(os.path.dirname(CONFIG), "state.json"))
EVENTS_FILE = os.path.join(os.path.dirname(STATE), "events.json")
MATCHES_FILE = os.path.join(os.path.dirname(STATE), "matches.json")
LIBRARY_FILE = os.path.join(os.path.dirname(STATE), "library.json")
RETRY_FILE = os.path.join(os.path.dirname(STATE), "retry.json")
LINKS_FILE = os.path.join(os.path.dirname(STATE), "links.json")
sources.TOKENS_FILE = os.path.join(os.path.dirname(STATE), "tokens.json")
VERSION = sources.VERSION
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
PAGE = 200
SERVERS = ("plex", "emby", "jellyfin", "silo")
SOURCES = SERVERS + tuple(sources.FETCH)
# How a server numbers episodes, as the Watchlink server takes it. Plex's episode-order setting (old and new names):
PLEX_ORDERS = {"aired": "tvdb-default", "tvdbAiring": "tvdb-default", "dvd": "tvdb-dvd", "tvdbDvd": "tvdb-dvd",
               "absolute": "tvdb-absolute", "tvdbAbsolute": "tvdb-absolute", "tmdbAiring": "tmdb"}
# The config's `numbering` for Emby, Jellyfin and Silo, which number by file name:
NUMBERINGS = {"tvdb": "tvdb-default", "tvdb-dvd": "tvdb-dvd", "tvdb-absolute": "tvdb-absolute", "tmdb": "tmdb", "anidb": "anidb"}


LOG_LINES = []  # the newest 1000, for the web UI's Logs page


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    LOG_LINES.append(line)
    del LOG_LINES[:-1000]


# What the web UI (ui.py) shows: every play's outcome, and each source's status. Written by the sync loop.
LOCK = threading.Lock()
EVENTS = []  # oldest first, the newest MAX_EVENTS kept
MAX_EVENTS = 2000
STATUS = {"sources": {}, "syncing": None, "next_sync": None}
LIBRARY = {}  # MetaDB id -> what's been synced of that title, for the Anime, TV shows and Movies pages


def record(sid, play, result, detail="", metadb_id=None):
    with LOCK:
        EVENTS.append({"at": iso(datetime.now(timezone.utc)), "source": sid, "label": play["label"], "media": play["media"], "name": play.get("name"), "year": play.get("year"),
                       "result": result, "detail": detail, "id": metadb_id, "watched": iso(play["at"]) if play.get("at") else None})
        del EVENTS[:-MAX_EVENTS]


def remember(play, metadb_id, answer):
    """Adds what the Watchlink server said about a title to the library."""
    if not metadb_id or not answer or play.get("kind", "watched") != "watched":
        return
    with LOCK:
        t = LIBRARY.setdefault(metadb_id, {"id": metadb_id, "media": play["media"], "progress": 0, "plays": 0})
        t.update({k: answer[k] for k in ("title", "poster_path", "anime", "episodes", "year") if k in answer})
        t["progress"] = max(t["progress"], answer.get("progress") or 0)
        t["plays"] += 1
        if play.get("at"):
            t["watched"] = max(t.get("watched") or "", iso(play["at"]))


WRITTEN = {}  # file -> what was last written to it, hashed


def write(path, text):
    """Never a half-written file, and none that hasn't changed: a sync every few minutes would keep a disk from sleeping."""
    if WRITTEN.get(path) == hash(text) and os.path.exists(path):
        return
    with open(path + ".tmp", "w") as f:
        f.write(text)
    os.replace(path + ".tmp", path)
    WRITTEN[path] = hash(text)


def save_library():
    with LOCK:
        data = json.dumps(LIBRARY)
    write(LIBRARY_FILE, data)


def load_library():
    try:
        with open(LIBRARY_FILE) as f:
            LIBRARY.update(json.load(f))
    except (FileNotFoundError, ValueError):
        pass


def source_status(sid, **fields):
    with LOCK:
        STATUS["sources"].setdefault(sid, {}).update(fields)


def save_events():
    with LOCK:
        data = json.dumps(EVENTS)
    write(EVENTS_FILE, data)


def load_events():
    try:
        with open(EVENTS_FILE) as f:
            EVENTS[:] = json.load(f)[-MAX_EVENTS:]
    except (FileNotFoundError, ValueError):
        pass


# Plays that couldn't be placed, tried again by themselves: after an update, once a day (MetaDB or TMDB may have added
# what was missing), and when a match is pinned. A restart carries on with the round it stopped.
UNPLACED = ("not_counted", "skipped")  # a match by hand can fix these
FAILED = (*UNPLACED, "unaired", "uncountable")  # tried again
RETRY = {}  # source id -> {play_id: the play, and when it was last "tried"}
BUILD = str(os.path.getmtime(__file__))  # differs in every image: how an update is told from a restart
MATCHED = {"at": "", "seasons": []}  # when a match was last made by hand (its plays are tried again at once), and each season's new numbering: (when, match)


def play_id(play):
    return play.get("key") or f"{play.get('kind', 'watched')}|{play['label']}|{iso(play['at']) if play['at'] else ''}"


def save_retry():
    write(RETRY_FILE, json.dumps(RETRY))


def load_retry():
    try:
        with open(RETRY_FILE) as f:
            RETRY.update(json.load(f))
    except (FileNotFoundError, ValueError):
        pass


def note_outcome(sid, play, result):
    """Keeps a play that couldn't be placed for later, or drops it once it is."""
    waiting, pid = RETRY.setdefault(sid, {}), play_id(play)
    if result in FAILED:
        waiting[pid] = {**play, "at": iso(play["at"]) if play["at"] else None, "tried": iso(datetime.now(timezone.utc))}
        while len(waiting) > MAX_EVENTS:
            del waiting[next(iter(waiting))]
    else:
        waiting.pop(pid, None)


def failed_before(sid):
    """{(label, date)} of the plays History says couldn't be placed: how installs from before RETRY find theirs."""
    with LOCK:
        return {(e["label"], e["watched"]) for e in EVENTS if e["source"] == sid and e["result"] in FAILED}


def failed_differently(sid, play, result):
    """Whether History says a play failed for another reason than it does now (it was unknown, now it's unaired)."""
    was = (play["label"], iso(play["at"]) if play["at"] else None)
    with LOCK:
        return any(e["source"] == sid and e["result"] in FAILED and e["result"] != result and (e["label"], e["watched"]) == was for e in EVENTS)


def forget_failure(sid, play):
    """Takes a play's old "Not counted" or "Skipped" out of History, now that it's logged."""
    was = (play["label"], iso(play["at"]) if play["at"] else None)
    with LOCK:
        EVENTS[:] = [e for e in EVENTS if not (e["source"] == sid and e["result"] in FAILED and (e["label"], e["watched"]) == was)]


# What each title and play was matched to and how, for the web UI's Matching tab: source id -> title -> its plays.
LINKS = {}
LINKS_CHANGED = threading.Event()
BACKLOG = {}  # source id -> plays from before LINKS existed, still to be looked at
RESTORED = set()  # titles that were missing from the library, being put back from those plays


def link_key(play):
    return f"{play['media']}:{play.get('name') or play['label']}:{play.get('year') or ''}"  # the year: two titles can share a name


def link(sid, play, result, detail, metadb_id, answer):
    if play.get("kind", "watched") != "watched":
        return
    how = (answer or {}).get("matched") or {}
    with LOCK:
        t = LINKS.setdefault(sid, {}).setdefault(link_key(play), {"media": play["media"], "name": play.get("name") or play["label"], "server_year": play.get("year"), "plays": {}})
        t["ids"] = {k.lower(): str(v) for k, v in (play.get("ids") or {}).items() if v} or t.get("ids", {})  # deleted items have none
        if metadb_id:
            t.update(id=metadb_id, title=answer.get("title"), year=answer.get("year"), title_by=how.get("title_by") or t.get("title_by"),
                     links={k: how[k] for k in ("tmdb", "imdb", "tvdb") if how.get(k)})
        t["changed"] = time.time()  # so the page knows to show it anew
        t["plays"].pop(play["label"], None)  # the newest last
        t["plays"][play["label"]] = {"result": result, "why": detail if result in FAILED else "", "watched": iso(play["at"]) if play["at"] else None, "id": metadb_id,
                                     "season": how.get("season"), "episode": how.get("episode"), "by": how.get("episode_by")}
    LINKS_CHANGED.set()


def sent_already(sid, play):
    """Whether this play, or a later one of the same item, has been sent. For "progress", any will do."""
    known = LINKS.get(sid, {}).get(link_key(play), {}).get("plays", {}).get(play["label"])
    return bool(known and known["watched"] and (play.get("progress") or known["watched"] >= iso(play["at"])))


def season_again(sid, since):
    """What was sent of the seasons whose numbering was picked since then: sent again, to where it belongs now."""
    out, matches = [], load_matches()
    for m in [m for at, m in MATCHED["seasons"] if at >= since and m in matches]:
        for t in list(LINKS.get(sid, {}).values()):
            for label, p in t["plays"].items():
                n = re.search(r"S(\d+)E(\d+)(?:-E(\d+))?$", label)
                if t["media"] != "tv" or not n or m["on_season"] not in (0, int(n[1])):
                    continue
                play = {"media": "tv", "name": t["name"], "year": t["server_year"], "ids": t["ids"], "label": label, "season": int(n[1]), "episode": int(n[2]),
                        "span": int(n[3]) - int(n[2]) if n[3] else 0, "at": parse_time(p["watched"]) if p["watched"] else None}
                if (pinned(play, matches) or {}).get("on_season") == m["on_season"]:  # not one matched by itself, or a season with its own pick
                    out.append(play)
    return out


def save_links():
    if not LINKS_CHANGED.is_set():
        return
    LINKS_CHANGED.clear()
    with LOCK:
        data = json.dumps(LINKS)
    write(LINKS_FILE, data)


def load_links():
    try:
        with open(LINKS_FILE) as f:
            LINKS.update(json.load(f))
        upgrade_links()
    except (FileNotFoundError, ValueError):
        pass


def upgrade_links():
    """The first version of links.json had no years: each title is kept as it is until explain_earlier has it with one."""
    for titles in LINKS.values():
        for key, t in titles.items():
            if "server_year" not in t:
                t["server_year"] = key.rsplit(":", 1)[1] or None if t["media"] == "movie" else None  # a movie's key had it
                t["old"] = t["media"] == "tv"


def explain_earlier(cfg, prof, src, sid, since, undated, seconds=120):
    """Finds out how plays from before LINKS existed are matched, saving nothing on MetaDB: two minutes' worth each
    sync, the newest first, so new plays never wait long. True once all are done."""
    if sid not in BACKLOG:
        log(f"{sid}: looking at how earlier plays are matched, for the Matching tab (once; nothing is sent)")
        try:
            found = FETCH[src["type"]](src, since, undated)
        except Exception as e:  # as in sync_profile
            log(f"{sid}: can't read the history: {e}")
            return False
        BACKLOG[sid] = sorted((p for p in found if p.get("kind", "watched") == "watched"), key=lambda p: p["at"] or EPOCH)
    left, until = BACKLOG[sid], time.time() + seconds
    while left and time.time() < until:
        play = left[-1]
        known = LINKS.get(sid, {}).get(link_key(play), {})
        if play["label"] not in known.get("plays", {}) or known.get("id") and (known["id"] not in LIBRARY or known["id"] in RESTORED):
            result, detail, metadb_id, answer = send(cfg["watchlink_url"], prof["metadb_api_key"], play, False, look=True)
            link(sid, play, result, detail, metadb_id, answer)
            if metadb_id not in LIBRARY:
                RESTORED.add(metadb_id)
            if metadb_id in RESTORED:
                remember(play, metadb_id, answer)
        left.pop()
    if left:
        log(f"{sid}: {len(left)} earlier play(s) left to look at, next time")
        return False
    del BACKLOG[sid]
    with LOCK:
        titles = LINKS.get(sid, {})
        again = {(t["media"], t["name"]) for t in titles.values() if not t.get("old")}
        for key in [k for k, t in titles.items() if t.get("old") and (t["media"], t["name"]) in again]:
            del titles[key]
    LINKS_CHANGED.set()
    return True


class Refused(Exception):
    """MetaDB turned the API key down: nothing more can be sent for this profile."""


class Unreachable(Exception):
    """The Watchlink server can't be reached right now: try again next time."""


def get_json(url, headers, params=None):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Accept": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=60) as res:
        return json.load(res)


def parse_time(s):
    """ISO 8601 as Emby and Jellyfin write it (7 decimals on the seconds; Python takes 6). To the second (see sources.when)."""
    t = datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", s).replace("Z", "+00:00"))
    return t.replace(microsecond=0, tzinfo=t.tzinfo or timezone.utc)


def iso(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Matches made by hand in the web UI, used before anything else: a title as the media server names it -> a MetaDB id; or,
# with a "label" (Ninjago S15E29), that one episode -> a "season" and "episode" of it as TMDB numbers them.
MATCH_ID_RE = re.compile(r"^([mt]\d{1,15}|\d{1,9}|(tvdb|anidb)-\d{1,9}|imdb-tt\d{1,10})$")


def plain(name):
    return re.sub(r"[\W_]+", "", str(name or "").casefold())


def load_matches():
    try:
        with open(MATCHES_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return []


def load_matched():
    """After a restart: a match made just before it still counts as new, until a sync has used it."""
    if os.path.exists(MATCHES_FILE):
        at = iso(datetime.fromtimestamp(os.path.getmtime(MATCHES_FILE), timezone.utc))
        MATCHED.update(at=at, seasons=[(at, m) for m in load_matches() if "on_season" in m])


def pinned(play, matches=None):
    """The match made for this episode, else for its season or show (only how it's numbered), else for its title, or None."""
    key = plain(play.get("name"))
    mine = [m for m in (load_matches() if matches is None else matches) if m["media"] == play["media"]
            and (not m.get("year") or not play.get("year") or str(m["year"]) == str(play["year"]))]  # not another title with that name
    mine.sort(key=lambda m: not m.get("year"))  # one for this very year first
    one = next((m for m in mine if m.get("label") and m["label"] == play.get("label")), None)
    named = [m for m in mine if key and not m.get("label") and plain(m["name"]) == key]
    whole = next((m for m in named if "on_season" not in m), None)
    season = next((m for n in (play.get("season"), 0) for m in named if n is not None and m.get("on_season") == n), None)  # 0: the whole show
    if season:
        season = {**season, "id": whole["id"], "whole": True} if whole else season
    return one or season or whole


# Anime sites' ids as Emby's, Jellyfin's and Silo's anime plugins name them -> as the Watchlink server does.
ANIME_SITE_KEYS = {"anilist": "anilist", "mal": "mal", "myanimelist": "mal", "kitsu": "kitsu", "simkl": "simkl"}


def anime_ids(ids):
    """AniList, MyAnimeList, Kitsu and SIMKL ids among a media server's ids. The server finds the title from them."""
    return {ANIME_SITE_KEYS[k.lower()]: str(v).strip() for k, v in ids.items() if k.lower() in ANIME_SITE_KEYS and str(v).strip().isdigit()}


def metadb_ref(ids):
    """The id to look a title up by on MetaDB: TMDB's first, then IMDb, TheTVDB, AniDB (Jellyfin's AniDB plugin).
    "search" (by name and year) if none."""
    i = {k.lower(): str(v).strip() for k, v in ids.items() if v}
    for key, pattern, prefix in (("tmdb", r"\d{1,9}", ""), ("imdb", r"tt\d{1,10}", "imdb-"), ("tvdb", r"\d{1,9}", "tvdb-"), ("anidb", r"\d{1,9}", "anidb-")):
        if re.fullmatch(pattern, i.get(key, "")):
            return prefix + i[key]
    return "search"


# ---------- Plex ----------


def plex_ids(item):
    """Ids from Plex's own agents only: the current ones (Guid: tmdb://550, tvdb://…, imdb://tt…) and the legacy
    built-in ones (guid: com.plexapp.agents.imdb://tt…, themoviedb://…, thetvdb://…). Third-party agents' ids
    aren't read: without ids a title is found by name and year."""
    ids = {}
    guids = [x.get("id", "") for x in item.get("Guid") or []]
    legacy = re.match(r"com\.plexapp\.agents\.(imdb|themoviedb|thetvdb)://(tt\d+|\d+)", item.get("guid") or "")
    for g in guids + ([f"{legacy[1]}://{legacy[2]}"] if legacy else []):
        m = re.fullmatch(r"(imdb|tmdb|themoviedb|tvdb|thetvdb)://(tt\d+|\d+)", g)
        if m:
            ids.setdefault({"themoviedb": "tmdb", "thetvdb": "tvdb"}.get(m[1], m[1]), m[2])
    return ids


def plex_plays(src, since, undated):
    url, headers = src["url"].rstrip("/"), {"X-Plex-Token": src["token"]}
    params = {"sort": "viewedAt:desc", "accountID": src.get("account_id", 1)}  # 1: the server's owner
    meta, orders = {}, {}

    def numbering(show_key):
        """The show's episode order, else its library's (None if neither is set)."""
        show = item(show_key)
        order, section = show.get("showOrdering"), show.get("librarySectionID")
        if not order and section:
            if section not in orders:
                prefs = get_json(f"{url}/library/sections/{section}/prefs", headers).get("MediaContainer", {}).get("Setting") or []
                orders[section] = next((p.get("value") for p in prefs if p.get("id") == "showOrdering"), None)
            order = orders[section]
        return PLEX_ORDERS.get(order)

    def item(key):
        if key and key not in meta:
            try:
                meta[key] = (get_json(f"{url}/library/metadata/{key}", headers, {"includeGuids": 1}).get("MediaContainer", {}).get("Metadata") or [{}])[0]
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                meta[key] = {}  # removed from the library: Plex keeps the play but not the ids
        return meta.get(key, {})

    # Further back than `since` once, for ticks an earlier version didn't read (sync_profile says so).
    ticks_since = min(since, src.get("ticks_since") or since) if str(params["accountID"]) == "1" else since

    def newest_first(path, query, date, what):
        """(row, when) for each row after ticks_since, a page at a time."""
        start = 0
        while True:
            rows = get_json(url + path, headers,
                            {**query, "X-Plex-Container-Start": start, "X-Plex-Container-Size": PAGE}).get("MediaContainer", {}).get("Metadata") or []
            for r in rows:
                at = datetime.fromtimestamp(int(r.get(date) or 0), timezone.utc)
                if at <= ticks_since:
                    return
                yield r, at
            if len(rows) < PAGE:
                return
            start += PAGE
            log(f"  read {start} {what} from Plex so far…")

    def play(r, at):
        """What to send for a movie or an episode; None for anything else."""
        if r.get("type") == "movie":
            movie = item(r.get("ratingKey"))
            return {"media": "movie", "ids": plex_ids(movie), "name": r.get("title"), "year": movie.get("year") or r.get("year"),
                    "at": at, "label": r.get("title")}
        if r.get("type") == "episode" and r.get("index") is not None and r.get("parentIndex") is not None:
            show = str(r.get("grandparentRatingKey") or r.get("grandparentKey", "")).rsplit("/", 1)[-1]
            aired = r.get("originallyAvailableAt") or item(r.get("ratingKey")).get("originallyAvailableAt")
            return {"media": "tv", "ids": plex_ids(item(show)), "name": r.get("grandparentTitle"), "year": item(show).get("year"),
                    "numbering": numbering(show),
                    "season": r["parentIndex"], "episode": r["index"], "aired": aired, "episode_title": r.get("title"), "at": at,
                    "label": f"{r.get('grandparentTitle')} S{r['parentIndex']:02}E{r['index']:02}"}

    plays, played = [], {}  # played: the newest play of each item (None: sent before)
    for r, at in newest_first("/status/sessions/history/all", params, "viewedAt", "plays"):
        if at <= since:
            played.setdefault(str(r.get("ratingKey")), None)
            continue
        p = play(r, at)
        if p:
            plays.append(p)
            played.setdefault(str(r.get("ratingKey")), p)

    # Ticked as watched by hand: Plex keeps that on the item, not in the history, and shows each token only its own
    # account's ticks. So for the owner only: the owner's token would give the owner's ticks for anyone else.
    if str(params["accountID"]) == "1":
        for section in get_json(f"{url}/library/sections", headers).get("MediaContainer", {}).get("Directory") or []:
            kind = {"movie": 1, "show": 4}.get(section.get("type"))  # 4: a show library's episodes
            if not kind:
                continue
            for r, at in newest_first(f"/library/sections/{section['key']}/all", {"type": kind, "sort": "lastViewedAt:desc"}, "lastViewedAt", "watched items"):
                if not r.get("viewCount") or r.get("viewOffset"):  # only started, or being watched again
                    continue
                key = str(r.get("ratingKey"))
                p = played.get(key)
                if key not in played:
                    p = play(r, at)
                    if p:
                        plays.append(p)
                elif p and p["at"] < at < p["at"] + timedelta(minutes=10):  # the same play, dated a moment later: not again next time
                    p["at"] = at
    return sorted(plays, key=lambda p: p["at"])


# ---------- Emby, Jellyfin and Silo (Jellyfin started as Emby; Silo speaks Jellyfin's API) ----------


def jellyfin_plays(src, since, undated):
    url, key = src["url"].rstrip("/"), src["api_key"]
    headers = {"X-Emby-Token": key, "Authorization": f'MediaBrowser Token="{key}"'}
    uid = src.get("user_id")  # linked in the web UI's Setup: the user's own token, which can't list the other users
    if not uid:
        users = get_json(f"{url}/Users", headers)
        wanted = str(src.get("user", "")).casefold()
        match = [u for u in users if u.get("Name", "").casefold() == wanted] or (users if not wanted and len(users) == 1 else [])
        if not match:
            raise ValueError(f"no user {src.get('user')!r} on {url}; its users: {', '.join(u.get('Name', '?') for u in users)}")
        uid = match[0]["Id"]
    series = {}

    def series_ids(sid):
        if sid not in series:
            try:
                series[sid] = get_json(f"{url}/Users/{uid}/Items/{sid}", headers)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                series[sid] = {}  # deleted: its episodes are found by name, and don't hold up the others
        return series[sid]

    plays, dateless, start = [], [], 0
    while True:
        res = get_json(f"{url}/Users/{uid}/Items", headers, {
            "Recursive": "true", "IsPlayed": "true", "IncludeItemTypes": "Movie,Episode", "Fields": "ProviderIds,PremiereDate",
            "EnableUserData": "true", "SortBy": "DatePlayed", "SortOrder": "Descending", "StartIndex": start, "Limit": PAGE})
        items = res.get("Items") or []
        for it in items:
            played = (it.get("UserData") or {}).get("LastPlayedDate")
            at = parse_time(played) if played else None
            if at and at <= since:
                return plays[::-1] + dateless
            if not at and not undated:
                continue  # marked played by hand, with no date: only taken in a full import
            to = plays if at else dateless  # sent after the dated ones, so a dated play keeps its date
            if it.get("Type") == "Movie":
                to.append({"media": "movie", "ids": it.get("ProviderIds") or {}, "name": it.get("Name"), "year": it.get("ProductionYear"),
                           "at": at, "label": it.get("Name")})
            elif it.get("Type") == "Episode" and it.get("SeriesId") and it.get("IndexNumber") is not None and it.get("ParentIndexNumber") is not None:
                s, e = it["ParentIndexNumber"], it["IndexNumber"]
                span = max(0, (it.get("IndexNumberEnd") or e) - e)  # one file with several episodes (S01E01-E02): all of them count
                show = series_ids(it["SeriesId"])
                show_ids = set(anime_ids(show.get("ProviderIds") or {})) | {k.lower() for k in (show.get("ProviderIds") or {})}
                per_entry = show_ids & {"anidb", *ANIME_SITE_KEYS.values()} and not show_ids & {"tvdb", "tmdb"}
                numbering = "anidb" if per_entry else NUMBERINGS.get(src.get("numbering"))  # anime sites number each season from 1
                to.append({"media": "tv", "ids": show.get("ProviderIds") or {}, "name": show.get("Name") or it.get("SeriesName"),
                           "year": show.get("ProductionYear"), "season": s, "episode": e, "span": span, "numbering": numbering,
                           "aired": (it.get("PremiereDate") or "")[:10] or None, "episode_title": it.get("Name"), "at": at,
                           "label": f"{it.get('SeriesName')} S{s:02}E{e:02}" + (f"-E{e + span:02}" if span else "")})
        if len(items) < PAGE:
            return plays[::-1] + dateless
        start += PAGE


FETCH = {"plex": plex_plays, "emby": jellyfin_plays, "jellyfin": jellyfin_plays, "silo": jellyfin_plays, **sources.FETCH}


# ---------- Sending ----------


KEPT = {"rating": "MetaDB has a newer rating, or the same score", "watchlist": "already on your watchlist, or you've watched it"}


def send(watchlink, key, play, dry_run, look=False):
    """("logged" | "not_counted" | "unaired" | "uncountable" | "rated" | "listed" | "unchanged" | "skipped" | "preview", why, MetaDB id, the server's
    answer or None). look: only find out how it's matched; nothing is saved."""
    say = (lambda msg: None) if look else log
    kind = play.get("kind", "watched")
    match = pinned(play)
    if match and match.get("label"):  # this very episode, as TMDB numbers it: nothing left to work out
        play = {**play, "season": match["season"], "episode": match["episode"], "numbering": "tmdb", "ids": {}, "aired": None, "span": 0}
    elif match and "on_season" in match:  # its numbers are right, counted the way that was picked
        play = {**play, "numbering": match["numbering"], "ids": {}, "aired": None}
    ref = match["id"] if match else metadb_ref(play["ids"])
    if ref == "search" and not play.get("name"):
        say(f"  skipped {play['label']}: the media server has neither an id nor a title for it")
        return "skipped", "the media server has neither an id nor a title for it", None, None
    body = {"season": play["season"], "episode": play["episode"], "span": play.get("span") or 0} if play["media"] == "tv" and kind == "watched" else {}
    if look:
        body["look"] = True
    if kind == "rating":
        body["score"] = play["score"]
    if play.get("numbering"):
        body["numbering"] = play["numbering"]
    ids = {**{k.lower(): str(v).strip() for k, v in play["ids"].items() if v}, **anime_ids(play["ids"])}
    body["ids"] = {k: ids[k] for k in ("tmdb", "tvdb", "anidb", *ANIME_SITE_KEYS.values()) if ids.get(k, "").isdigit() and len(ids[k]) <= 9}
    if play.get("name"):
        body["name"] = play["name"]
    year = str(play.get("year") or "")
    if year.isdigit() and 1870 <= int(year) <= 2100:
        body["year"] = int(year)
    if play["at"]:
        body[{"watched": "watched_at", "rating": "rated_at", "watchlist": "added_at"}[kind]] = iso(play["at"])
    if play.get("aired") and kind == "watched":  # lets the server find the TMDB episode whatever the numbering (see server.match_aired)
        body.update(aired=play["aired"][:10])
    if play.get("episode_title") and kind == "watched":
        body["episode_title"] = play["episode_title"][:500]
    if dry_run:
        how = f"by id {ref}" if ref != "search" else f"by title: {play['name']}" + (f" ({body['year']})" if "year" in body else "")
        log(f"  [dry run] would send {play['label']} ({play['media']} {how}, {iso(play['at']) if play['at'] else 'no date'})")
        return "preview", f"would be sent, matched {how}", None, None
    waits = [5, 15, 30, 60]  # MetaDB restarting, or a network blip: worth waiting for, rather than stopping the whole sync
    for _ in range(30):
        req = urllib.request.Request(f"{watchlink}/api/{kind}/{play['media']}/{ref}", data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                answer = json.load(res)
                if kind != "watched":
                    done = "rated" if kind == "rating" else "listed"
                    log(f"  {play['label']}: " + (f"{done} -> {answer.get('id')}" if answer.get("saved") else f"kept, {KEPT[kind]}"))
                    return ((done, "") if answer.get("saved") else ("unchanged", KEPT[kind])) + (answer.get("id"), answer)
                if match and "on_season" in match and not match.get("whole"):
                    answer.get("matched", {}).pop("title_by", None)  # found as before: only the numbering was picked
                elif match:
                    answer.setdefault("matched", {}).update({"title_by": "hand"}, **({"episode_by": "hand"} if match.get("label") else {}))
                if answer.get("progress") is None:
                    say(f"  {play['label']}: not counted, {answer.get('note')}")
                    return next((k for k in ("unaired", "uncountable") if answer.get(k)), "not_counted"), answer.get("note") or "", answer.get("id"), answer
                say(f"  logged {play['label']} -> {answer.get('id')}")
                return "logged", "" if play["media"] == "movie" else f"episodes watched: {answer['progress']}", answer.get("id"), answer
        except urllib.error.HTTPError as e:
            try:
                msg = json.load(e).get("error", {}).get("message", "")
            except ValueError:
                msg = ""
            if e.code == 429:
                wait = e.headers.get("Retry-After", "")
                log(f"  MetaDB's limit (40 requests every 10 seconds): waiting {int(wait) if wait.isdigit() else 10}s")
                time.sleep(int(wait) if wait.isdigit() else 10)
                continue
            if e.code in (401, 403):
                raise Refused(msg or f"MetaDB answered {e.code}")
            if e.code in (400, 404, 422):
                say(f"  skipped {play['label']}: {msg or e.code}")
                return "skipped", msg or f"the Watchlink server answered {e.code}", None, None
            problem = msg or f"the matcher answered {e.code}"
        except (OSError, http.client.HTTPException, ValueError) as e:  # not there, cut off, or not JSON
            problem = str(e)
        if not waits:
            raise Unreachable(problem)
        log(f"  {problem} Trying again in {waits[0]}s")
        time.sleep(waits.pop(0))
    raise Unreachable("still rate-limited after 30 tries")


# ---------- Running ----------


def expand(v):
    """${VAR} in any setting comes from the environment, so keys can stay out of the file."""
    if isinstance(v, str):
        return os.path.expandvars(v)
    if isinstance(v, list):
        return [expand(x) for x in v]
    if isinstance(v, dict):
        return {k: expand(x) for k, x in v.items()}
    return v


def load_config(path):
    with open(path, "rb") as f:
        cfg = expand(tomllib.load(f))
    problems = []
    tables = lambda v: [x for x in ([v] if isinstance(v, dict) else v if isinstance(v, list) else []) if isinstance(x, dict)]  # noqa: E731  [profiles] for [[profiles]] is fine too
    if "profiles" in cfg:
        cfg["profiles"] = tables(cfg["profiles"])
    for p in cfg.get("profiles", []):
        if "sources" in p:
            p["sources"] = tables(p["sources"])
        for t in (p, *p.get("sources", [])):
            t.update({k: v.strip() for k, v in t.items() if isinstance(v, str) and re.search("key|token", k)})  # pasted with a space or a line break
    for k in ("interval_minutes", "ui_port"):
        try:
            int(cfg.get(k, 1))
        except (TypeError, ValueError):
            problems.append(f"{k}: a number, like {k} = {5 if k == 'interval_minutes' else 8091}")
    if cfg.get("watchlink_url") and not str(cfg["watchlink_url"]).startswith(("http://", "https://")):
        problems.append("watchlink_url: leave it out (the matcher runs here), or a matcher's address like http://host:8090")
    for p in cfg.get("profiles") or problems.append("add at least one [[profiles]]") or []:
        name = p.get("name") or "?"
        if not p.get("name"):
            problems.append("each profile needs a name")
        if not str(p.get("metadb_api_key", "")).startswith("mdb_"):
            problems.append(f"{name}: metadb_api_key (press Connect under Settings in the web UI, or make one on MetaDB → Settings → Imports and apps; starts with mdb_)")
        imp = str(p.get("import", "all"))
        try:
            if imp not in ("all", "none"):
                assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", imp)
                datetime.fromisoformat(imp)
        except (AssertionError, ValueError):
            problems.append(f"{name}: import is all, none or a date like 2025-01-01")
        for s in p.get("sources") or problems.append(f"{name}: add at least one [[profiles.sources]]") or []:
            t = s.get("type")
            if t not in SOURCES:
                problems.append(f"{name}: a source's type is one of {', '.join(SOURCES)}")
            elif t in sources.NEEDS:
                problems += [f"{name}/{t}: {k} ({hint})" for k, hint in sources.NEEDS[t].items() if not str(s.get(k) or "").strip()
                             or k == "url" and not str(s[k]).startswith(("http://", "https://"))]
            elif not str(s.get("url", "")).startswith(("http://", "https://")):
                problems.append(f"{name}/{t}: url, e.g. http://192.168.1.10:32400")
            elif t == "plex" and not s.get("token"):
                problems.append(f"{name}/plex: token (your X-Plex-Token)")
            elif t != "plex" and not s.get("api_key"):
                problems.append(f"{name}/{t}: api_key (Dashboard → API Keys)")
            elif s.get("numbering") is not None and (t == "plex" or s["numbering"] not in NUMBERINGS):
                problems.append(f"{name}/{t}: numbering is " + ("set in Plex itself (the show's or library's episode order)" if t == "plex" else ", ".join(NUMBERINGS)))
    if not isinstance(cfg.get("ui_port", 8091), int):
        problems.append("ui_port: a port number, like 8091")
    if problems:
        raise SystemExit(f"{path} needs fixing:\n  " + "\n  ".join(problems))
    cfg["watchlink_url"] = str(cfg.get("watchlink_url") or "").rstrip("/")
    if cfg["watchlink_url"] == "https://watchlink.metadb.net":  # the old starter config's: never set up, the matcher runs here now
        cfg["watchlink_url"] = ""
    return cfg


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError:  # cut short by a power cut, say
        os.replace(STATE, STATE + ".broken")
        log(f"{STATE} can't be read, so everything is read again (nothing doubles on MetaDB). The old file is kept as {STATE}.broken")
        return {}


def save_state(state):
    write(STATE, json.dumps(state, indent=2))


def source_id(prof, src):
    where = src.get("url") or src.get("user") or src.get("account_id") or src.get("client_id") or src.get("profile") or ""
    return f"{prof['name']}:{src['type']}:{str(where).rstrip('/')}"


# How far back the daily look for late plays goes: Jellyfin dates a play by when it started, so one that ended after
# a shorter one is behind it; and apps send what was watched offline once they're back online.
LATE = timedelta(days=30)


def sync_profile(cfg, prof, state, dry_run):
    for src in prof["sources"]:
        sid = source_id(prof, src)
        st = state.get(sid)
        first, began, plain_src = st is None, iso(datetime.now(timezone.utc)), src
        imp = str(prof.get("import", "all"))  # where the import starts
        start = EPOCH if imp == "all" else datetime.now(timezone.utc) if imp == "none" else datetime.fromisoformat(imp).replace(tzinfo=timezone.utc)
        if first:
            st = {"cursor": iso(start), "undated": imp == "all", "from": iso(start)}
        if src["type"] == "plex" and not st.get("ticks"):  # synced before ticks were read: once, from the import's start
            src = {**src, "ticks_since": start}
            if not first:
                log(f"{sid}: also looking for older items marked as watched by hand (once; it can take a few minutes)")
        st = dict(st, sent=dict(st.get("sent") or {}))  # a copy: a dry run must not move where the real sync is up to
        due = not dry_run and (st.get("build") != BUILD or st.get("retried", "") <= iso(datetime.now(timezone.utc) - timedelta(days=1)))
        if due and not first and st.get("round", [""])[0] != BUILD:  # a new round, kept so a restart doesn't begin it again
            st["round"] = [BUILD, began]
            state[sid] = {**(state.get(sid) or {}), "round": st["round"]}
            save_state(state)
        cursor = since = parse_time(st["cursor"])
        if due and st.get("linked") == 3:  # once a day, further back: a play can turn up late (see LATE)
            since = min(cursor, max(cursor - LATE, parse_time(st.setdefault("from", st["cursor"] if imp == "none" else iso(start)))))
        log(f"{sid}: reading history" + (" (the first import can take a few minutes)" if first and st["undated"] else f" since {st['cursor']}"))
        try:
            plays = FETCH[src["type"]](src, since, st["undated"])
            matched = not dry_run and not first and MATCHED["at"] and st.get("matched", "") <= MATCHED["at"]
            matches = load_matches() if matched else []
            again = [{**p, "at": parse_time(p["at"]) if p["at"] else None} for p in RETRY.get(sid, {}).values()
                     if due and not first and p.get("tried", "") < st["round"][1] or pinned(p, matches)]
            if due and not first:
                failed = failed_before(sid) if "retried" not in st else None
                if failed:
                    log(f"{sid}: looking up {len(failed)} item(s) that couldn't be placed before, to try them again (once)")
                    dates = [w for _, w in failed if w]
                    oldest = parse_time(min(dates)) - timedelta(seconds=1) if dates else parse_time(st["cursor"])
                    again = [p for p in FETCH[src["type"]](plain_src, oldest, len(dates) < len(failed))
                             if (p["label"], iso(p["at"]) if p["at"] else None) in failed]
        except Exception as e:  # whatever another program answers, the other sources go on
            log(f"{sid}: can't read the history: {e}")
            source_status(sid, error=f"can't read the history: {e}", checked=iso(datetime.now(timezone.utc)))
            continue
        plays.sort(key=lambda p: (p["at"] is None, p["at"] or EPOCH))  # dated first, oldest first: the cursor follows
        # Things a source doesn't date (a watchlist, a score) go once, and again when they change. Not importing
        # the past: what's there on the first pass only marks the starting point.
        keyed = [p for p in plays if p.get("key")]
        plays = [p for p in plays if not p.get("key") or not (first and not st["undated"]) and st["sent"].get(p["key"]) != p["value"]]
        if first and not st["undated"]:
            st["sent"].update({p["key"]: p["value"] for p in keyed})
        if not first:  # looking further back, or carrying on where a sync stopped: only what it didn't send
            plays = [p for p in plays if not p["at"] or (not sent_already(sid, p) if p.get("kind", "watched") == "watched" else p["at"] > cursor)]
        if plays:
            log(f"{sid}: {len(plays)} new item(s)")
        new = {play_id(p) for p in plays}
        again = [p for p in again if play_id(p) not in new]
        if again:
            log(f"{sid}: trying {len(again)} item(s) again that couldn't be placed before")
        new |= {play_id(p) for p in again} | set(RETRY.get(sid, {}))
        moved = [p for p in season_again(sid, st.get("matched", "")) if play_id(p) not in new] if matched else []
        if moved:
            log(f"{sid}: sending {len(moved)} item(s) again, numbered the way you picked")
        error = None
        try:
            for i, play in enumerate(plays + again + moved):  # new ones first: a retry never holds them up
                result, detail, metadb_id, answer = send(cfg["watchlink_url"], prof["metadb_api_key"], play, dry_run)
                if not dry_run:
                    note_outcome(sid, play, result)
                    link(sid, play, result, detail, metadb_id, answer)
                    if i % 25 == 24:  # a crash keeps what a long import has done
                        save_seen() if i % 100 == 99 else save_retry()
                        save_state(state)
                if i >= len(plays) + len(again) and result not in FAILED:  # it's in History and the library already
                    continue
                if len(plays) <= i < len(plays) + len(again):
                    if result in FAILED and not failed_differently(sid, play, result):  # still: it's in History already
                        continue
                    forget_failure(sid, play)
                record(sid, play, result, detail, metadb_id)
                remember(play, metadb_id, answer)
                if play["at"] and (i + 1 >= len(plays) or plays[i + 1]["at"] != play["at"]):  # a season ticked at once has one date: past it once all are sent
                    st["cursor"] = max(st["cursor"], iso(play["at"]))
                if play.get("key") and not dry_run:
                    st["sent"][play["key"]] = play["value"]
                if not dry_run:
                    state[sid] = st
            if not dry_run:  # everything's sent: whatever happens below, not again
                st["undated"] = False
                if src["type"] == "plex":
                    st["ticks"] = True
                if due:
                    st.update(retried=began, build=BUILD)
                    st.pop("round", None)
                if matched:
                    st["matched"] = began
                state[sid] = st
                save_state(state)
            if first:
                st["linked"] = 3
            elif not dry_run and st.get("linked") != 3:  # 3: with years, and with what a stop in the middle of a sync used to lose
                watched = [w for w in (e["watched"] for e in EVENTS if e["source"] == sid) if w]  # import = "none": as far as History goes
                since = min([start] + [parse_time(w) - timedelta(seconds=1) for w in watched])
                st["linked"] = 3 if explain_earlier(cfg, prof, plain_src, sid, since, imp == "all") else False
        except Refused as e:
            log(f"{prof['name']}: MetaDB refused the API key ({e}). Check metadb_api_key.")
            for other in prof["sources"]:
                source_status(source_id(prof, other), error=f"MetaDB refused the API key ({e})", checked=iso(datetime.now(timezone.utc)))
            return
        except Unreachable as e:
            error = f"MetaDB isn't answering, so this sync stopped part way. The next one carries on by itself. ({e})"
            log(f"{sid}: {error}")
        finally:  # also when it's told to stop
            if not dry_run:
                save_retry()
                save_state(state)
        source_status(sid, error=error, checked=iso(datetime.now(timezone.utc)), cursor=state.get(sid, st)["cursor"])


CURRENT = {"cfg": None}  # the config in use; the web UI swaps in a new one when it saves config.toml
WAKE = threading.Event()  # set by the web UI's Sync now and Preview
PENDING = {"preview": False}


MATCHER = {"proc": None, "api": None}
MATCHER_BIN = os.environ.get("WATCHLINK_SERVER_BIN", "/app/watchlink-server")
MATCHER_PORT = int(os.environ.get("WATCHLINK_MATCHER_PORT") or 8090)


def matcher(cfg):
    """Where plays go: the matcher, started here on 127.0.0.1 (again if it stopped, or metadb_url changed). A
    watchlink_url in the config sends them to a matcher elsewhere instead."""
    if cfg.get("watchlink_url"):
        return cfg["watchlink_url"]
    api, proc = str(cfg.get("metadb_url") or "https://metadb.net").rstrip("/"), MATCHER["proc"]
    if proc is None or proc.poll() is not None or MATCHER["api"] != api:
        if proc and proc.poll() is None:
            proc.terminate()
            proc.wait(10)
        MATCHER["proc"] = subprocess.Popen([MATCHER_BIN], stdin=subprocess.PIPE,  # it stops when this pipe closes: when the bot stops
                                           env={**os.environ, "METADB_API_URL": api, "LISTEN": f"127.0.0.1:{MATCHER_PORT}", "STOP_WITH_PARENT": "1"})
        MATCHER["api"] = api
    url, started, up = f"http://127.0.0.1:{MATCHER_PORT}", proc is not MATCHER["proc"], False
    for _ in range(120):  # up; just started, it gets up to a minute to load the anime mappings
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=2) as res:
                health, up = json.load(res), True
            if not started or (health.get("anibridge_mappings") and health.get("animeapi")):
                return url
        except OSError:
            if MATCHER["proc"].poll() is not None:
                raise OSError(f"the matcher ({MATCHER_BIN}) stopped") from None
        time.sleep(0.5)
    if up:
        log("the anime mappings aren't loaded yet (see the container's log): syncing without them for now")
        return url
    raise OSError("the matcher didn't answer")


def run_pass(cfg, state, dry_run):
    with LOCK:
        STATUS["syncing"] = "preview" if dry_run else "sync"
    try:
        if not cfg.get("watchlink_url") and (MATCHER["proc"] is None or MATCHER["proc"].poll() is not None):
            log("starting the matcher (the first time, it loads the anime mappings: up to a minute)")
        try:
            cfg = dict(cfg, watchlink_url=matcher(cfg))
        except OSError as e:
            log(f"can't start the matcher: {e}")
            return
        for prof in cfg["profiles"]:
            sync_profile(cfg, prof, state, dry_run)
    finally:
        with LOCK:
            STATUS["syncing"] = None
        save_seen()


def save_seen():
    save_retry()
    save_events()
    save_library()
    save_links()


def drop_root():
    """Started as root with PUID set (Unraid's way): give the config folder to that user, then stop being root."""
    if os.getuid() != 0 or not os.environ.get("PUID"):
        return
    uid = int(os.environ["PUID"])
    gid = int(os.environ.get("PGID") or uid)
    folder = os.path.dirname(CONFIG)
    os.makedirs(folder, exist_ok=True)
    for root, dirs, files in os.walk(folder):
        for path in [root] + [os.path.join(root, n) for n in dirs + files]:
            os.chown(path, uid, gid)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)


def private(path):
    """Opens a file with keys in it to write: closed to other accounts, and never more open than config.toml is."""
    f = open(path, "w", encoding="utf-8")
    with contextlib.suppress(OSError):  # a disk without permissions (a Windows share)
        os.chmod(path, os.stat(CONFIG).st_mode & 0o770 if os.path.exists(CONFIG) else 0o600)
    return f


def first_config():
    """The config, or what's wrong with it. On the very first start a starter config.toml is written."""
    if not os.path.exists(CONFIG):
        shutil.copy(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.example.toml"), CONFIG)
        os.chmod(CONFIG, 0o600)
        log(f"First start: wrote a starter {CONFIG}.")
    with contextlib.suppress(OSError):  # it holds keys: close it to other accounts (Watchlink used to leave it open)
        os.chmod(CONFIG, os.stat(CONFIG).st_mode & 0o770)
    try:
        return load_config(CONFIG)
    except SystemExit as e:
        return str(e)
    except ValueError as e:  # TOML syntax
        return f"{CONFIG} isn't valid TOML: {e}"


def connect(service):
    """Signs in to a tracker and puts it in config.toml, in place of an earlier sign-in to the same one."""
    if service not in sources.NEEDS:
        raise SystemExit("connect: " + ", ".join(sources.NEEDS))
    sys.modules.setdefault("bot", sys.modules[__name__])
    import link
    import wizard
    drop_root()  # so config.toml stays the bot's own
    first_config()
    names = [p["name"] for p in link.profiles()]
    if not names:
        raise SystemExit(f"Add a [[profiles]] with a name to {CONFIG} first.")
    who = names[0] if len(names) == 1 else input(f"Whose is it? ({', '.join(names)}): ").strip()
    if who not in names:
        raise SystemExit(f"There's no profile called {who!r} in {CONFIG}.")
    import getpass
    given = {f["key"]: (getpass.getpass if f["key"] in ("password", "token", "api_key", "read_token") else input)(
        f"{f['label']}{' (' + f['hint'] + ')' if f['hint'] else ''}{'' if f['required'] else ', or just Enter'}: ") for f in sources.form(service)}

    def pick(question, options, url=None):
        if url:
            print(f"Open {url}")
        if len(options) == 1:
            input(f"{question}, then press Enter.")
            return next(iter(options))
        got = input(f"{question} " + ", ".join(f"{k} = {v}" for k, v in options.items()) + ": ").strip()
        if got not in options:
            raise ValueError("That isn't one of them.")
        return got
    try:
        source = sources.connect(service, given, lambda url, code: print(f"Open {url} and enter or check this code: {code}"), pick, time.sleep)
    except ValueError as e:
        raise SystemExit(str(e)) from None
    link.write(wizard.with_source(link.raw_config()[0], source, names.index(who)))
    print(f"Saved in {CONFIG}. Restart Watchlink to start syncing it.")


def main(argv):
    if argv[:1] == ["connect"]:
        return connect(argv[1] if len(argv) > 1 else "")
    drop_root()
    cfg = first_config()
    if isinstance(cfg, str) and "--once" in argv:
        raise SystemExit(cfg)
    state = load_state()
    load_events()
    load_library()
    load_retry()
    load_links()
    load_matched()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # an update stops the container: leave through run_pass's finally, which saves
    if "--once" in argv:
        return run_pass(cfg, state, "--dry-run" in argv or bool(cfg.get("dry_run")))
    sys.modules.setdefault("bot", sys.modules[__name__])  # ui.py's `import bot` must be this module, not a second copy
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import ui  # the web UI, on its own thread

    CURRENT["cfg"] = cfg if isinstance(cfg, dict) else {"watchlink_url": "", "profiles": [], "setup": cfg,
                                                         "ui_port": int(os.environ.get("WATCHLINK_UI_PORT") or 8091)}
    ui.start(CURRENT["cfg"])
    seen = None
    while CURRENT["cfg"].get("setup"):  # not usable yet: wait for it to be fixed, in the web UI or in the file
        if seen != CURRENT["cfg"]["setup"]:
            seen = CURRENT["cfg"]["setup"]
            log(f"{seen}\nWaiting to be set up: open the web UI and follow the steps, "
                "or edit the file. Syncing starts as soon as it's valid.")
        WAKE.wait(10)
        WAKE.clear()
        if CURRENT["cfg"].get("setup"):
            found = first_config()
            CURRENT["cfg"] = found if isinstance(found, dict) else {**CURRENT["cfg"], "setup": found}
    cfg = CURRENT["cfg"]
    log(f"MetaDB Watchlink: {len(cfg['profiles'])} profile(s), sending to {cfg['watchlink_url'] or cfg.get('metadb_url') or 'https://metadb.net'}" + (" (dry run)" if cfg.get("dry_run") else ""))
    while True:
        cfg = CURRENT["cfg"]
        preview, PENDING["preview"] = PENDING["preview"], False
        try:
            run_pass(cfg, state, preview or "--dry-run" in argv or bool(cfg.get("dry_run")))
        except Exception:  # stopping here would have Docker start it again, over and over
            log(f"This sync stopped on an error. The next one tries again.\n{traceback.format_exc()}")
        interval = max(1, int(cfg.get("interval_minutes", 5)))
        with LOCK:
            STATUS["next_sync"] = iso(datetime.fromtimestamp(time.time() + interval * 60, timezone.utc))
        WAKE.wait(interval * 60)
        WAKE.clear()


if __name__ == "__main__":
    main(sys.argv[1:])
