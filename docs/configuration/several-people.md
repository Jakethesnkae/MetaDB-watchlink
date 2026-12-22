---
description: One Watchlink for everyone on your server, each to their own MetaDB account.
---

# Several people

Give each person a profile. Each profile has that person's own MetaDB API key, so their plays land on their account.

## Plex with shared users

One Plex server can serve several people: Home users and friends you share with. Watchlink reads Plex history **per account**, so each person's plays stay separate.

```toml
[[profiles]]
name = "jay"
metadb_api_key = "mdb_..."        # Jay's key

  [[profiles.sources]]
  type = "plex"
  url = "http://192.168.1.10:32400"
  token = "..."                   # the server owner's token
  # account_id = 1                # the owner (the default)

[[profiles]]
name = "sam"
metadb_api_key = "mdb_..."        # Sam's key, from Sam's MetaDB account

  [[profiles.sources]]
  type = "plex"
  url = "http://192.168.1.10:32400"
  token = "..."                   # the same owner's token
  account_id = 12345678           # Sam's number on this server
```

### Finding each account's number

Open this in a browser, with your server's address and the owner's token:

```
http://192.168.1.10:32400/accounts?X-Plex-Token=YOURTOKEN
```

It lists each account's `id` and `name`. The `id` goes in `account_id`. `1` is always the server's owner.

{% hint style="info" %}
The owner's token can read the whole server's history, so the other profiles don't need their own Plex tokens. What decides whose MetaDB a play goes to is the profile's `metadb_api_key`. Each person should create their own key on MetaDB; with yours, their plays land on your account.
{% endhint %}

## Jellyfin, Emby and Silo

Same idea: one profile per person, each with their own `metadb_api_key`, and the person's user name in `user`. One admin API key reads every user's history.

```toml
  [[profiles.sources]]
  type = "jellyfin"
  url = "http://192.168.1.10:8096"
  api_key = "..."                 # one admin key for all
  user = "sam"
```

## Trackers

Tracker accounts belong to one person, so put each person's tracker sources in their own profile.
