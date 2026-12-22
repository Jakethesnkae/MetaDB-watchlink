---
description: What runs where, and how a play counts on MetaDB.
---

# How it works

```
Plex, Jellyfin, trackers…  ──>  Watchlink (one container in your homelab)  ──>  metadb.net/api
```

The container holds two parts:

* **The bot** reads the watch history of your media servers and trackers, every few minutes. It also runs the web UI.
* **The matcher** works out which MetaDB title and TMDB episode each play is (see [Matching](../using-watchlink/matching.md)), then saves it through MetaDB's public API with your API key. That's the same as ticking it on the site. The bot starts it inside the container; you never set it up.

Nothing runs on MetaDB's side, and your API key never leaves your container except to talk to `metadb.net/api`.

## How a play counts on MetaDB

* **Progress only moves forward.** Watching S02E05 logs it and every earlier episode not logged yet, on the same date. Episodes are counted from season 1, and specials don't count.
* **Rewatches change nothing**, and nor do plays sent twice.
* **The last episode marks a show Completed.** A movie is Completed when watched.
* **A watched title leaves your watchlist**, as on the site.
* **Imported plays keep their dates**, so an import doesn't flood this week's "Most watched".

## When it syncs

1. **First run:** it imports your history. You choose how much: everything, from a date, or nothing (only new plays from now on).
2. **After that:** it checks every 5 minutes (`interval_minutes`) and sends only what's new.

A play reaches MetaDB within about 5 minutes of your media server marking it watched. Servers do that near the end of an episode, not when you start it.

{% hint style="info" %}
MetaDB allows 40 API requests every 10 seconds per key. Each play needs about one, and each new title a few lookups the first time. Roughly, 1,000 plays take 5 to 10 minutes to import and 10,000 about an hour. After that, each check takes seconds.
{% endhint %}
