"""Connecting a profile to MetaDB: the key's place in config.toml, and the whole exchange with a fake MetaDB."""

import json
import os
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import bot  # noqa: E402
import link  # noqa: E402


class WithKey(unittest.TestCase):
    def test_starter_config(self):
        text = (ROOT / "config.example.toml").read_text(encoding="utf-8")
        out = link.with_value(text, 0, "metadb_api_key", "mdb_new")
        self.assertEqual(tomllib.loads(out)["profiles"][0]["metadb_api_key"], "mdb_new")
        changed = [(a, b) for a, b in zip(text.splitlines(), out.splitlines()) if a != b]
        self.assertEqual(len(changed), 1, "only that line changes")
        self.assertEqual(changed[0][0].split("#")[1], changed[0][1].split("#")[1], "its comment stays")

    def test_right_profile(self):
        text = '[[profiles]]\nname = "a"\nmetadb_api_key = "${A_KEY}"\n  [[profiles.sources]]\n  type = "plex"\n[[profiles]]\nname = "b"\n  [[profiles.sources]]\n  type = "plex"\n'
        a = tomllib.loads(link.with_value(text, 0, "metadb_api_key", "mdb_1"))["profiles"]
        self.assertEqual((a[0]["metadb_api_key"], a[1].get("metadb_api_key")), ("mdb_1", None))
        b = tomllib.loads(link.with_value(text, 1, "metadb_api_key", "mdb_2"))["profiles"]
        self.assertEqual((b[0]["metadb_api_key"], b[1]["metadb_api_key"], b[1]["sources"]), ("${A_KEY}", "mdb_2", [{"type": "plex"}]))


class Connect(unittest.TestCase):
    def setUp(self):
        self.answers = []
        test = self

        class MetaDB(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/connect":
                    assert body == {"app": "watchlink"}
                    code, out = 200, {"device_code": "dev", "user_code": "BCDF-GHJK", "verification_uri": "https://metadb.example/authorize?code=BCDF-GHJK", "expires_in": 600, "interval": 1}
                else:
                    assert body == {"device_code": "dev"}
                    code, out = test.answers.pop(0)
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), MetaDB)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        path = os.path.join(tempfile.mkdtemp(), "config.toml")
        with open(path, "w") as f:
            f.write(f'metadb_url = "http://127.0.0.1:{self.httpd.server_address[1]}"\n[[profiles]]\nname = "me"\nmetadb_api_key = ""\n')
        for p in (mock.patch.object(bot, "CONFIG", path), mock.patch.object(bot, "log"), mock.patch.dict(bot.CURRENT, {"cfg": {"profiles": [], "setup": "x"}})):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def wait(self):
        for _ in range(80):
            if link.state()["status"] != "waiting":
                break
            time.sleep(0.1)
        return link.state()

    def test_allowed(self):
        self.answers = [(400, {"error": "authorization_pending"}), (502, {}), (200, {"api_key": "mdb_fresh", "username": "jay"})]
        self.assertEqual(link.start(0)["code"], "BCDF-GHJK")
        s = self.wait()
        self.assertEqual((s["status"], s["username"], s["profiles"]), ("connected", "jay", [{"name": "me", "connected": True}]))
        self.assertNotIn("mdb_fresh", json.dumps(s), "the key isn't shown")
        self.assertEqual(link.raw_config()[1]["profiles"][0]["metadb_api_key"], "mdb_fresh", "saved though no media server is set up yet")
        self.assertIn("setup", bot.CURRENT["cfg"])

    def test_not_allowed(self):
        self.answers = [(400, {"error": "access_denied"})]
        link.start(0)
        self.assertEqual(self.wait()["status"], "failed")
        self.assertRaises(ValueError, link.start, 1)


if __name__ == "__main__":
    unittest.main()
