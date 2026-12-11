# nextcloudcmd — `backend/nextcloudcmd.py`

Finding the sync program and the constants every run shares. Small on
purpose — the interesting behaviour lives in the engine.

## Where the binary is found

`resolve()` tries, in order:

1. `/usr/bin/nextcloudcmd` — the fixed location, if it exists and is
   executable.
2. `PATH` — wherever the user put it.
3. **flatpak** — `flatpak run --command=nextcloudcmd
   com.nextcloud.desktopclient.nextcloud`, the verified route on ArmadaOS,
   probed only if a flatpak binary exists.

If none is found the plugin stays fully functional: a missing binary is a
log line ("install one to enable sync"), and each sync attempt logs the
failure rather than crashing at startup. The engine re-probes whenever
settings are saved.

On the flatpak route the engine adds a `--filesystem=<path>` grant before
the app id, so the sandboxed client may read the synced folder.

## Constants

- `SYNC_TIMEOUT_S` — 6 hours. A run exceeding it is killed (process group:
  SIGTERM, then SIGKILL) and counted as a failure.
- `NICE` — 10. Syncs run de-prioritized so a large upload never fights the
  game or the UI for CPU.
- `now_iso()` — the timestamp format used for "last sync" in the status.