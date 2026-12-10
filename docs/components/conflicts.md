# Conflicts — `backend/conflicts.py`

What happens when the same file changed on the server AND locally, and how
the user's choice is applied.

## What the client does

`nextcloudcmd` auto-resolves both-sides changes inside its discovery pass:
the server version takes the original filename, the local version is
renamed to `"<name> (conflicted copy [user ]yyyy-MM-dd hhmmss)<ext>"`
(the marker is a literal, not localized), and the run still exits 0 — a
plugin that only read the exit code would report plain success while
conflicted copies silently accumulate. There is no direction-control flag
and no pre-run signal to offer a choice: the resolution happens before the
plugin can see anything. So the engine detects the renamed files after
every successful run and offers the choice then.

## Pinning the client's exclude rule

Every run is pinned with `OWNCLOUD_UPLOAD_CONFLICT_FILES=0` in its
environment (`_spawn_sync`): the client's own capability check then keeps
conflicted copies out of the upload queue. Resolution stays local —
keep-local is one re-sync — and the server never accumulates duplicate
save versions from conflicts.

## Detection

After every successful tree run and every successful link run, the
engine scans the run's source tree (`conflicts.scan_conflicts`: root-
relative paths of files whose basename carries a conflict marker —
`(conflicted copy` or the legacy `_conflict-`; symlinks are never
followed, unreadable directories skipped). New files are registered in
`_conflicts` — keyed `(pair, rel, path)`, value the source root — and
only new detections warn + notify:

- a warning log line (how many conflicted files, which scope),
- `status["conflicts"]` — the sorted list of `{pair, rel, path}`,
  re-emitted through `emit_status`,
- `nextdeck/conflicts` (`{"count": <total pending>}`) — the frontend
  toasts it once per detection batch.

Unresolved conflicts are re-detected by later runs of the same scope
(already-registered keys stay quiet). The registry survives
`invalidate_sync_state()` — conflict files are real files on disk, and a
config change does not resolve them.

The watcher filters conflict names by event (`conflicts.is_conflict_name`
— the same test the client applies): a conflicted copy never dirties a
scope, so it can never trigger a sync on its own (watcher.md).

## Resolution

`resolve_conflicts(decisions)` (RPC, one decision per file) applies each
via `conflicts.resolve`; the RPC validates every decision (pair str, rel
str or null, path str, keep local|cloud) and keeps `rel`/`path` inside
the pair folder — relative, no `..` segments (`conflicts.is_relative_safe`):

- **keep-cloud** — delete the conflicted copy; the server version already
  occupies the original filename, so nothing else is needed.
- **keep-local** — rename the copy back over the downloaded version
  (`base_path` strips the rightmost conflict tag — a port of the client's
  `conflictFileBaseNameFromPattern`), touch it, and re-request the scope
  (the pair, or the link tuple), so the next run sees a local change and
  uploads the local version.

A decision for a conflict that is never detected is ignored; a conflicted
copy that vanished from disk (deleted outside the dialog) drops its
entry and reports resolved — there is nothing left to keep or discard,
and the entry could never clear otherwise. Filesystem errors come back as
`failed` entries with the error message and stay pending. The frontend
renders the pending list as a dialog with two buttons per file
(frontend.md / ConflictModal).