# MetaDB Watchlink

Keeps your [MetaDB](https://metadb.net) watch history in step with your media servers. Watch something on **Plex, Emby, Jellyfin or Silo**, and a few minutes later it's marked watched on MetaDB: movies as watched, shows as "episodes watched", with the date you watched them.

- **Plex, Emby, Jellyfin and Silo**, as many servers as you like
- **Players, monitors and trackers too**: Tautulli, Tracearr, Kodi, Stremio, SIMKL, AniList, MyAnimeList, Kitsu, MDBList, TMDB, PublicMetaDB and FlickList, with their ratings and watchlists where they keep them (see "Other sources")
- **History import** on the first run: everything, from a date, or nothing
- **Keeps syncing** new plays every few minutes after that
- **Several people**: one profile per person, each to their own MetaDB account
- **Its own matching, nothing to install**: no agents or plugins on your media server; anime and any numbering land on the right TMDB episode
- **Web UI**: dashboard, your synced anime, TV shows and movies, history of every play and why, matching by hand, logs and settings, on port 8091
- **Dry run** to see what would be sent before anything is
- **Docker**, set up with one config file

**The manual** is in [`docs/`](docs/README.md): installation, setup, every setting, the web UI, matching and troubleshooting. It's laid out for GitBook (`.gitbook.yaml`).

## How it works

```
Plex, Jellyfin, trackers…  ──>  Watchlink (one container in your homelab: bot + matcher)  ──>  metadb.net's public API
```

- **The bot** (Python) runs next to your media servers. It reads their watch history, and your trackers', with the TMDB, IMDb or TheTVDB ID from their own metadata, or else the title and year.
- **The matcher** (Go, `server/`) runs inside the same container; the bot starts it on `127.0.0.1`. It finds the MetaDB title and the TMDB episode (see "Matching") and saves each play, rating and watchlist entry through MetaDB's public API with your API key: `PUT /api/v1/me/watched`, `/rating` and `/me/watchlist`, the same as ticking it on the site. Nothing runs on MetaDB's side, and nothing touches its database.

How a play counts on MetaDB:

- **Progress only moves forward.** Watching S02E05 of a show logs it and every earlier episode not logged yet, on the same date (counted from season 1; specials don't count). Rewatches, and plays sent twice, change nothing.
- **The last episode marks a show Completed**, and a movie is Completed when watched.
- **A watched title leaves your watchlist**, as on the site.
- **Imported plays keep their dates**, so an import doesn't flood this week's "Most watched".

## Matching

Watchlink does its own matching. It uses only what Plex, Emby, Jellyfin and Silo have out of the box, so there's no agent, plugin or extra install on your media server. Plex's HAMA agent isn't read. Jellyfin's AniDB plugin is used if you have it, but it's never needed.

**Which title.** It uses the TMDB, TheTVDB, IMDb or AniDB ID from your server's own metadata (AniDB through Jellyfin's AniDB plugin). A title known only by AniList, MyAnimeList, Kitsu or SIMKL IDs (Emby's, Jellyfin's and Silo's anime plugins) is found through [AniBridge's mappings](https://github.com/anibridge/anibridge-mappings) (AniList, MyAnimeList), then [animeApi](https://github.com/nattadasu/animeApi) (all four). Without one (an unmatched item, a local or third-party agent), it searches MetaDB by title and year. A show is only taken if it aired an episode on the day yours did, so a remake or another show with the same name isn't picked. A movie is only taken if exactly one has that title and year. Anything unproven is skipped and named in the log, never guessed.

**Which episode.** MetaDB counts by TMDB's seasons, but servers number episodes their own way: TheTVDB's seasons (Sonarr's file names), absolute numbers, AniDB-style entries per season. Three things find the TMDB episode, all from MetaDB's own data:

- **TheTVDB's numbering**, through MetaDB's episode orders, which match every TheTVDB episode to its TMDB one. Plex says which order each show or library uses (TheTVDB aired, DVD or absolute, or TheMovieDB). For Emby, Jellyfin and Silo, set `numbering` in the config (`tvdb` if Sonarr names your files). MetaDB has these orders when TheTVDB is switched on for it.
- **The air date**, which doesn't change between databases: the TMDB episode that aired the same day, in MetaDB's season lists.
- **The title**, when neither of those finds it: the one TMDB episode with the same title ("Episode 5" and the like don't count as titles). TheTVDB and TMDB sometimes disagree on both the season and the date.

Numbered by a TheTVDB order, the order goes first and the air date backs it up. Otherwise the air date goes first, then TheTVDB's aired order (unless the server numbers by TMDB).

**Anime fallback.** For anime only, and only when the above can't place an episode, the matcher tries [AniBridge's mappings](https://github.com/anibridge/anibridge-mappings) (MIT; hand-checked links between AniDB, TheTVDB and TMDB episodes, updated daily). It downloads them when it starts and once a day (`MAPPINGS_URL`; set it empty to turn the fallback off), along with animeApi (`ANIMEAPI_URL`; AGPL-3.0, downloaded while running and never copied into this repository), which adds the AniDB, AniList and MyAnimeList IDs of titles known by Kitsu or SIMKL IDs. If nothing places an episode, it keeps the numbers your server sent, except AniDB-numbered ones (every season from 1), which aren't counted rather than guessed. A show known only by anime sites' IDs (AniDB, AniList, MyAnimeList, Kitsu, SIMKL) is taken as numbered per entry, every season from 1, as those sites do; `numbering = "anidb"` says so for a whole library.

| Case | What happens |
| --- | --- |
| TheTVDB splits a season TMDB keeps whole (TheTVDB S03E01 is TMDB S02E06) | MetaDB's TheTVDB order translates it, with or without an air date |
| Absolute numbering (Plex set to TheTVDB absolute, or `numbering = "tvdb-absolute"`) | MetaDB's absolute order translates it |
| An episode TheTVDB has but TMDB doesn't | The air date, else it can't be counted; the episodes after it still land on the right TMDB ones |
| Anime season numbered from 1 again ("Season 2", episode 3) | Its air date finds TMDB S02E03; without one, AniBridge's mappings |
| Anime TMDB and TheTVDB split differently, with MetaDB's TheTVDB orders off | AniBridge's mappings, if no air date matched |
| An anime episode AniBridge says has no TMDB counterpart | Can't be counted |
| A show known only by its AniList, MyAnimeList, Kitsu or SIMKL ID | Found through AniBridge's mappings or animeApi, then placed like any other |
| Aired past midnight in Japan (dates a day apart) | A day either side counts, if nothing aired that exact day |
| Double premiere, or a whole season released at once | The same title wins, then the same numbers, then the first that day |
| One file with two episodes (S01E05-E06) | Both count (Emby, Jellyfin, Silo) |
| A special that TMDB lists as a regular episode, or the reverse | TMDB decides: its regular episodes count, its specials don't |
| No air date and no TheTVDB order | Your server's numbering, if TMDB has that episode; season 1 past its end counts from the start |
| An episode TMDB doesn't list yet (a new season) | Not counted, rather than marking the show finished |
| A title with a suffix ("The Office (US)", "Doctor Who (2005)") | Searched without it |
| Two shows with the same name and no year | The air date decides; if neither aired then, skipped |
| Same movie title twice and no year | Skipped |
| Deleted from your server | Found by title if it can be proven, else skipped |
| Watched again, or sent twice | Changes nothing: progress only moves forward |

MetaDB's season lists, episode orders and search results are kept for 6 hours, so a long show costs its season count in API calls once (One Piece: about 22).

## Set up the bot (homelab)

Start the container and open `http://<the machine running the bot>:8091`. A new install walks you through it: choose a password, connect MetaDB, sign in to Plex, Jellyfin, Emby or Silo, and pick what to import. To fill in the config yourself instead:

1. Your MetaDB account: once it runs, press **Connect** under **Settings** in the web UI (needs `ui_password`) and allow it on MetaDB. Or make a key on MetaDB under **Settings → Imports and apps** and paste it into the config.
2. Get the files and make your config:

   ```bash
   git clone https://github.com/Jakethesnkae/MetaDB-watchlink.git && cd MetaDB-watchlink
   mkdir config && cp config.example.toml config/config.toml
   nano config/config.toml   # or start it and fill it in under Settings in the web UI
   ```

3. See what it would send, then start it:

   ```bash
   docker compose run --rm watchlink --once --dry-run
   docker compose up -d
   docker compose logs -f
   ```

The container runs as user `1000:1000`. If `./config` belongs to someone else, set `PUID` and `PGID` (for example in a `.env` file next to `compose.yml`). On the first start it writes a starter `config/config.toml` if there's none and waits until it's filled in, in the web UI or in the file. The bot saves its place in `config/state.json`. Delete that file to import again from the start (already-logged plays change nothing).

### Unraid

1. In **Apps** (Community Applications), search for **MetaDB Watchlink** and click **Install**. Until it's listed there, add the template by hand in Unraid's terminal, then go to **Docker → Add Container** and pick **MetaDB-Watchlink** under Template:

   ```bash
   wget -O /boot/config/plugins/dockerMan/templates-user/my-MetaDB-Watchlink.xml \
     https://raw.githubusercontent.com/Jakethesnkae/MetaDB-watchlink/main/templates/metadb-watchlink.xml
   ```

2. Set a **Web UI password** and **Apply**.
3. Open the web UI from the container's icon and follow the setup: connect MetaDB, sign in to your media server and pick what to import. Syncing starts straight away.

Everything lives in `appdata/metadb-watchlink`, owned by `nobody:users` (PUID 99, PGID 100, under Advanced). You can edit `config.toml` there instead: before the first sync the bot picks it up within a few seconds; after that, restart the container (changes saved in the web UI apply straight away).

### Web UI

Open `http://<the machine running the bot>:8091`. It works on a phone too.

| Page | What it's for |
| --- | --- |
| Dashboard | Totals, each server's status (how far it's got, errors, when it last checked), the latest plays, **Sync now** and **Preview** (a dry run you can look through) |
| Anime, TV shows, Movies | Everything synced, as posters, with episodes watched and when you last watched. Open one to see how it was matched, and to correct it. Anime holds anime shows and movies (animation from Japan, by TMDB's genres, language and country); the others hold the rest |
| Matching | What couldn't be placed, one by one: press **Match** and pick the title and episode on MetaDB. Below it, how every title and episode was matched, and its pages on MetaDB, TMDB, TheTVDB and IMDb |
| History | Every play: logged, not counted or skipped, and why, with a link to the title on MetaDB. Filter and search it |
| Logs | The bot's last 1,000 log lines |
| Settings | Connect your MetaDB account, and edit `config.toml`; it's checked before it's saved |
| About | What it does and how it matches |

Set `ui_password` in `config.toml` to use Sync now, Preview, Matching and Settings; the UI then opens on a login page, and signing in keeps you in for 30 days (changing the password signs everyone out; **Sign out** is at the bottom of the sidebar). Without a password the UI is read-only, and API keys and tokens are never shown either way. The UI is plain HTTP, so keep it on your home network (or behind your reverse proxy with HTTPS). History, the library and pinned matches are kept in `config/events.json`, `config/library.json` and `config/matches.json`. The library fills as plays are logged, and an update fills in by itself what's missing from it.

### Config

```toml
interval_minutes = 5

[[profiles]]
name = "me"
metadb_api_key = "mdb_..."
import = "all"            # "all", "none", or a date like "2025-01-01"

  [[profiles.sources]]
  type = "plex"
  url = "http://192.168.1.10:32400"
  token = "..."

  [[profiles.sources]]
  type = "jellyfin"       # or "emby", or "silo"
  url = "http://192.168.1.10:8096"
  api_key = "..."
  user = "yourname"
```

`config.example.toml` has every setting. Any value can come from the environment, as in `metadb_api_key = "${JAKE_METADB_KEY}"`.

| Server | What it needs |
| --- | --- |
| Plex | `token`: your [X-Plex-Token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/). `account_id`: whose plays to send. It defaults to `1`, the server's owner; the others are listed at `http://<server>:32400/accounts?X-Plex-Token=<token>`. |
| Emby, Jellyfin | `api_key`: an admin API key (Dashboard → API Keys). `user`: your user name on that server. `numbering` (optional): how your files number episodes, `tvdb` (Sonarr), `tvdb-dvd`, `tvdb-absolute`, `tmdb` or `anidb` (see "Matching"). |
| Silo | Same as Jellyfin: Silo speaks Jellyfin's API. `api_key` comes from Silo's admin settings. |

### Other sources

Everything comes into MetaDB; nothing is written back to these services. `config.example.toml` has a block to copy for each one.

| Source | Brings in | What it needs |
| --- | --- | --- |
| Tautulli | Plex history (finished plays) | `url`, `api_key`, `user` (optional: your Plex user name) |
| Tracearr | Plex, Jellyfin and Emby history | `url`, `api_key` (`trr_pub_…`), `user` |
| Kodi | history, your ratings | `url` (allow HTTP control in Kodi), `user` and `password` if Kodi's web server has them |
| Stremio | history, library as watchlist | `auth_key`: `python bot.py connect stremio` |
| SIMKL | history, ratings, Plan to Watch | `client_id` (a free app at simkl.com/settings/developer), `access_token`: `python bot.py connect simkl` |
| AniList | progress, scores, Planning | `user`; `token` only for a private list |
| MyAnimeList | progress, scores, Plan to Watch | `user` (a public list), `client_id` (myanimelist.net/apiconfig) |
| Kitsu | progress, ratings, Planned | `user` (a public library) |
| MDBList | history, ratings, watchlist | `api_key` |
| TMDB | ratings, watchlist (TMDB keeps no history) | `account_id`, `access_token`: `python bot.py connect tmdb` |
| PublicMetaDB | history, watchlist | `api_key` (`pm-…`) |
| FlickList | history, ratings, watchlist | `api_key` with the read scope (`fs_live_…`) |

`connect` signs in once and saves it in your config: run `docker exec -it metadb-watchlink python bot.py connect simkl`, then restart the container. Passwords are never stored (Stremio's is swapped for its key; Kodi's web server login is the exception, so use `${KODI_PASSWORD}`).

- **Anime trackers** (AniList, MyAnimeList, Kitsu) keep "episodes watched" per season entry. Watchlink sends that as the entry's episode, and the matcher places it on TMDB through AniBridge's mappings, like an AniDB-numbered file. They don't date each episode, so the entry's last change is used.
- **Ratings:** the newer one wins. A rating you make on MetaDB after the tracker's is kept. A score a service doesn't date (Kodi, anime trackers) is sent once, and again when you change it. MetaDB's API dates a rating, and a watchlist entry, when it's saved: imported ones show today's date on MetaDB, unlike plays, which keep theirs.
- **Watchlist:** added as on MetaDB's own Trakt import, never for a title you're already watching or have watched. Removing it on the service doesn't remove it on MetaDB.
- **Trakt** isn't a Watchlink source: MetaDB connects to Trakt itself (Settings → Trakt) and brings in history, ratings and watchlist every hour.
- **Not supported:** Sofa Time, Movie Paradise and Bingebase have no public API. PunchPlay has no personal API key (its API is for apps that sign in with OAuth). Nuvio, Floppy and Scrob don't document how to read your history. WeTrakr's public API isn't out yet. Tofa wasn't found; it's left out until there's a link to it.

### The matcher

The bot starts it and talks to it on `127.0.0.1:8090` (`WATCHLINK_MATCHER_PORT`). It saves through the MetaDB at `metadb_url` (default `https://metadb.net`). It downloads AniBridge's mappings and animeApi when it starts and once a day (`MAPPINGS_URL`, `ANIMEAPI_URL`; set either empty to turn it off); the first sync waits up to a minute for them. To run it somewhere else, start `/app/watchlink-server` with `LISTEN=0.0.0.0:8090` and set `watchlink_url` in the config.

MetaDB's limit is 40 API requests per 10 seconds per key. Titles are cached for 6 hours, so a long show costs one lookup, and each play, rating or watchlist entry is one write; the bot waits when MetaDB says so (`Retry-After`). A big first import takes a few minutes.

What the matcher answers, for the bot (`Authorization: Bearer <MetaDB API key>`):

```
POST /api/watched/{movie|tv}/{id}     {"season": 2, "episode": 5, "watched_at": "2026-12-10T21:30:00Z", "aired": "2012-04-29",
                                       "episode_title": "Garden of Bones", "span": 0, "name": "Game of Thrones", "year": 2011,
                                       "numbering": "tvdb-default", "ids": {"tmdb": "1399", "tvdb": "121361"}}
POST /api/rating/{movie|tv}/{id}      {"score": 8.5, "rated_at": "2026-12-10T21:30:00Z", "name", "year", "ids"}
POST /api/watchlist/{movie|tv}/{id}   {"name", "year", "ids"}
GET  /api/me                          (MetaDB's /api/v1/me: is the key good?)
GET  /health                          (and how many AniBridge and animeApi entries are loaded)
```

`{id}` is anything MetaDB's API takes (`550`, `m1042`, `imdb-tt0137523`, `tvdb-81189`, `anidb-1`), or `search`: the title is then found by anime sites' `ids`, else by `name` and `year`, proven by `aired`. `numbering` says how `season` and `episode` are numbered: `tvdb-default`, `tvdb-dvd`, `tvdb-absolute`, `tmdb` or `anidb`. `span` counts more episodes in the same file. A play answers `{"id": "t87", "progress": 13}` (episodes logged now), or a `note` when it isn't counted; a rating or watchlist entry answers `{"id", "saved"}` (`false`: MetaDB kept what it had). Errors are MetaDB's: `{"error": {"code", "message"}}`, with `Retry-After` on a `429`.

## License

MIT. See [LICENSE](LICENSE).

## Tests

```bash
(cd server && go test ./...)               # the matcher's tests (Go)
python -m unittest discover -s tests       # the bot's, the web UI's and end to end
```

The end-to-end test builds the matcher (or uses `WATCHLINK_SERVER_BIN`), has the bot start it, and runs the bot against fake Plex and Jellyfin servers through it into a fake MetaDB API that logs plays as MetaDB does, with fake mapping files. CI runs both. Each change on `main` goes to `ghcr.io/jakethesnkae/metadb-watchlink:edge` right away, and to `:latest`, the one people run, once a night (or at once: **Actions → CI → Run workflow**), if it's signed.

## Signed releases

Every release is signed with a key that isn't on GitHub, so someone who gets into the GitHub account can't make one that passes this check. Docker and Unraid don't check it by themselves. To do it, install [cosign](https://docs.sigstore.dev/cosign/system_config/installation/), keep your own copy of [`cosign.pub`](cosign.pub) (a changed one in this repository would prove nothing), and run this before updating:

```bash
cosign verify --key cosign.pub ghcr.io/jakethesnkae/metadb-watchlink:latest
```

**Making a release** (the owner): run `./sign.sh` after a change on `main` has been built. It signs the newest `:edge` image, which becomes `:latest` that night. An unsigned one never does.

## Not yet

- **Ratings from Plex, Emby and Jellyfin** aren't sent (Kodi's are), and reviews from anywhere.
- **Removing a play** on your media server doesn't remove it on MetaDB.
- **Air dates are trusted.** A wrong date on your server or on TMDB lands the play on the wrong episode.
- **Marked as watched by hand on Plex** is sent for the server's owner only: Plex doesn't show the owner's token what shared users marked. Their real plays are sent.
- **Plex and two-episode files:** Plex lists each part as its own episode, so each counts when Plex logs it.
