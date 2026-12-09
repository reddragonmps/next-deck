# Watcher — `backend/watcher.py`

A recursive inotify watch tree over the pairs' local roots. Events route to
the engine as scopes: a pair name for changes in the pair's real tree, or a
`("link", pair, rel)` tuple for changes inside a directory symlink's target
— those sync only the changed symlink, not the whole pair. A watcher-driven
pair scope settles as a tree-only pair sync (the engine requests it with
`link_runs=False`): symlinks sync when their own target changed or on the
next manual, boot or periodic request.

## Watch tree

`_wds` maps `{wd: [path, set(pair names)]}` — one watch per directory; a
directory shared by overlapping pairs is ONE watch with an owner set, giving
O(1) event-to-pairs mapping. New subdirectories are watched on
`IN_CREATE|IN_ISDIR`; deleting/moving a watched dir drops its subtree
(`_drop_watches_under`, idempotent — the kernel's implicit `IN_IGNORED`
events pop the rest uniformly).

Watch mask: create/delete/move/modify/attrib/close-write/self-delete/self-move
plus `IN_ONLYDIR|IN_DONT_FOLLOW` — a symlinked subdirectory is watched as a
link, never followed by the kernel. The link's TARGET directory gets a watch
of its own (`_add_tree` with the realpath, only while follow-symlinks is
on), because that is where the saves actually live.

## Link routing

- `_link_targets`: target realpath → {(pair, rel)} for every directory
  symlink found while watching (a fresh link is caught by `IN_CREATE` plus
  an `islink` check — the kernel never sets `IN_ISDIR` for links).
- `_link_wds`: watches at or under a registered link target carry that
  link's context; `_scopes_for` routes their events to the link tuple (plus
  any pair owners not covered by the context).

## Coverage predicate (`covers()`)

`covers()` is true while the watch tree proves the local side: armed,
usable, watch limit not latched and `watch_changes` on. The sync engine
skips a scope on an unchanged etag only while this holds — without
complete local coverage every full request runs unfiltered (see
sync-engine.md's etag gate).

## Client state files

The Nextcloud desktop client keeps state files INSIDE each synced folder
(`.nextcloudsync*`, `.owncloudsync*`, `.sync_<hash>.db`,
`.csync_journal.db`). They are never content and `nextcloudcmd` rewrites
them on every run — reacting to them would schedule a follow-up sync
forever, so their events are dropped (`_is_client_state_file`).

## Limits and degradation

- `/proc/sys/fs/inotify` limits are read at start and logged; unreadable
  (non-Linux/restricted) or `inotify_init1` failure → watcher marked
  unavailable, status `"unavailable"`, manual and periodic sync still work.
- `ENOSPC` from `add_watch` or reaching `max_user_watches` latches the
  limit and stops the walk with one summary warning: changes under
  unwatched dirs wait for the next periodic or manual sync. Any other
  `add_watch` error (e.g. a transient `ENOENT` when a directory is deleted
  mid-walk) skips that directory and the walk continues — the limit latch
  is `ENOSPC`-only, so one bad path never disables new-directory watching.
- `IN_Q_OVERFLOW` (events lost) → debounced resync of all pairs (tree-only
  pair scopes) — the backstop for bursty activity.
- One bad event never kills the reader: `drain()` catches per-event
  exceptions and logs them.

## Lifecycle

- `start()` reads limits, honours `watch_changes`, then `_arm()` (create
  fd, register the loop reader, build the tree).
- `rebuild()` re-arms from scratch after config changes (called from pair
  CRUD and `save_config`).
- `drain()` handles everything queued right now and returns the touched
  scopes. Called by the reader callback AND by the sync engine right after
  a run exits — draining while `active` still marks routes the run's own
  writes to the echo set (see sync-engine.md).

`status["watcher"]` is `on | off | unavailable` — the frontend hint on the
Sync tab.