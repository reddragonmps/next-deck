# WebDAV client — `backend/webdav.py`

The plugin's direct line to the Nextcloud server, used for the three things
`nextcloudcmd` does not do: asking about folders, creating folders, and
browsing for the folder picker. Standard library only (urllib).

## The three operations

**Etag probe** (`webdav_etag`) — a depth-0 PROPFIND asking one folder for
its etag, its fingerprint. Nextcloud changes a folder's etag whenever
anything under it changes — and propagates that upward to parent folders —
so an unchanged etag proves "nothing changed under here" without listing a
single file. This is what makes the skip decisions cheap. A folder that
does not exist yet answers 404, reported as "no etag, no error" so callers
can fail safe and run the sync anyway.

**Create folder** (`webdav_mkcol`) — MKCOL creates one cloud folder. "2xx
= created" and "405 = already exists" both count as success: the callers
only care that the folder is there.

**Browse** (`browse_sync`) — a depth-1 PROPFIND listing the direct
subdirectories of a cloud folder, for the folder picker in the UI. The
queried folder itself is skipped; paths are validated (absolute, no `..`).

## No XML parser — on purpose

The ArmadaOS Decky loader's frozen runtime ships without Python's `xml`
package, so PROPFIND responses are read with a small namespace-agnostic
string scan instead. The responses are regular enough for this: find the
`getetag` element (any namespace prefix), or walk `response`/`href`/
`collection` tags for the browse listing. It looks unusual; it is
deliberate and tested.

## TLS

The backend may run from a frozen bundle whose OpenSSL default CA paths are
wrong, so the host's CA store is located explicitly (a short list of known
paths) instead of trusting runtime defaults. A missing store fails loudly
rather than downgrading to unverified TLS.

## Credentials

They ride in the HTTP auth header, built from the saved config, and never
appear in URLs or log lines. The same code path serves the engine's probes
and the UI's picker.