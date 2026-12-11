# Symlinks — `backend/symlinks.py`

How folders that are symlinks get synced, and why the plugin has to
interpret them itself.

## Why

Two limitations of `nextcloudcmd`:

1. It **ignores symlinks inside the synced tree** — a link to a folder just
   doesn't get synced (nextcloud/desktop#250).
2. It **aborts when its target cloud folder does not exist** — only the GUI
   wizard creates remote folders.

The plugin works around both: when **Follow symlinks** is on, every
directory symlink inside a pair gets **its own sync run**, with the link's
real target folder synced to the matching cloud subfolder, and the missing
cloud folders are created beforehand (MKCOL — see
[sync-engine.md](sync-engine.md)).

Example: a pair rooted at `~/test` with `~/test/MyLink -> ~/games/saves`
syncs `~/games/saves` to the cloud folder `/test/MyLink`. To the server, a
linked folder looks like an ordinary one.

## What the scanner finds

`scan_link_dirs` walks a pair's tree **without following symlinks** (so
link cycles cannot recurse) and classifies every symlink:

- **directory links** — target is a directory: each gets its own sync run,
  reported as (path-inside-the-pair, real target).
- **file links** — target is a file: cannot be synced this way (the
  client's source root must be a directory); logged and skipped.
- **broken links** — target missing: logged and skipped.

## Path helpers

- `remote_join` maps a link's path inside the pair to its cloud subfolder
  (`/test` + `MyLink` → `/test/MyLink`).
- `dav_paths` splits a cloud path into its segments top-down
  (`/Juegos/Emu Saves/x` → `Juegos`, `Juegos/Emu Saves`,
  `Juegos/Emu Saves/x`) — that is the order the MKCOL ensure phase walks.
- `mkcol_segment` creates one cloud folder (the single MKCOL call site;
  the engine reserves segments and waits for parent folders before calling
  it).

## Interaction with the watcher

The watcher watches link targets at their **real paths** (the kernel never
follows links), so a change inside a linked folder is noticed — and routed
to that link's scope, syncing only the changed link, not the whole pair.
See [watcher.md](watcher.md).