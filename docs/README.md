---
description: Keep your MetaDB watch history in step with your media servers and trackers.
---

# MetaDB Watchlink

![What you watch, kept on MetaDB](banner.png)

Watch something on **Plex, Emby, Jellyfin or Silo**, and a few minutes later it's marked watched on [MetaDB](https://metadb.net): movies as watched, shows as "episodes watched", with the date you watched them.

Watchlink is one Docker container that runs in your homelab, next to your media servers. It reads their watch history, works out which MetaDB title and episode each play is, and saves it through MetaDB's public API with your API key.

## What it does

* **Media servers:** Plex, Emby, Jellyfin and Silo, as many as you like.
* **Players, monitors and trackers:** Tofa, Tautulli, Tracearr, Kodi, Stremio, SIMKL, AniList, MyAnimeList, Kitsu, MDBList, TMDB, PublicMetaDB, FlickList, Floppy, Scrob, PunchPlay and Nuvio, with their ratings and watchlists where they keep them.
* **History import** on the first run: everything, from a date, or nothing.
* **Keeps syncing** new plays every few minutes after that.
* **Several people:** one profile per person, each to their own MetaDB account.
* **Its own matching:** no agent or plugin to install on your media server. Anime and any episode numbering land on the right TMDB episode.
* **Web UI** on port 8091: dashboard, your synced anime, TV shows and movies, the history of every play and why, matching by hand, logs and settings.
* **Dry run** to see what would be sent before anything is.

{% hint style="success" %}
**Fastest path:** install it, open the web UI and follow its four steps. There's no config file to write. See [Installation](getting-started/installation/README.md).
{% endhint %}

## Where to start

* New here: [How it works](getting-started/how-it-works.md), then [Installation](getting-started/installation/README.md).
* Installed: [First-time setup](getting-started/first-time-setup.md).
* Something's wrong: [Troubleshooting](help/troubleshooting.md).

Watchlink is open source (MIT) at [github.com/Jakethesnkae/MetaDB-watchlink](https://github.com/Jakethesnkae/MetaDB-watchlink).
