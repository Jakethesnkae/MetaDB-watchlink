# MetaDB Watchlink

Keeps your [MetaDB](https://metadb.net) watch history in step with your media servers. Watch something on **Plex, Emby, Jellyfin or Silo**, and a few minutes later it's marked watched on MetaDB: movies as watched, shows as "episodes watched", with the date you watched them.

- **Plex, Emby, Jellyfin and Silo**, as many servers as you like
- **History import** on the first run: everything, from a date, or nothing
- **Keeps syncing** new plays every few minutes after that
- **Several people**: one profile per person, each to their own MetaDB account
- **Anime matching**: AniDB and TheTVDB numbering turned into TMDB's seasons with [AniBridge's mappings](https://github.com/anibridge/anibridge-mappings)
- **Dry run** to see what would be sent before anything is
- **Docker**, set up with one config file

## How it works

```
Plex / Emby / Jellyfin / Silo  ──>  Watchlink bot  ──>  Watchlink server  ──>  MetaDB
        (your homelab)              (your homelab)       (MetaDB's server)
```

- **The bot** runs next to your media servers. It reads their watch history, matches each title by the TMDB, IMDb, TheTVDB or AniDB id the server already has, and sends each play with your MetaDB API key.
- **The server** runs on the MetaDB server. MetaDB's public API can't log plays yet, so the server does it: it checks the API key against MetaDB's own key table, looks the title up through MetaDB's API, and logs the play in MetaDB's watch tracking tables, the same way the site's "episodes watched" does. It changes nothing in MetaDB's code.

How a play counts on MetaDB:

- **Progress only moves forward.** Watching S02E05 of a show sets "episodes watched" to its 5th episode of season 2 counted from the start (specials don't count). Rewatches, and plays sent twice, change nothing. Earlier episodes not yet logged are logged too, on the same date.
- **The last episode marks a show Completed**, and a movie is Completed when watched.
- **A watched title leaves your watchlist**, as on the site.
- **Imported plays keep their dates**, so an import doesn't flood this week's "Most watched".

## Anime

MetaDB counts a show's episodes by TMDB's seasons, but media servers often number anime another way: AniDB lists every season as its own entry numbered from 1 (Plex's HAMA agent, the Jellyfin AniDB plugin), and TheTVDB (Sonarr, most file names) splits seasons differently from TMDB. So with each play the bot says how the server numbered it:

| Server | Numbering it sends, first choice first |
| --- | --- |
| Plex | The episode order the show or its library is set to ("TheMovieDB" or "TheTVDB"), then AniDB (HAMA), TheTVDB, TMDB |
| Emby, Jellyfin, Silo | `numbering` from the config if set, then AniDB, TheTVDB, TMDB |

The server looks those up in [AniBridge's mappings](https://github.com/anibridge/anibridge-mappings) (MIT; over 250,000 entries, updated daily) and logs the matching TMDB season and episode: AniDB entry "Season 2", episode 3 becomes TMDB S02E03. Specials that TMDB counts as regular episodes are counted, and an episode the mappings say has no TMDB counterpart is skipped. Titles the mappings don't cover (most non-anime) keep the numbering they came with.

The server fetches the mappings when it starts and once a day (`MAPPINGS_URL`; set it empty to turn this off). Until the first fetch finishes, plays keep the numbering they came with. A wrong match is best fixed upstream, in AniBridge's [mappings.edits.yaml](https://github.com/anibridge/anibridge-mappings/blob/main/mappings.edits.yaml), so everyone gets it.

## Set up the bot (homelab)

1. On MetaDB, open **Settings → API keys** and create a key.
2. Get the files and make your config:

   ```bash
   git clone https://github.com/Jakethesnkae/MetaDB-watchlink.git && cd MetaDB-watchlink
   mkdir config && cp config.example.toml config/config.toml
   nano config/config.toml
   ```

3. See what it would send, then start it:

   ```bash
   docker compose run --rm watchlink --once --dry-run
   docker compose up -d
   docker compose logs -f
   ```

The container runs as user `1000:1000`. If `./config` belongs to someone else, set `PUID` and `PGID` (for example in a `.env` file next to `compose.yml`). The bot saves its place in `config/state.json`. Delete that file to import again from the start (already-logged plays change nothing).

### Config

```toml
watchlink_url = "https://watchlink.metadb.net"
interval_minutes = 5

[[profiles]]
name = "jake"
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
  user = "jake"
```

`config.example.toml` has every setting. Any value can come from the environment, as in `metadb_api_key = "${JAKE_METADB_KEY}"`.

| Server | What it needs |
| --- | --- |
| Plex | `token`: your [X-Plex-Token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/). `account_id`: whose plays to send. It defaults to `1`, the server's owner; the others are listed at `http://<server>:32400/accounts?X-Plex-Token=<token>`. |
| Emby, Jellyfin | `api_key`: an admin API key (Dashboard → API Keys). `user`: your user name on that server. `numbering` (optional): `anidb`, `tvdb` or `tmdb`, how your anime files are numbered (see "Anime"). |
| Silo | Same as Jellyfin: Silo speaks Jellyfin's API. `api_key` comes from Silo's admin settings. |

## Set up the server (MetaDB's host)

On the machine that runs MetaDB with its Docker setup (`/opt/metadb`):

```bash
git clone https://github.com/Jakethesnkae/MetaDB-watchlink.git /opt/metadb-watchlink && cd /opt/metadb-watchlink
docker compose -f compose.server.yml --env-file /opt/metadb/deploy/.env up -d
curl http://127.0.0.1:8090/health      # {"status": "ok"}
```

It joins MetaDB's Docker network, reaches the database as `db` and the API as `api:8080`, and listens on `127.0.0.1:8090`. Bots need it over HTTPS at an address like `https://watchlink.metadb.net`:

- **Cloudflare Tunnel:** create a tunnel whose public hostname is `watchlink.metadb.net` → `http://watchlink-server:8090`, then add `COMPOSE_PROFILES=tunnel` and `WATCHLINK_TUNNEL_TOKEN=…` and run the command above again.
- **Your own reverse proxy:** send `watchlink.metadb.net` to `127.0.0.1:8090` (or set `WATCHLINK_BIND` to listen elsewhere).

The server reads and writes MetaDB's `apikey`, `user`, `entity`, `watchlist`, `library_entry` and `watch_event` tables (MetaDB's `web/db/auth.sql` and migrations 0002 and 0013). If MetaDB ever changes those, update this too. `/health` fails if the tracking tables are missing.

### Server API

```
POST /api/watched/{movie|tv}/{id}
Authorization: Bearer <MetaDB API key>
{"season": 2, "episode": 5, "watched_at": "2026-12-10T21:30:00Z", "numbering": ["anidb:123:R"]}
```

`numbering` (optional, up to 5, first choice first) says how `season` and `episode` are numbered, as AniBridge descriptors: `anidb:<id>:R` (regular episodes) or `:S` (specials), `tvdb_show:<id>:s<season>`, `tmdb_show:<id>:s<season>`. Movies can send `anidb:<id>:R`. `{id}` takes anything MetaDB's API does: `550`, `m1042`, `imdb-tt0137523`, `tvdb-81189`, `anidb-1`. Shows need `season` and `episode`. `watched_at` is optional and defaults to now. The answer is `200 {"id": "t87", "progress": 13}`; errors are `{"error": {"code", "message"}}` with MetaDB's codes. A `429` from MetaDB's rate limit (40 requests per 10 seconds per key) is passed on with `Retry-After`, and the bot waits. Titles are cached for 6 hours, so importing a long show costs one MetaDB API call, not one per episode.

## Tests

```bash
pip install "psycopg[binary]==3.2.13"
python -m unittest discover -s tests                       # unit tests
TEST_DATABASE_URL=postgresql://… python -m unittest discover -s tests   # plus end to end, on an empty database
```

The end-to-end test runs the bot against fake Plex and Jellyfin servers, through the server, into Postgres with MetaDB's tables, with a fake MetaDB API. CI runs both and publishes `ghcr.io/jakethesnkae/metadb-watchlink:latest` from `main`.

## Not yet

- **Ratings and reviews** from your media server aren't sent.
- **Removing a play** on your media server doesn't remove it on MetaDB.
- **Anime the mappings don't cover** keeps your server's numbering, so it can land on the wrong TMDB episode.
- **Shoko** series ids aren't used yet (only AniDB ids that Plex or Jellyfin show).
- **Items deleted from Plex** keep their plays, but Plex no longer has their ids, so those plays are skipped.
