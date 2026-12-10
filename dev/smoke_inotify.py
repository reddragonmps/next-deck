#!/usr/bin/env python3
"""Inotify smoke test for the inline ctypes Inotify class (dev-only).

Proves: construction spawns zero subprocesses (libc by soname — no ldconfig),
the fd is non-blocking and drains via an asyncio add_reader callback, events
from another process arrive with the right names/masks, and rm_watch + close
release everything.

Run:  python3 dev/smoke_inotify.py
"""
import asyncio
import ctypes
import fcntl
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))

# The decky stub resolves its env at import time; point the settings dir at a
# scratch area so importing main.py touches nothing real.
_SCRATCH = tempfile.mkdtemp(prefix="nextdeck-smoke-")
os.environ.setdefault("DECKY_PLUGIN_SETTINGS_DIR",
                      os.path.join(_SCRATCH, "settings"))
sys.path.insert(0, _HERE)

from harness import load_main

IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_MODIFY = 0x00000002
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_TO = 0x00000080
IN_ISDIR = 0x40000000


def child_pids():
    """Direct child PIDs of this process (via /proc/*/stat ppid field)."""
    kids = set()
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/{}/stat".format(entry), "rb") as fh:
                data = fh.read()
            ppid = int(data.rsplit(b")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        if ppid == os.getpid():
            kids.add(int(entry))
    return kids


def main():
    # 1. import + construction must spawn ZERO subprocesses.
    before = child_pids()
    load_main()   # the whole backend import chain; must spawn nothing
    from backend.inotify_linux import Inotify
    # libc must load by soname (find_library can spawn ldconfig): spy on
    # the CDLL call.
    real_cdll = ctypes.CDLL
    sonames = []

    def spy_cdll(name, *args, **kwargs):
        sonames.append(name)
        return real_cdll(name, *args, **kwargs)

    ctypes.CDLL = spy_cdll
    try:
        ino = Inotify()
    finally:
        ctypes.CDLL = real_cdll
    after = child_pids()
    assert after == before, "import/construct spawned processes: {}".format(after - before)
    assert sonames == ["libc.so.6"], "libc was not loaded by soname: {}".format(sonames)
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/{}/cmdline".format(entry), "rb") as fh:
                cmd = fh.read()
        except OSError:
            continue
        assert b"ldconfig" not in cmd, "ldconfig running during smoke test"

    # 2. non-blocking fd + asyncio add_reader drain pattern.
    assert ino.fd >= 0
    flags = fcntl.fcntl(ino.fd, fcntl.F_GETFL)
    assert flags & os.O_NONBLOCK, "inotify fd is not non-blocking"

    watch_dir = tempfile.mkdtemp(prefix="nextdeck-smoke-watch-", dir=_SCRATCH)
    events = []
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def on_readable():
        for wd, mask, name in ino.read():   # drains until EAGAIN
            events.append((wd, mask, name))

    wd = ino.add_watch(watch_dir, IN_CREATE | IN_DELETE | IN_MODIFY
                       | IN_CLOSE_WRITE | IN_MOVED_TO | IN_ISDIR)
    loop.add_reader(ino.fd, on_readable)

    # 3. cross-process events (the pattern the real watcher runs on).
    child = (
        "import os\n"
        "d = {!r}\n"
        "p = os.path.join(d, 'cross.txt')\n"
        "open(p, 'w').write('a')\n"
        "open(p, 'a').write('b')\n"
        "os.remove(p)\n"
    ).format(watch_dir)
    subprocess.run([sys.executable, "-c", child], check=True)

    deadline = time.time() + 10.0
    names = set()
    while time.time() < deadline and not {"cross.txt"} <= names:
        loop.run_until_complete(asyncio.sleep(0.05))
        on_readable()
        names = {name for _wd, _mask, name in events if name}
    loop.remove_reader(ino.fd)
    assert {"cross.txt"} <= names, "cross-process events never arrived: {}".format(names)
    masks = [mask for _wd, mask, name in events if name == "cross.txt"]
    assert any(m & IN_CREATE for m in masks), "no IN_CREATE seen"
    assert any(m & IN_MODIFY for m in masks), "no IN_MODIFY seen"
    assert any(m & IN_DELETE for m in masks), "no IN_DELETE seen"

    # 4. overflow constant defined (the watcher's backstop).
    assert Inotify.IN_Q_OVERFLOW == 0x4000

    # 5. clean release.
    ino.rm_watch(wd)
    ino.close()
    assert ino.fd < 0

    # single event loop discipline: no threads ever created.
    assert threading.active_count() == 1, "threads leaked: {}".format(
        threading.active_count())

    loop.close()
    print("smoke inotify OK (inline ctypes, zero subprocesses, "
          "cross-process events verified)")


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(_SCRATCH, ignore_errors=True)