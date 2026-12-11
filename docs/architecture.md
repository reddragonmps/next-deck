# Architecture — the big picture

## What Next Deck is

A Decky plugin that keeps local folders in sync with a Nextcloud server.
You tell it which local folders go with which cloud folders (those are
"pairs"), and from then on it syncs them for you — when you ask, on a
schedule, when the device wakes up, at boot, or the moment files change.

The syncing itself is not done by this plugin. It is done by
`nextcloudcmd`, the official Nextcloud command-line client. Next Deck is
everything around it:

- **when** to run a sync,
- **what** actually needs syncing (and what can be skipped),
- **what to tell the user** about it.

## The two halves

**Backend** (`main.py` + `backend/`) — Python, running inside the Decky
loader. One event loop (asyncio) runs everything: the file watcher, the
timers, the network checks and the sync engine itself. Design rules the
whole backend follows:

- Standard library only, no third-party packages.
- The only external program it ever starts is `nextcloudcmd` itself.
- Credentials travel through the environment, never through command-line
  arguments or log lines.
- Event-driven, no polling loops — the one exception is a cheap 10-second
  check that detects device wake-ups.

**Frontend** (`src/`) — the React UI you see in the Decky menu: three tabs
(Sync, Folders, Config), dialogs for conflicts and folder picking, the log
viewer, and the toasts. It talks to the backend through a small set of
remote calls. See [frontend.md](components/frontend.md).

## The pieces

| Piece | One-line job | Doc |
| --- | --- | --- |
| Plugin entry (`main.py`) | Wires everything together; the UI's doorway | [plugin-entry.md](components/plugin-entry.md) |
| Config | Validates and stores settings | [config.md](components/config.md) |
| Sync engine | Queues and runs syncs; the decision maker | [sync-engine.md](components/sync-engine.md) |
| Watcher | Notices file changes via inotify | [watcher.md](components/watcher.md) |
| Scheduler | Periodic sync + wake detection | [scheduler.md](components/scheduler.md) |
| Network gate | "Is there a network right now?" | [network.md](components/network.md) |
| WebDAV client | Asks the server about folders directly | [webdav.md](components/webdav.md) |
| Conflicts | Both-sides changes, keep-local/keep-cloud | [conflicts.md](components/conflicts.md) |
| Log ring | The in-app log viewer's memory | [log-ring.md](components/log-ring.md) |

## The journey of one sync

Every trigger — pressing **Sync Now**, the periodic timer, a wake-up, boot,
or a file change — follows the same path:

1. **The request lands in a queue.** Each thing to sync is called a
   *scope*: usually a whole pair ("sync the *Emu Saves* folder"), or a
   single symlink inside a pair when only that symlink's target changed.
   The queue de-duplicates: asking twice for the same scope is one entry.

2. **Two gates decide whether to run now.** Is there a network? Is a game
   running (and is "pause sync during gameplay" on)? If either blocks, the
   scopes wait in the queue instead of starting runs that would fail or
   disturb the game. When the network comes back or the game exits, the
   waiting scopes run automatically.

3. **One worker, one scope at a time.** A single background worker drains
   the queue. No two syncs of the same pair ever overlap.

4. **Before running, ask the server.** Nextcloud gives every folder an
   *etag* — a fingerprint that changes whenever anything under the folder
   changes (even in subfolders, because it propagates upward). The engine
   asks for the fingerprint of the cloud folder and compares it with what
   it recorded after the last sync. Nothing changed on the server, nothing
   changed locally, and the watcher is fully covering the folder? Skip —
   no run, no noise. This is why a periodic pass on a quiet system costs
   one tiny HTTP request per pair instead of a full sync.

5. **Run it.** `nextcloudcmd` is started for the folder (and, for symlinks,
   for each changed link target — those run in parallel). Its output goes
   into the log ring.

6. **After the run, record the new state.** The engine asks the server for
   the folder's etag *again* — this time it's the state the run left
   behind — and stores it. That stored value is what the *next* pass
   compares against. It also scans the folder for conflict files (see
   below).

7. **Tell the user — or don't.** Each pair gets at most one toast per
   cycle. A pair whose syncs provably had nothing to do stays silent, and
   a pair that just produced conflicts stays silent too (the conflict
   dialog is its notification). Details in
   [sync-engine.md](components/sync-engine.md).

## Conflicts in one paragraph

If the same file changed on the server *and* locally since the last sync,
`nextcloudcmd` resolves it itself: the server version keeps the original
name, and your local version is saved beside it as
`"name (conflicted copy ...)"`. The plugin notices these files after every
run and asks you: **keep local** (your version gets renamed back over the
downloaded one and uploaded on the next sync) or **keep cloud** (the
conflicted copy is deleted). See [conflicts.md](components/conflicts.md).

## Symlinks in one paragraph

`nextcloudcmd` ignores symlinks inside a synced tree. So when **Follow
symlinks** is on, the plugin interprets them itself: every directory
symlink gets its own sync run, with its real target folder synced to the
matching cloud subfolder. Only changed links sync; the rest are skipped by
the same etag check as everything else. See [symlinks.md](components/symlinks.md).

## Where to go next

- Curious about the skip/toast decision rules? [sync-engine.md](components/sync-engine.md)
- Wondering why a game session didn't trigger a sync? [watcher.md](components/watcher.md) and the game gate in [sync-engine.md](components/sync-engine.md)
- Debugging on the device? [log-ring.md](components/log-ring.md) explains where log lines live.