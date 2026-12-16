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
        self.assertEqual(bot.metadb_ref({"AniDB": "23"}), "search", "plugin ids aren't used: found by title")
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

    def test_parse_time(self):
        self.assertEqual(bot.parse_time("2024-05-01T20:11:43.1234567Z"), datetime(2024, 5, 1, 20, 11, 43, 123456, tzinfo=timezone.utc))


if __name__ == "__main__":
    unittest.main()
