---
description: Tell Watchlink exactly what a play is, one at a time.
---

# Matching by hand

The top of the **Matching** tab lists every play Watchlink couldn't place on MetaDB, one row each. Press **Match** and pick what it is. You never have to: Watchlink also tries them again by itself after every update, and once a day.

## Match an episode

{% stepper %}
{% step %}
### Press Match

On the **Matching** tab, or next to a skipped or not-counted play in **History**.
{% endstep %}

{% step %}
### Find the show

If Watchlink already knows the show, its episodes open straight away. If it's the wrong show, or none, search by title and click the right one.
{% endstep %}

{% step %}
### Pick the season and episode

The list can show TMDB's episodes or TheTVDB's. In TheTVDB's, each one says which TMDB episode it is, and the ones MetaDB can't count are greyed out. The same episode number is highlighted, if the season has it. Click the right episode. It's sent to MetaDB straight away, with the date you watched it.
{% endstep %}
{% endstepper %}

That matches this one episode only. To use the show for everything with that name on your server, press **All of … is this show** instead: Watchlink then works out the episodes itself.

If your server has two titles with the same name, the match only covers the one from the same year.

## Match a movie

Press **Match**, search if needed, and click the movie.

## Fix a wrong title

Under **How everything is matched** (see [Matching](matching.md#see-how-everything-was-matched)), open the title and press **Wrong title?**. It's used from the next play on.

## Your matches

Everything you've matched is listed under **Your matches**. **Remove** takes one off the list. It doesn't remove the play from MetaDB.

{% hint style="info" %}
* MetaDB counts progress, so logging an episode also logs the earlier ones it doesn't have yet.
* Specials, and episodes only TheTVDB has, aren't listed as needing a match: MetaDB counts TMDB's regular episodes, so no match would help. They're in History as **Can't be counted**.
* A match doesn't move plays already logged on a wrong title. Remove those on MetaDB.
* You need a web UI password to match (see [The web UI](web-ui.md)).
{% endhint %}

## Match here or fix it on the server?

If your server has the whole show wrong, fixing it there ("Fix Match" in Plex, "Identify" in Jellyfin and Emby) is better: future plays then have the right IDs, for Watchlink and everything else.

Matches are kept in `matches.json` in your config folder.
