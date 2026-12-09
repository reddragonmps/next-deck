# Sync engine — `backend/engine.py`

Runs `nextcloudcmd` one scope at a time. The worker task is the
single-flight: there is no queue, no lock, no wakeup event. Within one
pair scope the tree run and ALL decided symlink runs start
concurrently — the tree no longer gates the links (they touch different
local directories and sibling cloud paths), and each link run is ~3 s
of client startup and server round trips that overlap well. The server
queues whatever it cannot process at once (measured: ~4.4 concurrent DAV
requests run in parallel on the user's server, beyond that it queues
gracefully — zero errors even at 16 concurrent), so full concurrency
pipelines better than discrete waves.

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

## Etag gate (full requests)

A full pair scope (manual, boot, periodic) spends no run before it has
proof a run is needed. Before the tree run the engine probes the pair's
cloud root with one depth-0 PROPFIND (`webdav_etag`); Nextcloud
propagates folder etags upward, so an unchanged root etag proves nothing
under the pair changed remotely. Only when that proof is missing does
the engine probe each link's cloud folder (parallel PROPFINDs, milliseconds
each — no process spawn) and decide per link.

A scope runs when any of these holds for it:

- its cloud etag differs from the baseline taken at its last sync
  (root etag gates the tree run, each link's own etag gates that link),
- it has no baseline yet (first request after start, new link, previous
  failure — this also covers changes made while the plugin was down),
- the probe failed (fail safe: run it),
- the watcher marked it dirty — a non-echo scope event since its last
  sync (`_pair_dirty` / `_link_dirty`), i.e. a local change not yet
  synced, or
- the watcher does not cover (`watcher.covers()`: armed, available, watch
  limit not latched, watching on) — then the local side is unprovable and
  every full request runs unfiltered.

If the root etag matches its baseline, nothing is dirty and the watcher
covers, the whole pair is skipped with a single probe and a log line —
an idle periodic tick costs one HTTP round trip, no process spawns.

Baselines are captured from the probe taken *before* the runs, so the
tick after any change event does one bounded no-op pass ("afterglow":
the event's own pushes changed the cloud etags after the probe) before
going quiet again. That direction can never miss a change; the first
request after a plugin start or `invalidate_sync_state()` (config save,
pair CRUD) runs everything once and re-baselines.

Watcher-driven scopes (`link_runs=False`: debounced settle, echo
re-checks) are change-triggered by definition — they never consult the
gate.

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
  any scope of a concurrent link group (`_echo_group`), or — during a
  pair-wide run — any link scope of the same pair, because the run's own
  link writes are not external changes).
- Otherwise → **dirty**: queued for the debounce, and marked in the etag
  gate's dirty sets (`_pair_dirty` for a pair scope, `_link_dirty` for a
  link tuple) so the gate cannot skip it on an unchanged etag.

After each run — or each link group — the worker drains the inotify queue
*while the run's scopes still route events to the echo set* (the children
have exited, so every event they caused is queued by then). Echoes get
exactly one re-check after the batch — a re-check looks the row up live,
and an echoed **pair** scope is re-checked tree-only (`_tree_only`): its
links already ran in the echoed pass, and link-target changes during the
run come back as their own link-scope echoes. The re-check's own echoes
are ignored via `echo_guard`, so the re-check can never loop. Dirty scopes
settle through one shared 5 s debounce timer (`DEBOUNCE_S`) before being
requested.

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
  warnings (the client syncs directories only). A full request gates first
  (see above): the tree runs only when the gate says so. The tree run
  (`_tree_run`, with the root-etag bookkeeping) and all decided link runs
  overlap in one `asyncio.gather` — a failed tree run drops the root
  baseline and fails the scope, but does not skip the links: each side
  reports its own result.
- `_run_link` — resolves the link's real target and runs `_sync_link`:
  MKCOL-ensure the cloud subfolder first (the client aborts when its
  `--path` target does not exist on the server), then sync the target.
  A full request's link runs skip the ensure phase when their gate probe
  already succeeded — the probe proves the cloud folder exists (MKCOL on
  an existing folder is a no-op anyway); a watcher-driven link scope has
  no probe and always ensures. A successful run drops the link's dirty
  mark; a vanished link drops it too. A failed run drops that path's
  segments from the ensure-cache — the folder may have been deleted
  server-side, so the next sync re-ensures them — and leaves no etag
  baseline, so the next full request retries.
- `_run_link_batch` — a batch holding several dirty links of one pair runs
  them as a **group**: consecutive same-pair link scopes in config order
  (`_link_group_at`) fan out in one `asyncio.gather`, the same overlap the
  pair-scope link runs use. A lone link scope still runs alone through
  `_run_link`. `_echo_group` covers the whole group while it runs, so each
  run's own writes route to the echo set.

All return `(ok, runs, failed)`; `_run_link_batch` collapses the group into
one combined result (True only when every run in it succeeded). After every
scope the worker pushes a `nextdeck/synced` notification ({pair, rel, ok})
via `plugin.notify_synced` — skipped scopes (pair gone, no local dir, link
vanished) notify nothing. The frontend toasts it.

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
  unload. Concurrent link runs are tracked in a `_procs` list; `stop()`
  killpg's every live one.
- Best-effort renice to `NICE` (10) — sync runs below the game's priority.
- Output: merged stdout/stderr pumped line-by-line into the log ring
  (`_pump`, 1 MiB line limit — a single longer line raises ValueError,
  kills the run and logs it).
- Timeout `SYNC_TIMEOUT_S` (6 h, defensive; normal runs are bounded by user
  data) → kill and log.

## Status

`_set_status` updates `state`/`current_pair`/`queued` and emits; the
frontend shows "Syncing: <pair> (N queued)". `last_sync_at` is stamped per
successful pair run. The worker's terminal `_set_status` runs on every
non-cancelled exit — including a gate deferral (network down, game
running) that breaks out of the batch loop — so the UI never keeps
showing "syncing" after the worker has stopped.

## Test seam

`SyncEngine(plugin, binary=...)` injects an argv prefix (used by the fake
`nextcloudcmd` in the test suite). An injected binary is sticky — `reprobe`
keeps it. `reprobe()` re-resolves the binary after a config save;
`forget_ensured_dirs()` drops the MKCOL session cache (a saved config may
point at a different server/user/paths); `invalidate_sync_state()` drops
every etag baseline and dirty mark (called from `save_config` and pair
CRUD — a stale baseline would skip a sync that is now needed). The etag
probe itself is `webdav.webdav_etag`, exercised live by
`dev/live_gate_test.py` and through fail-safe paths by the hermetic suite.