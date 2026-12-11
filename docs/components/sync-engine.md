# Sync engine — `backend/engine.py`

The heart of the plugin. The engine decides when syncs run, what actually
gets synced, and what the user gets told about it. Everything below happens
in one class, `SyncEngine`, on the plugin's single event loop.

## Scopes: what a sync request is about

Every sync request names *scopes*. A scope is either:

- a **pair name** — "sync this folder pair" (the whole local tree, plus one
  run per directory symlink when it's a full request), or
- a **link scope** `("link", pair, rel)` — "sync just this one symlink's
  target folder", used when the watcher saw a change inside a linked
  directory and there is no reason to touch the rest of the pair.

Requests go into a `pending` queue. The queue de-duplicates, and a broader
request subsumes narrower ones already waiting (a whole-pair request
absorbs that pair's pending link scopes). Each queued scope carries a
snapshot of its pair row taken at request time.

## The worker

One background worker task drains the queue — that is the single-flight
guarantee: syncs of one pair never overlap. Before starting, two gates are
checked, and both can hold the queue back:

- **Network gate** — no default route means no network right now; the
  scopes stay pending instead of starting runs that would fail. When the
  route comes back, the route listener re-triggers the engine automatically
  ([network.md](network.md)).
- **Game gate** — with "pause sync during gameplay" on and the UI reporting
  a running game, the scopes wait. The gate logs and flips the "Sync
  paused" status flag only on *transitions*, so a long session stays
  quiet; when the game exits (or the toggle is switched off), the deferred
  scopes run at once.

Scopes are processed in config order. A pair's link scopes that come
together run **concurrently** (a fan-out): they touch disjoint folders, so
they overlap safely, and the server queues whatever it cannot handle at
once.

## Watching for changes: debounce and echo

File-change events from the watcher are routed to the engine:

- **Debounce.** A change marks its scope dirty and schedules a sync 5
  seconds later. Rapid-fire events (a save folder getting ten files) become
  one sync.
- **Echo set.** Events that arrive *while the engine is already syncing
  that very scope* are the sync's own writes coming back (downloading a
  file fires the watcher locally). Those are recorded as "echo" and do not
  dirty anything — otherwise every sync would trigger another one forever.
  After each run, queued echo events are re-checked once: if they actually
  changed something, a tree-only re-sync is queued.

## The pair protocol: probe, compare, run, record

Whatever triggered a pair sync, the same steps run:

1. **Probe the server.** Ask for the cloud folder's etag (its fingerprint —
   [webdav.md](webdav.md)). Nextcloud propagates folder etags upward, so a
   quiet root proves nothing changed anywhere under it.
2. **Both-sides warning.** If the server moved since the last sync *and*
   the local side changed too, log a warning: this sync may produce
   conflicted copies.
3. **Decide what to run.** A full request (Sync Now, periodic, boot, wake)
   checks every item — the pair tree and each directory symlink — against
   its recorded state and skips whatever is provably unchanged. A
   watcher-driven run is dirty by definition and always runs; its probe
   only feeds the warning.
4. **Run.** The tree run and the link runs overlap; each is one
   `nextcloudcmd` invocation.
5. **Record the new state.** After a successful run, the engine probes the
   folder *again* — this time it sees the state the run left behind,
   including etags the parallel link uploads propagated up to the root —
   and stores it as the baseline for the next comparison. One probe feeds
   both the skip baseline and the warning reference. A failed or empty
   probe drops the stored state (fail-safe: the next request re-decides
   with fresh probes).
6. **Scan for conflicts** in the folder the run touched
   ([conflicts.md](conflicts.md)).

The skip decision needs two halves to agree: the server's etag must match
the recorded baseline, *and* the watcher must be provably covering the
local side (armed, complete, switched on, nothing dirty since the last
sync). If the watcher can't vouch for the local side, nothing is skipped —
every full request runs unfiltered. That is why a symlink-only change is
never missed even when the server looks quiet.

A nice consequence of recording the *post-run* state: after a sync uploads
a change inside a linked folder, the very next pass skips with a single
probe instead of re-running the whole folder chasing the sync's own echo.

## Notifications: when the user hears about a sync

Each cycle produces **one toast per pair**, never per scope:

- A pair whose runs all *provably had nothing to sync* (nothing dirty
  locally, watcher covering, probe matching) stays silent — one log line
  names it instead.
- A pair that **created conflicts** this cycle stays silent too: the
  conflict dialog is that cycle's notification, and a "synced" toast on
  top of "action needed" would contradict itself.
- A **failed run always notifies** (the toast shows the failure), whatever
  else happened.
- Resolving a conflict is not silent: keep-local uploads the restored
  version and toasts like any other sync. The resolution dirty-marks the
  scope itself, because the watcher's echo of its own rename would
  otherwise hide the change.

## Creating cloud folders (MKCOL)

`nextcloudcmd` aborts if its target cloud folder does not exist. Before the
first sync of a path, the engine creates the missing folders with WebDAV
MKCOL, segment by segment, and caches what it created for the session so
later syncs don't repeat the round trips. Reservations are taken under a
lock (exactly one run per session creates a given folder) while the actual
MKCOL round trips run unlocked, so links with different prefixes still
overlap. A failed segment drops its reservation so the next sync retries.

## Starting `nextcloudcmd`

One code path starts the client for every scope:

- The binary is resolved once at startup and re-probed on config save
  ([nextcloudcmd.md](nextcloudcmd.md)).
- Credentials go through the environment (`NC_USER`, `NC_PASSWORD`), never
  through argv.
- `OWNCLOUD_UPLOAD_CONFLICT_FILES=0` keeps conflicted copies local — the
  engine's detection and the user's choice own them; they are never
  uploaded as extra server versions.
- The child runs in its own process group, de-prioritized (nice 10), with
  a 6-hour timeout; on timeout or plugin unload it is killed as a group
  (SIGTERM, then SIGKILL), so no sync survives the plugin.
- Its output is pumped line by line into the log ring.

## State that gets dropped, and when

- A **failed run** drops its scope's stored state (baseline + warning
  reference), so the next full request retries with fresh probes.
- **Editing or removing one pair** drops only that pair's scopes' state —
  the other pairs keep their baselines and don't re-sync needlessly.
- **Saving server settings** drops everything: a server change may move
  every cloud path.
- A pair removed from the config while queued is skipped (logged), not
  failed.