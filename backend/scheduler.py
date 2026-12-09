"""Periodic sync as one CLOCK_BOOTTIME timerfd.

The event loop's own timers run on CLOCK_MONOTONIC, which stops while the
system is suspended, so a sleeping device stretches or stalls the periodic
cadence. A timerfd armed on CLOCK_BOOTTIME keeps counting through suspend:
expirations missed while asleep accumulate in the kernel, and the first
readable event after resume triggers a single catch-up sync.
"""
import asyncio
import ctypes
import os
import time

from backend.config import INTERVAL_UNITS


class _Timespec(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_nsec", ctypes.c_long)]


class _Itimerspec(ctypes.Structure):
    _fields_ = [("it_value", _Timespec), ("it_interval", _Timespec)]


class _BootTimerfd:
    """timerfd(2) on CLOCK_BOOTTIME via ctypes; libc loaded by soname."""

    def __init__(self):
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        self._create = libc.timerfd_create
        self._create.argtypes = [ctypes.c_int, ctypes.c_int]
        self._create.restype = ctypes.c_int
        self._settime = libc.timerfd_settime
        self._settime.argtypes = [ctypes.c_int, ctypes.c_int,
                                  ctypes.POINTER(_Itimerspec),
                                  ctypes.POINTER(_Itimerspec)]
        self._settime.restype = ctypes.c_int
        self.fd = self._check(
            self._create(time.CLOCK_BOOTTIME, os.O_NONBLOCK | os.O_CLOEXEC))

    @staticmethod
    def _check(ret):
        if ret < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        return ret

    def arm(self, seconds):
        """Arm as a repeating timer: first expiry and period in seconds.
        Zero disarms the timer (both fields zero)."""
        spec = _Itimerspec()
        whole = int(seconds)
        frac = int(round((seconds - whole) * 1e9))
        spec.it_value.tv_sec = whole
        spec.it_value.tv_nsec = frac
        spec.it_interval.tv_sec = whole
        spec.it_interval.tv_nsec = frac
        self._check(self._settime(self.fd, 0, ctypes.byref(spec), None))

    def drain(self):
        while True:
            try:
                os.read(self.fd, 8)
            except BlockingIOError:
                return

    def close(self):
        os.close(self.fd)
        self.fd = -1


class Scheduler:
    """One CLOCK_BOOTTIME timerfd, re-armed on every config save.

    The timer repeats on its own, so the loop does zero work between ticks
    and there is no per-tick re-arm to get wrong. A tick that lands mid-run
    is dropped (no pile-up); the next one covers it.
    """

    def __init__(self, plugin):
        self._plugin = plugin
        self._timerfd = None
        self._loop = None

    async def start(self):
        self._loop = asyncio.get_running_loop()
        timer = _BootTimerfd()
        self._loop.add_reader(timer.fd, self._on_timerfd)
        self._timerfd = timer
        self.restart()

    def _on_timerfd(self):
        self._timerfd.drain()
        self._tick()

    def restart(self):
        """Re-arm with the config's interval; 0 disables periodic sync."""
        value = self._plugin.config["sync_interval_value"]
        unit = self._plugin.config["sync_interval_unit"]
        seconds = self._interval()
        if seconds > 0:
            self._plugin.log_buffer.log(
                "periodic sync: interval set to {} {}".format(value, unit),
                host="info")
        else:
            self._plugin.log_buffer.log("periodic sync: disabled",
                                        host="info")
        self._timerfd.drain()
        self._timerfd.arm(seconds)

    def _interval(self):
        value = self._plugin.config["sync_interval_value"]
        unit = self._plugin.config["sync_interval_unit"]
        return float(value * INTERVAL_UNITS[unit])

    def stop(self):
        if self._timerfd is not None:
            self._loop.remove_reader(self._timerfd.fd)
            self._timerfd.close()
            self._timerfd = None

    def _tick(self):
        plugin = self._plugin
        engine = plugin.engine
        pairs = [p["name"] for p in plugin.config["pairs"] if p["local"]]
        if not engine.running and pairs:
            engine.request(pairs)