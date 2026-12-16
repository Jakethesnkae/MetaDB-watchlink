import json
import sys
import unittest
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
        self.assertEqual(server.facts("tv", GOT, 3, 1), (20, 20, 57), "past the end: capped at the total")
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

    def test_key_hash(self):  # the value MetaDB's own Go code (internal/core/auth.go hashKey) gives
        self.assertEqual(server.key_hash("mdb_test"), "mXJIBxOaARRWthwd151BY-sb39l3rgdXxaA7yUETHts")

    def test_plex_ids(self):
        self.assertEqual(bot.plex_ids({"Guid": [{"id": "imdb://tt0944947"}, {"id": "tmdb://1399"}, {"id": "tvdb://121361"}]}),
                         {"imdb": "tt0944947", "tmdb": "1399", "tvdb": "121361"})
        self.assertEqual(bot.plex_ids({"guid": "com.plexapp.agents.themoviedb://550?lang=en"}), {"tmdb": "550"})
        self.assertEqual(bot.plex_ids({"guid": "com.plexapp.agents.thetvdb://81189?lang=en"}), {"tvdb": "81189"})
        self.assertEqual(bot.plex_ids({"guid": "com.plexapp.agents.hama://anidb-23?lang=en"}), {"anidb": "23"})
        self.assertEqual(bot.plex_ids({"guid": "plex://movie/5d776825880197001ec967c4"}), {})

    def test_metadb_ref(self):
        self.assertEqual(bot.metadb_ref({"Tmdb": "550", "Imdb": "tt0137523"}), "550")
        self.assertEqual(bot.metadb_ref({"Imdb": "tt0137523"}), "imdb-tt0137523")
        self.assertEqual(bot.metadb_ref({"Tvdb": "81189", "Tmdb": ""}), "tvdb-81189")
        self.assertEqual(bot.metadb_ref({"AniDB": "23"}), "anidb-23")
        self.assertIsNone(bot.metadb_ref({"Tmdb": "abc"}))

    def test_target_episode(self):  # the README examples of github.com/anibridge/anibridge-mappings
        self.assertEqual(server.target_episode("1-12", 4), 5)
        self.assertEqual(server.target_episode("13-", 0), 13)
        self.assertEqual(server.target_episode("1-6,8-13", 6), 8, "skips 7")
        self.assertEqual(server.target_episode("14-|2", 0), 15, "two target episodes each: through the second")
        self.assertEqual(server.target_episode("1-|-2", 3), 2, "two source episodes make one")
        self.assertIsNone(server.target_episode("1-3", 5), "past the end")

    def test_mappings(self):
        server.load_mappings(json.dumps({
            "$meta": {"version": "3.0.3"},
            "anidb:5:R": {"tmdb_show:1399:s2": {"1-10": "1-10"}, "mal:9": {"1-10": "1-10"}},
            "anidb:5:S": {"tmdb_show:1399:s0": {"1": None}},
            "anidb:7:R": {"tmdb_movie:550": {"1": "1"}},
            "tvdb_show:81189:s3": {"tmdb_show:1396:s3": {"1-13": "1-13"}},
            "anilist:20": {"tmdb_show:46260:s1": {"1-52": "1-52"}},
            "anidb:8:R": {"mal:3": {}},
        }).encode())
        self.assertEqual(set(server._mappings), {"anidb:5:R", "anidb:5:S", "anidb:7:R", "tvdb_show:81189:s3"}, "only what's used is kept")
        self.assertEqual(server._mappings["anidb:5:R"], {"tmdb_show:1399:s2": {"1-10": "1-10"}})
        self.assertEqual(server.map_numbering("tv", ["tvdb_show:1:s1", "anidb:5:R"], 3), (1399, 2, 3), "the first known numbering wins")
        self.assertEqual(server.map_numbering("tv", ["anidb:5:S"], 1)[0], "skip")
        self.assertIsNone(server.map_numbering("tv", ["anidb:5:R"], 11), "outside the mapped range")
        self.assertEqual(server.map_numbering("movie", ["anidb:7:R"], 0), (550, 0, 0))
        self.assertIsNone(server.map_numbering("tv", ["anidb:7:R"], 1), "a movie mapping isn't a show's")

    def test_numbering(self):
        ids = {"tmdb": "1399", "tvdb": "121361", "anidb": "5", "imdb": "tt0944947"}
        self.assertEqual(bot.numbering(ids, 2), ["anidb:5:R", "tvdb_show:121361:s2", "tmdb_show:1399:s2"])
        self.assertEqual(bot.numbering(ids, 0, "tmdb"), ["tmdb_show:1399:s0", "anidb:5:S", "tvdb_show:121361:s0"])
        self.assertEqual(bot.numbering({"tvdb": "x"}, 1), [])

    def test_parse_time(self):
        self.assertEqual(bot.parse_time("2024-05-01T20:11:43.1234567Z"), datetime(2024, 5, 1, 20, 11, 43, 123456, tzinfo=timezone.utc))


if __name__ == "__main__":
    unittest.main()
