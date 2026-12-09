# WebDAV client — `backend/webdav.py`

Shared by the sync engine (MKCOL for symlink targets) and the cloud folder
picker (browse). Stdlib only (`urllib`).

## TLS

The backend may run from a frozen bundle whose OpenSSL default CA paths are
wrong, so the host store is located explicitly instead of trusting runtime
defaults: candidate CA files (`/etc/pki/tls/ca-bundle.crt`,
`/etc/ssl/certs/ca-certificates.crt`, ...) then hashed dirs. If no store is
found the context build fails loudly — the runtime defaults are never
trusted. The resolved context is cached once per process (`ca_context()`).

## Credentials

Ride in the Basic auth header only — never in URLs or log lines. The user
name is URL-quoted into the dav path (`/remote.php/dav/files/<user>/...`).

## Browse (`browse_sync`)

PROPFIND depth 1 of a cloud folder → `(display_path, [dir names])`. Used by
the `browse_remote` RPC (runs in the executor: urllib blocks). Path
validation (`_browse_path`): must be a string, absolute, no `..` segments;
`""` addresses the user's storage root.

No XML parser is used for the response: the ArmadaOS loader's frozen
runtime ships without the `xml` package, so `_parse_propfind` reads the
body with a small namespace-agnostic string scan — any prefix (or none),
comments/declarations skipped. `_entry_name` keeps only direct children of
the queried collection (href under the user's `/files/<user>/` marker with
exactly one segment beyond the request), skipping the collection itself,
and sorts names case-insensitively.

Errors map to user-facing messages (`WebDavError`): 401 → rejected
credentials, 404 → folder not found, others → HTTP code; both carry the
display path.

## MKCOL (`webdav_mkcol`)

One collection create; `(ok, error)`. 2xx means created, 405 means it
already exists — both are success for the ensure-folder step.

## Etag probe (`webdav_etag`)

Depth-0 PROPFIND of one collection, requesting only `d:getetag`; returns
`(etag, error)`. Nextcloud propagates folder etags upward — a folder's
etag changes whenever anything under it changes, at any depth — so an
unchanged etag proves "nothing changed under here" for the whole subtree
without listing anything. The sync engine uses this to gate symlink runs
(see sync-engine.md); the contract was verified live against Nextcloud
35 (`dev/live_gate_test.py`).

404 (the collection does not exist yet) returns `(None, None)`; any
other HTTP or transport failure returns `(None, message)`, so callers
fail safe and run the sync anyway. The response is read with the same
no-XML string scan as browse (`_parse_etag`): the first getetag element
(any namespace prefix) wins, and its raw text is kept — the server
escapes the quotes (`&quot;`) — because only exact comparison matters.
Runs in the loop's default executor: urllib blocks, the loop must not.