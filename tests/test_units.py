import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot  # noqa: E402

bot.RETRY_FILE = f"{tempfile.mkdtemp()}/retry.json"  # every sync writes it


class Units(unittest.TestCase):
    def test_config_mistakes(self):
        good = '[[profiles]]\nname = "me"\nmetadb_api_key = "mdb_x "\n[[profiles.sources]]\ntype = "plex"\nurl = "http://p"\ntoken = "t\\n"\n'
        path = os.path.join(tempfile.mkdtemp(), "config.toml")

        def load(text):
            with open(path, "w") as f:
                f.write(text)
            return bot.load_config(path)
        cfg = load(good)
        self.assertEqual((cfg["profiles"][0]["metadb_api_key"], cfg["profiles"][0]["sources"][0]["token"]), ("mdb_x", "t"), "pasted with a space or a line break")
        self.assertEqual(load(good.replace("[[", "[").replace("]]", "]")), cfg, "single brackets")
        for wrong, says in (('interval_minutes = "five"\n' + good, "interval_minutes"), ("profiles = 3", "at least one"), ('[[profiles]]\nname = "me"\nmetadb_api_key = "mdb_x"\nsources = ["plex"]', "at least one")):
            with self.assertRaisesRegex(SystemExit, says):  # shown in the web UI, not a crash
                load(wrong)

    def test_a_deleted_series(self):
        def get_json(url, headers, params=None):
            if url.endswith("/Items/gone"):
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if not url.endswith("/Items"):
                return {"Name": "Lost", "ProviderIds": {"Tmdb": "4607"}}
            return {"Items": [{"Type": "Episode", "SeriesId": s, "SeriesName": s, "IndexNumber": 1, "ParentIndexNumber": 1, "UserData": {"LastPlayedDate": f"2025-02-0{d}T00:00:00Z"}}
                              for s, d in (("lost", 2), ("gone", 1))]}
        with mock.patch.object(bot, "get_json", get_json):
            plays = bot.jellyfin_plays({"url": "http://j", "api_key": "k", "user_id": "u"}, bot.EPOCH, True)
        self.assertEqual([(p["name"], p["ids"]) for p in plays], [("gone", {}), ("Lost", {"Tmdb": "4607"})])

    def test_a_match_made_just_before_a_restart(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(bot, "MATCHES_FILE", f"{d}/matches.json"), mock.patch.dict(bot.MATCHED):
            bot.load_matched()  # none made yet
            season = {"name": "Ninjago", "media": "tv", "id": "t1", "on_season": 15, "numbering": "tmdb"}
            with open(bot.MATCHES_FILE, "w") as f:
                f.write(bot.json.dumps([season, {"name": "Heat", "media": "movie", "id": "m1"}]))
            os.utime(bot.MATCHES_FILE, (1735689600, 1735689600))
            bot.load_matched()
            self.assertEqual(bot.MATCHED, {"at": "2025-01-01T00:00:00Z", "seasons": [("2025-01-01T00:00:00Z", season)]})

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
            answers["/status/sessions/history/all"]["Metadata"].append({**ep, "ratingKey": "12", "index": 2, "viewedAt": t + 50})
            late = datetime.fromtimestamp(t + 1000, timezone.utc)
            self.assertEqual([p["label"] for p in bot.plex_plays({**src, "ticks_since": since}, late, True)], ["Heat"],
                             "the one look further back: only what was never played, since plays were sent already")
            asked.clear()
            self.assertEqual(len(bot.plex_plays({**src, "account_id": 5}, since, True)), 2, "their plays from the history")
            self.assertNotIn("/library/sections", asked, "the owner's ticks never go to someone else's profile")

    def sync(self, state, fetch, send=None, times=1, imp="all"):
        """What sync_profile sends, syncing a Jellyfin that gives fetch(since)."""
        sent, d = [], tempfile.mkdtemp()

        def ok(watchlink, key, play, dry_run, look=False):
            if not look:
                if send:
                    send(play)
                sent.append(play["label"])
            return "logged", "", "m1", {"progress": 1}
        prof = {"name": "me", "metadb_api_key": "mdb_x", "import": imp, "sources": [{"type": "jellyfin", "url": "http://j", "api_key": "k"}]}
        with mock.patch.dict(bot.FETCH, {"jellyfin": lambda src, since, undated: fetch(since)}), mock.patch.object(bot, "send", ok), mock.patch.object(bot, "log"), \
                mock.patch.multiple(bot, STATE=f"{d}/state.json", RETRY_FILE=f"{d}/r.json", EVENTS_FILE=f"{d}/e.json", LIBRARY_FILE=f"{d}/l.json", LINKS_FILE=f"{d}/k.json"):
            for _ in range(times):
                bot.sync_profile({"watchlink_url": "http://w"}, prof, state, False)
        return sent

    def setUp(self):
        for known in (bot.LINKS, bot.RETRY, bot.LIBRARY, bot.BACKLOG):
            known.clear()
        bot.EVENTS.clear()

    def test_newest_play_goes_once(self):  # Jellyfin's dates have a fraction
        at = bot.parse_time("2026-12-30T20:10:11.1234567Z")
        self.assertEqual(self.sync({}, lambda since: [{"media": "movie", "name": "Heat", "label": "Heat", "at": at}] if at > since else [], times=3), ["Heat"])

    def test_ticked_at_once(self):  # a season ticked as watched has one date; a sync that stops in the middle of it loses none
        at, left = datetime(2026, 12, 30, 20, tzinfo=timezone.utc), [2]

        def stops(play):
            left[0] -= 1
            if left[0] == 0:
                raise bot.Unreachable("down")
        season = [{"media": "tv", "name": "S", "label": f"S S01E0{n}", "season": 1, "episode": n, "at": at} for n in (1, 2, 3)]
        self.assertEqual(self.sync({}, lambda since: [dict(p) for p in season] if at > since else [], stops, times=3), ["S S01E01", "S S01E02", "S S01E03"])

    def test_late_plays(self):  # a film started before an episode that ended first
        day = lambda h: datetime(2026, 12, 30, h, tzinfo=timezone.utc)  # noqa: E731
        plays, state = [{"media": "tv", "name": "S", "label": "S S01E01", "season": 1, "episode": 1, "at": day(21)}], {}
        fetch = lambda since: [dict(p) for p in plays if p["at"] > since]  # noqa: E731
        for imp in ("all", "2026-12-30"):
            state, plays[1:] = {}, []
            bot.LINKS.clear()
            self.assertEqual(self.sync(state, fetch, imp=imp), ["S S01E01"])
            plays += [{"media": "movie", "name": "Heat", "label": "Heat", "at": day(20)}, {"media": "movie", "name": "Ran", "label": "Ran", "at": datetime(2026, 12, 29, tzinfo=timezone.utc)}]
            state["me:jellyfin:http://j"]["retried"] = "2026-12-01T00:00:00Z"  # a day later
            self.assertEqual(self.sync(state, fetch, times=2, imp=imp), ["Ran", "Heat"] if imp == "all" else ["Heat"], "once, and none from before the import's start")

    def test_progress_goes_once(self):  # AniList dates an entry anew for every change to it
        at = [datetime(2026, 12, 30, tzinfo=timezone.utc)]
        fetch = lambda since: [{"media": "tv", "name": "F", "label": "F S01E12", "season": 1, "episode": 12, "progress": True, "at": at[0]}] if at[0] > since else []  # noqa: E731
        state = {}
        self.assertEqual(self.sync(state, fetch), ["F S01E12"])
        at[0] += timedelta(days=1)
        self.assertEqual(self.sync(state, fetch), [])

    def test_writes_only_changes(self):
        path = f"{tempfile.mkdtemp()}/x.json"
        bot.write(path, "1")
        os.utime(path, (1, 1))
        bot.write(path, "1")
        self.assertEqual(os.path.getmtime(path), 1)
        bot.write(path, "2")
        os.remove(path)
        bot.write(path, "2")
        self.assertTrue(os.path.exists(path), "deleted by hand: written again")

    def test_plex_looks_back_once(self):
        cfg = {"watchlink_url": "http://w"}
        asked = []

        def fetch(src, since, undated):
            asked.append(src.get("ticks_since"))
            return [{"media": "movie", "name": "Heat", "label": "Heat", "at": datetime(2020, 1, 1, tzinfo=timezone.utc)}]
        for imp, expected in (("all", bot.EPOCH), ("2019-05-01", datetime(2019, 5, 1, tzinfo=timezone.utc))):
            prof = {"name": "me", "metadb_api_key": "mdb_x", "import": imp, "sources": [{"type": "plex", "url": "http://plex", "token": "t"}]}
            state = {"me:plex:http://plex": {"cursor": "2025-01-01T00:00:00Z", "undated": False, "linked": 3}}
            asked.clear()
            with mock.patch.dict(bot.FETCH, {"plex": fetch}), mock.patch.dict(bot.LINKS, clear=True), mock.patch.object(bot, "save_state"), mock.patch.object(bot, "record"), \
                    mock.patch.object(bot, "remember"), mock.patch.object(bot, "log"), mock.patch.object(bot, "source_status"):
                with mock.patch.object(bot, "send", side_effect=bot.Unreachable("down")):
                    bot.sync_profile(cfg, prof, state, False)
                with mock.patch.object(bot, "send", return_value=("logged", "", "m1", {})):
                    bot.sync_profile(cfg, prof, state, True)
                    for _ in range(2):
                        bot.sync_profile(cfg, prof, state, False)
            self.assertEqual(asked, [expected, expected, expected, None], "until it has worked for real, then never again")
            self.assertEqual(state["me:plex:http://plex"]["cursor"], "2025-01-01T00:00:00Z", "an old tick doesn't move it back")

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
        self.assertEqual(bot.parse_time("2024-05-01T20:11:43.1234567Z"), datetime(2024, 5, 1, 20, 11, 43, tzinfo=timezone.utc))


if __name__ == "__main__":
    unittest.main()
