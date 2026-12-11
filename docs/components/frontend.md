# Frontend — `src/`

The UI: what the user sees in the Decky menu, and the small bridge that
connects it to the backend.

## Shape

- `index.tsx` — registers the plugin with Decky (name, icon, content). At
  startup it also starts two background listeners: game-session tracking and
  the backend's toast events. Both are torn down on unmount.
- `Content.tsx` — the main view: fetches the initial state once
  (`get_state`), subscribes to `nextdeck/status` updates, and renders the
  tab carousel (Sync, Folders, Server, Config) on top of the shared
  armada-control styles.
- `backend.ts` — every backend remote call as a typed `callable` wrapper
  (`getState`, `saveConfig`, `syncNow`, `addPair`, ...). One line per RPC;
  no fetch logic anywhere else.
- `types.ts` — the shared TypeScript shapes (config payload, status, pair,
  conflict entries, ...).

## The tabs

- **Sync** (`tabs/Sync.tsx`) — the home tab: current state, last sync time,
  queued count, watcher status, the **Sync Now** button, the pending
  conflicts list with keep-local/keep-cloud buttons, and quick access to
  the log viewer.
- **Folders** (`tabs/Folders.tsx`) — the pair list: add/rename/remove
  pairs, pick the local directory and the cloud folder (the cloud picker
  browses the server live via `browse_remote`).
- **Server** (`tabs/Config.tsx`, `ServerTab`) — server settings: user,
  password, URL.
- **Config** (`tabs/Config.tsx`, `ConfigTab`) — the toggles (watch
  changes, follow symlinks, sync on boot/wake, pause during gameplay) and
  the periodic interval. Server and Config share one draft set, saved as a
  whole; an empty password field means "keep the saved one".

## Dialogs and toasts (`components/`, `lib/`)

- `ConflictModal` — resolve pending conflicts in bulk.
- `FolderPickerModal` — browse cloud folders for a pair's remote path.
- `LogsModal` — the log viewer: opens the ring's stream while open, pulls
  with a sequence number, renders the lines.
- `lib/notifications.ts` — wires the backend's two toast events
  (`nextdeck/synced`, `nextdeck/conflicts`) to UI toasts, once each.
- `lib/gameSessions.ts` — subscribes to Steam's app-lifetime notifications
  (`window.SteamClient.GameSessions`) and pushes the running state to the
  backend (`set_game_running`), which feeds the engine's game gate. This is
  how "pause sync during gameplay" knows a game is running.
- `lib/ui.ts` — toast/error-message helpers.

## Internationalization (`i18n.ts`, `locales/`)

English and Spanish. One typed key set (`TranslationKey`) both locales must
satisfy — the compiler rejects a missing or extra translation.

## Building

`pnpm run build` (rollup) — note the build script first runs `sync-armada`,
which re-copies the shared UI sources from the sibling armada-decky repo;
see [armada-control.md](armada-control.md). Type-check only with:

    npx tsc -p tsconfig.json --noEmit --skipLibCheck