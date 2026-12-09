# Network — `backend/network.py`

The availability gate and the route-restored listener.

## Gate — `available()`

True when the kernel routing table carries a default route (`/proc/net/route`,
Destination `00000000`). The sync engine checks it before every batch: with no
network the pending scopes are deferred (logged, kept pending) instead of
spawning nextcloudcmd runs that would fail.

Design notes:

- The gate checks the DEVICE's network path, not the server's health: a
  sync that fails against a reachable-but-down server is a failure (logged,
  notified), not a deferral.
- Fail-open: an unreadable routing table never blocks syncs — the sync
  itself fails loudly if the network is really down. IPv4 only.
- The gate itself uses no sockets, no DNS, no subprocess: a plain file
  read, cheap enough to run before every batch.
- Deferred scopes stay in `engine.pending` with their request-time
  snapshots; a later request for the same scope finds them pending and the
  worker restarts on them.

## Route listener — `RouteListener`

Without it, deferred scopes wait for the next request — up to a full
periodic interval. On resume that is the common case: the CLOCK_BOOTTIME
catch-up fires within milliseconds of wakeup, while Wi-Fi reassociates over
the next seconds, so the catch-up would idle until the next tick.

- One `NETLINK_ROUTE` socket bound to the `RTMGRP_IPV4_ROUTE` multicast
  group, registered with `loop.add_reader`; the loop does zero work between
  notifications — event-driven, no polling.
- Every notification drains the socket, then re-checks the default route:
  the event is only a wakeup, the routing table stays the source of truth.
  With a default route present, `engine.maybe_run()` resumes the deferred
  scopes at once — the game gate included, so a running game still holds
  them back.
- Creation or bind failure degrades to the request-driven retry: one
  warning log, no fd, syncs unaffected.
- `stop()` on unload (reverse construction order) removes the reader and
  closes the socket; the suite's clean-unload fd assertions count it via
  the `netlink_fd(plugin)` helper.