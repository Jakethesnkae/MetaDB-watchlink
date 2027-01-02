---
description: Common questions.
---

# FAQ

## Does it update MetaDB automatically?

Yes. After the first import, it checks every 5 minutes (`interval_minutes`), and a play reaches MetaDB within about 5 minutes of your server marking it watched.

## How long does the first import take?

It depends on how much history you have. MetaDB allows 40 requests every 10 seconds per key. Roughly, 1,000 plays take 5 to 10 minutes and 10,000 about an hour.

## What's the profile name for?

It's only a label, shown in the web UI and logs. MetaDB never sees it. Which account your plays go to is decided by `metadb_api_key`.

## Does it work with shared users on Plex?

Yes: each Plex account's plays are read separately. Give each person a profile with their own MetaDB key and their `account_id`. See [Several people](../configuration/several-people.md).

## Does marking something as watched by hand count?

Yes, on every server. On Plex, only for the server's owner. Items you marked before Watchlink could read them come in by themselves on the first sync after updating, as far back as your `import` setting (with `"none"`, only new ones).

## What if I watch something twice?

Nothing changes on MetaDB. Progress only moves forward.

## What if I remove a play on my server?

It stays on MetaDB. Watchlink only adds.

## Are ratings from Plex, Jellyfin or Emby sent?

No. Ratings come from Kodi and the trackers. See [Players and trackers](../configuration/players-and-trackers.md).

## Why does a two-episode file count as one on Plex?

Plex lists each part as its own episode, so each counts when Plex logs it. On Jellyfin, Emby and Silo, both count at once.

## Why do imported ratings show today's date on MetaDB?

MetaDB's API dates a rating, and a watchlist entry, when it's saved. Plays keep their own dates.

## Do I need to install anything on my media server?

No. Watchlink uses what Plex, Jellyfin, Emby and Silo know out of the box. No agent, plugin or HAMA.

## What about Trakt?

MetaDB connects to Trakt itself: Settings → Trakt on MetaDB.

## Is my API key safe?

It stays in your container. It's used only to talk to `metadb.net/api`, and the web UI never shows it.

## Does anything run on MetaDB's side?

No. Watchlink saves through MetaDB's public API, the same as the site does when you tick an episode.

## Can I see what it would send first?

Yes: **Preview** in the web UI, or `--once --dry-run`. Neither sends anything.
