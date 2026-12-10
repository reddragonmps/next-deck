# Changelog

All notable changes to Next Deck. These notes double as the GitHub
release notes; newest version first.

## v0.9.2 (2026-12-10)

### Conflicts — a file changed on the server and on the device at once

`nextcloudcmd` resolves such conflicts on its own: the server version keeps
the filename, and your local version is kept as a "(conflicted copy ...)"
file — silently, while the sync still reports success. Next Deck now owns
the whole flow:

- The **Sync tab** shows how many files are pending, and a **Resolve
  conflicts** dialog lets you keep the local or the cloud version of each
  file (D-pad left/right switches between the two buttons). Keeping local
  uploads your version on the next sync; keeping the cloud version
  discards the local copy.
- A **toast** tells you when new conflicted files appear.
- The plugin **warns before a sync** that is likely to produce conflicts
  (the file changed on the server AND locally since the last sync).
- Conflicted copies are **never uploaded** as extra server versions.

### New: Sync on device wake

A new **Sync on device wake** toggle (on by default) syncs every folder
right after the device wakes from suspend — even when the periodic
interval has not elapsed yet.

### Fewer unnecessary syncs and toasts

- Starting a game no longer triggers a sync when the emulator only opened
  the save files without changing them: a close-write whose content did
  not change is filtered out; a file that really changed always syncs.
- Sync notifications are now **one per folder per sync cycle** instead of
  one per sync run: a folder syncing its tree plus several linked folders
  raises a single toast.

### Fixes

- The game-running signal can no longer get stuck: opening the same
  non-Steam game twice used to leave syncs paused forever after exiting.
- A game-state push that failed while the backend was still starting is
  retried on the next game event instead of being lost.
- The "changed on the server and locally" warning no longer fires after
  every game exit although nothing external changed.
- The Sync tab can no longer get stuck showing "syncing": a worker that
  hits an unexpected error now logs it (Show Logs) and flips the status
  to error.
- The resolve dialog surfaces backend failures instead of silently
  dropping the row, and a conflicted file deleted outside the dialog no
  longer sticks in the list forever.