"""Network availability gate and route-restored listener for sync runs.

A sync only runs when the device has a network path out: the kernel routing
table carries a default route. Without one (Wi-Fi off, out of range, cable
unplugged) the engine defers the pending scopes instead of spawning
nextcloudcmd runs that would fail. The gate checks the device's network, not
the server's health — a sync that fails against a reachable-but-down server
is a failure, not a deferral.

Deferred scopes wait for the next request; the RouteListener closes the
gap between "network down" and "the next request": a NETLINK_ROUTE socket
subscribed to RTMGRP_IPV4_ROUTE wakes the event loop on every routing-table
change, and once the default route is back the deferred scopes run at once.
This is what keeps a resume catch-up from idling until the next periodic
tick while Wi-Fi reassociates — event-driven, no polling.
"""
import socket

ROUTE_FILE = "/proc/net/route"
RTMGRP_IPV4_ROUTE = 1 << 2
_RECV_SIZE = 4096


def available():
    """True when the routing table has a default route (0.0.0.0/0).

    Fail-open: an unreadable table must not block syncs — the sync itself
    fails loudly if the network is really down.
    """
    try:
        with open(ROUTE_FILE, "r") as fh:
            next(fh, None)
            for line in fh:
                fields = line.split()
                if len(fields) >= 2 and fields[1] == "00000000":
                    return True
    except OSError:
        return True
    return False


class RouteListener:
    """Retries deferred scopes on network-restored events.

    Subscribes to the kernel's IPv4 route-change multicast group; every
    notification drains the socket and re-checks the default route — the
    event is only a wakeup, the routing table stays the source of truth —
    and with one present, engine.maybe_run() picks the pending scopes up
    (the game gate included). Creation or bind failure degrades to the
    request-driven retry: one warning log, no fd, syncs unaffected.
    """

    def __init__(self, plugin):
        self._plugin = plugin
        self._sock = None

    async def start(self):
        log = self._plugin.log_buffer
        sock = None
        try:
            sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW,
                                 socket.NETLINK_ROUTE)
            sock.bind((0, RTMGRP_IPV4_ROUTE))
            sock.setblocking(False)
        except (OSError, AttributeError) as exc:
            if sock is not None:
                sock.close()
            log.log("network-recovery listener unavailable ({}); deferred "
                    "syncs wait for the next request".format(exc),
                    host="warning")
            return
        self._sock = sock
        self._plugin.loop.add_reader(sock.fileno(), self._on_readable)

    def _on_readable(self):
        while True:
            try:
                self._sock.recv(_RECV_SIZE)
            except OSError:
                break
        self._retry()

    def _retry(self):
        if available():
            self._plugin.engine.maybe_run()

    def stop(self):
        sock = self._sock
        if sock is None:
            return
        self._sock = None
        self._plugin.loop.remove_reader(sock.fileno())
        sock.close()