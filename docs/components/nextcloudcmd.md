# nextcloudcmd resolution — `backend/nextcloudcmd.py`

Locating the `nextcloudcmd` binary and the constants its runs share.

## Resolution order (`resolve()`)

1. `/usr/bin/nextcloudcmd` (if present and executable)
2. `nextcloudcmd` on PATH
3. `flatpak run --command=nextcloudcmd com.nextcloud.desktopclient.nextcloud`
   — the verified route on ArmadaOS; probed only if a `flatpak` binary
   exists.

Returns an argv prefix list, or `None` if absent. A missing binary is a log
line, not a startup error: the plugin stays functional and a sync attempt
logs the failure ("nextcloudcmd not found; probed ... — install one to
enable sync"). The engine re-probes after every config save. The test
suite patches `resolve` itself — production code has no injection hook.

## Constants

- `SYNC_TIMEOUT_S = 6 * 3600` — defensive guard; normal runs are bounded by
  user data. On timeout the process group is killed and the run logged.
- `NICE = 10` — sync runs below the game's priority (best-effort
  `os.setpriority` on the child).

## Helpers

- `now_iso()` — second-precision ISO timestamp for `last_sync_at`.