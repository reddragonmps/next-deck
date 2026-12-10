# Next Deck documentation

How the plugin works, component by component. Start with [architecture.md](architecture.md)
for the runtime model and data flow, then read the component docs for detail.

## Component map

| Doc | Source | Role |
| --- | --- | --- |
| [plugin-entry.md](components/plugin-entry.md) | `main.py` | Plugin lifecycle, RPC surface, component wiring |
| [config.md](components/config.md) | `backend/config.py` | Validation + atomic persistence of config.json |
| [sync-engine.md](components/sync-engine.md) | `backend/engine.py` | nextcloudcmd runner, scopes, etag gate, echo model |
| [conflicts.md](components/conflicts.md) | `backend/conflicts.py` | Both-sides changes: detection + keep-local / keep-cloud resolution |
| [watcher.md](components/watcher.md) | `backend/watcher.py` | Recursive inotify watch tree, event-to-scope routing |
| [inotify-linux.md](components/inotify-linux.md) | `backend/inotify_linux.py` | inotify(7) binding via ctypes |
| [scheduler.md](components/scheduler.md) | `backend/scheduler.py` | CLOCK_BOOTTIME timerfds: periodic sync + sync-on-wake detection |
| [network.md](components/network.md) | `backend/network.py` | Network-availability gate (default-route check) |
| [nextcloudcmd.md](components/nextcloudcmd.md) | `backend/nextcloudcmd.py` | Binary resolution + run constants |
| [symlinks.md](components/symlinks.md) | `backend/symlinks.py` | Directory-symlink sync runs + MKCOL ensure |
| [webdav.md](components/webdav.md) | `backend/webdav.py` | WebDAV browse/MKCOL/etag client (stdlib only) |
| [log-ring.md](components/log-ring.md) | `backend/logring.py` | Memory log ring with pull-based delivery |
| [frontend.md](components/frontend.md) | `src/index.tsx`, `src/Content.tsx`, `src/tabs/`, `src/backend.ts`, `src/i18n.ts` | Plugin UI: tabs, RPC wrappers, state |
| [armada-control.md](components/armada-control.md) | `src/armada-control/**` (dependency), `src/components/LogsModal.tsx`, `FolderPickerModal.tsx`, `src/icons.tsx` | Dependency orientation: tab carousel, modal framework, scroll/layout, theme; next-deck's dialogs and icons |

## Conventions

- Frontend shared UI is the armada-control dependency: everything under
  `src/armada-control/` is a byte-identical copy of the corresponding file
  in the armada-decky repo (`armada-control/src`) — never edit it here,
  change the original there and refresh with `pnpm sync-armada` (the
  closure of files next-deck imports, listed in `dev/armada-files.txt`;
  like the other armada apps, the tree is a build artifact — regenerated
  on every `pnpm run build`/`watch`/`test` and not committed). It carries
  the tab carousel, widgets, modal framework,
  theme, styles and their lib/hooks; it renders `armada-*` classes and
  uses its own i18n (en/zh-CN/pt-BR/pt-PT) for component-internal
  strings, while next-deck's own strings go through `src/i18n.ts`
  (en/es). next-deck's own UI code lives outside the dependency and
  keeps no stylesheet and no boxes of its own: rows are the
  dependency's widgets over plain QAM rows, inline geometry is composed
  from the dependency's theme tokens at the call sites, classes come
  from the dependency (`armada-*`).
- Backend: Python 3 stdlib only; the only subprocess ever spawned is
  `nextcloudcmd` itself, at exactly one call site in the sync engine.
- No threads, no sleep-polling: everything is asyncio tasks, loop timers,
  fd readers or one-shot subprocesses. (`dev/test_backend.py::test_static_greps`
  enforces both rules.)
- Frontend: event-driven only — no `setTimeout`/`setInterval` anywhere in `src/`.
- Credentials travel via environment variables and the WebDAV auth header,
  never via argv or log lines. The password never crosses the RPC boundary.
- `plugin.json` must keep `"flags": []` — the ArmadaOS loader aborts when the
  key is missing; the plugin runs unprivileged, so no `"root"` flag.

## Building and testing

Requires Node.js >= 18 and pnpm.

```bash
pnpm i
pnpm run build                # frontend -> dist/index.js
python3 dev/test_backend.py   # backend integration suite (fake nextcloudcmd)
python3 dev/run_plugin.py     # load main.py like decky-loader, hold 5 s, unload
python3 dev/smoke_inotify.py  # inline-ctypes inotify smoke test (Linux)
python3 dev/live_gate_test.py /path/to/plugin-config.json
    # live-server validation of the etag gate: real WebDAV probes + the real
    # engine with the fake binary; sandboxes everything under /test on the
    # server and deletes it again. Needs a config JSON (user/password/url).
python3 dev/live_strain_test.py /path/to/plugin-config.json
    # live-server strain: 16 symlink targets through the real client and
    # server, server-side hash verification, wall-clock per phase. Same
    # sandbox-under-/test + cleanup contract, same config JSON.
```

The harnesses share their infrastructure — the fresh main.py loader, the
transcript helpers, the wait loop, the live-server WebDAV wrapper and the
live plugin launch — in `dev/harness.py`.

Release zip: stage `dist/index.js`, `package.json`, `plugin.json`, `main.py`,
`backend/*.py`, `README.md`, `LICENSE` under one top-level `next-deck/`
directory and zip them into `out/next-deck-v<version>.zip` (version from
`package.json`).