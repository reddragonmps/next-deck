"""Network availability gate for sync runs.

A sync only runs when the device has a network path out: the kernel routing
table carries a default route. Without one (Wi-Fi off, out of range, cable
unplugged) the engine defers the pending scopes instead of spawning
nextcloudcmd runs that would fail; the next request (watcher event, periodic
tick, Sync Now) retries. The gate checks the device's network, not the
server's health — a sync that fails against a reachable-but-down server is
a failure, not a deferral.
"""

ROUTE_FILE = "/proc/net/route"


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