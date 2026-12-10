# Config — `backend/config.py`

Validation and atomic persistence of `config.json` (settings dir, mode
0600). The single validation point: every persisting RPC builds a candidate
dict and lets `ConfigStore.save()` validate here, so memory is only
committed after validation passes.

## Schema

| Key | Type | Rules |
| --- | --- | --- |
| `user` | str | non-empty |
| `password` | str | may be empty (kept from the saved config by `save_config`) |
| `url` | str | `http(s)://host`, no trailing `/`, **no `/remote/...` endpoint** — `nextcloudcmd` appends the WebDAV endpoint itself and would double-append |
| `sync_interval_value` / `sync_interval_unit` | int + `"s"\|"m"\|"h"` | whole number; 0 disables periodic sync, otherwise ≥ 30 s total |
| `watch_changes` | bool | default true |
| `follow_symlinks` | bool | default false — directory symlinks get their own sync runs against the matching cloud subfolder (symlinks.md) |
| `sync_on_boot` | bool | default true — request one sync of every complete pair when the plugin loads |
| `sync_on_wake` | bool | default true — request one sync of every complete pair when the device wakes from suspend (scheduler.md) |
| `pause_sync_on_game` | bool | default true — defer syncs while a game is running (sync-engine.md, frontend.md) |
| `pairs` | list | unique non-empty `name`; `local` absolute (or `""` = not filled in yet); `remote_path` starts with `/` (or `""`) |

Unknown keys are ignored (forward compatible). Validated local paths are
canonicalised with `os.path.realpath` so containment checks, shared-ancestor
dedup and the sync cwd all operate in one namespace.

`validate_config` returns a normalised copy or raises `ConfigError`
(user-facing: the message surfaces as a frontend toast).

## ConfigStore

- `load()` — stored config, or defaults on a fresh install. A corrupt file
  is quarantined next to it (`config.json.corrupt-<timestamp>`) so a bad
  write can never brick plugin startup; defaults are used and the event is
  logged to the host.
- `save(cfg)` — validate (raising before touching the filesystem on invalid
  input), then write atomically: `mkstemp` in the target directory, JSON
  dump, `fsync`, `chmod 0600`, `os.replace`. On any failure the temp file is
  unlinked. Returns the clean validated config — callers assign it to their
  in-memory state only after this returns.