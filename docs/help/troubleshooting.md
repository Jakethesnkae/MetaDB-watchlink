---
description: What to check when something isn't working.
---

# Troubleshooting

Start with **Logs** in the web UI. Most problems are named there in plain words. The container's own log (`docker logs metadb-watchlink`, or the log icon on Unraid) also has the matcher's lines.

## It says Syncing, but nothing happens

The first import reads your whole history before it sends anything. Under **Logs** you'll see:

1. "starting the matcher…": up to a minute the first time, while the anime mappings download.
2. "reading history (the first import can take a few minutes)".
3. "read 200 plays from Plex so far…", as it goes.
4. Each play as it's logged.

"MetaDB's limit… waiting" is normal on a big import: MetaDB allows 40 requests every 10 seconds, and Watchlink waits when told to.

## The web UI doesn't load

* Is the container running? (`docker ps`, or the Docker tab on Unraid.)
* Is port 8091 published, and is it the port you're opening?
* Look at the container's log for an error at start.

## The login page keeps coming back

* Check the password: `ui_password` in `config.toml` wins over `WATCHLINK_UI_PASSWORD`.
* Behind a reverse proxy or Cloudflare: turn off page caching for Watchlink ("Cache Everything" caches its live data too).
* Allow cookies for Watchlink's address: signing in sets one.

## "MetaDB refused the API key"

The log and the dashboard say "MetaDB refused the API key", with MetaDB's reason. The `metadb_api_key` is wrong, expired or deleted. Create a new one on MetaDB under **Settings → API keys**, paste it in, and **Save**.

## Can't read the history

* **Plex:** check `url` (only the server's address) and `token`. A token stops working if you sign out of all devices on Plex.
* **Jellyfin, Emby, Silo:** check `api_key` and `user`. The log lists the server's user names if `user` doesn't match one.
* Can the container reach the server? An address like `localhost` means the container itself. Use the server's IP or name.

## Plays are skipped

History says why for each one. Usually your server has no IDs for the title, or the wrong ones. Fix the match on your server, or [match them by hand](../using-watchlink/pinned-matches.md).

## Do I have to redo skipped plays?

No. Watchlink keeps every play that was skipped or not counted (the last 2,000 per source) and tries it again by itself: after each update or restart, once a day, and when you match something by hand. When one goes through, it's marked Logged in History.

It uses what your server said at the time. If you've since fixed the title's match on your server, match it in Watchlink as well, or import again (below).

## "MetaDB isn't answering, so this sync stopped part way"

MetaDB was down or restarting (its answer, often a 502, is in brackets), or your network was. There's nothing to do: Watchlink waits up to about two minutes for it, then stops and carries on from there at the next sync. Nothing is lost.

If it keeps coming back, check that metadb.net opens in your browser.

## "Not counted"

The title was found, but not the episode: usually one TMDB doesn't list yet. When TMDB adds it, Watchlink counts it by itself within a day.

**Can't be counted** means MetaDB has nowhere to put it: TMDB lists it as a special, or only TheTVDB has it.

## "The anime mappings aren't loaded yet"

Watchlink couldn't download AniBridge's mappings or animeApi. It keeps syncing without the anime fallback and tries again daily. The container's log says why: usually the container can't reach GitHub or `animeapi.my.id`.

## `/config` is not writable

The log says it can't save. With a bind mount, set `PUID` and `PGID` to the folder's owner. See [Docker setup](../getting-started/installation/docker-setup.md#container-user-and-permissions).

## A change in config.toml did nothing

Changes saved under **Settings** apply at the next sync. Changes made in the file apply after a container restart.

## Import everything again

Delete `state.json` in your config folder and restart. Plays already on MetaDB aren't doubled.
