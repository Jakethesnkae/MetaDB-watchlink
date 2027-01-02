"""Each player and tracker source against canned answers in its service's shape (no network)."""

import io
import http.client
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot  # noqa: E402
import sources  # noqa: E402

bot.RETRY_FILE = f"{tempfile.mkdtemp()}/retry.json"  # every sync writes it

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
T = lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc)  # noqa: E731


def answers(routes):
    """A stand-in for sources.call: the first route whose text is in the URL (or the request body) answers."""
    seen = []

    def call(url, headers=None, params=None, body=None, method=None):
        seen.append((url, params, body))
        probe = url + " " + str(params or "") + " " + str(body or "")
        for part, reply in routes:
            if part in probe:
                return (reply(url, params, body) if callable(reply) else reply), {}
        raise AssertionError(f"unexpected call {url} {params} {body}")
    return call, seen


def brief(items):
    return [(i["kind"], i["media"], i.get("season"), i.get("episode"), i.get("score"), i["at"] and i["at"].date().isoformat()) for i in items]


class Sources(unittest.TestCase):
    def run_source(self, name, src, routes, since=EPOCH, undated=True):
        call, seen = answers(routes)
        with mock.patch.object(sources, "call", call):
            return sources.FETCH[name](src, since, undated), seen

    def test_helpers(self):
        self.assertEqual(sources.when(1700000000).year, 2023)
        self.assertEqual(sources.when("2026-05-14T02:10:33.000Z"), datetime(2026, 5, 14, 2, 10, 33, tzinfo=timezone.utc))
        self.assertEqual(sources.when("2024-05-01 21:30:00").hour, 21)
        self.assertIsNone(sources.when("0000-00-00 00:00:00"))
        self.assertEqual([sources.score(8.26), sources.score(17, 20), sources.score(0), sources.score(None)], [8.5, 8.5, None, None])
        self.assertEqual(sources.ids_of({"imdb_id": "tt1", "tmdb_id": 5, "TVDB": "x", "MyAnimeList": 9}), {"imdb": "tt1", "tmdb": "5", "mal": "9"})

    def test_tautulli(self):
        history = {"response": {"result": "success", "data": {"data": [
            {"date": 1735000000, "stopped": 1735003000, "media_type": "episode", "rating_key": "11", "grandparent_rating_key": "10",
             "grandparent_title": "Severance", "parent_media_index": 2, "media_index": 3, "watched_status": 1, "user": "jake"},
            {"date": 1734000000, "media_type": "movie", "rating_key": "20", "title": "Dune", "year": 2021, "watched_status": 0.5, "user": "jake"},
            {"date": 1733000000, "media_type": "movie", "rating_key": "21", "title": "Heat", "watched_status": 1, "user": "someone"},
            {"date": 1000, "media_type": "movie", "rating_key": "22", "title": "Old", "watched_status": 1, "user": "jake"}]}}}
        meta = {"10": {"guids": ["tmdb://95396", "tvdb://371980"], "year": 2022}, "11": {"originally_available_at": "2025-01-31"}}
        items, _ = self.run_source("tautulli", {"url": "http://t:8181", "api_key": "k", "user": "Jake"}, [
            ("get_history", history), ("get_metadata", lambda u, p, b: {"response": {"data": meta.get(p["rating_key"], {})}})], since=T("2000-01-01"))
        self.assertEqual(len(items), 1, "partial plays, other users and plays before the cursor are left out")
        self.assertEqual((items[0]["ids"], items[0]["season"], items[0]["episode"], items[0]["aired"]), ({"tmdb": "95396", "tvdb": "371980"}, 2, 3, "2025-01-31"))
        rows = history["response"]["data"]["data"] = [{"date": 1735001000, "stopped": 1735002000, "media_type": "movie", "title": "Short", "watched_status": 1},
                                                      {"date": 1735000000, "stopped": 1735007000, "media_type": "movie", "title": "Long", "watched_status": 1}]
        items, _ = self.run_source("tautulli", {"url": "http://t:8181", "api_key": "k"}, [("get_history", history)], since=datetime.fromtimestamp(rows[0]["stopped"], timezone.utc))
        self.assertEqual([i["name"] for i in items], ["Long"], "started before one that's been sent, and ended after it")

    def test_tracearr(self):
        page1 = {"data": [{"media_type": "episode", "show_title": "Andor", "season_number": 1, "episode_number": 4, "show_media_id": "s1",
                           "started_at": "2025-03-01T20:00:00Z", "stopped_at": "2025-03-01T21:00:00Z", "user": {"username": "jake"}},
                          {"media_type": "movie", "media_title": "Heat", "year": 1995, "imdb_id": "tt0113277", "tmdb_id": 949,
                           "started_at": "2025-02-01T20:00:00Z", "user": {"username": "other"}}], "meta": {"nextCursor": "c2"}}
        page2 = {"data": [{"media_type": "movie", "media_title": "Dune", "year": 2021, "tmdb_id": 438631, "started_at": "2025-01-01T20:00:00Z",
                           "user": {"username": "JAKE"}}], "meta": {"nextCursor": None}}
        items, seen = self.run_source("tracearr", {"url": "http://tr", "api_key": "trr_pub_x", "user": "jake"}, [
            ("/media/s1", {"tmdb_id": 83867, "tvdb_id": 393189, "year": 2022}), ("c2", page2), ("/history", page1)])
        self.assertEqual(brief(items), [("watched", "movie", None, None, None, "2025-01-01"), ("watched", "tv", 1, 4, None, "2025-03-01")])
        self.assertEqual(items[1]["ids"], {"tmdb": "83867", "tvdb": "393189"})

    def test_kodi(self):
        def rpc(url, params, body):
            return {"result": {
                "VideoLibrary.GetMovies": {"movies": [{"movieid": 1, "title": "Heat", "year": 1995, "playcount": 2, "lastplayed": "2025-01-02 20:00:00",
                                                       "uniqueid": {"imdb": "tt0113277", "tmdb": "949"}, "userrating": 9},
                                                      {"movieid": 2, "title": "Unseen", "playcount": 0, "lastplayed": "", "uniqueid": {}, "userrating": 0}]},
                "VideoLibrary.GetTVShows": {"tvshows": [{"tvshowid": 5, "title": "Andor", "year": 2022, "uniqueid": {"tvdb": "393189"}, "userrating": 0}]},
                "VideoLibrary.GetEpisodes": {"episodes": [{"tvshowid": 5, "season": 1, "episode": 3, "lastplayed": "", "firstaired": "2022-09-21", "title": "Reckoning"}]},
            }[body["method"]]}
        items, _ = self.run_source("kodi", {"url": "http://kodi:8080"}, [("jsonrpc", rpc)], undated=False)
        self.assertEqual(brief(items), [("watched", "movie", None, None, None, "2025-01-02"), ("rating", "movie", None, None, 9.0, None)],
                         "an episode marked watched by hand has no date: left for a full import")
        self.assertEqual(items[1]["key"], "movie:1")
        items, _ = self.run_source("kodi", {"url": "http://kodi:8080"}, [("jsonrpc", rpc)], undated=True)
        self.assertEqual(items[-1]["aired"], "2022-09-21")

    def test_stremio(self):
        lib = {"result": [
            {"_id": "tt0903747", "type": "series", "name": "Breaking Bad", "state": {"lastWatched": "2025-04-01T10:00:00.123Z", "video_id": "tt0903747:2:6", "timesWatched": 5, "flaggedWatched": 0,
                                                                                     "watched": "tt0903747:2:5:12:eJyTZwAAAEAAIA=="}},  # episode 5 done: 6 is next
            {"_id": "tt5", "type": "series", "name": "Just opened", "removed": True, "temp": True, "state": {"lastWatched": "2025-04-01T10:00:00Z", "video_id": "tt5:1:1", "flaggedWatched": 0}},
            {"_id": "tt0113277", "type": "movie", "name": "Heat", "state": {"lastWatched": "2025-03-01T10:00:00Z", "timesWatched": 1}},
            {"_id": "kitsu:1376", "type": "series", "name": "Frieren", "state": {"lastWatched": "2025-02-01T10:00:00Z", "video_id": "kitsu:1376:7", "flaggedWatched": 1}},
            {"_id": "tt6", "type": "movie", "name": "Not added", "removed": True, "temp": True, "state": {"lastWatched": "2025-02-01T10:00:00Z", "timesWatched": 1}},
            {"_id": "tt0816692", "type": "movie", "name": "Interstellar", "_ctime": "2025-01-05T00:00:00Z", "state": {"lastWatched": "2025-01-05T00:00:00Z"}},  # dated when it was added
            {"_id": "tt1", "type": "movie", "name": "Gone", "removed": True, "_ctime": "2025-01-05T00:00:00Z", "state": {}},
            {"_id": "tt2", "type": "other", "name": "Channel", "state": {}}]}
        items, _ = self.run_source("stremio", {"auth_key": "a"}, [("datastoreGet", lib)])
        got = {(i["kind"], i["name"]): i for i in items}
        self.assertEqual(set(got), {("watched", "Breaking Bad"), ("watched", "Heat"), ("watched", "Frieren"), ("watched", "Not added"), ("watchlist", "Interstellar")})
        self.assertEqual((got[("watched", "Breaking Bad")]["season"], got[("watched", "Breaking Bad")]["episode"]), (2, 5))
        self.assertEqual((got[("watched", "Frieren")]["ids"], got[("watched", "Frieren")]["numbering"]), ({"kitsu": "1376"}, "anidb"))

    def test_simkl(self):
        res = {
            "movies": {"movies": [{"status": "completed", "last_watched_at": "2025-01-10T00:00:00Z", "user_rating": 8, "user_rated_at": "2025-01-11T00:00:00Z",
                                   "movie": {"title": "Heat", "year": 1995, "ids": {"simkl": 1, "imdb": "tt0113277", "tmdb": "949"}}},
                                  {"status": "plantowatch", "added_to_watchlist_at": "2025-01-12T00:00:00Z", "movie": {"title": "Ran", "ids": {"tmdb": "11645"}}}]},
            "shows": {"shows": [{"status": "watching", "show": {"title": "Andor", "ids": {"tvdb": "393189"}},
                                 "seasons": [{"number": 1, "episodes": [{"number": 1, "watched_at": "2025-01-13T00:00:00Z"}, {"number": 2}]}]}]},
            "anime": {"anime": [{"status": "completed", "anime_type": "tv", "show": {"title": "Frieren", "ids": {"mal": "52991", "anidb": "17617"}},
                                 "seasons": [{"number": 1, "episodes": [{"number": 28, "watched_at": "2025-01-14T00:00:00Z"}]}]},
                                {"status": "completed", "anime_type": "movie", "last_watched_at": "2025-01-15T00:00:00Z", "show": {"title": "Akira", "ids": {"mal": "47"}}}]},
        }
        items, seen = self.run_source("simkl", {"client_id": "c", "access_token": "t"},
                                      [(f"/all-items/{k}", v) for k, v in res.items()], since=T("2025-01-01"), undated=False)
        self.assertEqual(sorted(brief(items), key=str), sorted([
            ("watched", "movie", None, None, None, "2025-01-10"), ("rating", "movie", None, None, 8.0, "2025-01-11"),
            ("watchlist", "movie", None, None, None, "2025-01-12"), ("watched", "tv", 1, 1, None, "2025-01-13"),
            ("watched", "tv", 1, 28, None, "2025-01-14"), ("watched", "movie", None, None, None, "2025-01-15")], key=str))
        self.assertEqual(next(i for i in items if i.get("episode") == 28)["numbering"], "anidb")
        self.assertEqual(seen[0][1]["date_from"], "2025-01-01T00:00:00Z")

    def test_anilist(self):
        res = {"data": {"MediaListCollection": {"lists": [{"entries": [
            {"status": "CURRENT", "progress": 7, "score": 8.6, "updatedAt": 1736000000, "createdAt": 1735000000,
             "media": {"id": 154587, "idMal": 52991, "format": "TV", "seasonYear": 2023, "title": {"romaji": "Sousou no Frieren", "english": "Frieren"}}},
            {"status": "PLANNING", "progress": 0, "score": 0, "updatedAt": 1736000000, "createdAt": 1736000000,
             "media": {"id": 1, "idMal": None, "format": "MOVIE", "title": {"romaji": "Akira"}}},
            {"status": "COMPLETED", "progress": 1, "score": 0, "updatedAt": 900000000, "createdAt": 900000000,
             "media": {"id": 2, "format": "MOVIE", "title": {"romaji": "Old"}}}]}]}}}
        items, _ = self.run_source("anilist", {"user": "jake"}, [("graphql", res)], since=T("2024-06-01"))
        self.assertEqual(brief(items), [("watched", "tv", 1, 7, None, "2025-01-04"), ("rating", "tv", None, None, 8.5, "2025-01-04"),
                                        ("watchlist", "movie", None, None, None, "2025-01-04")])
        self.assertEqual((items[0]["ids"], items[0]["numbering"], items[0]["name"]), ({"anilist": "154587", "mal": "52991"}, "anidb", "Frieren"))

    def test_myanimelist(self):
        page1 = {"data": [{"node": {"id": 52991, "title": "Sousou no Frieren", "media_type": "tv", "alternative_titles": {"en": "Frieren"}},
                           "list_status": {"status": "watching", "score": 9, "num_episodes_watched": 10, "updated_at": "2025-02-01T00:00:00+00:00"}}],
                 "paging": {"next": "https://api.myanimelist.net/v2/users/jake/animelist?offset=1000"}}
        page2 = {"data": [{"node": {"id": 47, "title": "Akira", "media_type": "movie"},
                           "list_status": {"status": "plan_to_watch", "score": 0, "num_episodes_watched": 0, "updated_at": "2025-02-02T00:00:00+00:00"}}], "paging": {}}
        items, seen = self.run_source("myanimelist", {"user": "jake", "client_id": "c"}, [("offset=1000", page2), ("animelist", page1)])
        self.assertEqual(brief(items), [("watched", "tv", 1, 10, None, "2025-02-01"), ("rating", "tv", None, None, 9.0, "2025-02-01"),
                                        ("watchlist", "movie", None, None, None, "2025-02-02")])
        self.assertIsNone(seen[1][1], "the next page's URL carries its own query")

    def test_kitsu(self):
        entries = {"data": [{"attributes": {"status": "completed", "progress": 1, "ratingTwenty": 17, "updatedAt": "2025-03-01T00:00:00.000Z"},
                             "relationships": {"anime": {"data": {"type": "anime", "id": "11"}}}}],
                   "included": [{"type": "anime", "id": "11", "attributes": {"subtype": "movie", "canonicalTitle": "Akira", "startDate": "1988-07-16"}}],
                   "links": {}}
        items, _ = self.run_source("kitsu", {"user": "jake"}, [("filter[slug]", {"data": [{"id": "99"}]}), ("library-entries", entries)])
        self.assertEqual(brief(items), [("watched", "movie", None, None, None, "2025-03-01"), ("rating", "movie", None, None, 8.5, "2025-03-01")])
        self.assertEqual((items[0]["ids"], items[0]["year"]), ({"kitsu": "11"}, 1988))
        entries["data"][0]["attributes"].update(progressedAt="2025-03-01T00:00:00.000Z", updatedAt="2025-03-05T00:00:00.000Z")
        items, _ = self.run_source("kitsu", {"user": "jake"}, [("filter[slug]", {"data": [{"id": "99"}]}), ("library-entries", entries)], since=T("2025-03-02"), undated=False)
        self.assertEqual(brief(items), [("rating", "movie", None, None, 8.5, "2025-03-05")], "rated some days after it was watched")

    def test_mdblist(self):
        watched = {"movies": [{"last_watched_at": "2025-01-01T00:00:00Z", "movie": {"title": "Heat", "ids": {"imdb": "tt0113277", "tmdb": 949}}},
                              {"last_watched_at": None, "movie": {"title": "Removed", "ids": {"tmdb": 1}}}],
                   "episodes": [{"last_watched_at": "2025-01-02T00:00:00Z", "episode": {"season": 1, "number": 2, "show": {"title": "Andor", "ids": {"tvdb": 393189}}}}],
                   "pagination": {"has_more": False}}
        ratings = {"movies": [{"rating": 8, "rated_at": "2025-01-03T00:00:00Z", "movie": {"title": "Heat", "ids": {"tmdb": 949}}}],
                   "shows": [{"rating_precise": 7.5, "rated_at": "2025-01-04T00:00:00Z", "show": {"title": "Andor", "ids": {"tmdb": 83867}}}]}
        watchlist = {"movies": [{"id": 11645, "title": "Ran", "imdb_id": "tt0089881", "release_year": 1985}], "shows": [], "pagination": {"has_more": False}}
        items, _ = self.run_source("mdblist", {"api_key": "k"}, [("/sync/watched", watched), ("/sync/ratings", ratings), ("/watchlist/items", watchlist)])
        self.assertEqual(brief(items), [("watched", "movie", None, None, None, "2025-01-01"), ("watched", "tv", 1, 2, None, "2025-01-02"),
                                        ("rating", "movie", None, None, 8.0, "2025-01-03"), ("rating", "tv", None, None, 7.5, "2025-01-04"),
                                        ("watchlist", "movie", None, None, None, None)])
        self.assertEqual(items[-1]["key"], "movie:11645")

    def test_tmdb(self):
        def account(url, params, body):
            if url.endswith("/movie/rated"):
                return {"results": [{"id": 949, "title": "Heat", "release_date": "1995-12-15", "account_rating": {"value": 9.5, "created_at": "2025-01-01T00:00:00Z"}}], "total_pages": 1}
            if url.endswith("/tv/watchlist"):
                return {"results": [{"id": 83867, "name": "Andor", "first_air_date": "2022-09-21"}], "total_pages": 1}
            return {"results": [], "total_pages": 1}
        items, _ = self.run_source("tmdb", {"access_token": "t", "account_id": "a"}, [("/4/account/a/", account)])
        self.assertEqual(brief(items), [("rating", "movie", None, None, 9.5, "2025-01-01"), ("watchlist", "tv", None, None, None, None)])
        self.assertEqual(items[1]["key"], "tv:83867")

    def test_publicmetadb(self):
        def pm(url, params, body):
            if url.endswith("/api/external/watched"):
                return {"items": [{"tmdb_id": 1399, "media_type": "tv", "season": 1, "episode": 2, "watched_at": "2025-01-01 20:00:00+00"},
                                  {"tmdb_id": 949, "media_type": "movie", "watched_at": None}], "totalPages": 1}
            if url.endswith("/api/external/lists"):
                return {"items": [{"id": "L1", "type": "custom"}, {"id": "W1", "type": "watchlist"}], "totalPages": 1}
            return {"items": [{"tmdb_id": 11645, "media_type": "movie", "created_at": "2025-01-02T00:00:00Z"}], "totalPages": 1}
        items, _ = self.run_source("publicmetadb", {"api_key": "pm-x"}, [("publicmetadb.com", pm)], undated=False)
        self.assertEqual(brief(items), [("watched", "tv", 1, 2, None, "2025-01-01"), ("watchlist", "movie", None, None, None, "2025-01-02")])
        self.assertEqual(items[0]["numbering"], "tmdb")

    def test_flicklist(self):
        routes = [
            ("/sync/watched/movies", [{"title": "Heat", "year": 1995, "last_watched_at": "2025-01-01T00:00:00Z", "ids": {"fldb": "flm_1", "tmdb": 949}}]),
            ("/sync/watched/shows", [{"show": {"title": "Breaking Bad", "year": 2008, "ids": {"tmdb": 1396}},
                                      "seasons": [{"number": 1, "episodes": [{"number": 1, "last_watched_at": "2025-01-02T00:00:00Z"}]}]}]),
            ("/sync/ratings", [{"rated_at": "2025-01-03T00:00:00Z", "rating": 9, "type": "show", "show": {"title": "Breaking Bad", "ids": {"tmdb": 1396}}}]),
            ("/sync/watchlist", [{"listed_at": "2025-01-04T00:00:00Z", "type": "movie", "movie": {"title": "Ran", "ids": {"tmdb": 11645}}}]),
        ]
        items, _ = self.run_source("flicklist", {"api_key": "fs_live_x"}, routes)
        self.assertEqual(brief(items), [("watched", "movie", None, None, None, "2025-01-01"), ("watched", "tv", 1, 1, None, "2025-01-02"),
                                        ("rating", "tv", None, None, 9.0, "2025-01-03"), ("watchlist", "movie", None, None, None, "2025-01-04")])

    def test_tofa(self):
        state = {"items": [{"media_file_id": "f1", "completed": True, "completed_at": "2026-11-02T00:00:00Z"},
                           {"media_file_id": "f2", "completed": True, "completed_at": None, "last_watched_at": "2026-11-03T00:00:00Z"},
                           {"media_file_id": "f3", "completed": True, "completed_at": "2020-01-01T00:00:00Z"}], "next_after": None}
        files = {"1": [{"items": [{"media_file_id": "f9", "media_type": "movie"}], "next_after": "f9"},
                       {"items": [{"media_file_id": "f1", "media_type": "movie", "title": "Heat", "tmdb_id": 949, "imdb_id": "tt0113277", "tvdb_id": None},
                                  {"media_file_id": "f3", "media_type": "movie", "title": "Old", "tmdb_id": 1}], "next_after": None}],
                 "2": [{"items": [{"media_file_id": "f2", "media_type": "tv", "title": "Andor", "tmdb_id": 83867, "season_number": 1, "episode_number": 4, "tmdb_episode_id": 7}], "next_after": None}]}
        items, seen = self.run_source("tofa", {"url": "http://tofa:1/", "api_key": "k"}, [
            ("/users/me/watch-state", state), ("/users/me/watchlist", {"items": [{"media_type": "movie", "tmdb_id": 11645, "title": "Ran", "year": 1985, "added_at": "2026-11-04T00:00:00Z"}], "total_pages": 1}),
            ("/api/v1/libraries", [{"id": "1", "media_type": "movie"}, {"id": "2", "media_type": "tv"}, {"id": "3", "media_type": "other"}]),
            ("/media/files", lambda u, p, b: files[p["library_id"]][1 if p.get("after") else 0])], since=T("2026-01-01"), undated=False)
        self.assertEqual(brief(items), [("watched", "movie", None, None, None, "2026-11-02"), ("watched", "tv", 1, 4, None, "2026-11-03"), ("watchlist", "movie", None, None, None, "2026-11-04")])
        self.assertEqual((items[0]["ids"], items[1]["numbering"]), ({"tmdb": "949", "imdb": "tt0113277"}, "tmdb"))

    def test_floppy(self):
        pages = [{"results": [{"media_type": "episode", "source": "tvdb", "media_id": "81189", "ids": {"tmdb": "1396"}, "season_number": 1, "episode_number": 2, "watched": True, "watched_at": "2026-11-02T00:00:00Z"},
                              {"media_type": "movie", "source": "tmdb", "media_id": "949", "ids": {}, "watched": False, "watched_at": None}], "has_more": True, "after": "x"},
                 {"results": [{"media_type": "movie", "source": "tmdb", "media_id": "11645", "ids": {}, "watched": True, "watched_at": None},
                              {"media_type": "game", "source": "igdb", "media_id": "1", "watched": True, "watched_at": None}], "has_more": False, "after": None}]
        entry = lambda kind, src, mid, **more: {"item": {"media_type": kind, "source": src, "media_id": mid, "title": "T", "ids": {}}, "created_at": "2026-11-05T00:00:00Z", **more}  # noqa: E731
        routes = [("/sync/bootstrap", {"snapshots": {"watched": "/api/v1/sync/snapshot/?context=c&resource=watched"}}), ("/sync/snapshot", lambda u, p, b: pages[1 if p.get("after") else 0]),
                  ("rated", {"results": [entry("tv", "tmdb", "1396", score=9.0, scored_at="2026-11-03T00:00:00Z"), entry("movie", "tmdb", "949", score=7.5, scored_at=None), entry("book", "x", "1", score=5)], "pagination": {"next": None}}),
                  ("status", {"results": [entry("movie", "tmdb", "550"), entry("anime", "mal", "1")], "pagination": {"next": None}})]
        items, _ = self.run_source("floppy", {"url": "http://f", "api_key": "k"}, routes)
        self.assertEqual(brief(items), [("watched", "tv", 1, 2, None, "2026-11-02"), ("watched", "movie", None, None, None, None), ("rating", "tv", None, None, 9.0, "2026-11-03"),
                                        ("rating", "movie", None, None, 7.5, None), ("watchlist", "movie", None, None, None, "2026-11-05")])
        self.assertEqual((items[0]["ids"], items[0]["numbering"], items[3]["key"]), ({"tvdb": "81189", "tmdb": "1396"}, "tvdb-default", "rating:tmdb:movie:949"))

    def test_scrob(self):
        show = {"type": "episode", "show_title": "Andor", "show_tmdb_id": 83867, "season_number": 1, "episode_number": 4}
        pages = {1: {"results": [{"media": {**show}, "watched_at": "2026-11-02T00:00:00+00:00"}, {"media": {"type": "movie", "title": "Heat", "tmdb_id": 949, "release_date": "1995-12-15"}, "watched_at": "2020-01-01T00:00:00"}], "total_pages": 3}}
        routes = [("/api/proxy/history", lambda u, p, b: pages[p["page"]]),
                  ("/ratings", {"results": [{"media": {"type": "series", "title": "Andor", "tmdb_id": 83867}, "season_number": None, "episode_order": None, "rating": 9.0, "rated_at": "2026-11-03T00:00:00"},
                                            {"media": {"type": "series", "title": "Andor", "tmdb_id": 83867}, "season_number": 1, "episode_order": None, "rating": 2.0, "rated_at": "2026-11-03T00:00:00"}]}),
                  ("/lists/watchlist", {"id": 7}), ("/lists/7", {"items": [{"added_at": "2026-11-04T00:00:00", "media": {"type": "movie", "title": "Ran", "tmdb_id": 11645, "season_number": None}}]})]
        items, seen = self.run_source("scrob", {"url": "http://s:7330", "api_key": "k"}, routes, since=T("2026-01-01"), undated=False)  # page 2 isn't asked for
        self.assertEqual(brief(items), [("watched", "tv", 1, 4, None, "2026-11-02"), ("rating", "tv", None, None, 9.0, "2026-11-03"), ("watchlist", "movie", None, None, None, "2026-11-04")])

    def test_punchplay(self):
        refreshed = []

        def refresh(url, params, body):
            refreshed.append(body["refresh_token"])
            return {"access_token": "a", "refresh_token": f"r{len(refreshed)}", "expires_in": 3600}
        ep = {"type": "episode", "tmdbId": 5, "showTmdbId": 37854, "title": "One Piece", "season": 1, "episode": 62, "sourceSeason": 2, "sourceEpisode": 62, "watchedAt": "2026-11-02T00:00:00Z"}
        routes = [("/auth/refresh", refresh),
                  ("/me/history", lambda u, p, b: {"items": [{"type": "movie", "tmdbId": 949, "title": "Heat", "year": 1995, "watchedAt": "2026-11-09T00:00:00Z", "dateUnknown": True}], "nextCursor": None} if p.get("cursor") else {"items": [ep], "nextCursor": "c"}),
                  ("/me/ratings", {"items": [{"kind": "show", "tmdbId": 1396, "title": "Breaking Bad", "year": 2008, "rating": 9, "ratedAt": "2026-11-03T00:00:00Z"}], "hasMore": False}),
                  ("/me/watch-status", {"items": [{"kind": "movie", "tmdbId": 11645, "title": "Ran", "year": 1985, "updatedAt": "2026-11-04T00:00:00Z"}], "hasMore": False})]
        src = {"client_id": "c", "refresh_token": "first"}
        with mock.patch.object(sources, "TOKENS_FILE", f"{tempfile.mkdtemp()}/tokens.json"), mock.patch.dict(sources.ACCESS, clear=True):
            items, _ = self.run_source("punchplay", src, routes)
            self.run_source("punchplay", src, routes)  # the same access token still works
            sources.ACCESS.clear()  # a restart, or an hour later
            self.run_source("punchplay", src, routes)
            self.assertEqual(oct(os.stat(sources.TOKENS_FILE).st_mode)[-3:], "600")
        self.assertEqual(refreshed, ["first", "r1"], "each refresh uses the newest sign-in")
        self.assertEqual(brief(items), [("watched", "tv", 2, 62, None, "2026-11-02"), ("watched", "movie", None, None, None, None), ("rating", "tv", None, None, 9.0, "2026-11-03"), ("watchlist", "movie", None, None, None, "2026-11-04")])

    def test_nuvio(self):
        rows = [{"content_id": "tt0388629", "content_type": "series", "title": "One Piece - S2E62", "season": 2, "episode": 62, "watched_at": 1793577600000},
                {"content_id": "tt0388629", "content_type": "series", "title": "One Piece", "season": None, "episode": None, "watched_at": 1793577600000},  # the whole show, marked
                {"content_id": "kitsu:12", "content_type": "series", "title": "S1E5", "season": None, "episode": 5, "watched_at": 1793577600000}]
        film = {"content_id": "tmdb:949", "content_type": "movie", "title": "Heat", "watched_at": 1793664000000}
        library = [{"content_id": "tt0089881", "content_type": "movie", "name": "Ran", "release_info": "1985", "added_at": 1793750400000},
                   {"content_id": "tt0903747", "content_type": "series", "name": "Breaking Bad", "status": "watching", "added_at": 1793750400000}]
        asked = []

        def history(url, params, body):
            asked.append((body["p_profile_id"], body["p_page"]))
            return [film] * 500 if body["p_page"] == 1 else rows
        routes = [("grant_type=refresh_token", {"access_token": "a", "refresh_token": "r1", "expires_in": 604800}), ("sync_pull_watched_items", history), ("sync_pull_library", library)]
        with mock.patch.object(sources, "TOKENS_FILE", f"{tempfile.mkdtemp()}/tokens.json"), mock.patch.dict(sources.ACCESS, clear=True):
            items, _ = self.run_source("nuvio", {"refresh_token": "first", "profile": "2"}, routes)
        self.assertEqual(asked, [(2, 1), (2, 2)])
        self.assertEqual((items[0]["ids"], items[0]["name"]), ({"tmdb": "949"}, "Heat"))
        self.assertEqual([(i["ids"], i["name"], i.get("numbering")) for i in items[500:]], [({"imdb": "tt0388629"}, "One Piece", None), ({"kitsu": "12"}, None, "anidb"), ({"imdb": "tt0089881"}, "Ran", None)])
        self.assertEqual(brief(items[500:]), [("watched", "tv", 2, 62, None, "2026-11-02"), ("watched", "tv", 1, 5, None, "2026-11-02"), ("watchlist", "movie", None, None, None, "2026-11-04")])

    def connect(self, service, given, routes, picked=None):
        shown = []
        call, _ = answers(routes)
        with mock.patch.object(sources, "call", call), mock.patch.dict(sources.ACCESS, clear=True), mock.patch.object(sources, "TOKENS_FILE", f"{tempfile.mkdtemp()}/tokens.json"):
            src = sources.connect(service, given, lambda url, code: shown.append((url, code)), lambda q, options, url=None: shown.append((url, options)) or picked, lambda s: None)
        return src, shown

    def test_connect(self):
        """What's typed in, or the sign-in's answer, as it goes into config.toml, once the app has answered."""
        src, _ = self.connect("tautulli", {"url": " http://t:8181/ ", "api_key": " k "}, [("get_history", {"response": {"result": "success", "data": {"data": []}}})])
        self.assertEqual(src, {"type": "tautulli", "url": "http://t:8181", "api_key": "k", "user": ""})
        session = ("auth/v1/token", {"access_token": "a", "refresh_token": "r"})
        src, shown = self.connect("nuvio", {"email": "a@b.c", "password": " secret "}, [session, ("sync_pull_profiles", [{"profile_index": 1, "name": "Jay"}, {"profile_index": 2, "name": "Sam"}]), ("sync_pull", [])], "2")
        self.assertEqual((src, shown), ({"type": "nuvio", "profile": "2", "refresh_token": "r"}, [(None, {"1": "Jay", "2": "Sam"})]))
        pins = iter([{}, {"access_token": "t"}])
        src, shown = self.connect("simkl", {"client_id": "c"}, [("/oauth/pin/", lambda u, p, b: next(pins)), ("/oauth/pin", {"user_code": "ABC"}), ("simkl", {})])
        self.assertEqual((src, shown), ({"type": "simkl", "client_id": "c", "access_token": "t"}, [("https://simkl.com/pin", "ABC")]))
        src, _ = self.connect("tmdb", {"read_token": "r"}, [("auth/access_token", {"account_id": "u", "access_token": "t"}), ("request_token", {"request_token": "q"}), ("/4/account", {"results": [], "total_pages": 1})])
        self.assertEqual(src, {"type": "tmdb", "account_id": "u", "access_token": "t"})

    def test_connect_says_what_is_wrong(self):
        def fail(e):
            def reply(*_):
                raise e
            return reply
        typed = {"url": "http://t", "api_key": "k"}
        for given, error, said in ((typed, sources.urllib.error.HTTPError("", 401, "", {}, None), "didn't accept"), (typed, sources.urllib.error.URLError("no route"), "Can't reach Tautulli"),
                                   (typed, json.JSONDecodeError("", "<html>", 0), "didn't answer like Tautulli"), (typed, KeyError("x"), "didn't answer like Tautulli"),
                                   ({"url": "file:///etc/passwd", "api_key": "k"}, None, "address looks like"), ({"url": "http://t"}, None, "Fill in: API key")):
            with self.subTest(said), self.assertRaisesRegex(ValueError, said):
                self.connect("tautulli", given, [("t", fail(error))])

    def test_forms(self):
        for service in sources.NEEDS:
            self.assertTrue(sources.form(service) and sources.NAMES[service] and sources.FETCH[service])


class Sending(unittest.TestCase):
    """bot.sync_profile with a source's items: undated ones go once, and the first pass of import = "none" sends none."""

    def setUp(self):
        d = tempfile.mkdtemp()
        self.patches = [mock.patch.object(bot, "STATE", f"{d}/state.json"), mock.patch.object(bot, "EVENTS", []), mock.patch.dict(bot.LINKS, clear=True), mock.patch.dict(bot.LIBRARY, clear=True), mock.patch.object(bot, "RESTORED", set()),
                        mock.patch.object(bot, "STATUS", {"sources": {}, "syncing": None, "next_sync": None})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def run_pass(self, items, imp, state):
        sent = []

        def send(url, key, play, dry_run, look=False):
            sent.append((play["kind"], play.get("score")))
            return ("rated" if play["kind"] == "rating" else "listed"), "", "m1", {"saved": True}
        prof = {"name": "me", "import": imp, "metadb_api_key": "mdb_x", "sources": [{"type": "tmdb", "account_id": "a", "access_token": "t"}]}
        with mock.patch.dict(bot.FETCH, {"tmdb": lambda src, since, undated: [dict(i) for i in items]}), mock.patch.object(bot, "send", send):
            bot.sync_profile({"watchlink_url": "http://w"}, prof, state, False)
        return sent

    def test_earlier_plays_are_explained_once(self):
        play = lambda n, at: {"media": "tv", "ids": {"Tvdb": "1"}, "name": "Ninjago", "label": f"Ninjago S15E{n}", "at": T(at), "season": 15, "episode": n}  # noqa: E731
        history, sent, asked = [play(17, "2024-07-19"), play(18, "2024-07-20"), play(19, "2025-03-01")], [], []

        def fetch(src, since, undated):
            asked.append(since)
            return [dict(p) for p in history if p["at"] > since]

        def send(url, key, p, dry_run, look=False):
            sent.append((p["episode"], look))
            if p["episode"] == 17:
                return "not_counted", "a special", "t1", {"title": "Ninjago", "matched": {"title_by": "tvdb", "tvdb": 1}}
            return "logged", "", "t1", {"title": "Ninjago", "matched": {"title_by": "tvdb", "tvdb": 1, "episode_by": "title", "season": 16, "episode": p["episode"]}}
        prof = {"name": "me", "import": "all", "metadb_api_key": "mdb_x", "sources": [{"type": "plex", "url": "http://plex", "token": "t"}]}
        sid, now = "me:plex:http://plex", bot.iso(datetime.now(timezone.utc) + timedelta(hours=1))
        state = {sid: {"cursor": "2025-01-01T00:00:00Z", "undated": False, "ticks": True, "retried": now}}
        with mock.patch.dict(bot.FETCH, {"plex": fetch}), mock.patch.object(bot, "send", send), mock.patch.object(bot, "log"), \
                mock.patch.object(bot, "LINKS_FILE", f"{tempfile.mkdtemp()}/links.json"):
            bot.sync_profile({"watchlink_url": "http://w"}, prof, state, True)
            self.assertEqual((sent, bot.LINKS), ([(19, False)], {}), "a preview records nothing")
            sent.clear(), bot.EVENTS.clear()
            bot.sync_profile({"watchlink_url": "http://w"}, prof, state, False)
            self.assertEqual(sent, [(19, False), (18, True), (17, True)], "the new one is sent; earlier ones are only looked at")
            self.assertEqual(state[sid]["cursor"], "2025-03-01T00:00:00Z")
            self.assertEqual([e["label"] for e in bot.EVENTS], ["Ninjago S15E19"], "looking isn't in History")
            sent.clear(), asked.clear()
            bot.sync_profile({"watchlink_url": "http://w"}, prof, state, False)
            self.assertEqual((sent, len(asked)), ([], 1), "once")
            bot.save_links()
            saved = json.loads(json.dumps(bot.LINKS))
            bot.LINKS.clear()
            bot.load_links()
            self.assertEqual(bot.LINKS, saved)
            bot.LINKS.clear()  # 1.1.0's list put titles with the same name together: kept until it's looked up again
            with open(bot.LINKS_FILE, "w") as f:
                json.dump({sid: {"tv:Ninjago": {k: v for k, v in saved[sid]["tv:Ninjago:"].items() if k != "server_year"}}}, f)
            bot.load_links()
            self.assertEqual(len(bot.LINKS[sid]["tv:Ninjago"]["plays"]), 3, "an update never empties the list")
            state[sid]["linked"] = True
            bot.LIBRARY.clear()  # lost: an update used to stop the container before it was saved
            bot.sync_profile({"watchlink_url": "http://w"}, prof, state, False)
            self.assertEqual((sorted(e for e, _ in sent), {look for _, look in sent}, list(bot.LINKS[sid]), state[sid]["linked"]), ([17, 18, 19], {True}, ["tv:Ninjago:"], 3))
            self.assertEqual((list(bot.LIBRARY), bot.LIBRARY["t1"]["plays"]), (["t1"], 3), "put back")
        title = saved[sid]["tv:Ninjago:"]
        self.assertEqual((title["id"], title["title_by"], title["ids"], title["links"]), ("t1", "tvdb", {"tvdb": "1"}, {"tvdb": 1}))
        self.assertEqual([(k[-2:], p["season"], p["by"], p["why"]) for k, p in title["plays"].items()],
                         [("19", 16, "title", ""), ("18", 16, "title", ""), ("17", None, None, "a special")])

    def test_a_stopped_sync_carries_on(self):
        play = lambda n: {"media": "movie", "ids": {}, "name": f"Film {n}", "label": f"Film {n}", "at": T(f"2024-01-0{n}"), "year": 2000}  # noqa: E731
        sent, down = [], [3]

        def send(url, key, p, dry_run, look=False):
            if look or p["label"] == f"Film {down[0]}":
                raise bot.Unreachable("MetaDB's API answered 502.")
            sent.append(p["label"][-1])
            return "logged", "", "m1", {"title": p["name"], "matched": {}}
        prof = {"name": "me", "import": "all", "metadb_api_key": "mdb_x", "sources": [{"type": "plex", "url": "http://plex", "token": "t"}]}
        sid = "me:plex:http://plex"
        state = {sid: {"cursor": "2025-01-01T00:00:00Z", "undated": False}}  # an update that looks back for older ticks
        fetch = lambda src, since, undated: [play(n) for n in (1, 2, 3, 4)] if src.get("ticks_since") or since.year < 2025 else []  # noqa: E731
        with mock.patch.dict(bot.FETCH, {"plex": fetch}), mock.patch.object(bot, "send", send), mock.patch.object(bot, "log"):
            for expected in (["1", "2"], [], ["3", "4"], []):
                bot.sync_profile({"watchlink_url": "http://w"}, prof, state, False)
                self.assertEqual(sent, expected, "only what's left, and nothing twice")
                sent.clear()
                if expected == []:
                    down[0] = 0
        self.assertTrue(state[sid]["ticks"], "done, even though explaining the matches failed afterwards")

    def test_a_season_numbered_by_hand(self):
        sent = []

        def send(url, key, p, dry_run, look=False):
            sent.append((p["label"], p["season"], p["episode"], p.get("span"), bot.iso(p["at"])))
            return ("uncountable", "a special", "t1", {}) if p["episode"] == 25 else ("logged", "", "t1", {"title": "Ah", "matched": {"season": 1, "episode": p["episode"], "episode_by": "number"}})
        prof = {"name": "me", "import": "all", "metadb_api_key": "mdb_x", "sources": [{"type": "plex", "url": "http://plex", "token": "t"}]}
        sid, old = "me:plex:http://plex", {"result": "logged", "watched": "2024-01-01T00:00:00Z"}
        bot.LINKS[sid] = {f"tv:Ah:{y}": {"media": "tv", "name": "Ah", "server_year": y, "ids": {"tvdb": "1"}, "id": "t1", "title_by": "tvdb",
                                         "plays": {f"Ah S{n}": dict(old) for n in ("01E01", "02E03-E04", "02E25")}} for y in (2005, 1993)}
        state = {sid: {"cursor": "2025-01-01T00:00:00Z", "undated": False, "ticks": True, "linked": 3, "retried": "2999-01-01T00:00:00Z"}}
        match = {"name": "Ah", "media": "tv", "id": "t1", "year": 2005, "on_season": 2, "numbering": "tvdb-default"}
        now, picked = bot.iso(datetime.now(timezone.utc) - timedelta(seconds=1)), [match]
        with mock.patch.dict(bot.FETCH, {"plex": lambda *a: []}), mock.patch.object(bot, "send", send), mock.patch.object(bot, "log"), mock.patch.dict(bot.RETRY, clear=True), \
                mock.patch.object(bot, "RETRY_FILE", f"{tempfile.mkdtemp()}/retry.json"), mock.patch.dict(bot.MATCHED, {"at": now, "seasons": [(now, match)]}), \
                mock.patch.object(bot, "load_matches", lambda: picked):
            for expected in ([("Ah S02E03-E04", 2, 3, 1, "2024-01-01T00:00:00Z"), ("Ah S02E25", 2, 25, 0, "2024-01-01T00:00:00Z")], []):
                bot.sync_profile({"watchlink_url": "http://w"}, prof, state, False)
                self.assertEqual(sent, expected, "that season of that show, once")
                sent.clear()
            show = {**match, "on_season": 0, "numbering": "tmdb"}
            picked.append(show)
            bot.MATCHED["seasons"] = [(now, show)]
            self.assertEqual([p["label"] for p in bot.season_again(sid, "")], ["Ah S01E01"], "the whole show, but for the season with its own pick")
            picked.remove(show)
            self.assertEqual(bot.season_again(sid, ""), [], "taken back before it was sent")
        self.assertEqual([(e["label"], e["result"]) for e in bot.EVENTS], [("Ah S02E25", "uncountable")], "no second Logged in History")
        moved = bot.LINKS[sid]["tv:Ah:2005"]
        self.assertEqual((moved["title_by"], moved["plays"]["Ah S02E03-E04"]["by"]), ("tvdb", "number"))

        body = []

        def urlopen(req, timeout=None):
            body.append((req.full_url, json.loads(req.data)))
            return io.BytesIO(b'{"id": "t1", "progress": 3, "matched": {"title_by": "metadb"}}')
        play = {"media": "tv", "name": "Ah", "year": 2005, "label": "Ah S02E03", "season": 2, "episode": 3, "ids": {"tvdb": "1"}, "aired": "2006-04-20", "numbering": "tmdb", "at": None}
        whole = {"name": "Ah", "media": "tv", "id": "t9"}
        for matches, url, by in (([match], "t1", None), ([whole, match], "t9", "hand")):
            with mock.patch.object(bot.urllib.request, "urlopen", urlopen), mock.patch.object(bot, "load_matches", lambda: matches), mock.patch.object(bot, "log"):
                answer = bot.send("http://w", "k", play, False)[3]
            self.assertEqual((body[-1][0].rsplit("/", 1)[1], body[-1][1]["numbering"], "aired" in body[-1][1], answer["matched"].get("title_by")), (url, "tvdb-default", False, by))
        self.assertIsNone(bot.pinned({**play, "season": 1, "label": "Ah S01E03"}, [match]), "only that season")
        show = {**match, "on_season": 0, "numbering": "tmdb"}
        self.assertEqual([bot.pinned({**play, "season": s, "label": ""}, [show, match])["numbering"] for s in (1, 2)], ["tmdb", "tvdb-default"], "the season's own pick first")

    def test_an_update_in_the_middle_of_a_sync_loses_nothing(self):
        d = tempfile.mkdtemp()
        with open(f"{d}/config.toml", "w") as f:
            f.write('watchlink_url = "http://w"\n[[profiles]]\nname = "me"\nmetadb_api_key = "mdb_x"\n[[profiles.sources]]\ntype = "plex"\nurl = "http://p"\ntoken = "t"\n')
        code = """if 1:
            import bot, time
            from datetime import datetime, timezone
            films = [{"media": "movie", "ids": {}, "name": f"Film {i}", "label": f"Film {i}", "year": 2000, "at": datetime(2024, 1, i, tzinfo=timezone.utc)} for i in range(1, 29)]
            def send(url, key, p, dry_run, look=False):
                if p["label"] == "Film 4":
                    print("ready", flush=True)
                    time.sleep(30)
                return "logged", "", p["label"], {"title": p["name"], "matched": {}}
            bot.log, bot.send, bot.matcher, bot.FETCH["plex"] = lambda m: None, send, lambda cfg: "http://w", lambda src, since, undated: films
            bot.main(["--once"])"""
        env = {**os.environ, "WATCHLINK_CONFIG": f"{d}/config.toml", "WATCHLINK_STATE": f"{d}/state.json"}
        with subprocess.Popen([sys.executable, "-c", code], cwd=Path(bot.__file__).parent, env=env, stdout=subprocess.PIPE) as p:
            p.stdout.readline()
            p.terminate()  # what stopping the container does
            self.assertEqual(p.wait(10), 0)
        saved = {f: json.loads(Path(d, f).read_text()) for f in ("state.json", "events.json", "library.json", "links.json")}
        self.assertEqual(saved["state.json"]["me:plex:http://p"]["cursor"], "2024-01-03T00:00:00Z")
        self.assertEqual([len(saved["events.json"]), len(saved["library.json"]), len(saved["links.json"]["me:plex:http://p"])], [3, 3, 3])

    def test_a_blip_is_waited_out(self):
        answers, waited = [502, OSError("reset"), 200], []

        def urlopen(req, timeout=None):
            a = answers.pop(0) if answers else 502
            if isinstance(a, OSError):
                raise a
            if a != 200:
                raise bot.urllib.error.HTTPError("u", a, "", {}, io.BytesIO(b'{"error": {"message": "MetaDB\'s API answered 502."}}'))
            return io.BytesIO(b'{"id": "m1", "progress": 1}')
        film = {"media": "movie", "ids": {"tmdb": "1"}, "name": "Heat", "label": "Heat", "at": None}
        with mock.patch.object(bot.urllib.request, "urlopen", urlopen), mock.patch.object(bot.time, "sleep", waited.append), mock.patch.object(bot, "log"), \
                mock.patch.object(bot, "load_matches", lambda: []):
            self.assertEqual((bot.send("http://w", "k", film, False)[0], waited), ("logged", [5, 15]))
            waited.clear()
            with self.assertRaisesRegex(bot.Unreachable, "answered 502"):
                bot.send("http://w", "k", film, False)
            self.assertEqual(waited, [5, 15, 30, 60], "a real outage stops the sync")

    def test_unplaced_plays_are_retried(self):
        d = tempfile.mkdtemp()
        old, wrong = T("2024-07-19T22:41"), "TMDB doesn't list that episode"
        play = lambda n, at: {"media": "tv", "ids": {"tvdb": "1"}, "name": "Ninjago", "label": f"Ninjago S15E{n}", "at": at, "season": 15, "episode": n}  # noqa: E731
        history = [play(16, old), play(17, old), play(18, old), play(19, T("2025-03-01"))]
        placed, sent, asked = {19}, [], []

        def fetch(src, since, undated):
            asked.append(since)
            return [dict(p) for p in history if p["at"] > since]

        def send(url, key, p, dry_run, look=False):
            sent.append(p["episode"])
            return ("logged", "", "t1", {}) if p["episode"] in placed else ("not_counted", wrong, "t1", {})
        prof = {"name": "me", "import": "none", "metadb_api_key": "mdb_x", "sources": [{"type": "plex", "url": "http://plex", "token": "t"}]}
        sid = "me:plex:http://plex"

        def sync(state, dry_run=False):
            sent.clear(), asked.clear()
            bot.sync_profile({"watchlink_url": "http://w"}, prof, state, dry_run)
            return list(sent)
        event = lambda n, result: {"source": sid, "label": f"Ninjago S15E{n}", "watched": bot.iso(old), "result": result}  # noqa: E731
        later = lambda **k: bot.iso(datetime.now(timezone.utc) + timedelta(**k))  # noqa: E731
        with mock.patch.dict(bot.FETCH, {"plex": fetch}), mock.patch.object(bot, "send", send), mock.patch.object(bot, "log"), \
                mock.patch.object(bot, "RETRY_FILE", f"{d}/retry.json"), mock.patch.dict(bot.RETRY, clear=True), \
                mock.patch.object(bot, "BUILD", "1"):
            # An install from before retries existed: its History says 17 and 18 failed. The update can place 17.
            bot.EVENTS[:] = [event(16, "logged"), event(17, "not_counted"), event(18, "not_counted")]
            state = {sid: {"cursor": "2025-01-01T00:00:00Z", "undated": False, "ticks": True, "linked": 3}}
            placed.add(17)
            self.assertEqual(sync(state, dry_run=True), [19], "a preview retries nothing")
            self.assertEqual(sync(state), [19, 17, 18], "the new one, then what failed; not 16, which was logged")
            self.assertEqual([(e["label"][-2:], e["result"]) for e in bot.EVENTS if e["label"][-2:] in ("17", "18")], [("18", "not_counted"), ("17", "logged")],
                             "17's old failure is gone from History, and 18's isn't repeated")
            self.assertEqual(state[sid]["cursor"], "2025-03-01T00:00:00Z", "an old play doesn't move it back")
            self.assertEqual(sync(state), [], "not at every check")

            with mock.patch.dict(bot.MATCHED, {"at": later(seconds=5)}), mock.patch.object(bot, "load_matches", lambda: [
                    {"name": "Ninjago", "media": "tv", "id": "t1", "label": "Ninjago S15E99", "season": 1, "episode": 1}]):
                self.assertEqual(sync(state), [], "a match for another episode doesn't resend this one")
            state[sid].pop("matched")
            with mock.patch.dict(bot.MATCHED, {"at": later(seconds=5)}), mock.patch.object(bot, "load_matches", lambda: [
                    {"name": "Ninjago", "media": "tv", "id": "t1", "label": "Ninjago S15E18", "season": 16, "episode": 18}]):
                self.assertEqual(sync(state), [18], "matched by hand: sent at once")

            bot.RETRY.clear()
            bot.load_retry()  # a restart: only the files are left
            self.assertEqual(sync(state), [], "a restart alone retries nothing")
            bot.BUILD = "2"
            aged = lambda: [p.update(tried="2025-01-01T00:00:00Z") for p in bot.RETRY[sid].values()]  # noqa: E731
            aged()
            self.assertEqual(sync(state), [18], "an update does")
            self.assertEqual(len(asked), 1, "the history isn't read again for it")
            self.assertEqual(sync(state), [])
            aged()
            state[sid]["retried"] = later(days=-1, minutes=-1)
            placed.add(18)
            self.assertEqual(sync(state), [18], "a day later")
            self.assertEqual(bot.RETRY[sid], {})
            state[sid]["retried"] = later(days=-2)
            self.assertEqual(sync(state), [], "placed: done with")

            history.append(play(20, T("2025-03-02")))
            why = lambda: [e["result"] for e in bot.EVENTS if e["label"][-2:] == "20"]  # noqa: E731
            sync(state)
            for result, expected in ("unaired", ["unaired"]), ("unaired", ["unaired"]), ("uncountable", ["uncountable"]), ("logged", ["logged"]):
                state[sid]["retried"] = later(days=-2)
                aged()
                with mock.patch.object(bot, "send", lambda *a, **k: (result, "", "t1", {})):
                    sync(state)
                self.assertEqual(why(), expected, "History follows: not counted, then unaired, then logged")

    def test_a_stopped_retry_carries_on(self):
        d, sid, tried = tempfile.mkdtemp(), "me:plex:http://plex", []
        prof = {"name": "me", "metadb_api_key": "mdb_x", "sources": [{"type": "plex", "url": "http://plex", "token": "t"}]}
        waiting = {str(n): {"media": "movie", "ids": {}, "name": str(n), "label": str(n), "key": str(n), "value": 1, "at": None} for n in range(6)}

        def send(url, key, p, dry_run, look=False):
            if len(tried) % 4 == 3:  # the container is stopped
                tried.append("stop")
                raise SystemExit
            tried.append(p["label"])
            return "skipped", "no such title", None, None
        with mock.patch.dict(bot.FETCH, {"plex": lambda *a: []}), mock.patch.object(bot, "send", send), mock.patch.object(bot, "log"), \
                mock.patch.multiple(bot, BUILD="1", STATE=f"{d}/state.json", RETRY_FILE=f"{d}/retry.json", EVENTS_FILE=f"{d}/events.json",
                                    LIBRARY_FILE=f"{d}/library.json", LINKS_FILE=f"{d}/links.json"), mock.patch.dict(bot.RETRY, {sid: waiting}, clear=True):
            bot.save_state({sid: {"cursor": "2025-01-01T00:00:00Z", "undated": False, "ticks": True, "linked": 3, "retried": "2025-01-01T00:00:00Z"}})
            for _ in range(3):
                try:
                    bot.run_pass({"watchlink_url": "http://w", "profiles": [prof]}, bot.load_state(), False)
                except SystemExit:
                    pass
                bot.RETRY.clear()
                bot.load_retry()
        self.assertEqual(tried, ["0", "1", "2", "stop", "3", "4", "5"], "each once, however often it's stopped")

    def test_a_cut_off_answer_is_no_crash(self):
        def cut(*a, **k):
            raise http.client.IncompleteRead(b"{")
        prof = {"name": "me", "metadb_api_key": "mdb_x", "sources": [{"type": "plex", "url": "http://plex", "token": "t"}]}
        with mock.patch.dict(bot.FETCH, {"plex": cut}), mock.patch.object(bot, "log"):
            bot.sync_profile({"watchlink_url": "http://w"}, prof, {}, True)
        with mock.patch("urllib.request.urlopen", cut), mock.patch("time.sleep"), mock.patch.object(bot, "log"), self.assertRaises(bot.Unreachable):
            bot.send("http://w", "mdb_x", {"media": "movie", "ids": {"tmdb": "1"}, "name": "A", "label": "A", "at": None}, False)

    def test_a_broken_state_file_is_put_aside(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(bot, "STATE", f"{d}/state.json"), mock.patch.object(bot, "log"):
            open(bot.STATE, "w").close()
            self.assertEqual(bot.load_state(), {})
            self.assertEqual(os.listdir(d), ["state.json.broken"])

    def test_once_and_on_change(self):
        items = [sources.listed("movie", {"tmdb": "1"}, "A", None, None, key="movie:1"),
                 sources.rating("movie", {"tmdb": "2"}, "B", None, 7.0, None, key="movie:2")]
        state = {}
        self.assertEqual(self.run_pass(items, "all", state), [("watchlist", None), ("rating", 7.0)])
        self.assertEqual(self.run_pass(items, "all", state), [], "nothing changed: nothing sent")
        items[1] = sources.rating("movie", {"tmdb": "2"}, "B", None, 8.0, None, key="movie:2")
        self.assertEqual(self.run_pass(items, "all", state), [("rating", 8.0)], "a new score goes")

    def test_import_none_starts_from_now(self):
        items = [sources.listed("movie", {"tmdb": "1"}, "A", None, None, key="movie:1")]
        state = {}
        self.assertEqual(self.run_pass(items, "none", state), [])
        items.append(sources.listed("movie", {"tmdb": "3"}, "C", None, None, key="movie:3"))
        self.assertEqual(self.run_pass(items, "none", state), [("watchlist", None)], "added since: sent")


if __name__ == "__main__":
    unittest.main()
