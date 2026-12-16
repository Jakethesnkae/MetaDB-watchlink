"""The bot against fake Plex and Jellyfin servers, through the Watchlink server, into a real Postgres with MetaDB's
tables, with a fake MetaDB API. Needs TEST_DATABASE_URL (an empty database; skipped without it)."""

import json
import os
from datetime import date, timedelta
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot  # noqa: E402
import server  # noqa: E402

DB = os.environ.get("TEST_DATABASE_URL")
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

PLEX_HISTORY = [  # newest first, as asked for
    {"type": "episode", "grandparentKey": "/library/metadata/20", "grandparentTitle": "GoT 2 (HAMA)", "parentIndex": 0, "index": 1,
     "originallyAvailableAt": "2012-03-30", "viewedAt": 1735849000},
    {"type": "episode", "grandparentKey": "/library/metadata/20", "grandparentTitle": "GoT 2 (HAMA)", "parentIndex": 1, "index": 3, "ratingKey": "203",
     "title": "What Is Dead May Never Die", "viewedAt": 1735848500},
    {"type": "episode", "grandparentKey": "/library/metadata/10", "grandparentTitle": "Game of Thrones", "parentIndex": 2, "index": 2, "viewedAt": 1735848000},
    {"type": "episode", "grandparentKey": "/library/metadata/10", "grandparentTitle": "Game of Thrones", "parentIndex": 0, "index": 1, "viewedAt": 1735840000},
    {"type": "movie", "ratingKey": "99", "title": "Deleted Movie", "viewedAt": 1735800000},
    {"type": "episode", "grandparentKey": "/library/metadata/10", "grandparentTitle": "Game of Thrones", "parentIndex": 1, "index": 1, "viewedAt": 1735700000},
]
JELLYFIN_ITEMS = [
    {"Type": "Movie", "Name": "Fight Club", "ProviderIds": {"Imdb": "tt0137523"}, "UserData": {"LastPlayedDate": "2025-01-03T10:00:00.0000000Z"}},
    {"Type": "Movie", "Name": "Marked by hand", "ProviderIds": {"Tmdb": "550"}, "UserData": {}},
]


class Fakes(BaseHTTPRequestHandler):
    """MetaDB's API, Plex and Jellyfin, by path."""

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path
        if p.startswith("/api/v1/"):  # MetaDB
            if self.headers.get("Authorization") != f"Bearer {KEY}":
                return self.json(401, {"error": {"code": "invalid_api_key", "message": "nope"}})
            known = {"/api/v1/tv/1399": {"id": "t87", **SHOW}, "/api/v1/tv/tvdb-121361": {"id": "t87", **SHOW}, "/api/v1/tv/anidb-5": {"id": "t87", **SHOW},
                     **{f"/api/v1/tv/1399/season/{n}": {"episodes": eps} for n, eps in SEASONS.items()},
                     "/api/v1/movie/imdb-tt0137523": {"id": "m1042", **MOVIE}, "/api/v1/movie/550": {"id": "m1042", **MOVIE}}
            return self.json(200, known[p]) if p in known else self.json(404, {"error": {"code": "not_found", "message": "No title with that id."}})
        if p == "/status/sessions/history/all":
            assert self.headers.get("X-Plex-Token") == "plextoken" and q["accountID"] == "1"
            start, size = int(q["X-Plex-Container-Start"]), int(q["X-Plex-Container-Size"])
            return self.json(200, {"MediaContainer": {"Metadata": PLEX_HISTORY[start:start + size]}})
        if p == "/library/metadata/10":
            return self.json(200, {"MediaContainer": {"Metadata": [{"librarySectionID": 1, "Guid": [{"id": "tvdb://121361"}, {"id": "tmdb://1399"}]}]}})
        if p == "/library/metadata/20":  # the legacy HAMA agent: AniDB numbering, one AniDB entry per season
            return self.json(200, {"MediaContainer": {"Metadata": [{"librarySectionID": 2, "guid": "com.plexapp.agents.hama://anidb-5?lang=en"}]}})
        if p == "/library/metadata/203":  # an episode: its air date, when the history row doesn't carry it
            return self.json(200, {"MediaContainer": {"Metadata": [{"originallyAvailableAt": "2012-04-15"}]}})
        if p.startswith("/library/metadata/"):
            return self.json(404, {})
        if p == "/Users":
            assert self.headers.get("X-Emby-Token") == "jfkey"
            return self.json(200, [{"Name": "Someone", "Id": "u0"}, {"Name": "Jake", "Id": "u1"}])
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
                         VALUES ('k1', 'default', 'u-jake', %s, true, now(), now()) ON CONFLICT DO NOTHING""", (server.key_hash(KEY),))
            c.execute("INSERT INTO entity (id, kind, tmdb_id) VALUES (87, 'tv', 1399), (1042, 'movie', 550) ON CONFLICT DO NOTHING")
            c.execute("INSERT INTO watchlist (user_id, entity_id) VALUES ('u-jake', 87) ON CONFLICT DO NOTHING")
        cls.fakes, cls.fakes_httpd = serve(Fakes)
        server.DATABASE_URL, server.METADB_API_URL = DB, cls.fakes
        cls.watchlink, cls.watchlink_httpd = serve(server.Handler)
        server.Handler.log_message = lambda *a: None
        cls.tmp = tempfile.mkdtemp()
        bot.STATE = os.path.join(cls.tmp, "state.json")

    @classmethod
    def tearDownClass(cls):
        for httpd in (cls.fakes_httpd, cls.watchlink_httpd):
            httpd.shutdown()
            httpd.server_close()

    def cfg(self, key=KEY):
        return {"watchlink_url": self.watchlink, "profiles": [{"name": "jake", "metadb_api_key": key, "import": "all", "sources": [
            {"type": "plex", "url": self.fakes, "token": "plextoken"},
            {"type": "jellyfin", "url": self.fakes, "api_key": "jfkey", "user": "jake"}]}]}

    def rows(self, sql):
        with self.psycopg.connect(DB) as c:
            return c.execute(sql).fetchall()

    def test_sync(self):
        cfg, state = self.cfg(), {}
        bot.sync_profile(cfg, cfg["profiles"][0], state, dry_run=False)
        self.assertEqual(self.rows("SELECT entity_id, status, progress FROM library_entry ORDER BY entity_id"),
                         [(87, "watching", 13), (1042, "completed", 1)], "AniDB entry 5 episode 3 aired with TMDB S02E03: the 13th")
        got = self.rows("SELECT episode, minutes, to_char(watched_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') FROM watch_event WHERE entity_id = 87 ORDER BY episode")
        self.assertEqual(len(got), 13)
        self.assertEqual(got[0], (1, 57, "2025-01-01"), "S01E01 on the day Plex says")
        self.assertEqual(got[1][2], "2025-01-02", "S01E02 to S02E02 filled in on the day S02E02 was watched")
        self.assertEqual(self.rows("SELECT name, image_path FROM entity WHERE id = 87"), [("Game of Thrones", "/got.jpg")])
        self.assertEqual(self.rows("SELECT count(*) FROM watchlist"), [(0,)], "watched titles leave the watchlist")
        self.assertEqual(self.rows("SELECT to_char(watched_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') FROM watch_event WHERE entity_id = 1042"),
                         [("2025-01-03",)], "dated plays go first, so the hand-marked copy changes nothing")
        self.assertTrue(self.rows("""SELECT "lastRequest" IS NOT NULL FROM apikey""")[0][0])
        with open(bot.STATE) as f:
            saved = json.load(f)
        self.assertEqual(saved[f"jake:plex:{self.fakes}"], {"cursor": "2025-01-02T20:16:40Z", "undated": False})

        # Again: nothing new to send, nothing changes.
        before = self.rows("SELECT count(*) FROM watch_event")
        bot.sync_profile(cfg, cfg["profiles"][0], state, dry_run=False)
        self.assertEqual(self.rows("SELECT count(*) FROM watch_event"), before)

        # A new play arrives later.
        PLEX_HISTORY.insert(0, {"type": "episode", "grandparentKey": "/library/metadata/10", "grandparentTitle": "Game of Thrones",
                                "parentIndex": 2, "index": 10, "viewedAt": 1736000000})
        bot.sync_profile(cfg, cfg["profiles"][0], state, dry_run=False)
        self.assertEqual(self.rows("SELECT status, progress FROM library_entry WHERE entity_id = 87"), [("completed", 20)])

    def test_bad_key(self):
        play = {"media": "movie", "ids": {"tmdb": "550"}, "at": None, "label": "Fight Club"}
        with self.assertRaises(bot.Refused):
            bot.send(self.watchlink, "mdb_" + "b" * 64, play, dry_run=False)


if __name__ == "__main__":
    unittest.main()
