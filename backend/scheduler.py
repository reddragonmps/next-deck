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
        seconds = value * INTERVAL_UNITS[unit]
        if seconds > 0:
            self._plugin.log_buffer.log(
                "periodic sync: interval set to {} {}".format(value, unit),
                host="info")
        else:
            self._plugin.log_buffer.log("periodic sync: disabled",
                                        host="info")
        self._timerfd.drain()
        self._timerfd.arm(seconds)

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


def _suspend_delta():
    """CLOCK_BOOTTIME minus CLOCK_MONOTONIC — the kernel's accumulated
    suspend time. Constant while the system runs; grows by the sleep
    duration on every resume. A module-level function so the test suite
    can substitute it."""
    return (time.clock_gettime(time.CLOCK_BOOTTIME)
            - time.clock_gettime(time.CLOCK_MONOTONIC))


class WakeSync:
    """Sync on device wake: a second CLOCK_BOOTTIME timerfd used purely as
    a resume detector.

    CHECK_S is a fixed cadence, not a sync interval: each fire compares
    _suspend_delta() against the previous fire's value — growth means the
    system slept in between, and with sync_on_wake on, every complete pair
    is requested. The comparison is level-triggered, so a sleep that
    happened while the timer was disarmed (option off) is still caught by
    the first fire after re-arm; a sleep shorter than one period surfaces
    on the next fire, at most CHECK_S after the resume.
    """

    CHECK_S = 10.0
    MIN_SUSPEND_S = 0.05

    def __init__(self, plugin):
        self._plugin = plugin
        self._timerfd = None
        self._loop = None
        self._delta = None

    async def start(self):
        self._loop = asyncio.get_running_loop()
        timer = _BootTimerfd()
        self._loop.add_reader(timer.fd, self._on_timerfd)
        self._timerfd = timer
        self._delta = _suspend_delta()
        self.restart()

    def restart(self):
        """Arm the detector when sync_on_wake is on; disarm it otherwise."""
        if self._plugin.config["sync_on_wake"]:
            self._plugin.log_buffer.log("sync on wake: enabled", host="info")
            seconds = self.CHECK_S
        else:
            self._plugin.log_buffer.log("sync on wake: disabled", host="info")
            seconds = 0
        self._timerfd.drain()
        self._timerfd.arm(seconds)

    def stop(self):
        if self._timerfd is not None:
            self._loop.remove_reader(self._timerfd.fd)
            self._timerfd.close()
            self._timerfd = None

    def _on_timerfd(self):
        self._timerfd.drain()
        delta = _suspend_delta()
        previous = self._delta
        self._delta = delta
        if previous is None or delta <= previous + self.MIN_SUSPEND_S:
            return
        plugin = self._plugin
        pairs = [p["name"] for p in plugin.config["pairs"] if p["local"]]
        if not pairs:
            return
        plugin.log_buffer.log(
            "device resumed from suspend; syncing {} pair(s)".format(
                len(pairs)), host="info")
        plugin.engine.request(pairs)