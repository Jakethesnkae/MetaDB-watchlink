"""Connects a profile to its MetaDB account from the web UI, with no key to copy: MetaDB gives a code, the person
approves it at metadb.net/authorize, and the API key MetaDB then hands over goes into config.toml."""

import json
import os
import re
import threading
import time
import tomllib
import urllib.error
import urllib.request

import bot

LOCK = threading.Lock()
STATE = {"status": "idle"}  # the one connection in progress, as the web UI shows it


def post(url, body):
    """The JSON answer, also for a 4xx that has one."""
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", "User-Agent": f"metadb-watchlink/{bot.VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code >= 500:
            raise
        return json.load(e)


def raw_config():
    with open(bot.CONFIG, encoding="utf-8") as f:
        text = f.read()
    return text, tomllib.loads(text)


def profiles():
    """Each profile's name and whether it has a key, also while the rest of the config isn't filled in yet."""
    try:
        cfg = raw_config()[1]
        return [{"name": str(p.get("name") or "?"), "connected": bot.expand(str(p.get("metadb_api_key") or "")).startswith("mdb_")} for p in cfg.get("profiles") or []]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def quoted(v):
    return json.dumps(str(v), ensure_ascii=False)


def squeezed(line):
    """A line of config.toml without its spaces, to see what it starts."""
    return "".join(line.split())


def profile_lines(lines, index):
    """Where the index-th profile starts, and where the next one does (or the file ends)."""
    heads = [i for i, line in enumerate(lines) if squeezed(line).startswith("[[profiles]]")] + [len(lines)]
    if not 0 <= index < len(heads) - 1:
        raise ValueError("that profile isn't in config.toml")
    return heads[index], heads[index + 1]


def with_value(text, index, key, value):
    """config.toml with one setting changed, everything else (comments too) as it was: the index-th profile's, or one
    from the top of the file (index None)."""
    lines = text.splitlines(keepends=True)
    start = -1 if index is None else profile_lines(lines, index)[0]
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"\s*\[", lines[i])), len(lines))
    at = next((i for i in range(start + 1, end) if re.match(rf"\s*{key}\s*=", lines[i])), None)
    if at is None:
        if start >= 0:
            lines[start] = lines[start].rstrip("\r\n") + "\n"
        lines.insert(start + 1, f"{key} = {quoted(value)}\n")
    else:
        lines[at] = re.sub(r"""=\s*("[^"\n]*"|'[^'\n]*')?""", lambda _: f"= {quoted(value)}", lines[at], count=1)
    out = "".join(lines)
    cfg = tomllib.loads(out)
    if (cfg if index is None else cfg["profiles"][index]).get(key) != value:
        raise ValueError(f"couldn't change {key} in config.toml")
    return out


def write(text):
    tmp = bot.CONFIG + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, bot.CONFIG)


def save_key(name, index, key):
    text, cfg = raw_config()  # read again: it may have been edited while waiting
    names = [str(p.get("name") or "?") for p in cfg["profiles"]]
    if index >= len(names) or names[index] != name:
        index = names.index(name)
    write(with_value(text, index, "metadb_api_key", key))
    try:
        bot.CURRENT["cfg"] = bot.load_config(bot.CONFIG)
    except SystemExit as e:  # the media server isn't filled in yet: the key is saved, setup goes on
        bot.CURRENT["cfg"] = {**bot.CURRENT["cfg"], "setup": str(e)}
    bot.WAKE.set()


def start(index):
    """Asks MetaDB for a code. The state to show, or raises ValueError with what's wrong."""
    known = profiles()
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(known):
        raise ValueError("That profile isn't in config.toml.")
    base = str(raw_config()[1].get("metadb_url") or "https://metadb.net").rstrip("/")
    try:
        got = post(base + "/api/connect", {"app": "watchlink"})
        code, url, device = got["user_code"], got["verification_uri"], got["device_code"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        slow = isinstance(e, KeyError) and got.get("error") == "slow_down"
        raise ValueError("Too many tries. Wait ten minutes." if slow else "MetaDB didn't answer. Try again in a minute.") from e
    if not str(url).startswith(("http://", "https://")):
        raise ValueError("MetaDB sent a bad address.")
    state = {"status": "waiting", "profile": known[index]["name"], "code": code, "url": url}
    with LOCK:
        STATE.clear()
        STATE.update(state)
    wait = (base, device, known[index]["name"], index, code, max(1, int(got.get("interval") or 3)), time.time() + int(got.get("expires_in") or 600))
    threading.Thread(target=poll, args=wait, daemon=True).start()
    return state


def poll(base, device, name, index, code, interval, until):
    def done(**new):
        with LOCK:
            if STATE.get("code") == code:
                STATE.update(new)

    while time.time() < until:
        time.sleep(interval)
        with LOCK:
            if STATE.get("code") != code:  # Connect was pressed again: this code is dropped
                return
        try:
            got = post(base + "/api/connect/token", {"device_code": device})
        except (OSError, ValueError):
            continue  # MetaDB restarting, or the network: keep trying until the code runs out
        if got.get("api_key"):
            try:
                save_key(name, index, got["api_key"])
            except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
                bot.log(f"{name}: connected to MetaDB, but config.toml couldn't be changed ({e})")
                return done(status="failed", error="Connected, but the key couldn't be saved in config.toml. Check the file and try again.")
            bot.log(f"{name}: connected to MetaDB as {got.get('username')}")
            return done(status="connected", username=got.get("username"))
        if got.get("error") == "access_denied":
            return done(status="failed", error="It wasn't allowed on MetaDB.")
        if got.get("error") == "expired_token":
            break
    done(status="failed", error="The code ran out. Press Connect again.")


def state():
    with LOCK:
        return {**STATE, "profiles": profiles()}
