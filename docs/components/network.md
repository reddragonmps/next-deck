# Network gate — `backend/network.py`

Two small pieces that keep syncs from running into a dead network, and make
sure deferred syncs don't wait longer than they must.

## The availability check

A sync only runs when the device has a network path out: the kernel routing
table carries a default route (`0.0.0.0/0`). Without one — Wi-Fi off, out
of range, cable unplugged — the engine defers the pending scopes instead of
spawning `nextcloudcmd` runs that would fail.

Two clarifications:

- The check is **fail-open**: an unreadable routing table must not block
  syncs. If the network is really down, the sync itself fails loudly — that
  is a failure, not a deferral.
- It checks the **device's** network, not the server's health. A server
  that is down while the network is up is a normal sync failure.

## Catching the network's return (`RouteListener`)

Deferred scopes would otherwise wait for the next request — which after a
resume could be a long periodic tick while Wi-Fi reassociates. The route
listener closes that gap: it subscribes to the kernel's routing-table
change notifications (a NETLINK_ROUTE socket on the IPv4 route multicast
group) and wakes the event loop on every change.

Each notification is only a wakeup: the socket is drained and the routing
table is re-checked — it stays the source of truth. Once the default route
is back, the engine's `maybe_run()` picks the pending scopes up (the game
gate included).

This is what makes a resume catch-up run the moment Wi-Fi returns instead
of idling until the next tick. Event-driven, no polling.

If the socket cannot be created (permissions, exotic setup), the listener
degrades to the request-driven retry: one warning log, no file descriptor,
syncs unaffected.