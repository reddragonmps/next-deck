# Watcher — `backend/watcher.py`

Notices file changes with Linux's inotify and routes them to the engine as
scopes. This is what makes "sync when something changes" instant instead of
waiting for the next periodic pass.

## The watch tree

When the watcher arms (plugin start, or a config change that touches the
pairs), it creates **one inotify watch per directory** under every pair's
local root, plus — when "follow symlinks" is on — the real target directory
of every directory symlink found inside the tree. The kernel never follows
symlinks for you, so the target is watched at its own real path; that is
where the files actually live.

Nice properties of the design:

- **Overlapping pairs share watches.** Two pairs whose roots nest share one
  watch with a set of owners, and events map to pairs in constant time.
- **New directories are watched as they appear** (a created or moved-in
  directory gets its whole subtree watched immediately); deleting or moving
  a watched directory drops its subtree's watches.
- **A watch limit is handled gracefully.** If the system's inotify watch
  limit is reached, the watcher latches the fact, logs a warning, and the
  engine stops trusting it for skip decisions — every full request then
  runs unfiltered instead of missing changes in unwatched directories.

## What counts as a change

Events are filtered by name before anything is routed:

- **Client state files** (`.sync_*.db`, journal files, …) are ignored —
  they are `nextcloudcmd`'s own bookkeeping.
- **Conflict files** (`... (conflicted copy ...)`) are ignored — the engine
  owns those through detection and the user's keep-local/keep-cloud choice;
  they must never trigger a sync of their own.

**Close-write events are deliberately not watched at all.** A file closed
without a byte written is not a change — an emulator opens its save
metadata files at launch and closes them without writing. A real write
fires a modify event, which dirty-marks on its own. So a game session with
unchanged saves costs no sync and no toast, right after a reload or not.
(The accepted gap: a change that fires close-write but no modify event —
in-place mmap writers, quirky filesystems — is not seen by the watcher and
waits for the next real event or a server-side move.)

## Routing events to scopes

Each event maps to one or more scopes:

- A change inside a pair's real tree → that pair's scope.
- A change inside a directory symlink's target → that link's scope
  (`("link", pair, rel)`), so only the changed symlink syncs, not the whole
  pair.

The engine then does the debounce and echo handling described in
[sync-engine.md](sync-engine.md).

## Overflow

If the kernel's event queue overflows (events were literally lost), the
watcher logs a warning and requests a full resync of all pairs — the
backstop that guarantees nothing is missed no matter how bursty the
activity.

## Coverage is a claim, not a vibe

The engine asks the watcher `covers()` before it ever skips a scope on an
unchanged etag. The answer is "yes" only while the watch tree is armed,
usable, the limit was not latched, and watching is switched on. The
watcher also exposes a `drain()` the engine calls right after a run: events
that arrived *during* the run are then routed through the normal path while
the run still counts as "active", so the run's own writes land in the echo
set instead of dirtying a re-sync.