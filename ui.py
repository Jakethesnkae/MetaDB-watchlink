"""MetaDB Watchlink's web UI, served by the bot on its own thread (port 8091 by default).

Without a password it's read-only: the dashboard and the timeline. With `ui_password` in config.toml (or
WATCHLINK_UI_PASSWORD), every page asks for it (any user name), and Sync now, Preview and the config editor work.
"""

import base64
import hmac
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import bot

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui.html"), "rb") as f:
    PAGE = f.read()


def password():
    return str(bot.CURRENT["cfg"].get("ui_password") or os.environ.get("WATCHLINK_UI_PASSWORD") or "")


def status():
    cfg = bot.CURRENT["cfg"]
    with bot.LOCK:
        counts = {}
        for e in bot.EVENTS:
            if e["result"] != "preview":
                c = counts.setdefault(e["source"], {})
                c[e["result"]] = c.get(e["result"], 0) + 1
        sources = {k: dict(v) for k, v in bot.STATUS["sources"].items()}
        out = {"syncing": bot.STATUS["syncing"], "next_sync": bot.STATUS["next_sync"]}
    state = bot.load_state()
    profiles = []
    for p in cfg["profiles"]:  # never keys or tokens: only what's safe to show
        rows = []
        for s in p["sources"]:
            sid = bot.source_id(p, s)
            rows.append({"id": sid, "type": s["type"], "url": s.get("url") or s.get("user") or bot.sources.URLS.get(s["type"], ""), "numbering": s.get("numbering"),
                         "cursor": (state.get(sid) or {}).get("cursor"), "imported": sid in state, "counts": counts.get(sid, {}), **sources.get(sid, {})})
        profiles.append({"name": p["name"], "import": str(p.get("import", "all")), "sources": rows})
    return {**out, "profiles": profiles, "dry_run": bool(cfg.get("dry_run")), "interval_minutes": int(cfg.get("interval_minutes", 5)),
            "watchlink_url": cfg.get("watchlink_url") or "built in", "metadb_url": str(cfg.get("metadb_url", "https://metadb.net")).rstrip("/"),
            "editable": bool(password()), "version": bot.VERSION, "setup": cfg.get("setup")}


def save_matches(matches):
    """Checks pinned matches and saves them. None, or what's wrong."""
    if not isinstance(matches, list) or len(matches) > 5000:
        return "Send a list of matches."
    clean = []
    for m in matches:
        if not isinstance(m, dict) or m.get("media") not in ("tv", "movie") or not bot.plain(m.get("name")) or len(str(m["name"])) > 300:
            return "Each match needs a title and whether it's a show or a movie."
        mid = str(m.get("id") or "").strip()
        if not bot.MATCH_ID_RE.match(mid):
            return f"{m['name']}: use a MetaDB id (t87, m1042), a TMDB id (1399), tvdb-81189, anidb-9541 or imdb-tt0944947."
        clean.append({"name": str(m["name"]).strip(), "media": m["media"], "id": mid})
    tmp = bot.MATCHES_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(clean, f, indent=2)
    os.replace(tmp, bot.MATCHES_FILE)
    return None


def save_config(text):
    """Checks the new config.toml the way the bot does at start, and only then puts it in place. None, or what's wrong."""
    tmp = bot.CONFIG + ".new"
    with open(tmp, "w") as f:
        f.write(text)
    try:
        cfg = bot.load_config(tmp)
    except SystemExit as e:
        os.remove(tmp)
        return str(e).replace(tmp, "config.toml")
    except ValueError as e:  # TOML syntax
        os.remove(tmp)
        return f"config.toml isn't valid TOML: {e}"
    os.replace(tmp, bot.CONFIG)
    bot.CURRENT["cfg"] = cfg
    bot.WAKE.set()  # sync with it now (and leave first-start setup)
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "metadb-watchlink"

    def answer(self, status_code, body, kind="application/json", headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status_code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def allowed(self, changes):
        """True if the request may go ahead; otherwise answers it. Changes need a password to be set."""
        pw = password()
        if not pw:
            if not changes:
                return True
            self.answer(403, {"error": "Set ui_password in config.toml to sync and edit from here."})
            return False
        sent = self.headers.get("Authorization", "")
        try:
            given = base64.b64decode(sent[6:]).decode().split(":", 1)[1] if sent.startswith("Basic ") else ""
        except (ValueError, IndexError):
            given = ""
        if hmac.compare_digest(given.encode(), pw.encode()):
            return True
        self.answer(401, {"error": "Password needed."}, headers={"WWW-Authenticate": 'Basic realm="MetaDB Watchlink"'})
        return False

    def do_GET(self):
        u = urlparse(self.path)
        if not self.allowed(changes=u.path == "/api/config"):
            return
        if u.path == "/":
            return self.answer(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/api/status":
            return self.answer(200, status())
        if u.path == "/api/events":
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            with bot.LOCK:
                events = bot.EVENTS[::-1]
            if q.get("result"):
                events = [e for e in events if e["result"] == q["result"]]
            return self.answer(200, events[: min(int(q.get("limit") or 500) if (q.get("limit") or "").isdigit() else 500, bot.MAX_EVENTS)])
        if u.path == "/api/config":
            with open(bot.CONFIG) as f:
                return self.answer(200, {"text": f.read()})
        if u.path == "/api/library":
            kind = parse_qs(u.query).get("kind", [""])[0]
            with bot.LOCK:
                titles = [dict(t) for t in bot.LIBRARY.values()]
            if kind == "anime":
                titles = [t for t in titles if t.get("anime")]
            elif kind in ("tv", "movie"):
                titles = [t for t in titles if t["media"] == kind and not t.get("anime")]
            return self.answer(200, sorted(titles, key=lambda t: t.get("watched") or "", reverse=True))
        if u.path == "/api/logs":
            return self.answer(200, bot.LOG_LINES[::-1])
        if u.path == "/api/matches":
            return self.answer(200, bot.load_matches())
        self.answer(404, {"error": "No such page."})

    def do_POST(self):
        u = urlparse(self.path)
        if not self.allowed(changes=True):
            return
        if u.path in ("/api/sync", "/api/preview"):
            bot.PENDING["preview"] = u.path == "/api/preview"
            bot.WAKE.set()
            return self.answer(202, {"ok": True})
        if u.path in ("/api/config", "/api/matches"):
            size = int(self.headers.get("Content-Length") or 0)
            if size > 1048576:
                return self.answer(400, {"error": "That's too long."})
            try:
                body = json.loads(self.rfile.read(size))
                assert isinstance(body, dict)
            except (ValueError, AssertionError):
                return self.answer(400, {"error": "Malformed JSON."})
            if u.path == "/api/config":
                problem = save_config(body["text"]) if isinstance(body.get("text"), str) else "Send {\"text\": \"...\"}."
            else:
                problem = save_matches(body.get("matches"))
            return self.answer(400, {"error": problem}) if problem else self.answer(200, {"ok": True})
        self.answer(404, {"error": "No such page."})

    def log_message(self, *args):  # the page polls every few seconds: keep the log for plays
        pass


def start(cfg):
    port = int(cfg.get("ui_port", 8091))
    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    bot.log(f"web UI on port {port}" + ("" if password() else " (read-only: set ui_password in config.toml to sync and edit from it)"))
    return httpd
