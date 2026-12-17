import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot  # noqa: E402


class Units(unittest.TestCase):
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

    def test_anime_ids(self):
        self.assertEqual(bot.anime_ids({"AniList": "20958", "MyAnimeList": "25777", "Kitsu": "8671", "Simkl": "x", "Tvdb": "1"}),
                         {"anilist": "20958", "mal": "25777", "kitsu": "8671"})

    def test_parse_time(self):
        self.assertEqual(bot.parse_time("2024-05-01T20:11:43.1234567Z"), datetime(2024, 5, 1, 20, 11, 43, 123456, tzinfo=timezone.utc))


if __name__ == "__main__":
    unittest.main()
