---
description: Settings you can give the container.
---

# Environment variables

All optional. Most people set only `WATCHLINK_UI_PASSWORD`, and `PUID`/`PGID` with a bind mount.

| Variable | Default | What it does |
| --- | --- | --- |
| `WATCHLINK_UI_PASSWORD` | empty | The web UI's login password, if `ui_password` isn't set in `config.toml` |
| `PUID` | `65534` | The user Watchlink runs as and gives `/config` to. Unraid: `99` |
| `PGID` | `65534` | That user's group. Unraid: `100` |
| `WATCHLINK_UI_PORT` | `8091` | The web UI's port before the config exists. After that, `ui_port` in the config |
| `WATCHLINK_CONFIG` | `/config/config.toml` | Where the config file is. The other files go in the same folder |
| `WATCHLINK_STATE` | next to the config | Where `state.json` is |
| `WATCHLINK_MATCHER_PORT` | `8090` | The matcher's port, inside the container only. Change it only if something else uses 8090 |
| `MAPPINGS_URL` | AniBridge's latest release | Where the anime episode mappings come from. Empty: off |
| `ANIMEAPI_URL` | animeApi | Where the anime ID list comes from. Empty: off |
| `TZ` | UTC | The time zone of the times in the log, like `America/New_York`. Dates sent to MetaDB are exact either way |

Any other variable can be used inside `config.toml` as `${NAME}`, to keep keys out of the file. See [The config file](../configuration/config-file.md#keeping-keys-out-of-the-file).

{% hint style="info" %}
`TZ` takes a name from the time zone database, like `Europe/London`, not an offset like `GMT-5`.
{% endhint %}
