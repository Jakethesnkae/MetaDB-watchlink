import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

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

    def test_plex_ticked_by_hand(self):
        since = datetime(2025, 1, 1, tzinfo=timezone.utc)
        t = int(since.timestamp())
        ep = {"type": "episode", "grandparentRatingKey": "10", "grandparentTitle": "Andor", "parentIndex": 1, "originallyAvailableAt": "2022-09-21"}
        answers = {
            "/status/sessions/history/all": {"Metadata": [{**ep, "ratingKey": "11", "index": 1, "viewedAt": t + 100}]},
            "/library/sections": {"Directory": [{"key": "1", "type": "movie"}, {"key": "2", "type": "show"}, {"key": "3", "type": "artist"}]},
            "/library/sections/1/all": {"Metadata": [
                {"type": "movie", "ratingKey": "20", "title": "Started", "lastViewedAt": t + 400, "viewOffset": 5},
                {"type": "movie", "ratingKey": "21", "title": "Heat", "year": 1995, "lastViewedAt": t + 300, "viewCount": 1},
                {"type": "movie", "ratingKey": "22", "title": "Before", "lastViewedAt": t - 5, "viewCount": 1},
                {"type": "movie", "ratingKey": "23", "title": "Never"}]},
            "/library/sections/2/all": {"Metadata": [
                {**ep, "ratingKey": "12", "index": 2, "lastViewedAt": t + 200, "viewCount": 1},
                {**ep, "ratingKey": "11", "index": 1, "lastViewedAt": t + 103, "viewCount": 1}]},
        }
        asked = []

        def get_json(url, headers, params=None):
            path = url.removeprefix("http://plex")
            asked.append(path)
            return {"MediaContainer": answers.get(path, {})}
        src = {"url": "http://plex", "token": "t"}
        with mock.patch.object(bot, "get_json", get_json):
            plays = bot.plex_plays(src, since, True)
            self.assertEqual([(p["label"], int(p["at"].timestamp()) - t) for p in plays], [("Andor S01E01", 103), ("Andor S01E02", 200), ("Heat", 300)],
                             "a play that's also on the item is sent once; started, older and unwatched ones aren't")
            self.assertEqual(bot.plex_plays(src, plays[-1]["at"], True), [], "nothing again next time")
            asked.clear()
            self.assertEqual(len(bot.plex_plays({**src, "account_id": 5}, since, True)), 1)
            self.assertNotIn("/library/sections", asked, "the owner's ticks never go to someone else's profile")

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
