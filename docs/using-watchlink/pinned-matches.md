---
description: Tell Watchlink which MetaDB title a show or movie is.
---

# Pinned matches

A pin tells Watchlink which MetaDB title a show or movie is, so it stops guessing. Pins are used before anything else.

Use one when a play is:

* **Skipped:** your server matched the show wrong, or has no IDs for it, so Watchlink couldn't find it on MetaDB.
* **On the wrong title:** a remake, or an older show with the same name.

## Pin a match

{% stepper %}
{% step %}
### Start from History

Find the skipped play and press **Pin a match**. The Matches page opens with the title filled in, exactly as your server names it.
{% endstep %}

{% step %}
### Find the right title on MetaDB

Open the show or movie on metadb.net and copy its ID from the address: `t87` for a show, `m1042` for a movie. These work too:

| ID | Example |
| --- | --- |
| MetaDB | `t87`, `m1042` |
| TMDB | `1399` |
| TheTVDB | `tvdb-121361` |
| AniDB | `anidb-1` |
| IMDb | `imdb-tt0944947` |
{% endstep %}

{% step %}
### Press Pin

Every play of that title from now on goes to the MetaDB title you chose.
{% endstep %}
{% endstepper %}

{% hint style="info" %}
A pin only affects plays from now on. To redo plays already skipped, delete `state.json` in your config folder and Watchlink imports again. Plays already on MetaDB aren't doubled.
{% endhint %}

## Pin or fix on the server?

Fixing the match on your media server ("Fix Match" in Plex, "Identify" in Jellyfin and Emby) is usually better: the server then has the right IDs, for Watchlink and everything else. Pins are for when that isn't possible, or the server keeps getting it wrong.

Pins are kept in `matches.json` in your config folder. Remove one on the Matches page.
