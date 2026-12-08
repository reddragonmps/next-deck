# Network gate — `backend/network.py`

One function: `available()` — True when the kernel routing table carries a
default route (`/proc/net/route`, Destination `00000000`). The sync engine
checks it before every batch: with no network the pending scopes are
deferred (logged, kept pending) instead of spawning nextcloudcmd runs that
would fail; the next request (watcher event, periodic tick, Sync Now)
retries.

Design notes:

- The gate checks the DEVICE's network path, not the server's health: a
  sync that fails against a reachable-but-down server is a failure (logged,
  notified), not a deferral.
- Fail-open: an unreadable routing table never blocks syncs — the sync
  itself fails loudly if the network is really down.
- No sockets, no DNS, no subprocess: a plain file read, cheap enough to run
  before every batch.
- Deferred scopes stay in `engine.pending` with their request-time snapshots;
  a later request for the same scope finds them pending and the worker
  restarts on them (the next periodic tick covers them even with no further
  user action).