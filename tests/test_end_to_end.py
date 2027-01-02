"""The bot against fake Plex and Jellyfin servers, through the matcher (the Go program in server/, started by the bot as
in its container), into a fake MetaDB API that keeps what's logged as MetaDB does, with fake mapping files. Needs Go
or WATCHLINK_SERVER_BIN (a built matcher); skipped without them."""

import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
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

SERVER_DIR = Path(__file__).resolve().parent.parent / "server"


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


# What the fake MetaDB has logged: title id -> {episode number: day}; status; ratings (score, when); watchlist.
LOGGED, STATUS, RATINGS, WATCHLIST = {}, {}, {"m2001": (7.0, "2026-06-01T00:00:00Z")}, {"t87"}
EPISODES = {"t87": 20, "t300": 37}  # TMDB's episode counts (movies: 1)


class Fakes(BaseHTTPRequestHandler):
    """MetaDB's API, Plex and Jellyfin, by path."""

    def do_PUT(self):
        p = urlparse(self.path).path
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self.json(401, {"error": {"code": "invalid_api_key", "message": "nope"}})
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        m = re.fullmatch(r"/api/v1/me/watched/(movie|tv)/(\w+)", p)
        if m:  # as MetaDB's core.SetWatched: plays already logged aren't logged twice; the last episode completes a show
            tid, day = m[2], (body.get("watched_at") or "now")[:10]
            nums = [1] if m[1] == "movie" else [e["number"] for e in body["episodes"]]
            for n in nums:
                LOGGED.setdefault(tid, {}).setdefault(n, day)
            STATUS[tid] = "completed" if len(LOGGED[tid]) >= EPISODES.get(tid, 1) else "watching"
            WATCHLIST.discard(tid)
            return self.json(200, {"status": STATUS[tid], "progress": len(LOGGED[tid]), "episodes": sorted(LOGGED[tid])})
        m = re.fullmatch(r"/api/v1/(movie|tv)/(\w+)/rating", p)
        if m:
            RATINGS[m[2]] = (body["score"], datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
            return self.json(204, None)
        m = re.fullmatch(r"/api/v1/me/watchlist/(movie|tv)/(\w+)", p)
        if m:
            WATCHLIST.add(m[2])
            return self.json(204, None)
        self.json(404, {})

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
            known["/api/v1/tv/1399/orders/tvdb-official"] = {"order": {"key": "tvdb-official", "groups": [  # TheTVDB splits TMDB's season 2
                {"name": "Specials", "episodes": [tmdb(0, 1)]},
                {"name": "Season 1", "episodes": [tmdb(1, e) for e in range(1, 11)]},
                {"name": "Season 2", "episodes": [tmdb(2, e) for e in range(1, 6)]},
                {"name": "Season 3", "episodes": [tmdb(2, e) for e in range(6, 11)]}]}}
            searches = {("tv", "Game of Thrones"): [remake, got], ("movie", "Fight Club"): [fc, {"id": "m77", "tmdb_id": 77, "title": "Fight Club", "release_date": "2023-05-01"}]}
            if p == "/api/v1/me":
                return self.json(200, {"username": "jake"})
            if p == "/api/v1/me/ratings":  # newest first, 50 a page
                rows = sorted(({"id": i, "score": sc, "rated_at": at} for i, (sc, at) in RATINGS.items()), key=lambda r: r["rated_at"], reverse=True)
                page = int(q.get("page", 1))
                return self.json(200, {"page": page, "total_pages": max(1, -(-len(rows) // 50)), "results": rows[(page - 1) * 50:page * 50]})
            m = re.fullmatch(r"/api/v1/me/watched/(movie|tv)/(\w+)", p)
            if m:
                return self.json(200, {"status": STATUS.get(m[2], ""), "progress": len(LOGGED.get(m[2], {}))})
            if p.startswith("/api/v1/search/"):
                return self.json(200, {"results": searches.get((p.rsplit("/", 1)[1], q.get("q")), [])})
            return self.json(200, known[p]) if p in known else self.json(404, {"error": {"code": "not_found", "message": "No title with that id."}})
        if p == "/status/sessions/history/all":
            assert self.headers.get("X-Plex-Token") == "plextoken" and q["accountID"] == "1"
            start, size = int(q["X-Plex-Container-Start"]), int(q["X-Plex-Container-Size"])
            return self.json(200, {"MediaContainer": {"Metadata": PLEX_HISTORY[start:start + size]}})
        if p == "/library/sections":
            return self.json(200, {"MediaContainer": {"Directory": []}})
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
        data = json.dumps(body).encode() if body is not None else b""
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


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        binary = server_binary()
        if not binary:
            raise unittest.SkipTest("needs Go, or WATCHLINK_SERVER_BIN")
        cls.fakes, cls.fakes_httpd = serve(Fakes)
        cls.patches = [mock.patch.object(bot, "MATCHER_BIN", binary), mock.patch.object(bot, "MATCHER_PORT", free_port()),
                       mock.patch.dict(os.environ, {"MAPPINGS_URL": f"{cls.fakes}/mappings.json", "ANIMEAPI_URL": f"{cls.fakes}/animeapi.json"})]
        for p in cls.patches:
            p.start()
        cls.watchlink = bot.matcher({"metadb_url": cls.fakes})  # started as in the container, with both mapping files loaded
        cls.tmp = tempfile.mkdtemp()
        cls.patches += [mock.patch.object(bot, name, os.path.join(cls.tmp, f"{name.lower()}.json")) for name in ("STATE", "EVENTS_FILE", "LIBRARY_FILE", "RETRY_FILE", "LINKS_FILE")]
        for p in cls.patches[-5:]:
            p.start()

    @classmethod
    def tearDownClass(cls):
        bot.MATCHER["proc"].terminate()
        bot.MATCHER["proc"].wait(timeout=10)
        for p in cls.patches:
            p.stop()
        cls.fakes_httpd.shutdown()
        cls.fakes_httpd.server_close()

    def cfg(self, key=KEY):
        return {"metadb_url": self.fakes, "profiles": [{"name": "jake", "metadb_api_key": key, "import": "all", "sources": [
            {"type": "plex", "url": self.fakes, "token": "plextoken"},
            {"type": "jellyfin", "url": self.fakes, "api_key": "jfkey", "user": "jake", "numbering": "tvdb"}]}]}

    def test_sync(self):
        cfg, state, said = self.cfg(), {}, []
        with mock.patch.object(bot, "log", side_effect=said.append):
            bot.run_pass(cfg, state, dry_run=False)
        said = "\n".join(said)
        library = lambda: {i: (STATUS[i], len(LOGGED[i])) for i in ("t87", "t300", "m1042")}  # noqa: E731
        self.assertEqual(library(), {"t87": ("watching", 19), "t300": ("watching", 30), "m1042": ("completed", 1)}, "never the 2026 remake")
        self.assertNotIn("t999", LOGGED)
        for line in ("logged Game of Thrones S01E01 -> t87",
                     "skipped Deleted Movie: No movie on MetaDB matches 'Deleted Movie'",
                     "Game of Thrones S00E01: not counted, it's a special on TMDB",
                     "logged Game of Thrones (2011) S01E03 -> t87",            # found by title and year, then by air date: S02E03
                     "Game of Thrones (2011) S00E01: not counted, it's a special",   # aired with TMDB's special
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
        got = LOGGED["t87"]
        self.assertEqual(sorted(got), list(range(1, 20)))
        self.assertEqual(got[1], "2025-01-01", "S01E01 on the day Plex says")
        self.assertEqual(got[2], "2025-01-02", "S01E02 to S02E02 filled in on the day S02E02 was watched")
        self.assertEqual(got[16], "2025-01-02", "S02E06, from TheTVDB's S03E01 on Plex")
        self.assertEqual(got[18], "2025-01-03", "S02E08, from the two-episode file")
        self.assertNotIn("t87", WATCHLIST, "watched titles leave the watchlist")
        self.assertEqual(LOGGED["m1042"], {1: "2025-01-03"}, "dated plays go first, so later copies change nothing")
        with open(bot.STATE) as f:
            saved = json.load(f)
        self.assertTrue(saved[f"jake:plex:{self.fakes}"].pop("retried"))
        self.assertTrue(saved[f"jake:plex:{self.fakes}"].pop("build"))
        self.assertEqual(saved[f"jake:plex:{self.fakes}"].pop("linked"), 3)
        show = bot.LINKS[f"jake:plex:{self.fakes}"]["tv:Game of Thrones:"]
        self.assertEqual((show["title"], show["title_by"], show["links"]), ("Game of Thrones", "tmdb", {"tmdb": 1399}), "how it was matched, for the Matching tab")
        special = show["plays"]["Game of Thrones S00E01"]
        self.assertEqual((special["result"], special["season"]), ("uncountable", 0), "no match by hand would help")
        self.assertEqual({k: show["plays"]["Game of Thrones S03E01"][k] for k in ("season", "episode", "by")}, {"season": 2, "episode": 6, "by": "tvdb-order"})
        self.assertEqual(saved[f"jake:plex:{self.fakes}"], {"cursor": "2025-01-02T20:30:00Z", "undated": False, "from": "1970-01-01T00:00:00Z", "sent": {}, "ticks": True}, "skipped plays still move on")

        # Again: nothing new to send, nothing changes.
        before = json.dumps(LOGGED, sort_keys=True)
        bot.run_pass(cfg, state, dry_run=False)
        self.assertEqual(json.dumps(LOGGED, sort_keys=True), before)

        # A new play arrives later.
        PLEX_HISTORY.insert(0, {"type": "episode", "grandparentKey": "/library/metadata/10", "grandparentTitle": "Game of Thrones",
                                "parentIndex": 2, "index": 10, "viewedAt": 1736000000})
        bot.run_pass(cfg, state, dry_run=False)
        self.assertEqual(library()["t87"], ("completed", 20))
        got = bot.LIBRARY["t87"]
        self.assertEqual((got["title"], got["progress"], got["episodes"], got["anime"], got["media"]), ("Game of Thrones", 20, 20, False, "tv"))
        self.assertEqual(bot.LIBRARY["m1042"]["title"], "Fight Club")

    def test_ratings_and_watchlist(self):
        import sources

        def send(item):
            return bot.send(self.watchlink, KEY, item, dry_run=False)[:2]
        at = lambda y: datetime(y, 1, 1, tzinfo=timezone.utc)  # noqa: E731
        self.assertEqual(send(sources.rating("movie", {"tmdb": "11645"}, "Ran", 1985, 8.0, at(2025))), ("rated", ""))
        self.assertEqual(send(sources.rating("movie", {"tmdb": "11645"}, "Ran", 1985, 6.0, at(2024)))[0], "unchanged", "an older rating doesn't win")
        self.assertEqual(RATINGS["m2000"][0], 8.0)
        self.assertEqual(send(sources.rating("movie", {"tmdb": "11645"}, "Ran", 1985, 9.5, datetime.now(timezone.utc) + timedelta(seconds=5)))[0], "rated",
                         "a newer one does (a date ahead counts as now)")
        self.assertEqual(RATINGS["m2000"][0], 9.5)
        self.assertEqual(send(sources.rating("movie", {"tmdb": "11646"}, "Kagemusha", None, 9.0, at(2025)))[0], "unchanged",
                         "rated on MetaDB in June 2026: kept")
        self.assertEqual(send(sources.listed("movie", {"tmdb": "11645"}, "Ran", None, at(2025)))[0], "listed")
        self.assertIn("m2000", WATCHLIST)
        STATUS["m2001"] = "completed"
        self.assertEqual(send(sources.listed("movie", {"tmdb": "11646"}, "Kagemusha", None, None))[0], "unchanged", "watched: not wanted any more")
        self.assertNotIn("m2001", WATCHLIST)
        bad = sources.rating("movie", {"tmdb": "11645"}, "Ran", None, 8.0, None)
        bad["score"] = 8.3
        self.assertEqual(send(bad)[0], "skipped", "the matcher checks the score")

    def test_bad_key(self):
        play = {"media": "movie", "ids": {"tmdb": "550"}, "at": None, "label": "Fight Club"}
        with self.assertRaises(bot.Refused):
            bot.send(self.watchlink, "mdb_" + "b" * 64, play, dry_run=False)


if __name__ == "__main__":
    unittest.main()
