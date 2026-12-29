---
description: Tautulli, Tracearr, Kodi, Stremio, SIMKL, AniList, MyAnimeList, Kitsu, MDBList, TMDB, PublicMetaDB and FlickList.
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
| Stremio | History, your library as a watchlist | `auth_key` (see Sign in once, below) |
| SIMKL | History, ratings, Plan to Watch | `client_id`, `access_token` (see Sign in once) |
| AniList | Episodes watched, scores, Planning | `user`; `token` only for a private list |
| MyAnimeList | Episodes watched, scores, Plan to Watch | `user` (a public list), `client_id` |
| Kitsu | Episodes watched, ratings, Planned | `user` (a public library) |
| MDBList | History, ratings, watchlist | `api_key` |
| TMDB | Ratings, watchlist (TMDB keeps no history) | `account_id`, `access_token` (see Sign in once) |
| PublicMetaDB | History, watchlist | `api_key` (`pm-…`) |
| FlickList | History, ratings, watchlist | `api_key` with the read scope (`fs_live_…`) |

## Where to find each key

* **Tautulli:** Settings → Web Interface → API key.
* **Tracearr:** Settings → API.
* **Kodi:** Settings → Services → Control → allow remote control via HTTP. `url` is like `http://192.168.1.20:8080`.
* **SIMKL:** create a free app at simkl.com/settings/developer (any redirect URL). Its client ID is `client_id`.
* **MyAnimeList:** create an ID at myanimelist.net/apiconfig. Its client ID is `client_id`.
* **MDBList:** mdblist.com → Preferences → API key.
* **FlickList:** flicklist.tv → Settings → Developer → a key with the read scope.

## Sign in once

SIMKL, TMDB and Stremio need you to sign in. Run this on the machine with the container, and follow what it says:

```bash
docker exec -it metadb-watchlink python bot.py connect simkl     # or tmdb, or stremio
```

It saves the sign-in in your config. Restart the container afterwards. To sign in again later, run it again.

* **SIMKL:** asks for your client ID, then shows a code to enter at simkl.com/pin.
* **TMDB:** asks for your API Read Access Token (themoviedb.org → Settings → API), then a link to approve.
* **Stremio:** asks for your email and password, and swaps them for a key. The password isn't stored.

On Unraid, open the container's **Console** and run `python bot.py connect simkl`.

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
* **Sofa Time, Movie Paradise, Bingebase:** no public API.
* **PunchPlay:** no personal API key; its API is for apps that sign in with OAuth.
* **Nuvio, Floppy, Scrob:** no documented way to read your history.
* **WeTrakr:** its public API isn't out yet.
