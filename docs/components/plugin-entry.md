# Plugin entry — `main.py`

The decky plugin backend: lifecycle, RPC surface, component wiring. Stdlib
only. decky-loader loads this file by path, so the plugin directory is not
guaranteed importable — the module prepends its own directory to `sys.path`
before importing the `backend` package, which works either way.

## Lifecycle

`Plugin._main()` (called by the loader):

1. Grabs the running loop.
2. Ensures the settings dir, builds the `LogBuffer` and `ConfigStore`
   (settings dir + `config.json`), loads config, initialises the status dict.
3. Resolves the current uid/username for the load log line.
4. Starts components in order: `SyncEngine` → `InotifyWatcher` →
   `Scheduler` → `network.RouteListener`.
5. Fires the boot sync (`_sync_on_boot`) when `sync_on_boot` is enabled and
   the config is usable — a server URL is set and at least one pair has a
   local directory. It requests every complete pair, the same set `sync_now`
   would; an unconfigured or pair-less config skips it silently.

`Plugin._unload()` reverses construction order: scheduler.stop → watcher.stop
→ engine.stop (kills any running sync process group) → host log line. Every
task, reader and fd is left at zero.

## RPC surface

All JSON-serializable; `callable` wrappers live in `src/backend.ts`.

| RPC | Purpose |
| --- | --- |
| `get_state` | Deep-copied config (password stripped, `password_set` added) + status + `home_dir` (`os.path.expanduser("~")`, used by the frontend for the local picker's start path and `~` display) |
| `sync_now` | Request every complete pair (worker restores config order) |
| `set_game_running(running)` | Frontend game-session signal (Steam lifetime notifications via `src/lib/gameSessions.ts`) pushed as running/not; feeds the engine's game gate |
| `add_pair` / `update_pair` / `remove_pair` | Pair-row CRUD; a changed name or local path swaps the watch tree; update/remove also drop the etag baselines |
| `save_config` | Validate → atomic write → hot-swap: re-probe binary, forget MKCOL cache, drop the etag baselines (`engine.invalidate_sync_state`), resume deferred scopes if the gates now allow (`engine.maybe_run`), restart scheduler, rebuild watcher if pairs/watch settings changed, emit status |
| `get_logs(since)` | Log-ring window: `{end, lines}` |
| `set_log_stream(enabled)` | Gate the logs_updated pings on an open viewer |
| `browse_remote(path)` | Depth-1 WebDAV listing for the cloud folder picker; runs in the executor (urllib blocks); requires saved user/password/URL |

## Events

- `nextdeck/status` — status snapshot pushed by `emit_status()` (a
  `create_task` on the captured loop; RuntimeError-safe during shutdown).
- `nextdeck/synced` — {pair, rel, ok} pushed by `notify_synced()` after
  every completed sync scope; the frontend toasts it.
- `nextdeck/logs_updated` — emitted by the log ring (see log-ring.md).

## Routing points

- `on_fs_change(names)` — watcher → engine.
- `emit_status()` — status → frontend, through the shared loop-guarded
  `_emit()`.
- `notify_synced(info)` — sync result → frontend toast, through the same
  `_emit()`.

## Notes

- `update_pair` accepts only `name`/`local`/`remote_path` keys; pair index
  is strictly validated (bools rejected, range-checked).
- `save_config` treats an empty password as "keep the saved one" — the
  frontend can never accidentally wipe it.
- A missing `nextcloudcmd` is a log line, not a startup error: the plugin
  stays functional; the failed sync attempt logs the reason.