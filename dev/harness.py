"""Shared dev-test infrastructure (dev-only, NOT shipped).

The fresh main.py loader, the transcript helpers and the wait loop.
Stdlib only; nothing here imports the backend at module level —
load_main() is the gateway to the backend, so each consumer controls when
it loads.
"""
import asyncio
import importlib
import importlib.util
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FAKE = os.path.join(HERE, "fake_nextcloudcmd.py")


def load_main():
    """Fresh main + backend modules: main.py is re-executed per test, and
    cached backend modules would leak monkeypatches between tests."""
    for name in [n for n in sys.modules
                 if n == "backend" or n.startswith("backend.")]:
        del sys.modules[name]
    path = os.path.join(ROOT, "main.py")
    spec = importlib.util.spec_from_file_location("nextdeck_main", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # tests patch the backend modules through main's namespace
    for name in ("engine", "nextcloudcmd", "network", "symlinks", "watcher",
                 "webdav"):
        setattr(module, name, importlib.import_module("backend." + name))
    return module


async def wait_until(fn, timeout=10.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        await asyncio.sleep(interval)
    return fn()


def read_transcript(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def remote_of(rec):
    return rec["argv"][rec["argv"].index("--path") + 1]