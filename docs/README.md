# Next Deck documentation

How the plugin works, component by component. Start with [architecture.md](architecture.md)
for the runtime model and data flow, then read the component docs for detail.

## Component map

| Doc | Source | Role |
| --- | --- | --- |
| [plugin-entry.md](components/plugin-entry.md) | `main.py` | Plugin lifecycle, RPC surface, component wiring |
| [config.md](components/config.md) | `backend/config.py` | Validation + atomic persistence of config.json |
| [sync-engine.md](components/sync-engine.md) | `backend/engine.py` | Serial nextcloudcmd runner, scopes, echo model |
| [watcher.md](components/watcher.md) | `backend/watcher.py` | Recursive inotify watch tree, event-to-scope routing |
| [inotify-linux.md](components/inotify-linux.md) | `backend/inotify_linux.py` | inotify(7) binding via ctypes |
| [scheduler.md](components/scheduler.md) | `backend/scheduler.py` | Periodic sync as a single CLOCK_BOOTTIME timerfd |
| [network.md](components/network.md) | `backend/network.py` | Network-availability gate (default-route check) |
| [nextcloudcmd.md](components/nextcloudcmd.md) | `backend/nextcloudcmd.py` | Binary resolution + run constants |
| [symlinks.md](components/symlinks.md) | `backend/symlinks.py` | Directory-symlink sync runs + MKCOL ensure |
| [webdav.md](components/webdav.md) | `backend/webdav.py` | WebDAV browse/MKCOL client (stdlib only) |
| [log-ring.md](components/log-ring.md) | `backend/logring.py` | Memory log ring with pull-based delivery |
| [frontend.md](components/frontend.md) | `src/index.tsx`, `src/Content.tsx`, `src/tabs/`, `src/backend.ts`, `src/i18n.ts` | Plugin UI: tabs, RPC wrappers, state |
| [tab-navigation.md](components/tab-navigation.md) | `src/armada-control/components/TabNavigation*`, `src/armada-control/hooks/`, bumper hints | Tab carousel, motion, sticky header, panel sizing (dependency) |
| [modals.md](components/modals.md) | `src/armada-control/components/ArmadaModalRoot.tsx`, `modalFocusView.tsx`, `src/components/LogsModal.tsx`, `FolderPickerModal.tsx`, `src/armada-control/lib/modal*` | Modal framework (dependency), focus return, logs + cloud pickers |
| [layout-scroll.md](components/layout-scroll.md) | `src/armada-control/lib/scrollRegion.ts`, `src/armada-control/hooks/useStickyHeader.ts`, `usePanelHeight.ts` | Scroll reveal, sticky-header CSS vars, panel height (dependency) |
| [styles-theme.md](components/styles-theme.md) | `src/armada-control/theme.ts`, `src/armada-control/styles.ts`, `src/icons.tsx` | Design tokens (dependency), inline style composition, icon set |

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
```

Release zip: stage `dist/index.js`, `package.json`, `plugin.json`, `main.py`,
`backend/*.py`, `README.md`, `LICENSE` under one top-level `next-deck/`
directory and zip them into `out/next-deck-v<version>.zip` (version from
`package.json`).