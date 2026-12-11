# Plugin entry — `main.py`

`main.py` is the plugin's front door. It contains one class, `Plugin`, which
Decky instantiates when the plugin loads. It deliberately contains almost no
logic of its own: it creates the components (engine, watcher, scheduler,
wake detector, network listener, log ring), wires them together, and exposes
the calls the UI can make.

## Startup (`_main`)

When the plugin loads, in order:

1. Make sure the settings directory exists and load the config (defaults on
   a fresh install).
2. Create the log ring and log "plugin loaded".
3. Start the components: sync engine, watcher, periodic scheduler, wake
   detector, network route listener.
4. If "sync on boot" is on and there is at least one complete pair, request
   a sync of all of them.

Shutdown (`_unload`) reverses that order: network listener, wake detector,
scheduler, watcher, engine, log ring. Everything is stopped cleanly — no
task, timer or file descriptor is left behind, and any running `nextcloudcmd`
child is killed.

## What the UI can call

The frontend reaches the backend through these remote calls:

| Call | What it does |
| --- | --- |
| `get_state` | Config + status snapshot for the initial render. The password never leaves the backend — the UI only sees `password_set`. |
| `save_config` | Validate, persist and hot-apply new settings (see below). |
| `sync_now` | Request a sync of every complete pair. |
| `get_conflicts` / `resolve_conflicts` | List pending conflicts; apply keep-local / keep-cloud decisions (validated: paths must stay inside the pair folder). |
| `add_pair` / `update_pair` / `remove_pair` | Manage the pair list. Editing a pair's name or local path rebuilds that pair's watch tree; any pair change drops only *that pair's* skip state, so the other pairs don't needlessly re-sync. |
| `browse_remote` | List one level of a cloud folder (directories only) for the folder picker. |
| `get_logs` / `set_log_stream` | Serve the log ring; the UI opens/closes the stream so pings only flow while the viewer is open. |
| `set_game_running` | The UI tells the backend a game started/exited (it tracks Steam's own notifications); this feeds the engine's game gate. |

## Two single points of truth

**Status.** The UI's status line (state, current pair, queued count, watcher,
gaming, conflicts) is written through exactly one method, `set_status`, which
merges the new fields and pushes the whole snapshot to the UI as a
`nextdeck/status` event. Components never mutate the status dict directly.

**Config.** Every settings change goes through `_commit_config`: the config
is deep-copied, the change is applied to the copy, the copy is validated and
written to disk, and only then does memory switch to it. An invalid change
raises before anything is persisted, so the running config can never be
half-updated.

## What `save_config` re-does

Saving settings is not just a file write — depending on what changed, the
plugin also:

- re-probes for the `nextcloudcmd` binary,
- forgets the session cache of already-created cloud folders (the new config
  may point at a different server),
- drops all skip state (a server change may move every cloud path),
- restarts the periodic timer and the wake detector with the new interval,
- rebuilds the watch tree if the pairs or the watcher/symlink toggles
  changed,
- and requests a sync if anything is now eligible.

An empty password field means "keep the saved one" — the UI never re-sends
the password.