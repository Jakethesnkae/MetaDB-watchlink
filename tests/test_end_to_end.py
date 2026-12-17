"""The bot against fake Plex and Jellyfin servers, through the Watchlink server (the Go program in server/), into a real
Postgres with MetaDB's tables, with a fake MetaDB API and fake mapping files. Needs TEST_DATABASE_URL (an empty
database), and Go or WATCHLINK_SERVER_BIN (a built server); skipped without them."""

import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from datetime import date, timedelta
import sys
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot  # noqa: E402

DB = os.environ.get("TEST_DATABASE_URL")
SERVER_DIR = Path(__file__).resolve().parent.parent / "server"


def key_hash(key):  # how MetaDB stores API keys
    return base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()).rstrip(b"=").decode()


def server_binary():
    """The Go server: WATCHLINK_SERVER_BIN, else built from server/ now. None if neither is possible."""
    if os.environ.get("WATCHLINK_SERVER_BIN"):
        return os.environ["WATCHLINK_SERVER_BIN"]
    if not shutil.which("go"):
        return None
    out = os.path.join(tempfile.mkdtemp(), "watchlink-server")
    subprocess.run(["go", "build", "-o", out, "."], cwd=SERVER_DIR, check=True)
    return out


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
KEY = "mdb_" + "a" * 64

# The parts of MetaDB's schema the server touches (web/db/auth.sql and migrations 0002, 0013), as MetaDB creates them.
SCHEMA = """
CREATE TABLE IF NOT EXISTS "user" (id text PRIMARY KEY, name text NOT NULL, email text NOT NULL UNIQUE, "emailVerified" boolean NOT NULL,
  username text UNIQUE, banned boolean, "banExpires" timestamptz);
CREATE TABLE IF NOT EXISTS apikey (id text PRIMARY KEY, "configId" text NOT NULL, "referenceId" text NOT NULL, key text NOT NULL,
  enabled boolean, "lastRequest" timestamptz, "expiresAt" timestamptz, "createdAt" timestamptz NOT NULL, "updatedAt" timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS entity (id bigserial PRIMARY KEY, kind text NOT NULL, tmdb_id integer, name text, image_path text,
  release_date text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE (kind, tmdb_id));
CREATE TABLE IF NOT EXISTS watchlist (user_id text NOT NULL, entity_id bigint NOT NULL, added_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, entity_id));
CREATE TABLE IF NOT EXISTS library_entry (user_id text NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,
  entity_id bigint NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  status text NOT NULL CHECK (status IN ('watching', 'completed', 'on_hold', 'dropped')),
  progress int NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100000), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, entity_id));
CREATE TABLE IF NOT EXISTS watch_event (id bigserial PRIMARY KEY, user_id text NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,
  entity_id bigint NOT NULL REFERENCES entity(id) ON DELETE CASCADE, episode int, minutes int NOT NULL DEFAULT 0,
  watched_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS rating (user_id text NOT NULL REFERENCES "user"(id) ON DELETE CASCADE, entity_id bigint NOT NULL REFERENCES entity(id),
  score numeric(3, 1) NOT NULL CHECK (score BETWEEN 0.5 AND 10 AND score * 2 = floor(score * 2)), rated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, entity_id));
"""

SHOW = {"tmdb_id": 1399, "name": "Game of Thrones", "poster_path": "/got.jpg", "first_air_date": "2011-04-17", "number_of_episodes": 20,
        "episode_run_time": [57], "seasons": [{"season_number": 0, "episode_count": 3}, {"season_number": 1, "episode_count": 10},
                                              {"season_number": 2, "episode_count": 10}]}
SEASONS = {  # TMDB's air dates: weekly from the premiere
    0: [{"episode_number": 1, "air_date": "2012-03-30", "name": "Making of"}],
    1: [{"episode_number": i, "air_date": str(date(2011, 4, 17) + timedelta(weeks=i - 1)), "name": ""} for i in range(1, 11)],
    2: [{"episode_number": i, "air_date": str(date(2012, 4, 1) + timedelta(weeks=i - 1)), "name": ""} for i in range(1, 11)],
}
MOVIE = {"tmdb_id": 550, "title": "Fight Club", "poster_path": "/fc.jpg", "release_date": "1999-10-15", "runtime": 139}

AOT = {"tmdb_id": 1429, "name": "Attack on Titan", "first_air_date": "2013-04-07", "number_of_episodes": 37, "episode_run_time": [24],
       "genres": [{"id": 16, "name": "Animation"}], "original_language": "ja", "seasons": [{"season_number": 1, "episode_count": 25},
                                                                                       {"season_number": 2, "episode_count": 12}]}
MAPPINGS = {  # AniBridge's, for the anime fallback
    "anidb:9541:R": {"tmdb_show:1429:s2": {"1-12": "1-12"}},  # AniDB lists season 2 as its own entry
    "anidb:9541:S": {"tmdb_show:1429:s0": {"1": None}},
    "tvdb_show:121361:s4": {"tmdb_show:1399:s1": {"1": "1"}},  # Game of Thrones isn't anime: never used
}
REMAKE = {"tmdb_id": 999, "name": "Game of Thrones", "first_air_date": "2026-03-01", "number_of_episodes": 8, "episode_run_time": [60],
          "seasons": [{"season_number": 1, "episode_count": 8}]}

def ep(show_key, show, s, e, viewed, **kw):
    return {"type": "episode", "grandparentKey": f"/library/metadata/{show_key}", "grandparentTitle": show, "parentIndex": s, "index": e,
            "viewedAt": viewed, **kw}

PLEX_HISTORY = [  # newest first, as asked for. Show 10 has ids; 20, 30 and 40 have none (a third-party agent, a local one).
    ep(10, "Game of Thrones", 4, 1, 1735849800),                                   # not in TheTVDB's order or TMDB, no date -> not counted
    ep(10, "Game of Thrones", 3, 1, 1735849700),                                   # TheTVDB's S03E01 (library set to TheTVDB) -> TMDB S02E06
    ep(40, "Game of Thrones", 1, 1, 1735849600, originallyAvailableAt="1999-01-01"),  # no show aired that day -> skipped
    ep(30, "Game of Thrones", 1, 4, 1735849500, originallyAvailableAt="2012-04-22"),  # no year: the air date picks the 2011 show -> S02E04
    ep(20, "Game of Thrones (2011)", 0, 1, 1735849000, originallyAvailableAt="2012-03-30"),  # TMDB's special that day -> not counted
    ep(20, "Game of Thrones (2011)", 1, 3, 1735848500, ratingKey="203", title="What Is Dead May Never Die"),  # date from the episode -> S02E03
    ep(10, "Game of Thrones", 2, 2, 1735848000),
    ep(10, "Game of Thrones", 0, 1, 1735840000),                                   # a special -> not counted
    {"type": "movie", "ratingKey": "99", "title": "Deleted Movie", "viewedAt": 1735800000},  # gone from Plex, no match on MetaDB -> skipped
    ep(10, "Game of Thrones", 1, 1, 1735700000),
]
def aot(e, played, s=1):  # Jellyfin's AniDB plugin: the series has an AniDB id only, and no air dates here
    return {"Type": "Episode", "Name": f"AoT {s}x{e}", "SeriesId": "s2", "SeriesName": "Attack on Titan", "ParentIndexNumber": s, "IndexNumber": e,
            "UserData": {"LastPlayedDate": f"2025-01-03T{played}:00.0000000Z"}}


ANIMEAPI = [{"kitsu": 7442, "anidb": 9541, "themoviedb": 1429, "themoviedb_type": "tv"}]  # animeApi's record for it


JELLYFIN_ITEMS = [  # newest played first
    {**aot(5, "11:48"), "SeriesId": "s3", "SeriesName": "Shingeki no Kyojin"},  # known by its Kitsu id only -> animeApi -> AniBridge: S02E05
    aot(20, "11:47"),        # outside AniBridge's mapping, no air date -> not counted
    aot(1, "11:46", s=0),    # AniBridge: no TMDB counterpart -> not counted
    aot(3, "11:45"),         # AniDB's entry 9541 episode 3 -> TMDB S02E03 (AniBridge)
    {"Type": "Movie", "Name": "Fight Club", "ProviderIds": {}, "UserData": {"LastPlayedDate": "2025-01-03T12:30:00.0000000Z"}},  # two Fight Clubs, no year -> skipped
    {"Type": "Movie", "Name": "Fight Club", "ProductionYear": 1999, "ProviderIds": {"AniDB": "1"}, "UserData": {"LastPlayedDate": "2025-01-03T12:00:00.0000000Z"}},
    {"Type": "Episode", "Name": "TheTVDB S03E04, no date", "SeriesId": "s1", "SeriesName": "Game of Thrones", "ParentIndexNumber": 3, "IndexNumber": 4,
     "UserData": {"LastPlayedDate": "2025-01-03T11:30:00.0000000Z"}},                         # numbering = "tvdb" -> TMDB S02E09
    {"Type": "Episode", "Name": "A Man Without Honor", "SeriesId": "s1", "SeriesName": "Game of Thrones", "ParentIndexNumber": 2, "IndexNumber": 7,
     "IndexNumberEnd": 8, "PremiereDate": "2012-05-13T00:00:00.0000000Z", "UserData": {"LastPlayedDate": "2025-01-03T11:00:00.0000000Z"}},
     # two episodes in one file; not in TheTVDB's season 2 (5 episodes there), so the air date decides -> TMDB S02E07-E08
    {"Type": "Movie", "Name": "Fight Club", "ProviderIds": {"Imdb": "tt0137523"}, "UserData": {"LastPlayedDate": "2025-01-03T10:00:00.0000000Z"}},
    {"Type": "Movie", "Name": "Marked by hand", "ProviderIds": {"Tmdb": "550"}, "UserData": {}},
]


class Fakes(BaseHTTPRequestHandler):
    """MetaDB's API, Plex and Jellyfin, by path."""

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path
        if p == "/mappings.json":
            return self.json(200, MAPPINGS)
        if p == "/animeapi.json":
            return self.json(200, ANIMEAPI)
        if p.startswith("/api/v1/"):  # MetaDB
            if self.headers.get("Authorization") != f"Bearer {KEY}":
                return self.json(401, {"error": {"code": "invalid_api_key", "message": "nope"}})
            got, remake, fc = {"id": "t87", **SHOW}, {"id": "t999", **REMAKE}, {"id": "m1042", **MOVIE}
            aot = {"id": "t300", **AOT}
            known = {"/api/v1/tv/1399": got, "/api/v1/tv/t87": got, "/api/v1/tv/tvdb-121361": got, "/api/v1/tv/t999": remake, "/api/v1/tv/anidb-9541": aot, "/api/v1/tv/1429": aot,
                     "/api/v1/movie/imdb-tt0137523": fc, "/api/v1/movie/11645": {"id": "m2000", "tmdb_id": 11645, "title": "Ran"},
                     "/api/v1/movie/11646": {"id": "m2001", "tmdb_id": 11646, "title": "Kagemusha"}, "/api/v1/movie/550": fc, "/api/v1/movie/m1042": fc,
                     **{f"/api/v1/tv/1399/season/{n}": {"episodes": eps} for n, eps in SEASONS.items()},
                     "/api/v1/tv/999/season/1": {"episodes": [{"episode_number": i, "air_date": str(date(2026, 3, 1) + timedelta(weeks=i - 1))} for i in range(1, 9)]}}
            tmdb = lambda s, e: {"season": s, "episode": e, "name": ""}  # noqa: E731
            known["/api/v1/tv/1399/orders/tvdb-default"] = {"order": {"key": "tvdb-default", "groups": [  # TheTVDB splits TMDB's season 2
                {"name": "Specials", "episodes": [tmdb(0, 1)]},
                {"name": "Season 1", "episodes": [tmdb(1, e) for e in range(1, 11)]},
                {"name": "Season 2", "episodes": [tmdb(2, e) for e in range(1, 6)]},
                {"name": "Season 3", "episodes": [tmdb(2, e) for e in range(6, 11)]}]}}
            searches = {("tv", "Game of Thrones"): [remake, got], ("movie", "Fight Club"): [fc, {"id": "m77", "tmdb_id": 77, "title": "Fight Club", "release_date": "2023-05-01"}]}
            if p.startswith("/api/v1/search/"):
                return self.json(200, {"results": searches.get((p.rsplit("/", 1)[1], q.get("q")), [])})
            return self.json(200, known[p]) if p in known else self.json(404, {"error": {"code": "not_found", "message": "No title with that id."}})
        if p == "/status/sessions/history/all":
            assert self.headers.get("X-Plex-Token") == "plextoken" and q["accountID"] == "1"
            start, size = int(q["X-Plex-Container-Start"]), int(q["X-Plex-Container-Size"])
            return self.json(200, {"MediaContainer": {"Metadata": PLEX_HISTORY[start:start + size]}})
        if p == "/library/metadata/10":
            return self.json(200, {"MediaContainer": {"Metadata": [{"librarySectionID": 1, "Guid": [{"id": "tvdb://121361"}, {"id": "tmdb://1399"}]}]}})
        if p == "/library/sections/1/prefs":  # the library is set to TheTVDB's aired order
            return self.json(200, {"MediaContainer": {"Setting": [{"id": "showOrdering", "value": "aired"}]}})
        if p == "/library/metadata/20":  # a third-party agent (HAMA): its ids aren't read; the title carries the year
            return self.json(200, {"MediaContainer": {"Metadata": [{"year": 2011, "guid": "com.plexapp.agents.hama://anidb-5?lang=en"}]}})
        if p in ("/library/metadata/30", "/library/metadata/40"):  # Plex's local agent: no ids, no year
            return self.json(200, {"MediaContainer": {"Metadata": [{"guid": "local://30"}]}})
        if p == "/library/metadata/203":  # an episode: its air date, when the history row doesn't carry it
            return self.json(200, {"MediaContainer": {"Metadata": [{"originallyAvailableAt": "2012-04-15"}]}})
        if p.startswith("/library/metadata/"):
            return self.json(404, {})
        if p == "/Users":
            assert self.headers.get("X-Emby-Token") == "jfkey"
            return self.json(200, [{"Name": "Someone", "Id": "u0"}, {"Name": "Jake", "Id": "u1"}])
        if p == "/Users/u1/Items/s1":  # a series Jellyfin couldn't match: a name and a year only
            return self.json(200, {"Name": "Game of Thrones", "ProductionYear": 2011, "ProviderIds": {}})
        if p == "/Users/u1/Items/s2":
            return self.json(200, {"Name": "Attack on Titan Season 2", "ProviderIds": {"AniDB": "9541"}})
        if p == "/Users/u1/Items/s3":  # Jellyfin's Kitsu plugin
            return self.json(200, {"Name": "Shingeki no Kyojin", "ProviderIds": {"Kitsu": "7442"}})
        if p == "/Users/u1/Items":
            start, size = int(q["StartIndex"]), int(q["Limit"])
            return self.json(200, {"Items": JELLYFIN_ITEMS[start:start + size]})
        self.json(404, {})

    def json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def serve(handler):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{httpd.server_address[1]}", httpd


@unittest.skipUnless(DB, "set TEST_DATABASE_URL to an empty Postgres database")
class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg

        cls.psycopg = psycopg
        with psycopg.connect(DB) as c:
            c.execute(SCHEMA)
            c.execute("""INSERT INTO "user" (id, name, email, "emailVerified", username) VALUES ('u-jake', 'Jake', 'jake@example.com', true, 'jake')
                         ON CONFLICT DO NOTHING""")
            c.execute("""INSERT INTO apikey (id, "configId", "referenceId", key, enabled, "createdAt", "updatedAt")
                         VALUES ('k1', 'default', 'u-jake', %s, true, now(), now()) ON CONFLICT DO NOTHING""", (key_hash(KEY),))
            c.execute("INSERT INTO entity (id, kind, tmdb_id) VALUES (87, 'tv', 1399), (300, 'tv', 1429), (1042, 'movie', 550), (2000, 'movie', 11645), "
                      "(2001, 'movie', 11646) ON CONFLICT DO NOTHING")
            c.execute("INSERT INTO watchlist (user_id, entity_id) VALUES ('u-jake', 87) ON CONFLICT DO NOTHING")
        cls.fakes, cls.fakes_httpd = serve(Fakes)
        binary = server_binary()
        if not binary:
            raise unittest.SkipTest("needs Go, or WATCHLINK_SERVER_BIN")
        port = free_port()
        cls.server = subprocess.Popen([binary], env={**os.environ, "DATABASE_URL": DB, "METADB_API_URL": cls.fakes, "PORT": str(port),
                                                      "MAPPINGS_URL": f"{cls.fakes}/mappings.json", "ANIMEAPI_URL": f"{cls.fakes}/animeapi.json"},
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        cls.watchlink = f"http://127.0.0.1:{port}"
        for _ in range(100):  # up, with both mapping files loaded
            try:
                with urllib.request.urlopen(f"{cls.watchlink}/health", timeout=2) as res:
                    health = json.load(res)
                if health["anibridge_mappings"] and health["animeapi"]:
                    break
            except OSError:
                pass
            time.sleep(0.1)
        else:
            cls.server.kill()
            raise RuntimeError("the Watchlink server didn't start: " + cls.server.communicate()[0])
        cls.tmp = tempfile.mkdtemp()
        bot.STATE = os.path.join(cls.tmp, "state.json")

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(timeout=10)
        cls.fakes_httpd.shutdown()
        cls.fakes_httpd.server_close()

    def cfg(self, key=KEY):
        return {"watchlink_url": self.watchlink, "profiles": [{"name": "jake", "metadb_api_key": key, "import": "all", "sources": [
            {"type": "plex", "url": self.fakes, "token": "plextoken"},
            {"type": "jellyfin", "url": self.fakes, "api_key": "jfkey", "user": "jake", "numbering": "tvdb"}]}]}

    def rows(self, sql):
        with self.psycopg.connect(DB) as c:
            return c.execute(sql).fetchall()

    def test_sync(self):
        cfg, state, said = self.cfg(), {}, []
        with mock.patch.object(bot, "log", side_effect=said.append):
            bot.sync_profile(cfg, cfg["profiles"][0], state, dry_run=False)
        said = "\n".join(said)
        self.assertEqual(self.rows("SELECT entity_id, status, progress FROM library_entry ORDER BY entity_id"),
                         [(87, "watching", 19), (300, "watching", 30), (1042, "completed", 1)], "never the 2026 remake")
        for line in ("logged Game of Thrones S01E01 -> t87",
                     "skipped Deleted Movie: No movie on MetaDB matches 'Deleted Movie'",
                     "Game of Thrones S00E01: not counted, specials aren't counted",
                     "logged Game of Thrones (2011) S01E03 -> t87",            # found by title and year, then by air date: S02E03
                     "Game of Thrones (2011) S00E01: not counted, specials",   # aired with TMDB's special
                     "logged Game of Thrones S01E04 -> t87",                   # no year: the air date ruled the remake out -> S02E04
                     "skipped Game of Thrones S01E01: No show on MetaDB matches 'Game of Thrones' with an episode that aired then",
                     "logged Game of Thrones S03E01 -> t87",                   # TheTVDB's numbering -> TMDB S02E06
                     "Game of Thrones S04E01: not counted, TMDB doesn't list that episode",  # AniBridge has a mapping, but it isn't anime
                     "logged Attack on Titan S01E03 -> t300",                  # AniDB numbering, no date: AniBridge -> TMDB S02E03, the 28th
                     "Attack on Titan S00E01: not counted, AniBridge's mappings say it has no TMDB counterpart",
                     "Attack on Titan S01E20: not counted, it's numbered by AniDB",
                     "logged Shingeki no Kyojin S01E05 -> t300",               # Kitsu id -> animeApi -> TMDB 1429 + AniDB 9541 -> S02E05, the 30th
                     "logged Game of Thrones S02E07-E08 -> t87",               # one file, two episodes, found by title: 17 and 18
                     "logged Game of Thrones S03E04 -> t87",                   # Jellyfin numbering = "tvdb" -> TMDB S02E09
                     "logged Fight Club -> m1042",
                     "skipped Fight Club: No movie on MetaDB matches 'Fight Club'"):  # two of them and no year: not guessed
            self.assertIn(line, said)
        got = self.rows("SELECT episode, minutes, to_char(watched_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') FROM watch_event WHERE entity_id = 87 ORDER BY episode")
        self.assertEqual([g[0] for g in got], list(range(1, 20)))
        self.assertEqual(got[0], (1, 57, "2025-01-01"), "S01E01 on the day Plex says")
        self.assertEqual(got[1][2], "2025-01-02", "S01E02 to S02E02 filled in on the day S02E02 was watched")
        self.assertEqual(got[15][2], "2025-01-02", "S02E06, from TheTVDB's S03E01 on Plex")
        self.assertEqual(got[17][2], "2025-01-03", "S02E08, from the two-episode file")
        self.assertEqual(self.rows("SELECT name, image_path FROM entity WHERE id = 87"), [("Game of Thrones", "/got.jpg")])
        self.assertEqual(self.rows("SELECT count(*) FROM watchlist"), [(0,)], "watched titles leave the watchlist")
        self.assertEqual(self.rows("SELECT to_char(watched_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') FROM watch_event WHERE entity_id = 1042"),
                         [("2025-01-03",)], "dated plays go first, so later copies change nothing")
        self.assertTrue(self.rows("""SELECT "lastRequest" IS NOT NULL FROM apikey""")[0][0])
        with open(bot.STATE) as f:
            saved = json.load(f)
        self.assertEqual(saved[f"jake:plex:{self.fakes}"], {"cursor": "2025-01-02T20:30:00Z", "undated": False, "sent": {}}, "skipped plays still move on")

        # Again: nothing new to send, nothing changes.
        before = self.rows("SELECT count(*) FROM watch_event")
        bot.sync_profile(cfg, cfg["profiles"][0], state, dry_run=False)
        self.assertEqual(self.rows("SELECT count(*) FROM watch_event"), before)

        # A new play arrives later.
        PLEX_HISTORY.insert(0, {"type": "episode", "grandparentKey": "/library/metadata/10", "grandparentTitle": "Game of Thrones",
                                "parentIndex": 2, "index": 10, "viewedAt": 1736000000})
        bot.sync_profile(cfg, cfg["profiles"][0], state, dry_run=False)
        self.assertEqual(self.rows("SELECT status, progress FROM library_entry WHERE entity_id = 87"), [("completed", 20)])
        got = bot.LIBRARY["t87"]
        self.assertEqual((got["title"], got["progress"], got["episodes"], got["anime"], got["media"]), ("Game of Thrones", 20, 20, False, "tv"))
        self.assertEqual(bot.LIBRARY["m1042"]["title"], "Fight Club")

    def test_ratings_and_watchlist(self):
        from datetime import datetime, timezone
        import sources

        def send(item):
            return bot.send(self.watchlink, KEY, item, dry_run=False)[:2]
        at = lambda y: datetime(y, 1, 1, tzinfo=timezone.utc)  # noqa: E731
        try:
            self.assertEqual(send(sources.rating("movie", {"tmdb": "11645"}, "Ran", 1985, 8.0, at(2025))), ("rated", ""))
            self.assertEqual(send(sources.rating("movie", {"tmdb": "11645"}, "Ran", 1985, 6.0, at(2024)))[0], "unchanged", "an older rating doesn't win")
            self.assertEqual(self.rows("SELECT score::float FROM rating WHERE entity_id = 2000"), [(8.0,)])
            self.assertEqual(send(sources.rating("movie", {"tmdb": "11645"}, "Ran", 1985, 9.5, at(2026)))[0], "rated", "a newer one does")
            self.assertEqual(self.rows("SELECT score::float, rated_at = '2026-01-01Z' FROM rating WHERE entity_id = 2000"), [(9.5, True)])
            self.assertEqual(self.rows("SELECT name FROM entity WHERE id = 2000"), [("Ran",)])
            self.assertEqual(send(sources.listed("movie", {"tmdb": "11645"}, "Ran", None, at(2025)))[0], "listed")
            self.assertEqual(send(sources.listed("movie", {"tmdb": "11645"}, "Ran", None, None))[0], "unchanged", "already there")
            self.rows("INSERT INTO library_entry (user_id, entity_id, status, progress) VALUES ('u-jake', 2001, 'completed', 1) RETURNING 1")
            self.assertEqual(send(sources.listed("movie", {"tmdb": "11646"}, "Kagemusha", None, None))[0], "unchanged", "watched: not wanted any more")
            self.assertEqual(self.rows("SELECT entity_id FROM watchlist WHERE entity_id >= 2000"), [(2000,)])
            bad = sources.rating("movie", {"tmdb": "11645"}, "Ran", None, 8.0, None)
            bad["score"] = 8.3
            self.assertEqual(send(bad)[0], "skipped", "the server checks the score")
        finally:
            self.rows("DELETE FROM watchlist WHERE entity_id >= 2000 RETURNING 1")
            self.rows("DELETE FROM library_entry WHERE entity_id >= 2000 RETURNING 1")

    def test_bad_key(self):
        play = {"media": "movie", "ids": {"tmdb": "550"}, "at": None, "label": "Fight Club"}
        with self.assertRaises(bot.Refused):
            bot.send(self.watchlink, "mdb_" + "b" * 64, play, dry_run=False)


if __name__ == "__main__":
    unittest.main()
