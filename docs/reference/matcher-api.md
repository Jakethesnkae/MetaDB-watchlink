---
description: For developers. What the matcher inside the container answers.
---

# Matcher API

The matcher runs inside the container, on `127.0.0.1:8090`, and only the bot talks to it. You don't need this page to use Watchlink. It's here for anyone building on it, or running the matcher on its own.

Every request carries the MetaDB API key it saves with: `Authorization: Bearer mdb_...`. The matcher passes it to MetaDB's public API, and keeps nothing.

```
POST /api/watched/{movie|tv}/{id}     {"season": 2, "episode": 5, "watched_at": "2026-12-10T21:30:00Z", "aired": "2012-04-29",
                                       "episode_title": "Garden of Bones", "span": 0, "name": "Game of Thrones", "year": 2011,
                                       "numbering": "tvdb-default", "ids": {"tmdb": "1399", "tvdb": "121361"}}
POST /api/rating/{movie|tv}/{id}      {"score": 8.5, "rated_at": "2026-12-10T21:30:00Z", "name", "year", "ids"}
POST /api/watchlist/{movie|tv}/{id}   {"name", "year", "ids"}
GET  /api/me                          is the key good? (MetaDB's /api/v1/me)
GET  /health                          and how many anime mappings are loaded
```

## Fields

| Field | Meaning |
| --- | --- |
| `{id}` | Anything MetaDB's API takes (`550`, `m1042`, `imdb-tt0137523`, `tvdb-81189`, `anidb-1`), or `search`: the title is then found by `ids`, else by `name` and `year`, proven by `aired` |
| `season`, `episode` | As the source numbers them |
| `numbering` | How they're numbered: `tvdb-default`, `tvdb-dvd`, `tvdb-absolute`, `tmdb` or `anidb` |
| `span` | More episodes in the same file (`S01E05-E06`: `span` 1) |
| `aired` | The episode's air date, `YYYY-MM-DD` |
| `ids` | Any of `tmdb`, `tvdb`, `anidb`, `anilist`, `mal`, `kitsu`, `simkl` |
| `score` | 0.5 to 10, in halves |
| `look` | `true`: only say how a play is matched, and save nothing |

## Answers

| Request | Answer |
| --- | --- |
| A play | `{"id": "t87", "progress": 13}` (episodes logged now), or a `note` when it isn't counted. `matched` says how: `title_by`, `episode_by`, the TMDB `season` and `episode`, and the title's `tmdb`, `imdb` and `tvdb` IDs |
| A rating or watchlist entry | `{"id": "m1042", "saved": true}`; `false` when MetaDB kept what it had |
| An error | `{"error": {"code", "message"}}`, with `Retry-After` on a `429` |

## Running it on its own

```bash
LISTEN=0.0.0.0:8090 METADB_API_URL=https://metadb.net /app/watchlink-server
```

Then set `watchlink_url = "http://<that machine>:8090"` in the bot's config. Plays are saved through MetaDB's API either way.
