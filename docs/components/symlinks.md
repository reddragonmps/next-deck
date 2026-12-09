# Symlink handling — `backend/symlinks.py`

Why this module exists: `nextcloudcmd` ignores symlinks inside the synced
tree (nextcloud/desktop#250), so the backend interprets them — every
directory symlink gets its own sync run against the link's real target,
mapped to the matching cloud subfolder. The client also aborts when its
`--path` target does not exist on the server (only the GUI wizard creates
remote folders, with MKCOL) — so missing remote folders are created first
(the WebDAV primitives live in webdav.py). File symlinks and broken links
cannot be synced this way (the client's source root must be a directory)
and are reported as warnings.

## Functions

- `remote_join(remote_path, rel)` — cloud subfolder for a symlink at
  root-relative path `rel` (pair remote path + link path).
- `dav_paths(remote_path)` — every segment of the path top-down:
  `/Juegos/Emu Saves/x` → `["Juegos", "Juegos/Emu Saves", "Juegos/Emu
  Saves/x"]`. Used for MKCOL ensure and cache invalidation.
- `scan_link_dirs(root)` — walks `root` WITHOUT following symlinks and
  classifies what it finds into `(dir_links, file_links, broken)`:
  - `dir_links`: (root-relative path, realpath) — each gets its own sync
    run. The scandir walk never follows, so link cycles cannot recurse.
  - `file_links` / `broken`: reported, not synced.
- `ensure_remote_dirs_sync(cfg, remote_path, ensured)` — MKCOL every segment
  of `remote_path` not already in `ensured` (the session's set of dav paths
  already created — shared prefixes across links are not created twice).
  Stops at the first failing segment; later segments would fail behind it
  anyway. Runs in the loop's default executor (urllib blocks, the event loop
  must not). Returns `(ok, error)`.

`webdav_mkcol` is re-exported here because the test suite patches it at
this module's name.

The engine only calls `ensure_remote_dirs_sync` when the link's cloud
folder is not already proven to exist: a full request's gate probe
(`webdav_etag` success) proves the folder exists and the link run skips
the ensure phase entirely (MKCOL on an existing folder is a no-op
anyway). Only probe failures — folder genuinely missing or a transient
server error — pay for the MKCOL chain.