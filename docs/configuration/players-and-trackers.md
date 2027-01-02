---
description: Tofa, Tautulli, Tracearr, Kodi, Stremio, SIMKL, AniList, MyAnimeList, Kitsu, MDBList, TMDB, PublicMetaDB, FlickList, Floppy, Scrob, PunchPlay and Nuvio.
---

# Players and trackers

Besides media servers, Watchlink reads history, and where a service keeps them, ratings and watchlists. Everything comes **into** MetaDB. Nothing is written back to these services.

Add each as a `[[profiles.sources]]` block, like a media server. `config.example.toml` has a block for each one, with a `#` in front of every line: delete the `#`s and fill it in.

## What each one brings in

| Source | Brings in | What it needs |
| --- | --- | --- |
| Tautulli | Plex history (finished plays) | `url`, `api_key`, `user` (optional: your Plex user name) |
| Tracearr | Plex, Jellyfin and Emby history | `url`, `api_key` (`trr_pub_…`), `user` |
| Kodi | History, your ratings | `url`, and `user` and `password` if Kodi's web server has them |
| Stremio | History, your library as a watchlist | `auth_key` (see Connect one, below) |
| SIMKL | History, ratings, Plan to Watch | `client_id`, `access_token` (see Connect one) |
| AniList | Episodes watched, scores, Planning | `user`; `token` only for a private list |
| MyAnimeList | Episodes watched, scores, Plan to Watch | `user` (a public list), `client_id` |
| Kitsu | Episodes watched, ratings, Planned | `user` (a public library) |
| MDBList | History, ratings, watchlist | `api_key` |
| TMDB | Ratings, watchlist (TMDB keeps no history) | `account_id`, `access_token` (see Connect one) |
| PublicMetaDB | History, watchlist | `api_key` (`pm-…`) |
| FlickList | History, ratings, watchlist | `api_key` with the read scope (`fs_live_…`) |
| Tofa | History, watchlist | `url`, `api_key`; `profile` only for another household profile |
| Floppy | History, ratings, Planning | `url`, `api_key` |
| Scrob | History, ratings, watchlist | `url`, `api_key` |
| PunchPlay | History, ratings, Planning | `client_id`, `refresh_token` (see Connect one) |
| Nuvio | History, your library as a watchlist | `refresh_token`, `profile` (see Connect one) |

## Where to find each key

* **Tautulli:** Settings → Web Interface → API key.
* **Tracearr:** Settings → API.
* **Kodi:** Settings → Services → Control → allow remote control via HTTP. `url` is like `http://192.168.1.20:8080`.
* **SIMKL:** create a free app at simkl.com/settings/developer (any redirect URL). Its client ID is `client_id`.
* **MyAnimeList:** create an ID at myanimelist.net/apiconfig. Its client ID is `client_id`.
* **MDBList:** mdblist.com → Preferences → API key.
* **FlickList:** flicklist.tv → Settings → Developer → a key with the read scope.
* **Tofa:** Admin → Settings → API → a new key. Read only is enough. `url` is your server's own address; Tofa's keys don't work through tofa.tv.
* **Floppy:** Settings → Access & Tokens → API Token. Reading it switches on Floppy's own sync log for your account.
* **Scrob:** Connections → API Key.
* **PunchPlay:** create a public app at punchplay.tv/developers. Its client ID is `client_id`.

## Connect one

In the web UI, open **Settings → Apps** and pick it. During the first setup, the same list is under **Media server or app**. Fill in what it asks for, or sign in. Watchlink tries it once, then saves it in your config and starts syncing.

* **SIMKL, PunchPlay:** ask for your client ID, then show a code to allow on their site.
* **TMDB:** asks for your API Read Access Token, then opens a page to approve.
* **Stremio, Nuvio:** ask for your email and password, and swap them for a key. The password isn't stored. Nuvio also asks which profile.

PunchPlay and Nuvio change their sign-in as it's used. The newest one is kept in `tokens.json` in your config folder.

Without the web UI, run this on the machine with the container, then restart it (on Unraid, open the container's **Console** and run `python bot.py connect simkl`):

```bash
docker exec -it metadb-watchlink python bot.py connect simkl     # or any other one, in lower case
```

{% hint style="warning" %}
Kodi's web server login is the one password kept in the config. Use `password = "${KODI_PASSWORD}"` and set `KODI_PASSWORD` on the container to keep it out of the file.
{% endhint %}

## How their data lands on MetaDB

* **Anime trackers** (AniList, MyAnimeList, Kitsu) keep "episodes watched" per season entry. Watchlink places that on the right TMDB episode, like an anime file numbered per season. They don't date each episode, so the entry's last change is used as the date.
* **Ratings:** the newer one wins. A rating you make on MetaDB after the tracker's is kept. A score a service doesn't date (Kodi, anime trackers) is sent once, and again when you change it.
* **Watchlist:** a title is added unless you're already watching it or have watched it, as on MetaDB's own Trakt import. Removing it on the service doesn't remove it on MetaDB.

{% hint style="info" %}
MetaDB's API dates a rating, and a watchlist entry, when it's saved. So imported ones show the date of the import on MetaDB. Plays keep their own dates.
{% endhint %}

## Not here

* **Trakt:** MetaDB connects to Trakt itself (Settings → Trakt on MetaDB), and brings in history, ratings and watchlist every hour.
* **Sofa Time:** no public API.
* **BingeBase, Movie Paradise:** only apps they have approved can sign in.
* **WeTrakr:** gives out API keys on request.
* **Sonarr, Radarr:** they don't know what you've watched.
