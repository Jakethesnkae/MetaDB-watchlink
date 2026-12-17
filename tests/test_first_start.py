"""The real bot, started on an empty config folder as on a fresh Unraid install."""

import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

BOT = Path(__file__).resolve().parent.parent / "bot.py"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FirstStart(unittest.TestCase):
    def test_setup_then_sync(self):
        folder, port = tempfile.mkdtemp(), free_port()
        env = {**os.environ, "WATCHLINK_CONFIG": f"{folder}/config.toml", "WATCHLINK_UI_PASSWORD": "pw", "WATCHLINK_UI_PORT": str(port)}
        env.pop("PUID", None)
        bot = subprocess.Popen([sys.executable, str(BOT)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        auth = {"Authorization": "Basic " + base64.b64encode(b"admin:pw").decode()}

        def call(path, body=None):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=None if body is None else json.dumps(body).encode(),
                                         headers={**auth, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as res:
                return json.load(res)

        try:
            for _ in range(50):  # the web UI comes up although the config isn't usable yet
                try:
                    status = call("/api/status")
                    break
                except OSError:
                    time.sleep(0.1)
            self.assertIn("metadb_api_key", status["setup"], "what's missing is shown")
            starter = call("/api/config")["text"]
            self.assertIn("metadb_api_key", starter, "a starter config.toml was written")
            filled = starter.replace('metadb_api_key = ""', 'metadb_api_key = "mdb_test"').replace('token = ""', 'token = "plextoken"')
            call("/api/config", {"text": filled})
            for _ in range(50):
                if not call("/api/status")["setup"]:
                    break
                time.sleep(0.1)
            self.assertIsNone(call("/api/status")["setup"], "syncing starts without a restart")
        finally:
            bot.terminate()
            out = bot.communicate(timeout=10)[0]
        self.assertIn("First start: wrote a starter", out)
        self.assertIn("MetaDB Watchlink: 1 profile(s)", out)


if __name__ == "__main__":
    unittest.main()
