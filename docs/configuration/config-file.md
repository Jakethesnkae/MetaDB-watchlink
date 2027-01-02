---
description: Every setting in config.toml.
---

# The config file

Everything Watchlink does is set in one file, `config.toml`, in your config folder (`/config` in the container). Edit it under **Settings** in the web UI, or in any text editor.

* Lines starting with `#` are notes, and Watchlink skips them. To switch an example on, delete the `#` at the start of each of its lines.
* It's checked before the web UI saves it, and a file with a mistake is never used: Watchlink says what's wrong and keeps the last good settings.
* Saved under **Settings**, changes apply from the next sync, without a restart (except `ui_port`). Edited in the file, they apply when the container restarts, or within seconds while Watchlink is still waiting for its first valid config.

## General settings

```toml
interval_minutes = 5
dry_run = false
ui_password = ""
# ui_port = 8091
# metadb_url = "https://metadb.net"
```

| Setting | Default | What it does |
| --- | --- | --- |
| `interval_minutes` | `5` | How often to check for new plays after the first import |
| `dry_run` | `false` | `true`: only show what would be sent, and send nothing |
| `ui_password` | empty | The web UI's login password. One chosen in the web UI is kept scrambled (`scrypt:…`); to change it, type a new one in its place. Empty: the web UI is read-only. Can also come from `WATCHLINK_UI_PASSWORD` |
| `ui_port` | `8091` | The web UI's port inside the container. Needs a restart |
| `metadb_url` | `https://metadb.net` | Where MetaDB is. Plays are saved through its API there |
| `watchlink_url` | empty | Only to use a matcher running somewhere else. Leave it out |

## Profiles

One profile per person. Each sends to the MetaDB account its API key belongs to.

```toml
[[profiles]]
name = "me"
metadb_api_key = "mdb_..."
import = "all"
```

| Setting | Required | What it does |
| --- | --- | --- |
| `name` | yes | Any label, shown in the web UI and logs. Changing it later makes Watchlink import that profile again; nothing is doubled on MetaDB |
| `metadb_api_key` | yes | Filled in by **Connect** under Settings in the web UI, or a key from MetaDB → Settings → Imports and apps. Starts with `mdb_` |
| `import` | no | The first sync: `"all"` (default), `"none"` (only new plays), or a date like `"2025-01-01"` |

## Sources

Each `[[profiles.sources]]` block under a profile is one place to read from. Indenting them is only for readability.

```toml
  [[profiles.sources]]
  type = "plex"
  url = "http://192.168.1.10:32400"
  token = "..."
```

`type` says which kind. Each kind's settings are on its page:

* `plex`, `jellyfin`, `emby`, `silo`: [Media servers](media-servers.md)
* `tautulli`, `tracearr`, `kodi`, `stremio`, `simkl`, `anilist`, `myanimelist`, `kitsu`, `mdblist`, `tmdb`, `publicmetadb`, `flicklist`, `tofa`, `floppy`, `scrob`, `punchplay`, `nuvio`: [Players and trackers](players-and-trackers.md)

## Keeping keys out of the file

Any value can come from an environment variable, written as `${NAME}`:

```toml
metadb_api_key = "${MY_METADB_KEY}"
```

Then set `MY_METADB_KEY` on the container. Useful when you share or back up the file.

{% hint style="info" %}
The web UI never shows keys, tokens or passwords: not on the dashboard, not in History, not in the logs.
{% endhint %}

## Files in the config folder

| File | What's in it |
| --- | --- |
| `config.toml` | Your settings |
| `state.json` | Where each source is up to. Delete it to import everything again (plays already on MetaDB aren't doubled) |
| `events.json` | The last 2,000 plays for History |
| `library.json` | What's been synced, for the Anime, TV shows and Movies pages |
| `matches.json` | Matches you made by hand |
| `retry.json` | Plays that couldn't be placed, tried again by themselves |
| `links.json` | How each title and episode was matched, for the Matching tab |
