# Conflicts — `backend/conflicts.py`

What happens when the same file changed on the server *and* locally since
the last sync, and how the user's decision is applied.

## What the client does (and why the plugin gets involved)

`nextcloudcmd` resolves such conflicts on its own, quietly:

- the **server version keeps the original filename**,
- the **local version is renamed** to
  `"<name> (conflicted copy [user ]yyyy-MM-dd hhmmss)<ext>"`,
- and the run still exits 0 — a conflict is not a failure.

So the plugin watches for these renamed files after every successful run
and turns them into a user decision: **keep-local** or **keep-cloud**. The
client never uploads the conflicted copies (the run sets its exclude rule),
so there is exactly one copy of each version on disk until the user chooses.

## Detection

After each run, the folder the run touched is scanned for files whose name
carries a conflict marker (`(conflicted copy` or `_conflict-` — the same
test the client uses). New finds are registered and the UI is notified once
per detection batch with the total pending count; unresolved conflicts are
re-checked by later runs of the same folder. The scan never follows
symlinks and skips unreadable directories.

## The two choices

**Keep cloud** — delete the conflicted copy. The server version already
occupies the original name, so nothing else is needed. Silent, as it
should be: the user chose what was already there.

**Keep local** — rename the conflicted copy back over the downloaded
version and touch it (update its timestamp). The next sync now sees a local
change and uploads the user's version. The resolution also dirty-marks the
scope itself, because the rename's watcher events can be swallowed while
the sync worker is active on that scope — without the mark, the upload
would run but report the cycle empty, i.e. silently, without its toast.

If the conflicted copy was deleted outside the dialog before the decision
arrives, the entry is dropped and reported resolved — there is nothing left
to keep or discard.

## Safety

Decisions arrive from the UI as `{pair, rel, path, keep}`. Before anything
touches the disk, the paths are validated: relative, inside the pair's
tree, no `..` segments — a decision can never escape its folder.

## The both-sides warning

Conflicts are usually preceded by a warning: before a run, if the server
moved since the last sync *and* the local side changed too, the engine logs
"changed on the server and locally since the last sync; the sync may
create conflicted copies". Warning only — the skip decisions never read
it; it exists so the user can connect the dots afterwards.