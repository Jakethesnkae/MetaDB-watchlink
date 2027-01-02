---
description: Options for running Watchlink by hand.
---

# Command line

The container runs `python bot.py` and keeps syncing. These options change that:

| Command | What it does |
| --- | --- |
| *(nothing)* | Import, then check every `interval_minutes`. The web UI runs on port 8091 |
| `--once` | Run one sync, then exit. No web UI |
| `--dry-run` | Show what would be sent, and send nothing |
| `--once --dry-run` | One dry run, then exit: the safest first test |
| `connect simkl` | Sign in to SIMKL once, and print the lines for the config |
| `connect tmdb` | Sign in to TMDB once |
| `connect stremio` | Sign in to Stremio once |
| `connect punchplay` | Sign in to PunchPlay once |
| `connect nuvio` | Sign in to Nuvio once |

## Examples

{% tabs %}
{% tab title="Docker Compose" %}
```bash
docker compose run --rm watchlink --once --dry-run     # see what it would send
docker compose run --rm watchlink --once               # send it, then exit
docker compose exec watchlink python bot.py connect simkl
```
{% endtab %}

{% tab title="docker run" %}
```bash
docker run --rm -v metadb-watchlink:/config ghcr.io/jakethesnkae/metadb-watchlink:latest --once --dry-run
docker exec -it metadb-watchlink python bot.py connect simkl
```
{% endtab %}

{% tab title="Unraid" %}
Open the container's **Console** from its icon, then:

```bash
python bot.py --once --dry-run
python bot.py connect simkl
```
{% endtab %}
{% endtabs %}

{% hint style="warning" %}
Don't run `--once` while the container is also running normally with the same config folder: both would sync at the same time. Use **Sync now** in the web UI instead, or stop the container first.
{% endhint %}
