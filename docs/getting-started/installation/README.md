---
description: Pick how you run containers.
---

# Installation

Watchlink is one Docker image, for amd64 and arm64:

```
ghcr.io/jakethesnkae/metadb-watchlink:latest
```

It needs:

* **A `/config` folder that persists.** Your settings, where each source is up to, the history and the matches you made live there.
* **Port 8091** for the web UI.
* **Network access** to your media servers, to `metadb.net`, and to GitHub and `animeapi.my.id` for the anime mappings.

| You use | Go to |
| --- | --- |
| Unraid | [Unraid](unraid.md) |
| Docker or Docker Compose (any Linux machine, Portainer, a NAS) | [Docker setup](docker-setup.md) |

You also need a **MetaDB account**: press **Connect** in the web UI once it runs, or open **Settings → Imports and apps** on MetaDB and create an API key. It starts with `mdb_`.
