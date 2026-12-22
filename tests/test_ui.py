"""The web UI's API, and the bot's behaviour behind it (no media servers or database needed)."""

import base64
import json
import os
import sys
import tempfile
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
{password}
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
        bot.EVENTS.clear()
        bot.PENDING["preview"] = False
        bot.WAKE.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.httpd.shutdown()
        self.httpd.server_close()

    def start(self, password=""):
        with open(bot.CONFIG, "w") as f:
            f.write(CONFIG.format(password=f'ui_password = "{password}"' if password else ""))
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
        good = CONFIG.format(password='ui_password = "pw"\ninterval_minutes = 9')
        self.assertEqual(self.call("/api/config", {"text": good}, password="pw")[0], 200)
        self.assertEqual(bot.CURRENT["cfg"]["interval_minutes"], 9, "applies from the next sync")

    def test_pinned_matches(self):
        self.start("pw")
        bad = self.call("/api/matches", {"matches": [{"name": "Frieren", "media": "tv", "id": "frieren"}]}, password="pw")
        self.assertEqual(bad[0], 400)
        before = bot.iso(datetime.now(timezone.utc))
        ok = self.call("/api/matches", {"matches": [{"name": "Sousou no Frieren", "media": "tv", "id": "t209867"}]}, password="pw")
        self.assertEqual(ok[0], 200)
        self.assertTrue(bot.WAKE.is_set() and bot.RETRY_SINCE["at"] >= before, "what it may fix is tried again straight away")
        play = {"media": "tv", "ids": {}, "name": "Sousou no Frieren!", "season": 1, "episode": 1, "at": None, "label": "Frieren S01E01"}
        with mock.patch.object(bot, "log"):
            self.assertEqual(bot.send("https://w", "mdb_x", play, dry_run=True), ("preview", "would be sent, matched by id t209867", None, None))
            self.assertEqual(bot.send("https://w", "mdb_x", {**play, "media": "movie"}, dry_run=True)[1], "would be sent, matched by title: Sousou no Frieren!",
                             "a show's pin isn't a movie's")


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
