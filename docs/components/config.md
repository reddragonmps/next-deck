# Config — `backend/config.py`

Settings validation and storage. One file on disk
(`config.json` in the plugin's settings directory), one validation function,
one write path.

## What the settings mean

| Setting | Default | Meaning |
| --- | --- | --- |
| `user`, `password`, `url` | empty | Nextcloud account: username, password, server address (e.g. `https://cloud.example.com` — no `/remote/...` path, no trailing slash). |
| `sync_interval_value` + `sync_interval_unit` | 15 m | How often the periodic sync runs. Unit is s/m/h; 0 disables the periodic sync. Minimum 30 seconds. |
| `watch_changes` | on | Watch the folders for changes and sync as they happen ("sync on directory change"). |
| `follow_symlinks` | off | Interpret directory symlinks inside a pair: each link's real target gets its own sync run. |
| `sync_on_boot` | on | Sync every complete pair when the plugin loads. |
| `sync_on_wake` | on | Sync after the device resumes from suspend. |
| `pause_sync_on_game` | on | Hold syncs while a game is running; run them as a catch-up when it exits. |
| `pairs` | empty | The list of folder pairs: `{name, local, remote_path}`. |

A pair is "complete" once it has a local directory; incomplete pairs are
skipped (with a log line) by bulk triggers rather than failing.

## Validation

`validate_config` is the single validation point. Rules worth knowing:

- user and URL are required; the URL must be `http(s)://host`, must not end
  with `/`, and must not contain a `/remote/...` endpoint (the plugin builds
  the WebDAV URL itself).
- Pair names must be unique; local paths must be absolute (stored resolved,
  so symlinks in the path are settled once at save time); remote paths must
  start with `/`.
- Unknown keys are ignored, so a config written by a future version doesn't
  break an older plugin.
- Error messages are user-facing: they surface as toasts in the UI.

## Storage

- Writes are atomic: a temp file in the same directory, `fsync`, then
  `os.replace`. A crash mid-write can never leave a half-written config.
- The file is mode 0600 — it contains the password.
- On load, a corrupt or unreadable file is moved aside
  (`config.json.corrupt-<timestamp>`) and defaults are used, so a bad write
  can never brick plugin startup.

## Where the defaults live

The default values have exactly one code source: `_default_config()` (the
validation loop reads it). The same numbers are mirrored in the user-facing
docs (the root README, this doc) and in the test helper `make_config` in
`dev/test_backend.py`. If a default is ever flipped, all of them must move
together.