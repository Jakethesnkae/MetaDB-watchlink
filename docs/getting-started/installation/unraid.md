---
description: Install Watchlink from Community Applications.
---

# Unraid

{% stepper %}
{% step %}
### Install it

In **Apps** (Community Applications), search for **MetaDB Watchlink** and click **Install**.

If it isn't listed, add the template by hand. In Unraid's terminal:

```bash
wget -O /boot/config/plugins/dockerMan/templates-user/my-MetaDB-Watchlink.xml \
  https://raw.githubusercontent.com/Jakethesnkae/MetaDB-watchlink/main/templates/metadb-watchlink.xml
```

Then go to **Docker → Add Container** and pick **MetaDB-Watchlink** under Template.
{% endstep %}

{% step %}
### Set a web UI password

Fill in **Web UI password**, then **Apply**. Without one, the web UI is read-only and you can't edit settings from it.
{% endstep %}

{% step %}
### Open the web UI

Click the container's icon and choose **WebUI**, or open `http://<your server>:8091`. Sign in with the password you set.
{% endstep %}

{% step %}
### Fill in your settings

The dashboard says what's missing. Continue with [First-time setup](../first-time-setup.md).
{% endstep %}
{% endstepper %}

## The template's settings

| Setting | Default | What it's for |
| --- | --- | --- |
| Web UI port | `8091` | Where the web UI is |
| Config | `/mnt/user/appdata/metadb-watchlink` | Your settings and Watchlink's records |
| Web UI password | empty | The login password (`WATCHLINK_UI_PASSWORD`) |
| PUID / PGID (Advanced) | `99` / `100` | The user that owns the config folder: `nobody:users`, Unraid's usual |

You can also edit `config.toml` in the appdata folder directly. Before the first sync, Watchlink picks it up within a few seconds. After that, restart the container to apply a change made in the file. Changes saved under **Settings** in the web UI apply straight away.

## Updating

**Docker → Check for Updates**, then **Apply update** on MetaDB-Watchlink. Your settings and history stay in appdata.
