"""First-time setup in the web UI, a button per step: choose a password, connect MetaDB (link.py), sign in to the media
server or another app, choose what to import. What was connected is kept in memory until the last step, which writes it to
config.toml: syncing starts as soon as the config is valid, so not before the import choice. Settings → Apps connects more
with the same steps."""

import hashlib
import hmac
import json
import os
import re
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date

import bot
import link
import sources
from sources import server_address

PRODUCT = "MetaDB Watchlink"
PLEX = "https://plex.tv/api/v2"
PLEX_LOGIN = "https://app.plex.tv/auth#?"
NAMES = {"plex": "Plex", "jellyfin": "Jellyfin", "emby": "Emby", "silo": "Silo"}
LOCK = threading.Lock()
SERVER = {"status": "idle"}  # idle, waiting (for a sign-in, or the app's answer), choose, ready or failed; "source" and "found" stay here


def set_server(**new):
    with LOCK:
        SERVER.clear()
        SERVER.update(new)


def request(url, headers=None, form=None, body=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else urllib.parse.urlencode(form).encode() if form is not None else None
    req = urllib.request.Request(url, data, {"Accept": "application/json", "User-Agent": f"metadb-watchlink/{bot.VERSION}",
                                             **({"Content-Type": "application/json"} if body is not None else {}), **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


# ---------- The password ----------


def secrets(v):
    """Whether any key, token or password in here is filled in."""
    if isinstance(v, list):
        return any(secrets(x) for x in v)
    return isinstance(v, dict) and any(secrets(x) if isinstance(x, (dict, list)) else bool(x) and bool(re.search("key|token|password", k)) for k, x in v.items())


def claimable():
    """A brand-new install: not set up, no password and nothing secret in the config yet, so whoever opens the page may
    choose the password. Never once there's something to protect."""
    if not bot.CURRENT["cfg"].get("setup"):
        return False
    try:
        return bool(link.profiles()) and not secrets(bot.expand(link.raw_config()[1]))
    except (OSError, ValueError):
        return False


def scrambled(pw, salt=None):
    """The password as it's kept in config.toml: enough to check it, not to read it. No $, which would be read as a
    setting from the environment."""
    salt = salt or os.urandom(16).hex()
    return f"scrypt:{salt}:{hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32).hex()}"


def is_password(given, kept):
    """Whether it's the web UI's password: kept scrambled, or as typed into config.toml or the environment by hand."""
    known = re.fullmatch(r"scrypt:([0-9a-f]{32}):[0-9a-f]{64}", kept)
    return hmac.compare_digest((scrambled(given, known[1]) if known else given).encode(), kept.encode())


def choose_password(pw):
    """Saves the web UI password. None, or what's wrong."""
    if not isinstance(pw, str) or not 8 <= len(pw) <= 200 or not pw.isprintable():
        return "Use 8 to 200 characters."
    link.write(link.with_value(link.raw_config()[0], None, "ui_password", scrambled(pw)))
    return None


# ---------- The media server ----------


def plex_start():
    """Starts Plex's own sign-in (forums.plex.tv/t/609370): the address to open."""
    client = str(uuid.uuid4())
    ids = {"X-Plex-Product": PRODUCT, "X-Plex-Client-Identifier": client}
    try:
        pin = request(f"{PLEX}/pins", ids, form={"strong": "true"})
        pin_id, code = int(pin["id"]), str(pin["code"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ValueError("plex.tv didn't answer. Try again in a minute.") from e
    url = PLEX_LOGIN + urllib.parse.urlencode({"clientID": client, "code": code, "context[device][product]": PRODUCT})
    set_server(status="waiting", type="plex", url=url, attempt=client)
    threading.Thread(target=plex_wait, args=(client, ids, pin_id, code), daemon=True).start()
    return url


def plex_wait(client, ids, pin_id, code, every=2, until=600):
    end = time.time() + until
    while time.time() < end:
        time.sleep(every)
        if SERVER.get("attempt") != client:  # another server was picked, or the button was pressed again
            return
        try:
            token = request(f"{PLEX}/pins/{pin_id}?" + urllib.parse.urlencode({"code": code}), ids).get("authToken")
            if not token:
                continue
            devices = request(f"{PLEX}/resources?includeHttps=1", {**ids, "X-Plex-Token": token})
        except urllib.error.HTTPError as e:
            if e.code == 404:  # the sign-in ran out
                break
            continue
        except (OSError, ValueError):
            continue
        # Only your own servers: Plex shows the watch history to a server's owner alone.
        found = {d["clientIdentifier"]: d for d in devices if "server" in str(d.get("provides")).split(",") and d.get("owned")}
        if SERVER.get("attempt") != client:
            return
        if not found:
            return set_server(status="failed", type="plex", error="That Plex account has no server of its own. Sign in as the server's owner.")
        set_server(status="choose", type="plex", found=found)
        if len(found) == 1:
            plex_choose(next(iter(found)))
        return
    if SERVER.get("attempt") == client:
        set_server(status="failed", type="plex", error="The Plex sign-in ran out. Try again.")


def plex_choose(server_id, address=None):
    """Finds an address of this Plex server that Watchlink can reach, home network first. `address`: one typed by hand."""
    found = SERVER.get("found") or {}
    server = found.get(server_id)
    if not server:
        raise ValueError("Sign in with Plex first.")
    conns = [c for c in server.get("connections") or [] if not c.get("relay")]
    local, away = [c for c in conns if c.get("local")], [c for c in conns if not c.get("local")]
    tries = [address] if address else [f"http://{c['address']}:{c['port']}" for c in local if ":" not in str(c.get("address"))] + [c["uri"] for c in local + away]
    token = server.get("accessToken")
    for url in dict.fromkeys(tries):
        try:
            request(f"{url}/accounts", {"X-Plex-Token": token}, timeout=4)  # only the owner may see it
        except (OSError, ValueError):
            continue
        return set_server(status="ready", type="plex", name=server.get("name"), source={"type": "plex", "url": url, "token": token})
    set_server(status="choose", type="plex", found=found, address_for=server_id,
               error=f"Watchlink can't reach {server.get('name')}" + (f" at {address}." if address else ".") + " Type its address, like http://192.168.1.10:32400.")


def sign_in(kind, url, user, password):
    """Jellyfin, Emby or Silo: trades the login for that person's own token. The password isn't kept."""
    if kind not in NAMES or kind == "plex":
        raise ValueError("Pick a media server.")
    url = server_address(url)
    who = f'MediaBrowser Client="{PRODUCT}", Device="Watchlink", DeviceId="{uuid.uuid4()}", Version="{bot.VERSION}"'
    try:
        got = request(f"{url}/Users/AuthenticateByName", {"Authorization": who, "X-Emby-Authorization": who}, body={"Username": str(user or ""), "Pw": str(password or "")})
        source = {"type": kind, "url": url, "api_key": got["AccessToken"], "user": got["User"]["Name"], "user_id": got["User"]["Id"]}
    except urllib.error.HTTPError as e:
        raise ValueError(f"{NAMES[kind]} didn't accept that name and password." if e.code in (400, 401, 403) else f"{NAMES[kind]} answered with an error ({e.code}). Check the address.") from e
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ValueError(f"Can't reach {NAMES[kind]} at {url}. Check the address.") from e
    set_server(status="ready", type=kind, name=source["user"], source=source)


# ---------- The other apps (sources.py) ----------


class Dropped(Exception):
    """Something else was picked meanwhile."""


def app_start(kind, given):
    """Connects an app with what was typed in. state() says how it goes."""
    attempt = str(uuid.uuid4())
    set_server(status="waiting", type=kind, attempt=attempt)
    threading.Thread(target=app_connect, args=(attempt, kind, given), daemon=True).start()


def app_connect(attempt, kind, given):
    def now(**new):
        with LOCK:
            if SERVER.get("attempt") != attempt:
                raise Dropped
            SERVER.clear()
            SERVER.update(type=kind, attempt=attempt, **new)

    def wait(seconds):
        time.sleep(seconds)
        if SERVER.get("attempt") != attempt:
            raise Dropped

    def show(url, code=None):
        if not str(url).startswith("https://"):
            raise ValueError(f"{sources.NAMES[kind]} sent a bad address.")
        now(status="waiting", url=url, code=code)

    def pick(question, options, url=None):
        now(status="choose", question=question, url=url, found={k: {"name": v} for k, v in options.items()})
        for _ in range(1200):
            wait(.5)
            if SERVER.get("answer") in options:
                answer = SERVER["answer"]
                now(status="waiting")
                return answer
        raise ValueError("That took too long. Try again.")
    try:
        source = sources.connect(kind, given, show, pick, wait)
        now(status="ready", name=source.get("user") or "", source=source)
    except Dropped:
        pass
    except Exception as e:  # noqa: BLE001 the page waits for an answer, whatever went wrong
        if not isinstance(e, ValueError):
            bot.log(f"connecting {sources.NAMES[kind]} failed: {type(e).__name__}: {e}")
        try:
            now(status="failed", error=str(e) if isinstance(e, ValueError) else f"Connecting {sources.NAMES[kind]} failed. The logs say more.")
        except Dropped:
            pass


def app_answer(answer):
    with LOCK:
        if answer not in (SERVER.get("found") or {}):
            raise ValueError("Pick one of them.")
        SERVER["answer"] = answer


# ---------- The end ----------


def with_source(text, source, index=0):
    """config.toml with this source in a profile (the first): in place of the starter's blank media server or, when
    signing in again, of the same server or app; else added."""
    lines = text.splitlines(keepends=True)
    start, end = link.profile_lines(lines, index)
    block = ["  [[profiles.sources]]\n"] + [f"  {k} = {link.quoted(v)}\n" for k, v in source.items()]
    heads = [i for i in range(start + 1, end) if link.squeezed(lines[i]).startswith("[[profiles.sources]]")]
    for i, s in zip(heads, tomllib.loads(text)["profiles"][index].get("sources") or []):
        blank = s.get("type") in bot.SERVERS and not s.get("token") and not s.get("api_key")
        again = s.get("type") == source["type"] and (s["type"] not in bot.SERVERS or str(s.get("url")).rstrip("/") == source["url"])
        if again:
            block = block[:1] + [f"  {k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in {**s, **source}.items()]
        if blank or again:
            stop = next((j for j in range(i + 1, end) if link.squeezed(lines[j])[:1] in ("", "[")), end)
            return "".join(lines[:i] + block + lines[stop:])
    if lines and not lines[end - 1].endswith("\n"):
        lines[end - 1] += "\n"
    return "".join(lines[:end] + block + lines[end:])


def finished(imports):
    """config.toml with the media server and what to import filled in, for the UI to check and save."""
    if imports not in ("all", "none"):
        try:
            date.fromisoformat(imports)
        except (TypeError, ValueError):
            raise ValueError("Pick what to import.") from None
    with LOCK:
        source = SERVER.get("source")
    if not source:
        raise ValueError("Connect your media server or another app first.")
    text = link.with_value(link.raw_config()[0], 0, "import", imports)
    return with_source(text, source)


def added(index):
    """config.toml with what was just connected added to a profile."""
    with LOCK:
        source = SERVER.get("source")
    if not source or type(index) is not int:
        raise ValueError("Connect an app first.")
    return with_source(link.raw_config()[0], source, index)


def state():
    """Where setup is, with no keys or tokens in it."""
    with LOCK:
        s = dict(SERVER)
    server = {k: s[k] for k in ("status", "type", "name", "url", "error", "address_for", "code", "question") if s.get(k)}
    if s["status"] == "choose":
        server["servers"] = [{"id": k, "name": d.get("name")} for k, d in (s.get("found") or {}).items()]
    return {"link": link.state(), "server": server, "apps": {k: {"form": sources.form(k), "page": sources.PAGES.get(k)} for k in sources.NEEDS}}
