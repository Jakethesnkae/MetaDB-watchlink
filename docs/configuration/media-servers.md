---
description: Plex, Jellyfin, Emby and Silo.
---

# Media servers

Add one `[[profiles.sources]]` block per server. You can have as many as you like, of any kind.

{% tabs %}
{% tab title="Plex" %}
```toml
  [[profiles.sources]]
  type = "plex"
  url = "http://192.168.1.10:32400"
  token = "..."
  # account_id = 1
```

| Setting | What it is |
| --- | --- |
| `url` | Your server's address: `http://IP:32400`, or your domain like `https://plex.example.com`. Only the address, not a link to an item |
| `token` | Your X-Plex-Token: in Plex Web, **Get Info → View XML** on any item, then the part after `X-Plex-Token=` in the address |
| `account_id` | Whose plays to read. Default `1`: the server's owner. See [Several people](several-people.md) |

**Episode numbering:** Plex says which episode order each show or library uses (TheTVDB aired, DVD, absolute, or TheMovieDB), and Watchlink follows it. There's nothing to set.

**Not read:** the HAMA agent's ids. Plex's own agents are enough.
{% endtab %}

{% tab title="Jellyfin, Emby" %}
```toml
  [[profiles.sources]]
  type = "jellyfin"          # or "emby"
  url = "http://192.168.1.10:8096"
  api_key = "..."
  user = "yourname"
  # numbering = "tvdb"
```

| Setting | What it is |
| --- | --- |
| `url` | Your server's address |
| `api_key` | An admin API key: **Dashboard → API Keys** |
| `user` | Your user name on that server: whose plays to read. Can be left out if the server has only one user |
| `numbering` | Optional: how your files number episodes. See below |
{% endtab %}

{% tab title="Silo" %}
```toml
  [[profiles.sources]]
  type = "silo"
  url = "http://192.168.1.10:8096"
  api_key = "..."
  user = "yourname"
```

Silo speaks Jellyfin's API, so it takes the same settings. The API key comes from Silo's admin settings.
{% endtab %}
{% endtabs %}

## `numbering` (Jellyfin, Emby, Silo)

MetaDB counts episodes by TMDB's seasons. If your files are numbered another way, say so, and Watchlink translates:

| Value | Your files are numbered by |
| --- | --- |
| `"tvdb"` | TheTVDB's aired order: what Sonarr names files by |
| `"tvdb-dvd"` | TheTVDB's DVD order |
| `"tvdb-absolute"` | Absolute numbers (episode 1 to 1100, no seasons) |
| `"tmdb"` | TMDB's seasons |
| `"anidb"` | AniDB-style: every season numbered from 1, as anime sites do |

Not sure? Leave it out. Air dates still match most episodes. See [Matching](../using-watchlink/matching.md).

## What counts as watched

What your server calls watched, whether you played it to the end or marked it as watched by hand. An item marked by hand is dated when you marked it.

{% hint style="info" %}
**Plex shared users:** marking by hand only works for the server's owner (`account_id = 1`). Plex doesn't show the owner's token what other people marked, so for them only real plays are sent.
{% endhint %}

Two-episode files (`S01E05-E06`) count both episodes on Jellyfin, Emby and Silo. Plex lists each part as its own episode, so each counts when Plex logs it.
