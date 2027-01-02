"""MetaDB Watchlink's web UI, served by the bot on its own thread (port 8091 by default).

Without a password it's read-only: the dashboard and the timeline. With `ui_password` in config.toml (or
WATCHLINK_UI_PASSWORD), a login page asks for it, and Sync now, Preview and the config editor work. Signing in sets a
cookie for 30 days, signed with the password, so changing the password signs everyone out. Scripts can send the
password as HTTP Basic auth instead (any user name).
"""

import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import takewhile
from urllib.parse import parse_qs, urlparse

import bot
import link
import wizard

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "ui.html"), "rb") as f:
    PAGE = f.read()
with open(os.path.join(HERE, "login.html"), "rb") as f:
    LOGIN = f.read()
COOKIE, SESSION = "watchlink_session", 30 * 86400
GUESS = threading.Lock()


def password():
    cfg = bot.CURRENT["cfg"]
    if cfg.get("setup"):  # not a usable config yet: the password may already be in it
        try:
            cfg = bot.expand(link.raw_config()[1])
        except (OSError, ValueError):
            pass
    return str(cfg.get("ui_password") or os.environ.get("WATCHLINK_UI_PASSWORD") or "")


def is_right(given, pw):
    """One guess at a time, and a wrong one takes a second: many at once get no further, and don't fill the memory."""
    with GUESS:
        if wizard.is_password(given, pw):
            return True
        time.sleep(1)
        return False


def session(pw, expires):
    """A signed-in cookie's value: when it expires, signed with the password."""
    return f"{expires}." + hmac.new(pw.encode(), f"watchlink-session:{expires}".encode(), hashlib.sha256).hexdigest()


def status():
    cfg = bot.CURRENT["cfg"]
    with bot.LOCK:
        counts = {}
        for sid, titles in bot.LINKS.items():  # every play there is; History only has the newest
            c = counts.setdefault(sid, {})
            for t in titles.values():
                for p in t["plays"].values():
                    c[p["result"]] = c.get(p["result"], 0) + 1
        for e in bot.EVENTS:
            if e["result"] != "preview" and e["label"] not in bot.LINKS.get(e["source"], {}).get(bot.link_key(e), {}).get("plays", {}):  # ratings, watchlist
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
            "editable": bool(password()), "version": bot.VERSION, "setup": cfg.get("setup"), "claimable": not password() and wizard.claimable()}


def save_matches(matches):
    """Checks pinned matches and saves them. None, or what's wrong."""
    if not isinstance(matches, list) or len(matches) > 5000:
        return "Send a list of matches."
    clean = []
    for m in matches:
        if not isinstance(m, dict) or m.get("media") not in ("tv", "movie") or not bot.plain(m.get("name")) or len(str(m["name"])) > 300:
            return "Each match needs a title and whether it's a show or a movie."
        episode = {}
        if m.get("label"):  # one episode, not the whole title
            episode = {k: m.get(k) for k in ("label", "season", "episode")}
            if m["media"] != "tv" or not isinstance(m["label"], str) or len(m["label"]) > 400 or not all(
                    type(episode[k]) is int and 1 <= episode[k] <= 99999 for k in ("season", "episode")):
                return "A match for one episode needs its season and episode on MetaDB."
        year = str(m.get("year") or "")
        if year and not re.fullmatch(r"\d{4}", year):
            return f"{m['name']}: that isn't a year."
        if "on_season" in m:  # how one season is numbered; 0: the whole show
            episode = {k: m.get(k) for k in ("on_season", "numbering")}
            if m["media"] != "tv" or m.get("label") or type(m["on_season"]) is not int or not 0 <= m["on_season"] <= 99999 or m.get("numbering") not in ("tmdb", "tvdb-default"):
                return "Pick TMDB or TheTVDB for a show or one of its seasons."
        mid = str(m.get("id") or "").strip()
        if not bot.MATCH_ID_RE.match(mid):
            return f"{m['name']}: use a MetaDB id (t87, m1042), a TMDB id (1399), tvdb-81189, anidb-9541 or imdb-tt0944947."
        clean.append({"name": str(m["name"]).strip(), "media": m["media"], "id": mid, **({"year": int(year)} if year else {}), **episode})
    before = bot.load_matches()
    tmp = bot.MATCHES_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(clean, f, indent=2)
    os.replace(tmp, bot.MATCHES_FILE)
    now = bot.iso(bot.datetime.now(bot.timezone.utc))
    bot.MATCHED["seasons"] += [(now, m) for m in clean if "on_season" in m and m not in before]
    bot.MATCHED["at"] = now  # what this may fix is tried again now
    bot.WAKE.set()
    return None


def metadb(path, params=None):
    """MetaDB's API, with the first profile's key: for finding a title to match by hand."""
    cfg = bot.CURRENT["cfg"]
    if not cfg.get("profiles"):
        raise ValueError("Fill in config.toml first.")
    for wait in (5, 10, 10, 0):  # a sync uses up MetaDB's 40 requests every 10 seconds: worth a short wait
        try:
            return bot.get_json(str(cfg.get("metadb_url") or "https://metadb.net").rstrip("/") + "/api/v1" + path,
                                {"Authorization": f"Bearer {cfg['profiles'][0]['metadb_api_key']}"}, params)
        except bot.urllib.error.HTTPError as e:
            if wait and (e.code == 429 or e.code >= 500):
                time.sleep(wait)
                continue
            problem = ValueError({401: "MetaDB refused the API key.", 404: "MetaDB doesn't have that.",
                                  429: "MetaDB is busy: try again in a few seconds."}.get(e.code, f"MetaDB answered {e.code}."))
            problem.missing = e.code == 404
            if problem.missing and b"tvdb_unavailable" in e.read():  # MetaDB can't say right now: not "none"
                problem = ValueError("TheTVDB isn't answering MetaDB.")
            raise problem from None
        except OSError:
            raise ValueError("MetaDB can't be reached.") from None


def find(path, q):
    """/api/search?media=&q=, /api/show?id= (its seasons), /api/order?id= (those of TheTVDB) and /api/season?id=&season= (its episodes)."""
    if path == "/api/search":
        media, words = q.get("media"), q.get("q", "").strip()[:200]
        if media not in ("tv", "movie") or not words:
            raise ValueError("Type a title to search for.")
        return [{"id": r["id"], "title": r.get("name") or r.get("title"), "year": (r.get("first_air_date") or r.get("release_date") or "")[:4],
                 "poster_path": r.get("poster_path")} for r in metadb(f"/search/{media}", {"q": words}).get("results") or [] if r.get("id")][:20]
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")  # it's already tomorrow somewhere
    aired = lambda x: (x.get("air_date") or "") <= tomorrow  # noqa: E731
    if not re.fullmatch(r"t?\d{1,15}", q.get("id", "")):
        raise ValueError("Which show?")
    if path == "/api/show":
        t = metadb(f"/tv/{q['id']}")
        return {"id": t["id"], "title": t.get("name"), "seasons": [{"season": s["season_number"], "name": s.get("name"), "episodes": s.get("episode_count")}
                                                                  for s in t.get("seasons") or [] if s.get("season_number") and aired(s)]}  # MetaDB doesn't count specials
    if path == "/api/order":  # each TheTVDB episode, and the TMDB one MetaDB pairs it with
        out, groups = [], []
        for name in ("tvdb-official", "tvdb-default"):  # MetaDB lists the aired order by TheTVDB's own name for it, "official"
            try:
                groups = (metadb(f"/tv/{q['id']}/orders/{name}").get("order") or {}).get("groups") or []
                break
            except ValueError as e:
                if not getattr(e, "missing", False):
                    raise  # not "none": it couldn't say
        for g in groups:
            n = re.search(r"(\d+)$", (g.get("name") or "").strip())  # not Specials
            if n:
                out.append({"season": int(n[1]), "episodes": [{"episode": i, "name": e.get("name"), "aired": e.get("air_date"), "on": e.get("season"), "tmdb": e.get("episode")}
                                                               for i, e in enumerate(g.get("episodes") or [], 1) if aired(e)]})
        return out
    if not re.fullmatch(r"\d{1,5}", q.get("season", "")):
        raise ValueError("Which season?")
    return [{"episode": e["episode_number"], "name": e.get("name"), "aired": e.get("air_date")}
            for e in takewhile(aired, metadb(f"/tv/{q['id']}/season/{q['season']}").get("episodes") or []) if e.get("episode_number")]


def unplaced():
    """Each play that couldn't be placed, once, the newest first."""
    with bot.LOCK:
        events = bot.EVENTS[::-1]
    out, seen = [], set()
    for e in events:
        key = (e["source"], e["media"], e["label"], e.get("year"))
        if e["result"] != "preview" and key not in seen:
            seen.add(key)
            if e["result"] in bot.UNPLACED:
                out.append(e)
    with bot.LOCK:  # and those History no longer has
        old = [{"at": p["watched"], "source": sid, "label": label, "media": t["media"], "name": t["name"], "year": t.get("server_year"), "result": p["result"],
                "detail": p.get("why"), "id": p.get("id"), "watched": p["watched"]}
               for sid, titles in bot.LINKS.items() for t in titles.values() for label, p in t["plays"].items()
               if p["result"] in bot.UNPLACED and (sid, t["media"], label, t.get("server_year")) not in seen]
    return out + sorted(old, key=lambda e: e["at"] or "", reverse=True)


def links(source=None, key=None):
    """What everything was matched to: each title, or with source and key, one title's plays."""
    with bot.LOCK:
        if source is not None:
            return [{"label": label, **p} for label, p in bot.LINKS.get(source, {}).get(key, {}).get("plays", {}).items()][::-1]
        return sorted(({**{k: v for k, v in t.items() if k != "plays"}, "source": sid, "key": k2, "plays": len(t["plays"]),
                        "failed": sum(p["result"] in bot.UNPLACED for p in t["plays"].values()), "poster_path": bot.LIBRARY.get(t.get("id"), {}).get("poster_path"),
                        "watched": max((p["watched"] or "" for p in t["plays"].values()), default="")}
                       for sid, titles in bot.LINKS.items() for k2, t in titles.items()), key=lambda t: t["watched"], reverse=True)


def save_config(text):
    """Checks the new config.toml the way the bot does at start, and only then puts it in place. None, or what's wrong."""
    tmp = bot.CONFIG + ".new"
    with bot.private(tmp) as f:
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
    timeout = 30  # a connection that says nothing is closed

    def sent(self, most):
        """The JSON object sent, or ValueError with what's wrong."""
        size = self.headers.get("Content-Length") or "0"
        if not re.fullmatch(r"[0-9]{1,9}", size) or int(size) > most:  # a negative one would read until the sender stops
            raise ValueError("That's too long.")
        try:
            body = json.loads(self.rfile.read(int(size)))
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise ValueError("Malformed JSON.")
        return body

    def answer(self, status_code, body, kind="application/json", headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status_code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def signed_in(self, pw):
        """The session cookie, or the password as Basic auth."""
        # By hand: Python's SimpleCookie gives up on all of them at one it doesn't like, and a browser also sends those
        # of every other app on this address, whatever its port.
        value = next((v for k, _, v in (c.strip().partition("=") for c in self.headers.get("Cookie", "").split(";")) if k == COOKIE), "")
        expires = value.split(".", 1)[0]
        if re.fullmatch(r"[0-9]{1,12}", expires) and int(expires) > time.time() and hmac.compare_digest(value.encode(), session(pw, int(expires)).encode()):
            return True
        sent = self.headers.get("Authorization", "")
        if not sent.startswith("Basic "):
            return False
        try:
            given = base64.b64decode(sent[6:]).decode().split(":", 1)[1]
        except (ValueError, IndexError):
            given = ""
        return is_right(given, pw)

    def allowed(self, changes):
        """True if the request may go ahead; otherwise answers it. Changes need a password to be set."""
        pw = password()
        if not pw:
            if not changes:
                return True
            self.answer(403, {"error": "Set ui_password in config.toml to sync and edit from here."})
            return False
        if self.signed_in(pw):
            return True
        self.answer(401, {"error": "Sign in first."})
        return False

    def login(self):
        pw = password()
        try:
            given = self.sent(4096).get("password")
        except ValueError:
            given = None
        if not pw:
            return self.answer(400, {"error": "No password is set: the web UI is open, read-only."})
        if not isinstance(given, str) or not is_right(given, pw):
            return self.answer(401, {"error": "That password isn't right."})
        self.sign_in(pw)

    def sign_in(self, pw):
        expires = int(time.time()) + SESSION
        self.answer(200, {"ok": True}, headers={"Set-Cookie": f"{COOKIE}={session(pw, expires)}; Max-Age={SESSION}; Path=/; HttpOnly; SameSite=Strict"})

    def first_password(self):
        """A new install's first visitor chooses the password."""
        try:
            given = self.sent(4096).get("password")
        except ValueError:
            given = None
        if password() or not wizard.claimable():
            return self.answer(403, {"error": "A password is already set, or config.toml is already filled in."})
        try:
            problem = wizard.choose_password(given)
        except (OSError, ValueError) as e:
            problem = f"config.toml couldn't be changed: {e}"
        return self.answer(400, {"error": problem}) if problem else self.sign_in(password())

    # Setup's steps (wizard.py). Each answers with where setup is now, or raises ValueError with what's wrong.
    def _plex(body):
        return {**wizard.state(), "url": wizard.plex_start()}

    def _server(body):
        if body.get("id") and wizard.SERVER.get("type") != "plex":
            wizard.app_answer(str(body["id"]))
        elif body.get("id"):
            wizard.plex_choose(str(body["id"]), wizard.server_address(body["address"]) if body.get("address") else None)
        elif body.get("type") in bot.sources.NEEDS:
            wizard.app_start(body["type"], body)
        else:
            wizard.sign_in(body.get("type"), body.get("url"), body.get("user"), body.get("password"))
        return wizard.state()

    def _again(body):
        wizard.set_server(status="idle")
        return wizard.state()

    def _finish(body):
        problem = save_config(wizard.finished(body.get("import")))
        if problem:
            raise ValueError(problem)
        wizard.set_server(status="idle")
        return {"ok": True}

    def _add(body):
        problem = save_config(wizard.added(body.get("profile")))
        if problem:
            raise ValueError(problem)
        wizard.set_server(status="idle")
        return {"ok": True}

    SETUP = {"/api/setup/add": _add, "/api/setup/plex": _plex, "/api/setup/server": _server, "/api/setup/again": _again, "/api/setup/finish": _finish}

    def do_GET(self):
        u = urlparse(self.path)
        # The pages are the same for everyone, each at its own address, so a cached copy is never the wrong one: the
        # app holds no data (it asks the API, which checks the cookie) and goes to /login when the API says so.
        if u.path in ("/", "/login"):
            return self.answer(200, PAGE if u.path == "/" else LOGIN, "text/html; charset=utf-8")
        finding = u.path in ("/api/search", "/api/show", "/api/order", "/api/season")
        if not self.allowed(changes=finding or u.path in ("/api/config", "/api/connect", "/api/setup")):
            return
        if finding:
            try:
                return self.answer(200, find(u.path, {k: v[0] for k, v in parse_qs(u.query).items()}))
            except ValueError as e:
                return self.answer(400, {"error": str(e)})
        if u.path == "/api/unplaced":
            return self.answer(200, unplaced())
        if u.path == "/api/links":
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            return self.answer(200, links(q.get("source"), q.get("key")))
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
        if u.path == "/api/connect":
            return self.answer(200, link.state())
        if u.path == "/api/setup":
            return self.answer(200, wizard.state())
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
        # JSON only: another website's page, or another app's on this address, can't send that here. A script with the
        # password in it may send anything.
        if u.path != "/api/logout" and "Authorization" not in self.headers and self.headers.get_content_type() != "application/json":
            return self.answer(403, {"error": "Send JSON, with Content-Type: application/json."})
        if u.path == "/api/login":
            return self.login()
        if u.path == "/api/logout":
            return self.answer(200, {"ok": True}, headers={"Set-Cookie": f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"})
        if u.path == "/api/setup/password":
            return self.first_password()
        if not self.allowed(changes=True):
            return
        if u.path in ("/api/sync", "/api/preview"):
            bot.PENDING["preview"] = u.path == "/api/preview"
            bot.WAKE.set()
            return self.answer(202, {"ok": True})
        if u.path in ("/api/config", "/api/matches", "/api/connect") or u.path in self.SETUP:
            try:
                body = self.sent(1048576)
            except ValueError as e:
                return self.answer(400, {"error": str(e)})
            if u.path == "/api/connect" or u.path in self.SETUP:
                try:
                    return self.answer(200, link.start(body.get("profile")) if u.path == "/api/connect" else self.SETUP[u.path](body))
                except ValueError as e:
                    return self.answer(400, {"error": str(e)})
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
