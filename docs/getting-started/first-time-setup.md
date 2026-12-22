---
description: From an empty config to your first sync.
---

# First-time setup

On its first start, Watchlink writes a starter `config.toml` in `/config` and waits. The dashboard says what's missing. As soon as the config is valid, it starts syncing: no restart needed.

{% stepper %}
{% step %}
### Connect your MetaDB account

In the web UI, open **Settings** and press **Connect**. MetaDB opens: check that it shows the same code, then press **Allow**. The key goes into your config by itself. This needs a web UI password.

Without the web UI: on MetaDB, open **Settings → Imports and apps**, create an API key (it starts with `mdb_`) and paste it into the config. Plays go to the account the key belongs to.
{% endstep %}

{% step %}
### Get your media server's key

* **Plex:** your X-Plex-Token. Open any item in Plex Web, choose **Get Info → View XML**, and copy what comes after `X-Plex-Token=` in the address. [Plex's guide](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/).
* **Jellyfin, Emby:** an API key from **Dashboard → API Keys**.
* **Silo:** an API key from Silo's admin settings.

{% hint style="danger" %}
These keys open your server and your MetaDB account. Paste them only into Watchlink, never into a chat or a forum post.
{% endhint %}
{% endstep %}

{% step %}
### Fill in the config

In the web UI, open **Settings** (or edit `config.toml` in your config folder):

```toml
[[profiles]]
name = "me"                  # any label
metadb_api_key = "mdb_..."
import = "all"               # "all", "none", or a date like "2025-01-01"

  [[profiles.sources]]
  type = "plex"
  url = "http://192.168.1.10:32400"
  token = "..."
```

For `url`, use only your server's address: `https://plex.example.com`, not a link to an item. Press **Save**. It's checked before it's saved, so a mistake can't break anything.
{% endstep %}

{% step %}
### Preview, then sync

On the dashboard, press **Preview**: a dry run that lists what would be sent, and sends nothing. If it looks right, press **Sync now**.

Follow it under **Logs**: "reading history", then "read 200 plays from Plex so far…", then each play as it's logged.
{% endstep %}
{% endstepper %}

## What `import` means

| Value | The first sync brings in |
| --- | --- |
| `"all"` | Your whole history |
| `"none"` | Nothing: only plays from now on |
| `"2025-01-01"` | Plays from that date on |

It only matters for the first sync of each source. After that, Watchlink remembers where each one is up to.

## Next steps

* More servers or trackers: [Media servers](../configuration/media-servers.md), [Players and trackers](../configuration/players-and-trackers.md).
* Other people on your Plex: [Several people](../configuration/several-people.md).
* A play was skipped: [Matching by hand](../using-watchlink/pinned-matches.md).
