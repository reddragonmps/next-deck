# Sync engine — `backend/engine.py`

Runs `nextcloudcmd` one scope at a time. The worker task is the
single-flight: there is no queue, no lock, no wakeup event.

## Scopes

- **Pair name** (str) — the whole pair: the tree plus — on a full request —
  one run per directory symlink inside it.
- **Link tuple** `("link", pair, rel)` — only that symlink's real target,
  mapped to the matching cloud subfolder. The watcher routes changes inside
  a link target to the link scope, so a save in a linked folder syncs just
  that link.

`request(scopes, link_runs=True)` decides whether pair scopes include the
symlink runs: manual ("Sync Now"), boot and periodic requests do; the
watcher's debounced settle (`link_runs=False`) does not — symlinks sync when
their own target changed (a link scope) or on the next full request. A full
pair scope subsumes that pair's link scopes (pending ones are dropped; a
link scope arriving while it is pending is a no-op); a tree-only pair scope
does not subsume them, so link scopes queue beside it, and a full request
for a pair already queued tree-only upgrades it (the `_tree_only` set).
Scopes whose pair was removed are dropped.

## Request / pending semantics

`request(scopes)` snapshots the pair rows (config at request time) so a save
landing mid-run cannot rewrite the argv of a run that started. It ends in
`maybe_run()`, the single worker start point: `running` is set synchronously
before the worker task is created, so a second request cannot double-start
it.

## Game gate

`maybe_run()` starts the worker only when the gates allow. Before starting —
and again at the top of every batch loop — `_game_gate()` consults the
`pause_sync_on_game` toggle and the game state: the frontend's Steam
game-session signal (`set_game_frontend`, pushed on every lifetime-event
change). While a game is running the scopes stay pending, the pause is
logged once, `status.gaming` flips on. The game-exit push resumes at once
(`set_game_frontend` -> `maybe_run`), as does turning the toggle off
(`save_config` calls `maybe_run`). Logging and the status flag fire on
transitions only, so a long session stays quiet. A batch already in
flight is not interrupted; the gate holds the next batch.

## Echo model (no self-sync loops)

`on_fs_change(scopes)` classifies each scope:

- Matches the run in flight → **echo** (`_is_echo`: the active scope itself,
  or — during a pair-wide run — any link scope of the same pair, because the
  run's own link writes are not external changes).
- Otherwise → **dirty**.

After each run the worker drains the inotify queue *while `active` still
routes events to the echo set* (the child has exited, so every event it
caused is queued by then). Echoes get exactly one re-check after the batch
(`pending.setdefault(scope, None)` — re-checks look the row up live); the
re-check's own echoes are ignored via `echo_guard`, so the re-check can
never loop. Dirty scopes settle through one shared 5 s debounce timer
(`DEBOUNCE_S`) before being requested.

## Worker loop

Before each batch it checks `network.available()` (a default route in
`/proc/net/route` — see network.md) and the game gate (see above): with
no network it logs "network unavailable", keeps the scopes pending and
stops — the next request retries. Then it drains `pending` batch by batch
in config order
(`_config_order`: each pair's scopes together, pair-wide before its link
scopes). For each scope:

- `_run_pair(scope, row, link_runs)` — skip (not fail) if the pair is gone
  from config or has no local dir yet; fail if the binary is missing. With
  `link_runs` on and follow-symlinks on, it scans directory symlinks
  (`symlinks.scan_link_dirs`) and logs file symlinks and broken links as
  warnings (the client syncs directories only). It runs the whole tree
  first: a failed main run means connectivity or auth is broken — the link
  runs would fail the same way. Then one run per directory symlink.
- `_run_link` — resolves the link's real target and runs `_sync_link`:
  MKCOL-ensure the cloud subfolder first (the client aborts when its
  `--path` target does not exist on the server), then sync the target. A
  failed run drops that path's segments from the ensure-cache — the folder
  may have been deleted server-side, so the next sync re-ensures them.

Both return `(ok, runs, failed)`. After every scope the worker pushes a
`nextdeck/synced` notification ({pair, rel, ok}) via `plugin.notify_synced`
— skipped scopes (pair gone, no local dir, link vanished) notify nothing.
The frontend toasts it.

## One subprocess call site

`_spawn_sync` is the only `create_subprocess_exec` in the codebase:

- argv: `<binary> [--filesystem=<src>] --non-interactive --silent --path
  <remote> <source> <url>`. On the flatpak route, `--filesystem` opens just
  this run's source folder to the sandbox (stricter exposure, portable to
  SD-card paths). `source` is always a real path, never a symlink.
- Credentials via `NC_USER`/`NC_PASSWORD` environment variables — never
  argv.
- The child runs in its own session (`start_new_session=True`) so it can be
  killed via `os.killpg`: SIGTERM → wait 10 s → SIGKILL. On the flatpak
  route that stops bwrap and the client too, so no sync survives a plugin
  unload.
- Best-effort renice to `NICE` (10) — sync runs below the game's priority.
- Output: merged stdout/stderr pumped line-by-line into the log ring
  (`_pump`, 1 MiB line limit — a single longer line raises ValueError,
  kills the run and logs it).
- Timeout `SYNC_TIMEOUT_S` (6 h, defensive; normal runs are bounded by user
  data) → kill and log.

## Status

`_set_status` updates `state`/`current_pair`/`queued` and emits; the
frontend shows "Syncing: <pair> (N queued)". `last_sync_at` is stamped per
successful pair run.

## Test seam

`SyncEngine(plugin, binary=...)` injects an argv prefix (used by the fake
`nextcloudcmd` in the test suite). An injected binary is sticky — `reprobe`
keeps it. `reprobe()` re-resolves the binary after a config save;
`forget_ensured_dirs()` drops the MKCOL session cache (a saved config may
point at a different server/user/paths).