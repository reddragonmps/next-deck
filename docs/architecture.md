# Architecture

Next Deck is a Decky plugin that syncs local folders with a Nextcloud server
using `nextcloudcmd` (the Nextcloud desktop client's CLI). Syncs are manual,
at boot (plugin load), on device wake (resume from suspend), periodic, or
driven by filesystem changes (inotify) — and they only run when the network
is available and no game is running (the pause toggle, on by default).

## Runtime model

Two halves, one plugin:

- **Frontend** (`src/`, TypeScript/React): the UI in the Steam client's
  Quick Access Menu. Built by rollup into `dist/index.js`. The loader
  renders a plugin's content only while it is the active plugin —
  `alwaysRender` keeps the active plugin's content mounted while the QAM
  popup is hidden, not across plugin switches. Background listeners
  (game-session tracking, sync toasts) therefore live at plugin scope:
  started in the `definePlugin` callback, stopped in `onDismount`.
- **Backend** (`main.py` + `backend/`, Python 3): the sync machinery. On
  ArmadaOS the loader (Decky Loader v3.3.1 via homebrew's PluginLoader)
  spawns each plugin's `main.py` as its own OS process (forkserver child,
  titled `Next Deck (<plugin path>)`). The process is the plugin's backend:
  an asyncio event loop with the engine worker, watcher reader, scheduler
  timer, netlink route reader and RPC handlers. Nothing else persistent is
  spawned — `nextcloudcmd` runs only during a sync and is killed when it
  ends or the plugin unloads.

The two halves talk over decky's RPC (`callable` in `src/backend.ts`) and
events (`nextdeck/status`, `nextdeck/synced`, `nextdeck/conflicts`,
`nextdeck/logs_updated`).

## Data flow

```
 UI (React)                      Backend (asyncio loop)
 ----------                      ---------------------
 get_state()    ───────────────▶  config + status + home_dir
 sync_now()     ───────────────▶  engine.request(all complete pairs)
 update_pair()  ───────────────▶  config save + watcher rebuild
 browse_remote()───────────────▶  PROPFIND depth 1 (executor thread)
 get_conflicts()────────────────▶  pending conflicted files
 resolve_conflicts()───────────▶  keep-local / keep-cloud + re-sync
                                 plugin load ──▶ engine.request(...) (boot sync)
                                 scheduler timer ──▶ engine.request(...)
                                 wake timer ──▶ engine.request(...) (resume)
                                 set_game_running RPC ◀── Steam lifetime events
                                 inotify fd ──▶ scopes ──▶ engine
 dist/index.js ◀───────────────  nextdeck/status, nextdeck/synced,
                                 nextdeck/conflicts, nextdeck/logs_updated
```

### Sync pipeline

1. A trigger produces **scopes**: a pair name (whole pair) or a
   `("link", pair, rel)` tuple (one directory symlink's target). Triggers:
   the user (Sync tab), plugin load (boot sync), the scheduler (periodic),
   the watcher (file changes). Manual, boot and periodic requests include
   the pair's directory symlinks (`link_runs`); a watcher-driven pair scope
   is tree-only — symlinks sync when their own target changed (a link
   scope) or on the next full request.
2. `SyncEngine.request()` snapshots the pair rows and hands them to
   `maybe_run()`, which starts the worker task only when none runs and the
   gates allow — no queue, no lock, no wakeup event.
3. Before each batch the worker checks the network (a default route in the
   kernel routing table — `backend/network.py`) and the game gate (the
   frontend's `set_game_running` pushes, toggle `pause_sync_on_game`). With
   no network, or with a game running while the toggle is on, the pending
   scopes are deferred: logged, kept pending, and run later — by the next
   request (watcher event, periodic tick, Sync Now) or by the game-exit
   push, which runs the catch-up at once.
4. The worker runs scopes in config order. Every scope probes the cloud
   root first — the pair root's etag (propagated upward by Nextcloud from
   everything under the pair) against the baseline from the last sync. A
   full pair scope gates on the probe: the tree runs only when it moved
   (or the pair is dirty / uncovered), and each symlink's cloud folder is
   probed only when the root moved — quiet links are decided on their
   dirty mark and baseline alone. A watcher-driven scope is dirty by
   definition and always runs; its probe only feeds the both-sides check
   (cloud moved + locally dirty → the sync may create conflicted copies,
   warned). Scopes unchanged on both sides are skipped. What survives
   runs: `nextcloudcmd` once for the whole tree and the decided directory
   symlinks (the client ignores symlinks; see symlinks.md), all at once —
   the server queues what it cannot process concurrently. Several dirty
   links of one pair in the same watcher batch fan out concurrently (a
   link group); a lone link scope runs alone.
5. Each run is one `nextcloudcmd` subprocess from a single call site, with
   credentials in the environment, output pumped into the log ring, a 6 h
   timeout, and process-group kill escalation (SIGTERM → 10 s → SIGKILL).
6. After every successful run the source tree is scanned for the
   conflicted copies the client leaves behind when a file changed on both
   sides; new ones update `status.conflicts` and raise
   `nextdeck/conflicts` — the user chooses keep-local or keep-cloud per
   file (conflicts.md).
7. When the worker's queue empties, `nextdeck/synced` ({pair, ok}) is
   pushed once per pair that ran this cycle — the frontend toasts one
   notification per synced pair, not per scope.
8. Status (`state`, `current_pair`, `queued`, `last_sync_at`, `watcher`,
   `gaming`, `conflicts`) is pushed to the frontend as an event after
   every change.

### Watch pipeline and the echo model

The watcher routes inotify events to scopes: changes in a pair's real tree →
the pair name; changes inside a directory symlink's target → that link's
tuple. The engine must not re-sync what a sync itself wrote:

- Scopes matching the run in flight are **echoes**, not external changes —
  for a concurrent link group, every scope of the group (`_echo_group`).
- After each run (or each link group) the worker drains the inotify queue
  while the run's scopes still route events to the echo set.
- Echoes get exactly **one** re-check after the batch; during that re-check
  their own echoes are ignored (`echo_guard`), so the loop can never spin.
  An echoed pair scope re-checks tree-only — its links already ran, and
  link-target changes come back as their own link-scope echoes.

Non-echo changes land in `_settling` and settle through one shared 5 s debounce
timer before being requested. The watcher drops contentless close-writes first
(a per-path content hash tells "closed with unchanged bytes" from a real
change), so a game session with unchanged saves costs no sync (watcher.md).

## Lifecycle

Start order: engine → watcher → scheduler → wake detector → route
listener, then the boot sync (when enabled and the config is usable). Stop
order is reversed. Unload kills any running sync process group first, so no
`nextcloudcmd` (or flatpak bwrap) survives a plugin unload.

Periodic ticks are armed on `CLOCK_BOOTTIME` (a timerfd), so the schedule
stays wall-clock accurate across suspend and a sync missed while asleep fires
as one catch-up on resume. The same clock arms the wake detector: a second
timerfd compares the kernel's accumulated suspend time on every fire and
requests a sync when the device resumed (scheduler.md).

First-boot log lines (host log / Show Logs dialog), in order:
`plugin loaded (uid=... user=...)` → `using nextcloudcmd argv: ...` →
`inotify limits: ...` → `periodic sync: interval set to ...` →
`sync on wake: ...` → `sync on boot: ...` (when enabled).

## Config

`backend/config.py` is the single validation point. Every persisting RPC
builds a candidate dict and lets `ConfigStore.save()` validate before any
filesystem write; callers commit in-memory config only after a successful
save. Writes are atomic (tmp + `os.replace`), mode 0600; a corrupt file is
quarantined next to it so startup can never brick.

## Security model

- Credentials: saved in config (0600), passed to `nextcloudcmd` via
  `NC_USER`/`NC_PASSWORD` environment variables — never argv, never log
  lines. The WebDAV client puts them in the auth header only.
- The password never crosses the RPC boundary: the frontend sees
  `password_set` only; an empty password field on save keeps the saved one.
- TLS: the backend may run from a frozen bundle whose OpenSSL default CA
  paths are wrong, so the host CA store is located explicitly
  (webdav.md).
- `libc` is loaded by soname (`libc.so.6`), never `find_library` (which can
  spawn `ldconfig` at plugin load).
- Sync runs are reniced (nice 10) to stay below the game's priority.

## Hard rules (enforced by dev/test_backend.py)

- Backend never imports `threading`; no `time.sleep`/`asyncio.sleep`
  polling loops.
- Exactly one `create_subprocess_exec` call site (the sync engine); no
  `os.system`, no `Popen`.
- Frontend contains no `setTimeout`/`setInterval` — event-driven only.