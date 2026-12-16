"""MetaDB Watchlink server: saves plays sent by Watchlink bots into a MetaDB account.

Runs on the MetaDB server, next to MetaDB's containers, and changes nothing in MetaDB's code. It checks the
MetaDB API key the bot sends against MetaDB's own `apikey` table, reads the title through MetaDB's public API,
and logs the play in MetaDB's watch tracking tables (`library_entry`, `watch_event`) the way the site's
"episodes watched" does.

    POST /api/watched/{movie|tv}/{id}   Authorization: Bearer <MetaDB API key>
         {"season": 2, "episode": 5, "watched_at": "2026-12-10T21:30:00Z",   (all optional for a movie)
          "numbering": ["anidb:123:R", "tvdb_show:81189:s2"]}                 (how the server numbered it; see below)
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
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg

DATABASE_URL = os.environ.get("DATABASE_URL", "")
METADB_API_URL = os.environ.get("METADB_API_URL", "http://api:8080").rstrip("/")
PORT = int(os.environ.get("PORT", "8090"))

MAX_STEP = 2000  # episodes logged by one play, as on the site
PATH_RE = re.compile(r"^/api/watched/(movie|tv)/([^/?]+)$")
ID_RE = re.compile(r"^([mt]\d{1,15}|\d{1,9}|(tvdb|anidb)-\d{1,9}|imdb-tt\d{1,10})$")  # the ids MetaDB's API takes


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


def title(media, ref, key):
    with _titles_lock:
        hit = _titles.get((media, ref))
    if hit and hit[0] > time.time():
        return hit[1]
    req = urllib.request.Request(f"{METADB_API_URL}/api/v1/{media}/{ref}", headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            d = json.load(res)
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
    keep = {k: d.get(k) for k in ("id", "tmdb_id", "title", "name", "poster_path", "release_date", "first_air_date",
                                  "runtime", "number_of_episodes", "episode_run_time", "last_episode_to_air", "seasons")}
    with _titles_lock:
        if len(_titles) > 20000:  # a rough cap; the entries are small
            _titles.clear()
        _titles[(media, ref)] = (time.time() + TITLE_TTL, keep)
    return keep


def episode_number(show, season, episode):
    """Season s, episode e as the show's nth episode (1 = first), the count the site's "episodes watched" uses.
    Specials (season 0) aren't counted: 0."""
    if season < 1 or episode < 1:
        return 0
    return episode + sum(s.get("episode_count") or 0 for s in show.get("seasons") or [] if 1 <= (s.get("season_number") or 0) < season)


def facts(media, d, season, episode):
    """(nth episode, episodes in total or 0 if unknown, minutes per episode) for a play."""
    if media == "movie":
        return 1, 1, d.get("runtime") or 0
    n = episode_number(d, season, episode)
    total = d.get("number_of_episodes") or 0
    runs = d.get("episode_run_time") or []
    minutes = (runs[0] if runs else 0) or (d.get("last_episode_to_air") or {}).get("runtime") or 0
    return (min(n, total) if total else n), total, minutes


# ---------- Anime numbering, through AniBridge's mappings ----------
# Media servers number anime the way AniDB or TheTVDB does (AniDB lists each season as its own entry), but MetaDB
# counts episodes by TMDB's seasons. AniBridge's open mappings (MIT, github.com/anibridge/anibridge-mappings) say
# which TMDB season and episode each one is: "anidb:123:R" {"tmdb_show:1399:s2": {"1-12": "1-12"}}.

MAPPINGS_URL = os.environ.get("MAPPINGS_URL", "https://github.com/anibridge/anibridge-mappings/releases/download/v3/mappings.min.json")
NUMBERING_RE = re.compile(r"^(anidb|tvdb_show|tmdb_show):\d{1,9}:(R|S|s\d{1,4})$")
_mappings = {}


class _Targets(dict):
    pass


def _keep(pairs):
    """json.load hook that keeps only what's needed while parsing (the whole file is hundreds of MB as objects):
    sources numbered by AniDB, TheTVDB or TMDB, and their TMDB targets."""
    if any(isinstance(v, _Targets) for _, v in pairs):  # the top level: {source: targets}
        return {k: v for k, v in pairs if isinstance(v, _Targets) and v and k.split(":")[0] in ("anidb", "tvdb_show", "tmdb_show")}
    if pairs and all(isinstance(v, dict) and ":" in k for k, v in pairs):  # targets: {target: {range: range}}
        return _Targets((k, v) for k, v in pairs if k.startswith(("tmdb_show:", "tmdb_movie:")))
    return dict(pairs)


def load_mappings(data):  # shortcut: a pure-Python parse holds up requests for a while once a day; parse in a subprocess if that shows
    global _mappings
    _mappings = json.loads(data, object_pairs_hook=_keep)


def refresh_mappings():
    """Fetches the mappings now and once a day (AniBridge updates them daily). Until the first fetch, and if one
    fails, plays use the numbering they came with."""
    while MAPPINGS_URL:
        try:
            with urllib.request.urlopen(MAPPINGS_URL, timeout=300) as res:
                load_mappings(res.read())
            print(f"anime mappings: {len(_mappings)} entries", flush=True)
        except (OSError, ValueError) as e:
            print(f"anime mappings: can't fetch them ({e}); trying again in a day", flush=True)
        time.sleep(24 * 3600)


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


# ---------- Saving ----------


def mark_watched(conn, user_id, media, d, season, episode, at):
    """Logs a play. Progress only moves forward, so a rewatch or a play sent twice changes nothing; reaching the
    last episode completes the show. New log rows get `at`, so imported history lands on the day it was watched.
    Returns the progress after the play."""
    if not re.fullmatch(r"[mt]\d+", str(d.get("id") or "")):
        raise Fail(502, "metadb_unavailable", "MetaDB's API returned no id for that title.")
    entity = int(d["id"][1:])
    if media == "tv" and not d.get("tmdb_id"):
        raise Fail(422, "no_episode_list", "This show has no TMDB record, so its episodes can't be counted.")
    n, total, minutes = facts(media, d, season, episode)
    if n == 0:
        return None  # a special: not part of the count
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
            numbering = body.get("numbering") or []
            if not isinstance(numbering, list) or len(numbering) > 5 or not all(isinstance(n, str) and NUMBERING_RE.match(n) for n in numbering):
                raise Fail(400, "invalid_request", "numbering: up to 5 of anidb:<id>:R|S, tvdb_show:<id>:s<season>, tmdb_show:<id>:s<season>")
            with psycopg.connect(DATABASE_URL, connect_timeout=5) as conn:  # shortcut: a connection per play; add a pool if one server takes many bots
                user_id = user_for(conn, auth[1])
                conn.commit()
                hit = map_numbering(media, numbering, episode)
                if hit and hit[0] == "skip":
                    return self.answer(200, {"id": None, "progress": None, "note": "it has no TMDB counterpart, so MetaDB doesn't count it"})
                if hit:
                    ref, season, episode = str(hit[0]), hit[1], hit[2]
                d = title(media, ref, auth[1])
                progress = mark_watched(conn, user_id, media, d, season, episode, at)
            self.answer(200, {"id": d["id"], "progress": progress} if progress is not None else
                        {"id": d["id"], "progress": None, "note": "specials aren't counted on MetaDB"})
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
