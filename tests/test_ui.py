"""The web UI's API, and the bot's behaviour behind it (no media servers or database needed)."""

import base64
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot  # noqa: E402
import ui  # noqa: E402

CONFIG = """watchlink_url = "https://watchlink.example"
{top}
[[profiles]]
name = "jake"
metadb_api_key = "mdb_secretkey"
  [[profiles.sources]]
  type = "plex"
  url = "http://plex:32400"
  token = "plexsecret"
"""


class UI(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        paths = {"CONFIG": "config.toml", "STATE": "state.json", "EVENTS_FILE": "events.json", "MATCHES_FILE": "matches.json"}
        self.patches = [mock.patch.object(bot, k, os.path.join(self.dir, v)) for k, v in paths.items()]
        for p in self.patches:
            p.start()
        self.patches.append(mock.patch.dict(bot.LINKS, clear=True))
        self.patches[-1].start()
        bot.EVENTS.clear()
        bot.PENDING["preview"] = False
        bot.WAKE.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.httpd.shutdown()
        self.httpd.server_close()

    def start(self, login=""):
        with open(bot.CONFIG, "w") as f:
            f.write(CONFIG.format(top=f'ui_password = "{login}"' if login else ""))
        bot.CURRENT["cfg"] = cfg = bot.load_config(bot.CONFIG)
        with mock.patch.object(bot, "log"):
            self.httpd = ui.start({**cfg, "ui_port": 0})
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def call(self, path, body=None, password=None):
        headers = {"Content-Type": "application/json"}
        if password is not None:
            headers["Authorization"] = "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(), headers=headers)
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, res.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def raw(self, head):
        with socket.create_connection(self.httpd.server_address, timeout=5) as c:
            c.sendall(head.replace("\n", "\r\n").encode())
            return c.recv(4096).decode()

    def test_signed_out_requests_cant_do_harm(self):
        self.start("hunter2hunter2")
        cookie = f"{ui.COOKIE}={ui.session('hunter2hunter2', int(time.time()) + 99)}"
        post = "POST /api/sync HTTP/1.1\nContent-Length: 2\nCookie: " + cookie + "\nContent-Type: {}\n\n{{}}"
        self.assertIn(" 403 ", self.raw(post.format("text/plain")))  # a page of another app on this address
        self.assertFalse(bot.WAKE.is_set())
        self.assertIn(" 202 ", self.raw(post.format("application/json")))
        # Answered without waiting for the body: it isn't read at all.
        self.assertIn(" 401 ", self.raw("POST /api/login HTTP/1.1\nContent-Type: application/json\nContent-Length: -1\n\n"))
        with mock.patch.object(ui.Handler, "timeout", .1), socket.create_connection(self.httpd.server_address, timeout=5) as c:
            c.sendall(b"GET / HTTP/1.1\r\n")
            self.assertEqual(c.recv(10), b"")  # says nothing more: closed

    def test_wrong_passwords_one_at_a_time(self):
        self.start()
        at_once, most = [0], [0]

        def wrong(given, pw):
            at_once[0] += 1
            most[0] = max(most[0], at_once[0])
            time.sleep(.01)
            at_once[0] -= 1
            return False
        with mock.patch.object(ui.wizard, "is_password", wrong), mock.patch.object(ui, "time", mock.Mock()):
            threads = [threading.Thread(target=ui.is_right, args=("a", "b")) for _ in range(5)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(most[0], 1)

    def test_config_is_closed_to_other_accounts(self):
        self.start("hunter2hunter2")
        for before, after in ((0o600, "600"), (0o644, "640")):
            os.chmod(bot.CONFIG, before)
            self.assertEqual(self.call("/api/config", {"text": CONFIG.format(top="")}, "hunter2hunter2")[0], 200)
            self.assertEqual(oct(os.stat(bot.CONFIG).st_mode)[-3:], after)
            bot.CURRENT["cfg"]["ui_password"] = "hunter2hunter2"
        os.remove(bot.CONFIG)
        with mock.patch.object(bot, "log"):
            bot.first_config()
        self.assertEqual(oct(os.stat(bot.CONFIG).st_mode)[-3:], "600")

    def test_read_only_without_password(self):
        self.start()
        code, page = self.call("/")
        self.assertEqual(code, 200)
        self.assertIn(b"Watchlink", page)
        code, body = self.call("/api/status")
        self.assertEqual(code, 200)
        self.assertNotIn(b"secret", body, "keys and tokens never leave the bot")
        self.assertFalse(json.loads(body)["editable"])
        self.assertEqual(self.call("/api/config")[0], 403, "the config holds keys: never without a password")
        self.assertEqual(self.call("/api/sync", {})[0], 403)

    def test_password(self):
        self.start("hunter2")
        self.assertEqual(self.call("/api/status")[0], 401)
        self.assertEqual(self.call("/api/status", password="wrong")[0], 401)
        self.assertEqual(self.call("/api/status", password="hunter2")[0], 200)
        self.assertEqual(self.call("/api/preview", {}, password="hunter2")[0], 202)
        self.assertTrue(bot.WAKE.is_set() and bot.PENDING["preview"], "Preview wakes the sync loop for a dry run")

    def test_login_page(self):
        self.start("hunter2")

        def go(path, body=None, cookie=None):
            req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})})
            try:
                with urllib.request.urlopen(req) as res:
                    return res.status, res.read(), res.headers.get("Set-Cookie")
            except urllib.error.HTTPError as e:
                return e.code, e.read(), e.headers.get("Set-Cookie")

        self.assertEqual(go("/")[1], go("/", cookie="x=1")[1], "the page is the same signed in or out: a cached copy is never wrong")
        self.assertEqual(go("/api/status")[0], 401, "signed out, the data isn't given (the page then goes to /login)")
        self.assertIn(b"Sign in", go("/login")[1])
        code, _, set_cookie = go("/api/login", {"password": "wrong"})
        self.assertEqual((code, set_cookie), (401, None))
        code, _, set_cookie = go("/api/login", {"password": "hunter2"})
        self.assertEqual(code, 200)
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)
        cookie = set_cookie.split(";")[0]
        self.assertNotIn("hunter2", cookie, "the cookie never holds the password")
        self.assertEqual(go("/api/status", cookie=cookie)[0], 200)
        self.assertEqual(go("/api/preview", {}, cookie=cookie)[0], 202)

        name, value = cookie.split("=", 1)
        expires, sig = value.split(".")
        self.assertEqual(go("/api/status", cookie=f"{name}={int(expires) + 999}.{sig}")[0], 401, "a changed date breaks the signature")
        self.assertEqual(go("/api/status", cookie=f"{name}={ui.session('hunter2', 1000)}")[0], 401, "expired")
        self.assertIn("Max-Age=0", go("/api/logout", {})[2], "sign out clears the cookie")

        bot.CURRENT["cfg"] = {**bot.CURRENT["cfg"], "ui_password": "new one"}
        self.assertEqual(go("/api/status", cookie=cookie)[0], 401, "a new password signs everyone out")

    def test_config_is_checked_before_saving(self):
        self.start("pw")
        code, body = self.call("/api/config", {"text": 'watchlink_url = "nope"'}, password="pw")
        self.assertEqual(code, 400)
        self.assertIn("watchlink_url", json.loads(body)["error"])
        self.assertEqual(self.call("/api/config", {"text": "this isn't toml ["}, password="pw")[0], 400)
        with open(bot.CONFIG) as f:
            self.assertIn("mdb_secretkey", f.read(), "a bad config never replaces the good one")
        good = CONFIG.format(top='ui_password = "pw"\ninterval_minutes = 9')
        self.assertEqual(self.call("/api/config", {"text": good}, password="pw")[0], 200)
        self.assertEqual(bot.CURRENT["cfg"]["interval_minutes"], 9, "applies from the next sync")

    def test_pinned_matches(self):
        self.start("pw")
        bad = self.call("/api/matches", {"matches": [{"name": "Frieren", "media": "tv", "id": "frieren"}]}, password="pw")
        self.assertEqual(bad[0], 400)
        before = bot.iso(datetime.now(timezone.utc))
        ok = self.call("/api/matches", {"matches": [{"name": "Sousou no Frieren", "media": "tv", "id": "t209867"}]}, password="pw")
        self.assertEqual(ok[0], 200)
        self.assertTrue(bot.WAKE.is_set() and bot.MATCHED["at"] >= before, "what it may fix is tried again straight away")
        play = {"media": "tv", "ids": {}, "name": "Sousou no Frieren!", "season": 1, "episode": 1, "at": None, "label": "Frieren S01E01"}
        with mock.patch.object(bot, "log"):
            self.assertEqual(bot.send("https://w", "mdb_x", play, dry_run=True), ("preview", "would be sent, matched by id t209867", None, None))
            self.assertEqual(bot.send("https://w", "mdb_x", {**play, "media": "movie"}, dry_run=True)[1], "would be sent, matched by title: Sousou no Frieren!",
                             "a show's pin isn't a movie's")


    def test_same_name_other_year(self):
        self.start("pw")
        remake = {"name": "Twister", "media": "movie", "id": "m2", "year": 2024}
        self.assertEqual(self.call("/api/matches", {"matches": [{**remake, "year": "24"}]}, password="pw")[0], 400)
        self.assertEqual(self.call("/api/matches", {"matches": [remake]}, password="pw")[0], 200)
        match = lambda year: (bot.pinned({"media": "movie", "name": "Twister", "year": year, "label": "Twister"}) or {}).get("id")  # noqa: E731
        self.assertEqual((match("2024"), match(1996), match(None)), ("m2", None, "m2"), "not the other one; without a year, the name is all there is")
        self.call("/api/matches", {"matches": [{"name": "Twister", "media": "movie", "id": "m1"}, remake]}, password="pw")
        self.assertEqual((match(2024), match(1996)), ("m2", "m1"), "an older match without a year still covers the rest")
        play = {"media": "movie", "name": "Twister", "label": "Twister", "at": None, "ids": {}}
        with mock.patch.dict(bot.LINKS, clear=True), mock.patch.object(bot, "EVENTS", []):
            for year in (1996, 2024):
                bot.link("s", {**play, "year": year}, "skipped", "", None, None)
                bot.record("s", {**play, "year": year}, "skipped")
            self.assertEqual([t["server_year"] for t in json.loads(self.call("/api/links", password="pw")[1])], [1996, 2024], "a row each")
            self.assertEqual([e["year"] for e in json.loads(self.call("/api/unplaced", password="pw")[1])], [2024, 1996])

    def test_links(self):
        self.start("pw")
        play = {"id": "t1", "season": 16, "episode": 1, "by": "title", "why": ""}
        titles = {"tv:Ninjago": {"media": "tv", "name": "Ninjago", "id": "t1", "title_by": "tvdb", "links": {"tmdb": 5}, "plays": {
            "Ninjago S15E17": {**play, "result": "logged", "watched": "2024-07-19T00:00:00Z"}, "Ninjago S15E18": {**play, "result": "skipped", "watched": None}}},
            "movie:Heat:1995": {"media": "movie", "name": "Heat", "plays": {"Heat": {"result": "logged", "watched": "2025-01-01T00:00:00Z"}}}}
        with mock.patch.dict(bot.LINKS, {"me:plex:x": titles}, clear=True):
            self.assertEqual([(t["name"], t["plays"], t["failed"]) for t in json.loads(self.call("/api/links", password="pw")[1])], [("Heat", 1, 0), ("Ninjago", 2, 1)], "newest first")
            self.assertEqual([p["label"] for p in json.loads(self.call("/api/links?source=me:plex:x&key=tv:Ninjago", password="pw")[1])], ["Ninjago S15E18", "Ninjago S15E17"])
            self.assertEqual(json.loads(self.call("/api/links?source=no&key=no", password="pw")[1]), [])

    def test_other_apps_cookies(self):
        self.start("pw")
        mine = f"{ui.COOKIE}={ui.session('pw', 9999999999)}"
        for cookies, code in ((mine, 200), ('ui={"dark": true, "n": 1}; ' + mine, 200), ("a[b]=1; " + mine, 200), (f"x{mine}", 401), (mine[:-1], 401), ("", 401)):
            req = urllib.request.Request(self.base + "/api/logs", headers={"Cookie": cookies})
            try:
                with urllib.request.urlopen(req) as res:
                    self.assertEqual(res.status, code, cookies)
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, code, cookies)

    def test_more_than_history_holds(self):
        self.start("pw")
        sid = "jake:plex:http://plex:32400"
        play = {"media": "tv", "name": "Big", "year": 2000, "at": None}
        for n in range(bot.MAX_EVENTS + 5):
            result = "skipped" if n < 3 else "logged"
            bot.link(sid, {**play, "ids": {}, "label": f"Big S01E{n}"}, result, "", "t1", {})
            bot.record(sid, {**play, "label": f"Big S01E{n}"}, result)
        bot.record(sid, {**play, "label": "Big rated 8"}, "rated")
        self.assertEqual(json.loads(self.call("/api/status", password="pw")[1])["profiles"][0]["sources"][0]["counts"], {"skipped": 3, "logged": bot.MAX_EVENTS + 2, "rated": 1})
        self.assertEqual(len(json.loads(self.call("/api/unplaced", password="pw")[1])), 3)

    def test_matching_one_episode(self):
        self.start("pw")
        bot.EVENTS[:] = [{"source": "s", "media": "tv", "label": f"Ninjago S15E{n}", "name": "Ninjago", "result": r}
                         for n, r in ((18, "not_counted"), (19, "skipped"), (19, "logged"), (18, "not_counted"), (18, "preview"), (20, "skipped"), (21, "unaired"), (22, "uncountable"))]
        self.assertEqual([e["label"] for e in json.loads(self.call("/api/unplaced", password="pw")[1])], ["Ninjago S15E20", "Ninjago S15E18"],
                         "each one once, not the one logged since, and not what no match can fix")

        api = {"/search/tv": {"results": [{"id": "t5", "name": "Ninjago", "first_air_date": "2012-01-14", "poster_path": "/n.jpg", "overview": "x"}]},
               "/tv/t5": {"id": "t5", "name": "Ninjago", "seasons": [{"season_number": 0, "name": "Specials"}, {"season_number": 16, "name": "Crystalized", "episode_count": 30},
                                                                  {"season_number": 17, "name": "Next", "episode_count": 9, "air_date": "2999-01-01"}]},
               "/tv/t5/orders/tvdb-default": {"order": {"groups": [{"name": "Season 1", "episodes": [
                   {"name": "One", "air_date": "2012-01-14", "season": 1, "episode": 1}, {"name": "Extra", "air_date": None, "season": None, "episode": None},
                   {"name": "Next", "air_date": "2999-01-01"}]}, {"name": "Specials", "episodes": []}]}},
               "/tv/t5/season/16": {"episodes": [{"episode_number": 18, "name": "The Coming of the King", "air_date": "2022-10-01"},
                                             {"episode_number": 19, "name": "Next", "air_date": "2999-01-01"}, {"episode_number": 20, "air_date": None}]}}
        asked = []

        def get_json(url, headers, params=None):
            asked.append(headers["Authorization"])
            path = url.removeprefix("https://metadb.net/api/v1")
            if path not in api:
                raise urllib.error.HTTPError(url, 404, "", {}, None)
            return api[path]
        with mock.patch.object(bot, "get_json", get_json):
            self.assertEqual(self.call("/api/search?media=tv&q=ninjago")[0], 401, "it uses the API key: never without the password")
            get = lambda path: json.loads(self.call(path, password="pw")[1])  # noqa: E731
            self.assertEqual(get("/api/search?media=tv&q=ninjago"), [{"id": "t5", "title": "Ninjago", "year": "2012", "poster_path": "/n.jpg"}])
            self.assertEqual(get("/api/show?id=t5")["seasons"], [{"season": 16, "name": "Crystalized", "episodes": 30}], "no specials (MetaDB doesn't count them), nothing that hasn't aired")
            self.assertEqual(get("/api/season?id=t5&season=16"), [{"episode": 18, "name": "The Coming of the King", "aired": "2022-10-01"}])
            self.assertEqual(get("/api/order?id=t5"), [{"season": 1, "episodes": [{"episode": 1, "name": "One", "aired": "2012-01-14", "on": 1, "tmdb": 1},
                                                                                  {"episode": 2, "name": "Extra", "aired": None, "on": None, "tmdb": None}]}], "TheTVDB's, with TMDB's number")
            self.assertEqual(get("/api/show?id=t6"), {"error": "MetaDB doesn't have that."})
            self.assertEqual(get("/api/order?id=t6"), [], "MetaDB has none")
            with mock.patch.object(bot, "get_json", side_effect=urllib.error.HTTPError("", 404, "", {}, io.BytesIO(b'{"error":{"code":"tvdb_unavailable"}}'))):
                self.assertEqual(get("/api/order?id=t6"), {"error": "TheTVDB isn't answering MetaDB."}, "MetaDB can't say: the page asks again")
            for bad in ("/api/show?id=../me", "/api/season?id=t5&season=x", "/api/search?media=me&q=x", "/api/search?media=tv&q="):
                self.assertEqual(self.call(bad, password="pw")[0], 400, bad)
        self.assertEqual(set(asked), {"Bearer mdb_secretkey"})

        waited, answers = [], []

        def busy(url, headers, params=None):
            a = answers.pop(0) if answers else 503
            if isinstance(a, int):
                raise urllib.error.HTTPError(url, a, "", {}, None)
            return a
        order = lambda: self.call("/api/order?id=t5", password="pw")  # noqa: E731
        with mock.patch.object(bot, "get_json", busy), mock.patch.object(ui.time, "sleep", waited.append):
            answers[:] = [429, 502, {"order": {"groups": [{"name": "Season 1", "episodes": [{"name": "One"}]}]}}]
            self.assertEqual((len(json.loads(order()[1])[0]["episodes"]), waited), (1, [5, 10]), "a sync using up the limit is waited out")
            answers[:] = [404, 404]  # by neither name
            self.assertEqual(json.loads(order()[1]), [], "MetaDB has none")
            self.assertEqual(order()[0], 400, "MetaDB couldn't say: never shown as none")

        one = {"name": "Ninjago", "media": "tv", "id": "t5", "label": "Ninjago S15E18", "season": 16, "episode": 18}
        for bad in ({"season": None}, {"episode": 0}, {"season": "16"}, {"media": "movie"}):
            self.assertEqual(self.call("/api/matches", {"matches": [{**one, **bad}]}, password="pw")[0], 400, bad)
        everything = {"name": "Ninjago", "media": "tv", "id": "t9"}
        season = {**everything, "on_season": 15, "numbering": "tvdb-default"}
        for bad in ({"on_season": -1}, {"on_season": "15"}, {"numbering": "x"}, {"media": "movie"}, {"label": "Ninjago S15E18", "season": 1, "episode": 1}):
            self.assertEqual(self.call("/api/matches", {"matches": [{**season, **bad}]}, password="pw")[0], 400, bad)
        with mock.patch.dict(bot.MATCHED, {"seasons": []}):
            for _ in range(2):
                self.assertEqual(self.call("/api/matches", {"matches": [season, {**season, "on_season": 0}]}, password="pw")[0], 200)
            self.assertEqual([m for _, m in bot.MATCHED["seasons"]], [season, {**season, "on_season": 0}], "only when it's new")
        self.assertEqual(self.call("/api/matches", {"matches": [everything, one, {"name": "\u9b3c\u6ec5", "media": "tv", "id": "t7"}]}, password="pw")[0], 200)

        sent = []

        class Answer(io.BytesIO):
            headers = {}

        def urlopen(req, timeout=None):
            sent.append((req.full_url, json.loads(req.data)))
            return Answer(b'{"id": "t5", "progress": 200}')
        play = {"media": "tv", "ids": {"tvdb": "1"}, "name": "Ninjago", "season": 15, "episode": 18, "label": "Ninjago S15E18", "aired": "2022-09-17",
                "episode_title": "x", "numbering": "tvdb-default", "at": datetime(2024, 7, 19, tzinfo=timezone.utc)}
        with mock.patch.object(bot, "log"), mock.patch.object(bot.urllib.request, "urlopen", urlopen):
            self.assertEqual(bot.send("http://w", "mdb_x", play, False)[0], "logged")
            bot.send("http://w", "mdb_x", {**play, "episode": 19, "label": "Ninjago S15E19"}, False)
        self.assertEqual(sent[0][0], "http://w/api/watched/tv/t5")
        self.assertEqual({k: sent[0][1].get(k) for k in ("season", "episode", "numbering", "aired", "ids", "watched_at")},
                         {"season": 16, "episode": 18, "numbering": "tmdb", "aired": None, "ids": {}, "watched_at": "2024-07-19T00:00:00Z"},
                         "exactly the episode picked, on the day it was watched")
        self.assertEqual((sent[1][0], sent[1][1]["season"], sent[1][1]["episode"]), ("http://w/api/watched/tv/t9", 15, 19), "the others: the show's match")
        self.assertEqual(bot.pinned({"media": "tv", "name": "\u9b3c\u6ec5", "label": ""})["id"], "t7", "a title in any script")

    def test_library(self):
        self.start()
        bot.LIBRARY.clear()
        at = bot.parse_time("2026-12-01T20:00:00Z")
        frieren = {"title": "Frieren", "anime": True, "episodes": 28, "poster_path": "/f.jpg"}
        bot.remember({"media": "tv", "at": at}, "t1", {**frieren, "progress": 3})
        bot.remember({"media": "tv", "at": bot.parse_time("2026-11-01T20:00:00Z")}, "t1", {**frieren, "progress": 2})
        bot.remember({"media": "movie", "at": at}, "m2", {"title": "Your Name.", "anime": True, "progress": 1})
        bot.remember({"media": "tv", "at": at}, "t3", {"title": "Severance", "anime": False, "progress": 9})
        bot.remember({"media": "movie", "at": None}, "m4", {"title": "Dune", "anime": False, "progress": 1})
        bot.remember({"media": "movie", "at": at}, None, None)  # skipped plays add nothing
        get = lambda kind: [t["id"] for t in json.loads(self.call(f"/api/library?kind={kind}")[1])]  # noqa: E731
        self.assertEqual(sorted(get("anime")), ["m2", "t1"], "anime shows and anime movies")
        self.assertEqual(get("tv"), ["t3"])
        self.assertEqual(get("movie"), ["m4"])
        t1 = bot.LIBRARY["t1"]
        self.assertEqual((t1["progress"], t1["watched"], t1["plays"]), (3, "2026-12-01T20:00:00Z", 2), "progress and dates only move forward")


class DryRun(unittest.TestCase):
    def test_a_preview_leaves_the_real_sync_where_it_was(self):
        state = {"jake:plex:http://plex": {"cursor": "2025-01-01T00:00:00Z", "undated": False}}
        play = {"media": "movie", "ids": {"tmdb": "550"}, "at": bot.parse_time("2025-02-01T00:00:00Z"), "label": "Fight Club"}
        prof = {"name": "jake", "metadb_api_key": "mdb_x", "sources": [{"type": "plex", "url": "http://plex"}]}
        with mock.patch.dict(bot.FETCH, {"plex": lambda *a: [play]}), mock.patch.object(bot, "log"):
            bot.sync_profile({"watchlink_url": "https://w"}, prof, state, dry_run=True)
        self.assertEqual(state["jake:plex:http://plex"]["cursor"], "2025-01-01T00:00:00Z")
        self.assertEqual(bot.EVENTS[-1]["result"], "preview")


if __name__ == "__main__":
    unittest.main()
