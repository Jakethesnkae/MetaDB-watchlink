"""MetaDB Watchlink: copies what you watch on Plex, Emby, Jellyfin and Silo to your MetaDB account.

Reads each media server's watch history and sends each play to a Watchlink server, which logs it on MetaDB. Only
what the media server has out of the box is used, nothing to install on it: the title's TMDB, TheTVDB or IMDb id
from its built-in metadata, else the title and year; and each episode's air date, which finds the TMDB episode
whatever the server's numbering. The first run imports your history (all of it, from a
date, or none); after that it checks for new plays every few minutes. Settings: config.toml (see
config.example.toml). `--once` runs one pass and exits; `--dry-run` shows what would be sent and sends nothing.
"""

import json
import os
import re
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

CONFIG = os.environ.get("WATCHLINK_CONFIG", "/config/config.toml")
STATE = os.environ.get("WATCHLINK_STATE", os.path.join(os.path.dirname(CONFIG), "state.json"))
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
PAGE = 200
SOURCES = ("plex", "emby", "jellyfin", "silo")
# How a server numbers episodes, as the Watchlink server takes it. Plex's episode-order setting (old and new names):
PLEX_ORDERS = {"aired": "tvdb-default", "tvdbAiring": "tvdb-default", "dvd": "tvdb-dvd", "tvdbDvd": "tvdb-dvd",
               "absolute": "tvdb-absolute", "tvdbAbsolute": "tvdb-absolute", "tmdbAiring": "tmdb"}
# The config's `numbering` for Emby, Jellyfin and Silo, which number by file name:
NUMBERINGS = {"tvdb": "tvdb-default", "tvdb-dvd": "tvdb-dvd", "tvdb-absolute": "tvdb-absolute", "tmdb": "tmdb"}


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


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
    """ISO 8601 as Emby and Jellyfin write it (7 decimals on the seconds; Python takes 6)."""
    t = datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", s).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def iso(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def metadb_ref(ids):
    """The id to look a title up by on MetaDB: TMDB's first, then IMDb, TheTVDB. "search" (by name and year) if none."""
    i = {k.lower(): str(v).strip() for k, v in ids.items() if v}
    for key, pattern, prefix in (("tmdb", r"\d{1,9}", ""), ("imdb", r"tt\d{1,10}", "imdb-"), ("tvdb", r"\d{1,9}", "tvdb-")):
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

    plays, start = [], 0
    while True:
        rows = get_json(f"{url}/status/sessions/history/all", headers,
                        {**params, "X-Plex-Container-Start": start, "X-Plex-Container-Size": PAGE}).get("MediaContainer", {}).get("Metadata") or []
        for r in rows:
            at = datetime.fromtimestamp(int(r.get("viewedAt") or 0), timezone.utc)
            if at <= since:
                return plays[::-1]
            if r.get("type") == "movie":
                movie = item(r.get("ratingKey"))
                plays.append({"media": "movie", "ids": plex_ids(movie), "name": r.get("title"), "year": movie.get("year") or r.get("year"),
                              "at": at, "label": r.get("title")})
            elif r.get("type") == "episode" and r.get("index") is not None and r.get("parentIndex") is not None:
                show = str(r.get("grandparentRatingKey") or r.get("grandparentKey", "")).rsplit("/", 1)[-1]
                aired = r.get("originallyAvailableAt") or item(r.get("ratingKey")).get("originallyAvailableAt")
                plays.append({"media": "tv", "ids": plex_ids(item(show)), "name": r.get("grandparentTitle"), "year": item(show).get("year"),
                              "numbering": numbering(show),
                              "season": r["parentIndex"], "episode": r["index"], "aired": aired, "episode_title": r.get("title"), "at": at,
                              "label": f"{r.get('grandparentTitle')} S{r['parentIndex']:02}E{r['index']:02}"})
        if len(rows) < PAGE:
            return plays[::-1]
        start += PAGE


# ---------- Emby, Jellyfin and Silo (Jellyfin started as Emby; Silo speaks Jellyfin's API) ----------


def jellyfin_plays(src, since, undated):
    url, key = src["url"].rstrip("/"), src["api_key"]
    headers = {"X-Emby-Token": key, "Authorization": f'MediaBrowser Token="{key}"'}
    users = get_json(f"{url}/Users", headers)
    wanted = str(src.get("user", "")).casefold()
    match = [u for u in users if u.get("Name", "").casefold() == wanted] or (users if not wanted and len(users) == 1 else [])
    if not match:
        raise ValueError(f"no user {src.get('user')!r} on {url}; its users: {', '.join(u.get('Name', '?') for u in users)}")
    uid = match[0]["Id"]
    series = {}

    def series_ids(sid):
        if sid not in series:
            series[sid] = get_json(f"{url}/Users/{uid}/Items/{sid}", headers)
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
                to.append({"media": "tv", "ids": show.get("ProviderIds") or {}, "name": show.get("Name") or it.get("SeriesName"),
                           "year": show.get("ProductionYear"), "season": s, "episode": e, "span": span, "numbering": NUMBERINGS.get(src.get("numbering")),
                           "aired": (it.get("PremiereDate") or "")[:10] or None, "episode_title": it.get("Name"), "at": at,
                           "label": f"{it.get('SeriesName')} S{s:02}E{e:02}" + (f"-E{e + span:02}" if span else "")})
        if len(items) < PAGE:
            return plays[::-1] + dateless
        start += PAGE


FETCH = {"plex": plex_plays, "emby": jellyfin_plays, "jellyfin": jellyfin_plays, "silo": jellyfin_plays}


# ---------- Sending ----------


def send(watchlink, key, play, dry_run):
    ref = metadb_ref(play["ids"])
    if ref == "search" and not play.get("name"):
        log(f"  skipped {play['label']}: the media server has neither an id nor a title for it")
        return
    body = {"season": play["season"], "episode": play["episode"], "span": play.get("span") or 0} if play["media"] == "tv" else {}
    if play.get("numbering"):
        body["numbering"] = play["numbering"]
    if play.get("name"):
        body["name"] = play["name"]
    year = str(play.get("year") or "")
    if year.isdigit() and 1870 <= int(year) <= 2100:
        body["year"] = int(year)
    if play["at"]:
        body["watched_at"] = iso(play["at"])
    if play.get("aired"):  # lets the server find the TMDB episode whatever the numbering (see server.match_aired)
        body.update(aired=play["aired"][:10], episode_title=play.get("episode_title") or "")
    if dry_run:
        log(f"  [dry run] would log {play['label']} ({play['media']}/{ref if ref != 'search' else 'by title: ' + play['name']}, {body.get('watched_at', 'no date')})")
        return
    for _ in range(30):
        req = urllib.request.Request(f"{watchlink}/api/watched/{play['media']}/{ref}", data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                answer = json.load(res)
                log(f"  logged {play['label']} -> {answer.get('id')}" if answer.get("progress") is not None else f"  {play['label']}: not counted, {answer.get('note')}")
                return
        except urllib.error.HTTPError as e:
            try:
                msg = json.load(e).get("error", {}).get("message", "")
            except ValueError:
                msg = ""
            if e.code == 429:
                wait = e.headers.get("Retry-After", "")
                time.sleep(int(wait) if wait.isdigit() else 10)
                continue
            if e.code in (401, 403):
                raise Refused(msg or f"MetaDB answered {e.code}")
            if e.code in (400, 404, 422):
                log(f"  skipped {play['label']}: {msg or e.code}")
                return
            raise Unreachable(f"the Watchlink server answered {e.code} {msg}")
        except OSError as e:
            raise Unreachable(str(e))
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
    if not str(cfg.get("watchlink_url", "")).startswith(("http://", "https://")):
        problems.append("watchlink_url: the Watchlink server's address, e.g. https://watchlink.metadb.net")
    for p in cfg.get("profiles") or problems.append("add at least one [[profiles]]") or []:
        name = p.get("name") or "?"
        if not p.get("name"):
            problems.append("each profile needs a name")
        if not str(p.get("metadb_api_key", "")).startswith("mdb_"):
            problems.append(f"{name}: metadb_api_key (MetaDB → Settings → API keys; starts with mdb_)")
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
            elif not str(s.get("url", "")).startswith(("http://", "https://")):
                problems.append(f"{name}/{t}: url, e.g. http://192.168.1.10:32400")
            elif t == "plex" and not s.get("token"):
                problems.append(f"{name}/plex: token (your X-Plex-Token)")
            elif t != "plex" and not s.get("api_key"):
                problems.append(f"{name}/{t}: api_key (Dashboard → API Keys)")
            elif s.get("numbering") is not None and (t == "plex" or s["numbering"] not in NUMBERINGS):
                problems.append(f"{name}/{t}: numbering is " + ("set in Plex itself (the show's or library's episode order)" if t == "plex" else ", ".join(NUMBERINGS)))
    if problems:
        raise SystemExit(f"{path} needs fixing:\n  " + "\n  ".join(problems))
    cfg["watchlink_url"] = cfg["watchlink_url"].rstrip("/")
    return cfg


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_state(state):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE)  # never a half-written file


def sync_profile(cfg, prof, state, dry_run):
    for src in prof["sources"]:
        sid = f"{prof['name']}:{src['type']}:{src['url'].rstrip('/')}"
        st = state.get(sid)
        if st is None:  # first time: where the import starts
            imp = str(prof.get("import", "all"))
            start = EPOCH if imp == "all" else datetime.now(timezone.utc) if imp == "none" else datetime.fromisoformat(imp).replace(tzinfo=timezone.utc)
            st = {"cursor": iso(start), "undated": imp == "all"}
        try:
            plays = FETCH[src["type"]](src, parse_time(st["cursor"]), st["undated"])
        except (OSError, ValueError, KeyError) as e:
            log(f"{sid}: can't read the history: {e}")
            continue
        if plays:
            log(f"{sid}: {len(plays)} new play(s)")
        try:
            for play in plays:
                send(cfg["watchlink_url"], prof["metadb_api_key"], play, dry_run)
                if play["at"]:
                    st["cursor"] = max(st["cursor"], iso(play["at"]))
                if not dry_run:
                    state[sid] = st
                    save_state(state)
        except Refused as e:
            log(f"{prof['name']}: MetaDB refused the API key ({e}). Check metadb_api_key.")
            return
        except Unreachable as e:
            log(f"{sid}: stopped, will retry next time: {e}")
            continue
        st["undated"] = False
        if not dry_run:
            state[sid] = st
            save_state(state)


def main(argv):
    cfg = load_config(CONFIG)
    dry_run = "--dry-run" in argv or bool(cfg.get("dry_run"))
    interval = max(1, int(cfg.get("interval_minutes", 5)))
    state = load_state()
    log(f"MetaDB Watchlink: {len(cfg['profiles'])} profile(s), sending to {cfg['watchlink_url']}" + (" (dry run)" if dry_run else ""))
    while True:
        for prof in cfg["profiles"]:
            sync_profile(cfg, prof, state, dry_run)
        if "--once" in argv:
            return
        time.sleep(interval * 60)


if __name__ == "__main__":
    main(sys.argv[1:])
