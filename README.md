![MetaDB Watchlink: what you watch, kept on MetaDB. Plex, Jellyfin, Emby, Silo and 17 more, synced every few minutes.](docs/banner.png)

Watch something on Plex, Jellyfin, Emby or Silo, and a few minutes later it's marked watched on [MetaDB](https://metadb.net), with the date you watched it. Watchlink is one Docker container that runs at home, next to your media server.

**[Install](#install)** &nbsp;·&nbsp; **[What it works with](#what-it-works-with)** &nbsp;·&nbsp; **[The guide](docs/README.md)** &nbsp;·&nbsp; **[Help](docs/help/troubleshooting.md)**

## Set up in four steps

Choose a password, connect MetaDB, pick where you watch, and choose what to import. It's all in the browser, with no config file to write.

![The setup screen, asking "Where do you watch?" with Plex, Jellyfin, Emby and Silo as big buttons, and a button for other players and trackers](docs/screenshot-setup.png)

## Install

```bash
docker run -d --name metadb-watchlink \
  --restart unless-stopped \
  -p 8091:8091 \
  -v metadb-watchlink:/config \
  ghcr.io/jakethesnkae/metadb-watchlink:latest
```

Then open `http://<the machine running it>:8091` and follow the steps. Do it soon after installing: until you've chosen a password, anyone on your network could.

- **Unraid:** see [the Unraid guide](docs/getting-started/installation/unraid.md).
- **Docker Compose, Portainer or a NAS:** see [Docker setup](docs/getting-started/installation/docker-setup.md).

## What you get

- **Your whole history, if you want it.** The first run brings in everything, only what's new, or everything since a date.
- **The right episode, anime included.** Servers and sites number episodes differently. Watchlink finds the TMDB episode by ID, air date, title and anime mappings, and skips what it can't prove instead of guessing. [How matching works](docs/using-watchlink/matching.md)
- **Nothing to install on your media server.** No agent and no plugin.
- **Several people.** Each gets their own profile and their own MetaDB account.
- **A look before it sends.** Preview lists what would go to MetaDB and sends nothing.

![The dashboard: 1,752 plays logged, each source with how far it's got, and the latest plays](docs/screenshot-dashboard.png)

Every play is listed with what happened to it and why, and everything you've watched is there to browse.

![The Anime page: posters with episodes watched and when each was last watched](docs/screenshot-anime.png)

## What it works with

Everything comes into MetaDB. Nothing is written back to these apps.

| | App | Brings in |
| --- | --- | --- |
| **Media servers** | Plex, Jellyfin, Emby, Silo | What you watch, as you watch it |
| **Players** | Kodi | History, ratings |
| | Stremio, Nuvio | History, library as a watchlist |
| | Tofa | History, watchlist |
| **Monitors** | Tautulli | Plex history |
| | Tracearr | Plex, Jellyfin and Emby history |
| **Trackers** | SIMKL, MDBList, FlickList, Floppy, Scrob, PunchPlay | History, ratings, watchlist |
| | AniList, MyAnimeList, Kitsu | Episodes watched, ratings, planned titles |
| | PublicMetaDB | History, watchlist |
| | TMDB | Ratings, watchlist |

Trakt isn't on the list because MetaDB connects to it directly. [What each app needs](docs/configuration/players-and-trackers.md)

## How it works

```mermaid
flowchart LR
  A["Plex, Jellyfin, trackers…"] -->|"what you watched"| B["Watchlink, at home"] -->|"your API key"| C["MetaDB"]
```

Watchlink reads the watch history, works out which title and episode each play is, and saves it through MetaDB's public API, the same as ticking it on the site. Your keys stay in your container. [More on how it works](docs/getting-started/how-it-works.md)

## Good to know

- Removing a play on your media server doesn't remove it on MetaDB.
- Ratings from Plex, Jellyfin and Emby aren't sent. Kodi's and the trackers' are.
- Plays you mark by hand on Plex count for the server's owner only, because Plex doesn't share other people's.
- Keep the web page on your home network, or behind a reverse proxy with HTTPS.

More in the [FAQ](docs/help/faq.md).

<details>
<summary><b>For developers</b></summary>

The bot and the web UI are Python (`bot.py`, `sources.py`, `ui.py`); the matcher is Go (`server/`) and [has its own API](docs/reference/matcher-api.md).

```bash
(cd server && go test ./...)               # the matcher's tests
python -m unittest discover -s tests       # the bot's, the web UI's and end to end
```

The end-to-end test runs the bot and the matcher against stand-in Plex, Jellyfin and MetaDB servers. Each change on `main` goes to the `:edge` image right away, and to `:latest` once a night (or at once: **Actions → CI → Run workflow**).

</details>

## License

[MIT](LICENSE). Watchlink isn't affiliated with Plex, Jellyfin, Emby or any other app named here.
