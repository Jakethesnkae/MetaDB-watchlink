---
description: The dashboard, your library, history, logs and settings.
---

# The web UI

Open `http://<the machine running Watchlink>:8091`. It works on a phone too.

![The dashboard](../screenshot-dashboard.png)

## Signing in

With a password set (`ui_password`, or `WATCHLINK_UI_PASSWORD` on the container), the web UI opens on a login page. Signing in keeps you in for 30 days on that browser. **Sign out** is at the bottom of the sidebar.

* Changing the password signs everyone out.
* A wrong password takes a second, and only one is checked at a time, so guessing is slow.
* Without a password, the web UI is read-only: you can look, but not sync or change settings.

{% hint style="warning" %}
The web UI is plain HTTP. Keep it on your home network, or put it behind your reverse proxy with HTTPS. If that proxy caches pages (Cloudflare's "Cache Everything", for example), turn caching off for Watchlink, or the pages won't update.
{% endhint %}

## Pages

| Page | What it's for |
| --- | --- |
| **Dashboard** | Totals, each source's status (how far it's got, errors, when it last checked), the latest plays, and the **Sync now** and **Preview** buttons |
| **Anime, TV shows, Movies** | Everything synced, as posters, with episodes watched and when you last watched. Open one to see [how it was matched](matching.md#see-how-everything-was-matched), episode by episode, and to correct it |
| **Matching** | [How each title and episode was matched](matching.md#see-how-everything-was-matched), and what it's linked to. What couldn't be placed is at the top: [pick it by hand](pinned-matches.md) |
| **History** | Every play: logged, not counted, skipped, rated or added to the watchlist, and why. Filter and search it |
| **Logs** | Watchlink's last 1,000 log lines |
| **Settings** | Edit `config.toml`. It's checked before it's saved |
| **About** | What Watchlink does and how it matches |

![The Anime page](../screenshot-anime.png)

## Sync now and Preview

* **Sync now** runs a sync straight away instead of waiting for the next check.
* **Preview** is a dry run: it lists what would be sent, under History, and sends nothing.

## What History's results mean

| Result | Meaning |
| --- | --- |
| Logged | Saved on MetaDB |
| Rated | A rating saved on MetaDB |
| Watchlist | Added to your MetaDB watchlist |
| Kept | MetaDB already had it: a newer rating, or the title is already being watched |
| Not counted | Found the title, but not the episode: usually one TMDB doesn't list yet |
| Can't be counted | A special, or an episode only TheTVDB has. MetaDB counts TMDB's regular episodes, so there's nothing to match it to |
| Not aired yet | The episode hasn't aired yet on TMDB. It's sent by itself once it has |
| Skipped | Couldn't be matched for sure. The reason is shown; **Match** fixes it |
| Preview | What a dry run would have sent |

## The Anime page

Anime shows and movies are those TMDB lists as animation from Japan (by genre, language and country). TV shows and Movies hold the rest. The pages fill as plays are logged, and an update fills in by itself what's missing from them.
