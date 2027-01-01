---
description: Run Watchlink with docker run or Docker Compose.
---

# Docker setup

Watchlink runs as one container. Keep `/config` on a volume or a folder of your own, and publish port `8091` for the web UI. The same values work in Portainer or a NAS's container screen.

{% columns %}
{% column %}
**Docker volume**

Docker keeps the files. Simplest: nothing to set up, no permissions to get right.
{% endcolumn %}

{% column %}
**Bind mount**

A folder on the host that you choose. Easy to back up and to edit `config.toml` in, but the folder's owner must match the container's user.
{% endcolumn %}
{% endcolumns %}

{% hint style="warning" %}
Always keep `/config`. Without it, Watchlink forgets where each source is up to and imports everything again after every update. Nothing is doubled on MetaDB, but it's slow.
{% endhint %}

## Quick start

{% stepper %}
{% step %}
### Pick where the config lives

A Docker volume (Option A) or a bind mount (Option B).
{% endstep %}

{% step %}
### Start the container

With a web UI password, so you can fill in your settings from the browser.
{% endstep %}

{% step %}
### Open the web UI

`http://<this machine>:8091`, then go on to [First-time setup](../first-time-setup.md).
{% endstep %}
{% endstepper %}

## Option A: Docker volume

```bash
docker volume create metadb-watchlink
```

{% tabs %}
{% tab title="docker run" %}
```bash
docker run -d --name metadb-watchlink \
  --restart unless-stopped \
  -p 8091:8091 \
  -v metadb-watchlink:/config \
  -e WATCHLINK_UI_PASSWORD='choose-a-password' \
  ghcr.io/jakethesnkae/metadb-watchlink:latest
```
{% endtab %}

{% tab title="Docker Compose" %}
```yaml
services:
  watchlink:
    image: ghcr.io/jakethesnkae/metadb-watchlink:latest
    container_name: metadb-watchlink
    restart: unless-stopped
    ports:
      - "8091:8091"
    volumes:
      - metadb-watchlink:/config
    environment:
      WATCHLINK_UI_PASSWORD: choose-a-password

volumes:
  metadb-watchlink:
```
{% endtab %}
{% endtabs %}

## Option B: Bind mount

```bash
mkdir -p /srv/metadb-watchlink
```

{% tabs %}
{% tab title="docker run" %}
```bash
docker run -d --name metadb-watchlink \
  --restart unless-stopped \
  -p 8091:8091 \
  -v /srv/metadb-watchlink:/config \
  -e PUID=1000 -e PGID=1000 \
  -e WATCHLINK_UI_PASSWORD='choose-a-password' \
  ghcr.io/jakethesnkae/metadb-watchlink:latest
```
{% endtab %}

{% tab title="Docker Compose" %}
```yaml
services:
  watchlink:
    image: ghcr.io/jakethesnkae/metadb-watchlink:latest
    container_name: metadb-watchlink
    restart: unless-stopped
    ports:
      - "8091:8091"
    volumes:
      - /srv/metadb-watchlink:/config
    environment:
      PUID: 1000
      PGID: 1000
      WATCHLINK_UI_PASSWORD: choose-a-password
```
{% endtab %}
{% endtabs %}

## Container user and permissions

The container starts as root only long enough to give `/config` to the user in `PUID` and `PGID`, then runs as that user.

* **Docker volume:** nothing to change. The default user is `65534` (nobody).
* **Bind mount:** set `PUID` and `PGID` to the owner of the host folder. Find them with:

```bash
id -u    # PUID, often 1000
id -g    # PGID, often 1000
```

* **Unraid:** `99` and `100` (`nobody:users`), as the template sets.
* **Compose `user:` instead:** if you run the container with `user: "1000:1000"`, it never starts as root, and `PUID`/`PGID` are ignored. The folder must then already belong to that user. Use one way or the other, not both.

## Optional: health check

`/login` always answers, so it shows whether the web UI is up.

{% tabs %}
{% tab title="docker run" %}
```bash
--health-cmd "python -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8091/login')\"" \
--health-interval 1m --health-timeout 10s --health-retries 3
```
{% endtab %}

{% tab title="Docker Compose" %}
```yaml
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8091/login')"]
      interval: 1m
      timeout: 10s
      retries: 3
```
{% endtab %}
{% endtabs %}

## Run a sync once

For testing, or to run Watchlink from your own scheduler instead of leaving it running:

```bash
docker run --rm -v metadb-watchlink:/config ghcr.io/jakethesnkae/metadb-watchlink:latest --once --dry-run
```

`--dry-run` shows what would be sent and sends nothing. Leave it out to send. See [Command line](../../reference/command-line.md).

## Updating

```bash
docker compose pull && docker compose up -d     # Compose
```

With `docker run`: `docker pull` the image, remove the container, and start it again with the same command. Your config and history stay in `/config`.

Releases are signed. To check one before you update, see [Signed releases](https://github.com/Jakethesnkae/MetaDB-watchlink#signed-releases).

## Troubleshooting

**The web UI doesn't load**

* `docker ps`: is the container running, and is `0.0.0.0:8091->8091` listed?
* `docker logs metadb-watchlink`: any error at start?
* Another program on port 8091? Publish another one, like `-p 8092:8091`.

**`/config` is not writable**

The log says it can't save. Set `PUID` and `PGID` to the folder's owner (see above), or `chown -R 1000:1000 /srv/metadb-watchlink` on the host. On a NAS, check the share's permissions too.

More in [Troubleshooting](../../help/troubleshooting.md).

## Next steps

* [First-time setup](../first-time-setup.md)
* [The config file](../../configuration/config-file.md)
* [Environment variables](../../reference/environment-variables.md)
