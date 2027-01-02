---
description: How Watchlink finds the right MetaDB title and TMDB episode.
---

# Matching

Watchlink does its own matching, using only what your media server knows out of the box. There's no agent, plugin or extra install on your server.

Each play needs two answers: **which title** on MetaDB, and **which episode** as TMDB numbers it.

## Which title

In order:

1. **A match you made by hand**, if there is one. See [Matching by hand](pinned-matches.md).
2. **An ID from your server's metadata:** TMDB, TheTVDB or IMDb. Jellyfin's AniDB plugin adds AniDB IDs.
3. **Anime sites' IDs** (AniList, MyAnimeList, Kitsu, SIMKL), from Emby's, Jellyfin's and Silo's anime plugins or from anime trackers. These are looked up in [AniBridge's mappings](https://github.com/anibridge/anibridge-mappings) and [animeApi](https://github.com/nattadasu/animeApi).
4. **The title and year**, searched on MetaDB. A show is only taken if it aired an episode on the day yours did, so a remake or another show with the same name isn't picked. A movie is only taken if exactly one has that title and year.

Anything that can't be proven is **skipped** and named in History, never guessed.

## Which episode

MetaDB counts by TMDB's seasons, but servers number episodes their own way: TheTVDB's seasons (Sonarr's file names), absolute numbers, or anime-style seasons that each start from 1. Three things find the TMDB episode:

* **TheTVDB's numbering**, translated through MetaDB's episode orders, which pair every TheTVDB episode with its TMDB one. Plex says which order each show uses. For Jellyfin, Emby and Silo, set [`numbering`](../configuration/media-servers.md#numbering-jellyfin-emby-silo).
* **The air date**, usually the same in every database: the TMDB episode that aired that day.
* **The episode's title**, when neither of those finds it: the one TMDB episode with the same title.

If your files are numbered by one of TheTVDB's orders, that order goes first and the air date backs it up. Otherwise the air date goes first, then TheTVDB's aired order (unless your server numbers by TMDB).

**Anime fallback:** for anime only, when none of them places an episode, AniBridge's hand-checked episode mappings are tried. They're downloaded when Watchlink starts and once a day.

## See how everything was matched

In the web UI, open a show or movie under **Anime**, **TV shows** or **Movies**. The **Matching** tab has the same for every title in one list, **How everything is matched**. It shows

* its name and year on your server, and the title it became on MetaDB. Titles with the same name get a row each;
* **how the title was found**: by which ID, by its title and year, by the anime mappings, or by you;
* **what it's linked to**: its pages on MetaDB, TMDB, TheTVDB and IMDb.

Open one to see each episode: its number on your server, on MetaDB, on TheTVDB and on TMDB, and what paired them.

Each season says whose numbers your files match, and how many episodes each site has, for example *Matches TheTVDB: TheTVDB has 26 episodes, TMDB has 24.* (TheTVDB's numbers and the counts need a web UI password.)

| How | Meaning |
| --- | --- |
| TheTVDB's order | MetaDB's episode order translated TheTVDB's number |
| Same air date | The TMDB episode that aired that day |
| Same episode title | The one TMDB episode with that title |
| AniBridge's anime mappings | The anime fallback |
| Same number | Nothing else placed it, so your server's own number was used |
| Matched by you | You picked it |

### Pick TMDB or TheTVDB

Open a show in that list to pick who numbers it, for the whole show or for one season:

* **Automatic** (the default): worked out for each episode, as above.
* **TMDB**: your files' numbers are TMDB's, as they are.
* **TheTVDB**: your files' numbers are TheTVDB's, translated to TMDB's.

Picking one sends what you've watched of it again, to where it belongs now. It adds what's missing on MetaDB, and doesn't remove what was on a wrong episode. You need a web UI password.

MetaDB itself counts TMDB's regular episodes. If TheTVDB has more episodes in a season than TMDB does, the extra ones show as **Can't be counted** whichever you pick.

After an update from a version without this list, Watchlink fills it in by itself. It looks at your earlier plays again, about two minutes' worth at each sync, and sends nothing to MetaDB for it.

## Common cases

| Case | What happens |
| --- | --- |
| TheTVDB splits a season TMDB keeps whole | MetaDB's TheTVDB order translates it |
| TheTVDB and TMDB number a season differently and date it differently (Ninjago's season 15) | The episode's title finds it |
| Absolute numbering | MetaDB's absolute order translates it |
| Anime season numbered from 1 again ("Season 2", episode 3) | Its air date finds the TMDB episode; without one, AniBridge's mappings |
| Aired past midnight in Japan (dates a day apart) | A day either side counts, if nothing aired that exact day |
| A double premiere, or a whole season released at once | The same episode title wins, then the same numbers |
| One file with two episodes (S01E05-E06) | Both count (Jellyfin, Emby, Silo) |
| A special that TMDB lists as a regular episode, or the reverse | TMDB decides: its regular episodes count, its specials can't be counted |
| An episode TheTVDB has but TMDB doesn't | Can't be counted; the episodes after it still land on the right TMDB ones |
| An episode that hasn't aired yet on TMDB | Not aired yet: it isn't sent, or offered when you match by hand. Watchlink sends it by itself once it has aired |
| An episode TMDB doesn't list yet (a new season) | Not counted, rather than marking the show finished |
| A title with a suffix ("The Office (US)") | Searched without it |
| Two shows with the same name and no year | The air date decides; if neither aired then, skipped |
| Same movie title twice and no year | Skipped |
| No air date and no TheTVDB order | Your server's numbering, if TMDB has that episode |
| An anime episode AniBridge says has no TMDB counterpart | Can't be counted |
| Deleted from your server | Found by title if it can be proven, else skipped |
| Watched again, or sent twice | Changes nothing |

## When it gets it wrong

* **Fix the match on your media server** ("Fix Match" in Plex, "Identify" in Jellyfin and Emby). That gives Watchlink the right IDs for every future play.
* Or **match it by hand** in Watchlink: see [Matching by hand](pinned-matches.md).

{% hint style="info" %}
Air dates are trusted. A wrong date on your server or on TMDB can land a play on the wrong episode.
{% endhint %}
