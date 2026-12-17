import json
import sys
import unittest
from unittest import mock
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot  # noqa: E402
import server  # noqa: E402

GOT = {"seasons": [{"season_number": 0, "episode_count": 5}, {"season_number": 1, "episode_count": 10},
                   {"season_number": 2, "episode_count": 10}], "number_of_episodes": 20, "episode_run_time": [57], "tmdb_id": 1399}


class Units(unittest.TestCase):
    def test_episode_number(self):
        self.assertEqual(server.episode_number(GOT, 1, 1), 1)
        self.assertEqual(server.episode_number(GOT, 2, 3), 13)
        self.assertEqual(server.episode_number(GOT, 0, 2), 0, "specials aren't counted")

    def test_facts(self):
        self.assertEqual(server.facts("tv", GOT, 2, 10), (20, 20, 57))
        self.assertEqual(server.facts("tv", GOT, 3, 1)[0], 0, "a season TMDB doesn't have: not counted, not completed")
        self.assertEqual(server.facts("tv", GOT, 2, 11)[0], 0, "past the season's end")
        self.assertEqual(server.facts("tv", GOT, 1, 15)[0], 15, "season 1 past its end: numbered from the start")
        self.assertEqual(server.facts("tv", GOT, 1, 21)[0], 0, "but not past the show's end")
        self.assertEqual(server.facts("tv", GOT, 2, 5, span=1)[0], 16, "S02E05-E06 in one file")
        self.assertEqual(server.facts("tv", GOT, 2, 10, span=3)[0], 20, "a span past the end stops at the end")
        self.assertEqual(server.facts("tv", GOT, 0, 1)[0], 0, "specials")
        self.assertEqual(server.facts("movie", {"runtime": 139}, 0, 0), (1, 1, 139))

    def test_read_play(self):
        s, e, at = server.read_play("tv", {"season": 2, "episode": 5, "watched_at": "2025-01-02T20:00:00Z"})
        self.assertEqual((s, e, at), (2, 5, datetime(2025, 1, 2, 20, tzinfo=timezone.utc)))
        for bad in ({"season": 1}, {"season": 1, "episode": 1.5}, {"season": True, "episode": 1},
                    {"season": 1, "episode": float("nan")}, {"season": 1, "episode": 1, "watched_at": "yesterday"},
                    {"season": 1, "episode": 1, "watched_at": "2025-01-02T20:00:00"}):
            with self.assertRaises(server.Fail, msg=bad):
                server.read_play("tv", bad)
        future = server.read_play("movie", {"watched_at": "2999-01-01T00:00:00Z"})[2]
        self.assertLessEqual(future, datetime.now(timezone.utc), "a clock running fast counts as now")

    def test_is_anime(self):
        anim = [{"id": 16, "name": "Animation"}]
        self.assertTrue(server.is_anime({"genres": anim, "original_language": "ja"}))
        self.assertTrue(server.is_anime({"genres": anim, "original_language": "en", "origin_country": ["JP"]}))
        self.assertFalse(server.is_anime({"genres": anim, "original_language": "en", "origin_country": ["US"]}), "Western animation")
        self.assertFalse(server.is_anime({"genres": [{"id": 18, "name": "Drama"}], "original_language": "ja"}), "Japanese live action")
        self.assertFalse(server.is_anime({}))

    def test_key_hash(self):  # the value MetaDB's own Go code (internal/core/auth.go hashKey) gives
        self.assertEqual(server.key_hash("mdb_test"), "mXJIBxOaARRWthwd151BY-sb39l3rgdXxaA7yUETHts")

    def test_plex_ids(self):
        self.assertEqual(bot.plex_ids({"Guid": [{"id": "imdb://tt0944947"}, {"id": "tmdb://1399"}, {"id": "tvdb://121361"}]}),
                         {"imdb": "tt0944947", "tmdb": "1399", "tvdb": "121361"})
        self.assertEqual(bot.plex_ids({"guid": "com.plexapp.agents.themoviedb://550?lang=en"}), {"tmdb": "550"})
        self.assertEqual(bot.plex_ids({"guid": "com.plexapp.agents.thetvdb://81189?lang=en"}), {"tvdb": "81189"})
        self.assertEqual(bot.plex_ids({"guid": "com.plexapp.agents.hama://anidb-23?lang=en"}), {}, "third-party agents aren't read")
        self.assertEqual(bot.plex_ids({"guid": "com.plexapp.agents.hama://tvdb-81189?lang=en"}), {})
        self.assertEqual(bot.plex_ids({"guid": "plex://movie/5d776825880197001ec967c4"}), {})

    def test_metadb_ref(self):
        self.assertEqual(bot.metadb_ref({"Tmdb": "550", "Imdb": "tt0137523"}), "550")
        self.assertEqual(bot.metadb_ref({"Imdb": "tt0137523"}), "imdb-tt0137523")
        self.assertEqual(bot.metadb_ref({"Tvdb": "81189", "Tmdb": ""}), "tvdb-81189")
        self.assertEqual(bot.metadb_ref({"AniDB": "23"}), "anidb-23", "Jellyfin's AniDB plugin")
        self.assertEqual(bot.metadb_ref({"Tmdb": "abc"}), "search")

    def test_match_aired(self):
        eps = [("2011-04-17", 1, 1, "Winter Is Coming"), ("2011-04-24", 1, 2, "The Kingsroad"),
               ("2012-04-01", 2, 1, "The North Remembers"), ("2012-04-01", 2, 2, "The Night Lands"),
               ("2012-04-08", 2, 3, "What Is Dead May Never Die"), ("", 2, 4, "No date yet"), ("2011-04-24", 0, 1, "Inside the Episode")]
        eps.sort(key=lambda e: (e[1] == 0, e[1], e[2]))  # as server.episodes keeps them
        m = server.match_aired
        self.assertEqual(m(eps, "2012-04-08", "", 1, 3), (2, 3), "AniDB-style S01E03 of the second entry")
        self.assertEqual(m(eps, "2012-04-09", "", 1, 3), (2, 3), "a day off (time zones)")
        self.assertEqual(m(eps, "2011-04-24", "", 5, 5), (1, 2), "a regular episode beats a special on the same day")
        self.assertEqual(m(eps, "2012-04-01", "the night lands!", 9, 9), (2, 2), "same day: the title decides")
        self.assertEqual(m(eps, "2012-04-01", "", 2, 2), (2, 2), "same day, no title: the same numbers")
        self.assertEqual(m(eps, "2012-04-01", "", 7, 7), (2, 1), "else the first that day")
        self.assertIsNone(m(eps, "2015-01-01", "", 1, 1))

    def test_order_map(self):
        e = lambda s, n: {"season": s, "episode": n}  # noqa: E731
        groups = [{"name": "Specials", "episodes": [e(0, 1)]}, {"name": "Season 1", "episodes": [e(1, 1), e(1, 2)]},
                  {"name": "Season 2", "episodes": [{"season": None, "episode": None}, e(2, 1)]}, {"name": "Story arcs", "episodes": [e(1, 1)]}]
        self.assertEqual(server.order_map(groups, absolute=False), {(0, 1): (0, 1), (1, 1): (1, 1), (1, 2): (1, 2), (2, 2): (2, 1)},
                         "unmatched episodes keep their place but aren't mapped; groups that aren't seasons are left out")
        self.assertEqual(server.order_map(groups[1:3], absolute=True), {(1, 1): (1, 1), (1, 2): (1, 2), (1, 4): (2, 1)}, "absolute: one long season 1")

    def test_tmdb_episode_order(self):
        d = {"tmdb_id": 1}
        with mock.patch.object(server, "tvdb_order", return_value={(3, 1): (2, 6)}), \
             mock.patch.object(server, "episodes", return_value=[("2012-05-13", 2, 7, "")]):
            self.assertEqual(server.tmdb_episode(d, "k", 3, 1, "2012-05-13", "", "tvdb-default"), (2, 6), "TheTVDB numbering: its order first")
            self.assertEqual(server.tmdb_episode(d, "k", 3, 1, "2012-05-13", "", None), (2, 7), "unknown numbering: the air date first")
            self.assertEqual(server.tmdb_episode(d, "k", 3, 1, None, "", None), (2, 6), "no air date: TheTVDB's aired order")
            self.assertIsNone(server.tmdb_episode(d, "k", 3, 1, None, "", "tmdb"), "numbered by TMDB: kept as sent")
            self.assertEqual(server.tmdb_episode(d, "k", 2, 7, "2012-05-13", "", "tvdb-default"), (2, 7), "not in the order: the air date")
            self.assertIsNone(server.tmdb_episode(d, "k", 3, 1, None, "", "anidb"), "AniDB numbering: never TheTVDB's order")

    def test_target_episode(self):  # the README examples of github.com/anibridge/anibridge-mappings
        self.assertEqual(server.target_episode("1-12", 4), 5)
        self.assertEqual(server.target_episode("13-", 0), 13)
        self.assertEqual(server.target_episode("1-6,8-13", 6), 8, "skips 7")
        self.assertEqual(server.target_episode("14-|2", 0), 15, "two target episodes each: through the second")
        self.assertEqual(server.target_episode("1-|-2", 3), 2, "two source episodes make one")
        self.assertIsNone(server.target_episode("1-3", 5), "past the end")

    def test_anibridge_mappings(self):
        server.load_mappings(json.dumps({
            "$meta": {"version": "3.0.3"},
            "anidb:5:R": {"tmdb_show:1399:s2": {"1-10": "1-10"}, "mal:9": {"1-10": "1-10"}},
            "anidb:5:S": {"tmdb_show:1399:s0": {"1": None}},
            "anidb:7:R": {"tmdb_movie:550": {"1": "1"}},
            "tvdb_show:81189:s3": {"tmdb_show:1396:s3": {"1-13": "1-13"}},
            "anilist:20": {"tmdb_show:46260:s1": {"1-52": "1-52"}},
            "anidb:8:R": {"mal:3": {}},
        }).encode())
        self.assertEqual(set(server._mappings), {"anidb:5:R", "anidb:5:S", "anidb:7:R", "tvdb_show:81189:s3", "anilist:20"}, "only what's used is kept")
        self.assertEqual(server.map_numbering("tv", ["tvdb_show:1:s1", "anidb:5:R"], 3), (1399, 2, 3), "the first known numbering wins")
        self.assertEqual(server.map_numbering("tv", ["anidb:5:S"], 1)[0], "skip")
        self.assertIsNone(server.map_numbering("tv", ["anidb:5:R"], 11), "outside the mapped range")
        self.assertEqual(server.map_numbering("movie", ["anidb:7:R"], 0), (550, 0, 0))
        self.assertIsNone(server.map_numbering("tv", ["anidb:7:R"], 1), "a movie mapping isn't a show's")

    def test_anime_sites(self):
        server.load_mappings(json.dumps({"anilist:16498": {"tmdb_show:1429:s1": {"1-25": "1-25"}}}).encode())
        server.load_animeapi(json.dumps([  # animeApi's records (a dict of them works too)
            {"title": "Attack on Titan Season 2", "kitsu": 8671, "simkl": 609340, "myanimelist": 25777, "anilist": 20958, "anidb": 10944,
             "themoviedb": 1429, "themoviedb_type": "tv"},
            {"title": "A movie", "kitsu": 1, "themoviedb": 550, "themoviedb_type": "movie"},
            {"title": "Unknown on TMDB", "simkl": 5, "themoviedb": None},
            "not a record",
        ]).encode())
        self.assertEqual(server.from_anime_sites("tv", {"anilist": "16498"})[0], 1429, "AniBridge's mappings first")
        tmdb_id, ids = server.from_anime_sites("tv", {"kitsu": "8671"})
        self.assertEqual((tmdb_id, ids), (1429, {"kitsu": "8671", "anidb": "10944", "anilist": "20958", "mal": "25777"}),
                         "animeApi: the TMDB show, and the AniDB, AniList and MyAnimeList ids for placing episodes")
        self.assertEqual(server.from_anime_sites("tv", {"simkl": "609340"})[0], 1429)
        self.assertIsNone(server.from_anime_sites("tv", {"kitsu": "1"})[0], "a movie's ids don't make a show")
        self.assertEqual(server.from_anime_sites("movie", {"kitsu": "1"})[0], 550)
        self.assertIsNone(server.from_anime_sites("tv", {"simkl": "5"})[0], "no TMDB id: found by title instead")
        self.assertEqual(server.descriptors("tv", {"anidb": "10944", "anilist": "20958", "mal": "25777"}, 1, "anidb"),
                         ["anidb:10944:R", "anilist:20958", "mal:25777"])
        self.assertEqual(server.descriptors("tv", {"anilist": "20958"}, 0, "anidb"), [], "AniList lists specials as their own entries")

    def test_anime_ids(self):
        self.assertEqual(bot.anime_ids({"AniList": "20958", "MyAnimeList": "25777", "Kitsu": "8671", "Simkl": "x", "Tvdb": "1"}),
                         {"anilist": "20958", "mal": "25777", "kitsu": "8671"})

    def test_descriptors(self):
        ids = {"tmdb": "1399", "tvdb": "121361", "anidb": "5"}
        self.assertEqual(server.descriptors("tv", ids, 2, None), ["tvdb_show:121361:s2", "tmdb_show:1399:s2"])
        self.assertEqual(server.descriptors("tv", ids, 2, "tmdb"), ["tmdb_show:1399:s2"])
        self.assertEqual(server.descriptors("tv", ids, 0, "anidb"), ["anidb:5:S"])
        self.assertEqual(server.descriptors("tv", ids, 2, "tvdb-absolute"), [], "AniBridge has TheTVDB's aired seasons only")
        self.assertEqual(server.descriptors("movie", ids, 0, None), ["anidb:5:R"])
        self.assertEqual(server.descriptors("tv", None, 1, None), [])

    def test_parse_time(self):
        self.assertEqual(bot.parse_time("2024-05-01T20:11:43.1234567Z"), datetime(2024, 5, 1, 20, 11, 43, 123456, tzinfo=timezone.utc))


if __name__ == "__main__":
    unittest.main()
