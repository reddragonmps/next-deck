"""Memory-only log ring with pull-based delivery to open viewers."""
import itertools
from collections import deque
from datetime import datetime

import decky


class LogBuffer:
    """Ring of the last CAPACITY timestamped lines; no log file.

    Every line carries an implicit sequence number; viewers pull with
    get_logs(since) after a logs_updated ping. Pings are batched (one
    call_soon per burst) and only sent while a viewer is open — a big sync
    spawns hundreds of lines. Lifecycle/error lines are also echoed to
    decky.logger so they stay in the host log.
    """

    CAPACITY = 1000

    def __init__(self, loop=None):
        self._lines = deque(maxlen=self.CAPACITY)
        self._end = 0
        self._viewers = False
        self._ping_queued = False
        self._loop = loop

    def log(self, message, pair=None, host=None):
        ts = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        prefix = "[{}] ".format(pair) if pair else ""
        self._lines.append("{} {}{}".format(ts, prefix, message))
        self._end += 1
        if host is not None:
            log_fn = decky.logger.warning if host == "warning" else decky.logger.info
            log_fn(message)
        if self._viewers and not self._ping_queued and self._loop is not None:
            self._ping_queued = True
            self._loop.call_soon(self._ping_logs)

    def _ping_logs(self):
        self._ping_queued = False
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.create_task(decky.emit("nextdeck/logs_updated"))
            except RuntimeError:
                pass

    def get_logs(self, since=0):
        """Lines with sequence >= since, clamped to what the ring holds."""
        since = int(since)
        if since > self._end:
            since = 0
        first = self._end - len(self._lines)
        start = max(since, first)
        return {"end": self._end,
                "lines": list(itertools.islice(self._lines, start - first, None))}

    def set_log_stream(self, enabled):
        self._viewers = bool(enabled)