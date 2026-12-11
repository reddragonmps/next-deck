# Next Deck documentation

How Next Deck works, in plain language.

Next Deck is a Decky plugin for ArmadaOS (and similar handhelds) that keeps
local folders in sync with a Nextcloud server. The actual syncing is done by
the official Nextcloud client (`nextcloudcmd`); the plugin is the smart glue
around it: it decides *when* to sync, *what* really needs syncing, and when
to stay quiet.

Start with [architecture.md](architecture.md) for the big picture — what the
pieces are and how a sync travels through them. Then read the component docs
for the details; each one covers a single source file or area.

## Map

| Doc | Source | What it covers |
| --- | --- | --- |
| [architecture.md](architecture.md) | — | The big picture: parts, data flow, the journey of one sync |
| [plugin-entry.md](components/plugin-entry.md) | `main.py` | How the plugin starts up, stops, and talks to the UI |
| [config.md](components/config.md) | `backend/config.py` | The settings: what they mean, how they are validated and saved |
| [sync-engine.md](components/sync-engine.md) | `backend/engine.py` | The heart: queuing syncs, deciding what to run, notifications |
| [watcher.md](components/watcher.md) | `backend/watcher.py` | Watching folders for changes (inotify) and routing those changes |
| [inotify-linux.md](components/inotify-linux.md) | `backend/inotify_linux.py` | The thin binding to Linux's inotify API |
| [scheduler.md](components/scheduler.md) | `backend/scheduler.py` | Periodic sync and "sync when the device wakes up" |
| [network.md](components/network.md) | `backend/network.py` | Checking the network is up, and catching its return |
| [nextcloudcmd.md](components/nextcloudcmd.md) | `backend/nextcloudcmd.py` | Finding the nextcloudcmd program and its run settings |
| [symlinks.md](components/symlinks.md) | `backend/symlinks.py` | Syncing folders that are symlinks |
| [webdav.md](components/webdav.md) | `backend/webdav.py` | Talking to the server directly: folder fingerprints, creating folders, browsing |
| [log-ring.md](components/log-ring.md) | `backend/logring.py` | The in-app log viewer's memory |
| [conflicts.md](components/conflicts.md) | `backend/conflicts.py` | Files changed on both sides: detection and the keep-local/keep-cloud choice |
| [frontend.md](components/frontend.md) | `src/` | The UI: tabs, dialogs, notifications |
| [armada-control.md](components/armada-control.md) | `src/armada-control/` | The vendored shared UI library — what it is and the rules around it |

## Testing

The backend test suite runs locally, no device needed:

    python3 dev/test_backend.py

It covers the whole engine with a fake `nextcloudcmd` and fake WebDAV
servers. Type-check the frontend with:

    npx tsc -p tsconfig.json --noEmit --skipLibCheck