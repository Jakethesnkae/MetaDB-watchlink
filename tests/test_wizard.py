"""First-time setup: who may choose the password, the sign-ins, and what ends up in config.toml."""

import json
import os
import shutil
import sys
import tempfile
import time
import tomllib
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import bot  # noqa: E402
import link  # noqa: E402
import ui  # noqa: E402
import wizard  # noqa: E402

PLEX = {"type": "plex", "url": "http://plex:32400", "token": "tok"}


class Wizard(unittest.TestCase):
    def setUp(self):
        path = os.path.join(tempfile.mkdtemp(), "config.toml")
        shutil.copy(ROOT / "config.example.toml", path)
        for p in (mock.patch.object(bot, "CONFIG", path), mock.patch.object(bot, "log"), mock.patch.dict(os.environ, {"WATCHLINK_UI_PASSWORD": ""}),
                  mock.patch.dict(bot.CURRENT, {"cfg": {"profiles": [], "watchlink_url": "", "setup": "not filled in", "ui_port": 0}})):
            p.start()
            self.addCleanup(p.stop)
        wizard.set_server(status="idle")
        httpd = ui.start(bot.CURRENT["cfg"])
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(self, path, body, kind="application/json", cookie=""):
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(), {"Content-Type": kind, "Cookie": cookie})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.headers.get("Set-Cookie")
        except urllib.error.HTTPError as e:
            return e.code, None

    def test_password_once(self):
        self.assertEqual(self.post("/api/setup/plex", {})[0], 403, "nothing else works before there's a password")
        self.assertEqual(self.post("/api/setup/password", {"password": "longpassword"}, "text/plain")[0], 403, "not from another website's page")
        self.assertEqual(self.post("/api/setup/password", {"password": "short"})[0], 400)
        mine = 'long"$HOME\\wörd'
        code, cookie = self.post("/api/setup/password", {"password": mine})
        self.assertEqual(code, 200)
        self.assertNotIn(mine[5:], link.raw_config()[0], "only kept scrambled")
        self.assertRegex(ui.password(), "^scrypt:")
        self.assertEqual(self.post("/api/login", {"password": mine})[0], 200)
        self.assertEqual(self.post("/api/login", {"password": ui.password()})[0], 401, "what's in the file isn't the password")
        self.assertEqual(self.post("/api/setup/password", {"password": "anotherone"})[0], 403, "only the first visitor")
        self.assertEqual(self.post("/api/setup/again", {})[0], 401)
        self.assertEqual(self.post("/api/setup/again", {}, cookie=cookie.split(";")[0])[0], 200)

    def test_not_claimable_with_secrets(self):
        link.write(link.with_value(link.raw_config()[0], 0, "metadb_api_key", "mdb_x"))
        self.assertFalse(wizard.claimable())
        self.assertEqual(self.post("/api/setup/password", {"password": "longpassword"})[0], 403)

    def app(self, connect, until):
        """Connects Nuvio with this in place of the real thing, until setup says `until`."""
        with mock.patch.object(wizard.sources, "connect", connect):
            wizard.app_start("nuvio", {"email": "a", "password": "hunter2"})
            for _ in range(200):
                if wizard.SERVER["status"] == until:
                    return
                time.sleep(.02)
        self.fail(wizard.SERVER)

    def test_apps(self):
        def connect(kind, given, show, pick, wait):
            return {"type": kind, "profile": pick("Which?", {"1": "Jay", "2": "Sam"}), "refresh_token": "tok"}
        link.write(link.with_value(link.raw_config()[0], 0, "metadb_api_key", "mdb_x"))
        with mock.patch.object(wizard.sources, "connect", connect):
            wizard.app_start("nuvio", {})
            while wizard.state()["server"]["status"] != "choose":
                time.sleep(.02)
            self.assertEqual(wizard.state()["server"]["servers"], [{"id": "1", "name": "Jay"}, {"id": "2", "name": "Sam"}])
            self.assertRaises(ValueError, wizard.app_answer, "3")
            wizard.app_answer("2")
            while wizard.SERVER["status"] != "ready":
                time.sleep(.02)
        self.assertNotIn("tok", json.dumps(wizard.state()["server"]))
        self.assertIsNone(ui.save_config(wizard.finished("all")), "an app alone is enough to start with")
        nuvio = {"type": "nuvio", "profile": "2", "refresh_token": "tok"}
        self.assertEqual(bot.CURRENT["cfg"]["profiles"][0]["sources"], [nuvio])
        # Later, under Settings: another one next to it, and the same server again in its own place.
        for url, token, n in (("http://plex:32400", "tok", 2), ("http://plex:32400", "new", 2), ("http://other:32400", "x", 3)):
            wizard.set_server(status="ready", type="plex", source={"type": "plex", "url": url, "token": token})
            self.assertIsNone(ui.save_config(wizard.added(0)))
            self.assertEqual(len(bot.CURRENT["cfg"]["profiles"][0]["sources"]), n)
        self.assertEqual(bot.CURRENT["cfg"]["profiles"][0]["sources"][1]["token"], "new")
        self.assertRaises(ValueError, wizard.added, 7)
        self.assertRaises(ValueError, wizard.added, None)

    def test_apps_that_fail(self):
        def wrong(*_):
            raise ValueError("Nuvio didn't accept that.")

        def crash(*_):
            raise RuntimeError("boom")

        def bad_page(kind, given, show, pick, wait):
            show("javascript:alert(1)", "X")
        for connect, said in ((wrong, "didn't accept"), (crash, "The logs say more"), (bad_page, "bad address")):
            self.app(connect, "failed")
            self.assertIn(said, wizard.state()["server"]["error"])
            self.assertNotIn("hunter2", json.dumps(wizard.SERVER))

        def slow(kind, given, show, pick, wait):
            show("https://x", "C")
            wait(.1)
            return {"type": kind}
        self.app(slow, "waiting")
        wizard.set_server(status="idle")  # Cancel
        time.sleep(.3)
        self.assertEqual(wizard.SERVER["status"], "idle")

    def test_finish(self):
        link.write(link.with_value(link.raw_config()[0], 0, "metadb_api_key", "mdb_x"))
        self.assertRaises(ValueError, wizard.finished, "all")  # no media server yet
        wizard.set_server(status="ready", type="plex", source=PLEX)
        self.assertRaises(ValueError, wizard.finished, "soon")
        self.assertNotIn("tok", json.dumps(wizard.state()["server"]), "tokens aren't shown")
        self.assertIsNone(ui.save_config(wizard.finished("none")))
        p = bot.CURRENT["cfg"]["profiles"][0]
        self.assertEqual((p["import"], p["sources"]), ("none", [PLEX]))
        self.assertIn("# Players, monitors and trackers", link.raw_config()[0], "the examples stay")

    def test_keeps_other_sources(self):
        text = '[[profiles]]\nname = "a"\n  [[profiles.sources]]\n  type = "anilist"\n  user = "me"\n[[profiles]]\nname = "b"'
        got = tomllib.loads(wizard.with_source(text, PLEX))["profiles"]
        self.assertEqual(got, [{"name": "a", "sources": [{"type": "anilist", "user": "me"}, PLEX]}, {"name": "b"}])
        self.assertEqual(tomllib.loads(wizard.with_source('[[profiles]]\nname = "a"', PLEX))["profiles"][0]["sources"], [PLEX])

    def test_kept_as_typed(self):
        self.assertTrue(wizard.is_password("typed by hand", "typed by hand"))
        self.assertFalse(wizard.is_password("Typed by hand", "typed by hand"))
        self.assertNotEqual(wizard.scrambled("same"), wizard.scrambled("same"))

    def test_connect_a_tracker(self):
        text = '[[profiles]]\nname = "a"\n[[profiles]]\nname = "b"\n\n  [[ profiles.sources ]]\n  type = "simkl"\n  client_id = "old"\n  access_token = "old"\n  ratings = false\n\n# mine\n'
        link.write(text)
        new = {"type": "simkl", "client_id": "c", "access_token": "t"}
        with mock.patch.object(bot.sources, "connect", lambda service, *_: new), mock.patch.dict(os.environ, {"PUID": ""}), mock.patch("builtins.print") as said:
            for who in ("b", "a"):
                with mock.patch("builtins.input", lambda _: who):
                    bot.connect("simkl")
            with mock.patch("builtins.input", lambda _: "nobody"), self.assertRaises(SystemExit):
                bot.connect("simkl")
        text, cfg = link.raw_config()
        self.assertEqual(cfg["profiles"], [{"name": "a", "sources": [new]}, {"name": "b", "sources": [{**new, "ratings": False}]}])
        self.assertIn("# mine", text)
        self.assertNotIn("'t'", str(said.mock_calls), "the key isn't shown")

    def test_plex_address(self):
        conns = [{"address": "10.0.0.5", "port": 32400, "local": True, "uri": "https://a.plex.direct:32400"}, {"address": "1.2.3.4", "port": 32400, "local": False, "uri": "https://b.plex.direct:32400"},
                 {"address": "relay", "port": 443, "local": False, "relay": True, "uri": "https://relay"}]
        tried = []

        def request(url, *a, **k):
            tried.append(url)
            if "b.plex" not in url:
                raise OSError("unreachable")
        wizard.set_server(status="choose", type="plex", found={"s": {"name": "Home", "accessToken": "tok", "connections": conns}})
        with mock.patch.object(wizard, "request", request):
            wizard.plex_choose("s")
        self.assertEqual(tried, ["http://10.0.0.5:32400/accounts", "https://a.plex.direct:32400/accounts", "https://b.plex.direct:32400/accounts"], "home network first, never a relay")
        self.assertEqual(wizard.SERVER["source"]["url"], "https://b.plex.direct:32400")

    def test_addresses(self):
        self.assertEqual(wizard.server_address(" http://jf:8096/ "), "http://jf:8096")
        for bad in ("jf:8096", "file:///etc/passwd", "http://", "http://a:b@jf", None):
            self.assertRaises(ValueError, wizard.server_address, bad)


if __name__ == "__main__":
    unittest.main()
