#!/usr/bin/env python3
"""Integration tests for the Next Deck backend (dev-only, NOT shipped).

Covers the full behavioral contract: config store + validation, the log ring,
the sync engine against a fake nextcloudcmd (ordering, env-only credentials,
failure handling, echo guard, killpg on unload, big output lines), symlink
handling (per-target runs fed real paths, MKCOL folder creation, flatpak
exposure, watcher coverage of link targets), the link_runs contract
(watcher-driven pair syncs are tree-only; manual, boot and periodic requests
include the links), the etag gate (webdav_etag primitive + the engine's skip
decisions, probe-skip on a quiet root, the both-sides warning), conflict
handling (detection of the client's conflicted copies, keep-local /
keep-cloud resolution, the watcher's conflict-name filter, the upload pin),
the network-availability gate, the game-running gate
(frontend game-session signal: deferral, exit catch-up, toggle-off
resume), sync-completion
notifications, the inotify watch tree (tree build, auto-watch, subtree drop,
debounce, toggle, overflow, unavailability), the scheduler, pair/config RPCs,
clean unload, and the static efficiency greps.

Run:  python3 dev/test_backend.py
"""
import asyncio
import base64
import errno
import functools
import glob
import importlib
import inspect
import json
import os
import re
import shutil
import ssl
import stat as statmod
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import decky  # dev stub; reloaded per test so env is re-resolved
from harness import FAKE, load_main, read_transcript, remote_of, wait_until

PY = sys.executable
DEBOUNCE = 0.25   # SyncEngine.DEBOUNCE_S patched down for fast tests
USER = "deck"
PASSWORD = "***"


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def setup_test(name):
    """Fresh settings dir, reloaded decky stub, fresh main module."""
    settings = os.path.realpath(tempfile.mkdtemp(prefix="nextdeck-{}-".format(name)))
    os.environ["DECKY_PLUGIN_SETTINGS_DIR"] = settings
    importlib.reload(decky)
    mod = load_main()
    mod.SyncEngine.DEBOUNCE_S = DEBOUNCE
    return mod, settings


def teardown(settings):
    shutil.rmtree(settings, ignore_errors=True)
    for k in list(os.environ):
        if k.startswith("NEXTDECK_"):
            del os.environ[k]


def integration(name):
    """Run one test body in a fresh scratch environment.

    setup_test loads main.py against a throwaway settings dir; teardown
    removes it. Sync bodies run as-is, async bodies through asyncio.run.
    The body receives (mod, settings) and keeps its own inner try/finally
    (e.g. plugin._unload) — only the outer skeleton is replaced.
    """
    def decorate(fn):
        @functools.wraps(fn)
        def run():
            mod, settings = setup_test(name)
            try:
                result = fn(mod, settings)
                if inspect.iscoroutine(result):
                    asyncio.run(result)
            finally:
                teardown(settings)
        return run
    return decorate


def write_config(mod, settings, cfg):
    store = mod.ConfigStore(os.path.join(settings, "config.json"))
    return store.save(cfg)


def make_plugin(mod, transcript=None, fake_env=None):
    for k in list(os.environ):
        if k.startswith("NEXTDECK_"):
            del os.environ[k]
    if transcript:
        os.environ["NEXTDECK_FAKE_TRANSCRIPT"] = transcript
    for k, v in (fake_env or {}).items():
        os.environ[k] = str(v)
    mod.engine.resolve = lambda: [PY, FAKE]
    return mod.Plugin()


def make_config(**overrides):
    cfg = {
        "user": USER,
        "password": PASSWORD,
        "url": "https://cloud.example.com",
        "sync_interval_value": 15,
        "sync_interval_unit": "m",
        "watch_changes": True,
        # off by default in tests so a plugin load never syncs on its own;
        # the boot-sync test opts in explicitly
        "sync_on_boot": False,
        # off by default in tests so no unrelated test has a wake timer
        # armed; the wake test opts in explicitly
        "sync_on_wake": False,
        # on like production; setup_test stubs the scan to False, so the
        # game gate never fires unless a test opts in
        "pause_sync_on_game": True,
        "pairs": [],
    }
    cfg.update(overrides)
    return cfg


def pair(name, local, remote):
    return {"name": name, "local": local, "remote_path": remote}


def allow_mkcol(mod):
    """Stub folder-ensure as always succeeding — the sync tests' default."""
    mod.symlinks.webdav_mkcol = lambda url, user, password, dav_path: (True, None)


def fd_count():
    return len(os.listdir("/proc/self/fd"))


def sched_fd(plugin):
    """Persistent fds the scheduler holds (the CLOCK_BOOTTIME timerfd)."""
    return 1 if plugin.scheduler._timerfd is not None else 0


def wake_fd(plugin):
    """Persistent fd the wake detector holds (its CLOCK_BOOTTIME timerfd)."""
    wake = getattr(plugin, "wake", None)
    return 1 if wake is not None and wake._timerfd is not None else 0


def netlink_fd(plugin):
    """Persistent fd the route listener holds (the netlink socket)."""
    rl = getattr(plugin, "route_listener", None)
    return 1 if rl is not None and rl._sock is not None else 0


def watched(w):
    return {p for p, _owners in w._wds.values()}


def rec_for(recs, path):
    """The one transcript record whose --path equals ``path``."""
    matches = [r for r in recs if remote_of(r) == path]
    assert len(matches) == 1, \
        "expected exactly one run for {!r}, got {!r}".format(path, recs)
    return matches[0]


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def log_lines(plugin):
    return plugin.log_buffer.get_logs(0)["lines"]


async def assert_no_stray_tasks():
    await asyncio.sleep(0.05)   # let pending emit tasks run
    stray = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    assert not stray, "stray tasks after unload: {}".format(stray)


# --------------------------------------------------------------------------
# config store
# --------------------------------------------------------------------------

@integration("config")
def test_config_roundtrip(mod, settings):
    store = mod.ConfigStore(os.path.join(settings, "config.json"))
    assert store.load() == mod.ConfigStore.defaults()
    assert mod.ConfigStore.defaults()["follow_symlinks"] is False
    cfg = make_config(pairs=[pair("Docs ünicode", "", "/Docs")])
    clean = store.save(cfg)
    assert statmod.S_IMODE(os.stat(store.path).st_mode) == 0o600
    with open(store.path, encoding="utf-8") as fh:
        assert json.load(fh) == clean
    assert store.load() == clean


@integration("valid")
def test_config_validation(mod, settings):
    store = mod.ConfigStore(os.path.join(settings, "config.json"))
    good = make_config(pairs=[pair("Docs", "", "/Docs")])
    clean = store.save(good)
    bad = [
        ({}, "user"),
        (make_config(user="  "), "user"),
        (make_config(url=""), "url"),
        (make_config(url="ftp://h/x"), "url"),
        (make_config(url="https://cloud.example.com/"), "'/'"),
        (make_config(url="https://cloud.example.com/remote/webdav"), "remote"),
        (make_config(sync_interval_value=1.5), "whole"),
        (make_config(sync_interval_value=True), "whole"),
        (make_config(sync_interval_unit="d"), "unit"),
        (make_config(sync_interval_value=15, sync_interval_unit="s"), "30"),
        (make_config(sync_interval_value=-5), "30"),
        (make_config(watch_changes="yes"), "boolean"),
        (make_config(follow_symlinks="yes"), "boolean"),
        (make_config(sync_on_boot="yes"), "boolean"),
        (make_config(sync_on_wake="yes"), "boolean"),
        (make_config(pause_sync_on_game="yes"), "boolean"),
        (make_config(pairs=[pair("A", "", ""), pair("A", "", "")]), "unique"),
        (make_config(pairs=[pair("", "", "")]), "name"),
        (make_config(pairs=[pair("A", "relative/path", "")]), "absolute"),
        (make_config(pairs=[pair("A", "", "Docs")]), "'/'"),
    ]
    for bad_cfg, fragment in bad:
        try:
            store.save(bad_cfg)
            raise AssertionError("accepted invalid config: {!r}".format(bad_cfg))
        except mod.ConfigError as exc:
            assert str(exc).strip(), "rejection must carry a toast-able message"
            assert fragment.lower() in str(exc).lower(), \
                "message {!r} lacks {!r}".format(str(exc), fragment)
    with open(store.path, encoding="utf-8") as fh:
        assert json.load(fh) == clean, "failed saves must leave the file untouched"
    # the boundaries: 0 disables periodic sync, 30 s is the minimum
    assert store.save(make_config(sync_interval_value=0))["sync_interval_value"] == 0
    assert store.save(make_config(
        sync_interval_value=30, sync_interval_unit="s"))["sync_interval_value"] == 30


@integration("symlink")
def test_symlink_and_corrupt_config(mod, settings):
    store = mod.ConfigStore(os.path.join(settings, "config.json"))
    real = os.path.join(settings, "real")
    os.mkdir(real)
    link = os.path.join(settings, "link")
    os.symlink(real, link)
    clean = store.save(make_config(pairs=[pair("A", link, "/A")]))
    assert clean["pairs"][0]["local"] == os.path.realpath(real), \
        "symlinked local path must be stored canonicalized"
    assert store.load()["pairs"][0]["local"] == os.path.realpath(real)

    with open(store.path, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    assert store.load() == mod.ConfigStore.defaults()
    assert not os.path.exists(store.path)
    assert len(glob.glob(store.path + ".corrupt-*")) == 1, \
        "corrupt config must be quarantined, not deleted"


# --------------------------------------------------------------------------
# log ring
# --------------------------------------------------------------------------

@integration("logs")
async def test_log_buffer(mod, settings):
    loop = asyncio.get_running_loop()
    events = []
    orig_emit = decky.emit

    async def fake_emit(event, *args):
        events.append(event)

    decky.emit = fake_emit
    try:
        buf = mod.LogBuffer(loop=loop)
        for i in range(3):
            buf.log("line-{}".format(i), pair="Docs")
        await asyncio.sleep(0.05)
        assert events == [], "no ping may fire while no viewer is open"
        logs = buf.get_logs(0)
        assert set(logs) == {"end", "lines"} and logs["end"] == 3
        assert re.match(
            r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2} \[Docs\] line-0$",
            logs["lines"][0]), logs["lines"][0]

        buf.set_log_stream(True)
        for i in range(3):
            buf.log("x-{}".format(i))
        await asyncio.sleep(0.05)
        assert events.count("nextdeck/logs_updated") == 1, \
            "one ping per batch, got: {}".format(events)

        n = mod.LogBuffer.CAPACITY
        for i in range(n + 5):
            buf.log("flood-{}".format(i))
        logs = buf.get_logs(0)
        assert logs["end"] == 6 + n + 5
        assert len(logs["lines"]) == n, "ring must cap at CAPACITY"
        assert len(buf.get_logs(logs["end"] - 5)["lines"]) == 5
        assert len(buf.get_logs(logs["end"] + 100)["lines"]) == n, \
            "since beyond the counter returns the whole ring"
        assert not [f for f in os.listdir(settings) if f.startswith("sync.log")], \
            "logs are memory-only: no log file may be written"
    finally:
        decky.emit = orig_emit


# --------------------------------------------------------------------------
# sync engine
# --------------------------------------------------------------------------

@integration("sync")
async def test_sync_engine(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    b = os.path.join(settings, "B"); os.mkdir(b)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs"), pair("Photos", b, "/Photos")]))
    fd_base = fd_count()
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        assert plugin.status["watcher"] == "on"
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        recs = read_transcript(transcript)
        assert [remote_of(r) for r in recs] == ["/Docs", "/Photos"], \
            "batch must run in config order"
        for r in recs:
            assert r["nc_user"] == USER and r["nc_password"] == PASSWORD, \
                "bad credentials record: {!r}".format(r)
            assert all(PASSWORD not in arg for arg in r["argv"]), \
                "password must never appear in argv"
            assert r["nice"] >= mod.nextcloudcmd.NICE, "child must be reniced"
        assert plugin.status["last_sync_at"], "success must stamp last_sync"
        assert any("using nextcloudcmd argv" in l for l in log_lines(plugin))
        assert fd_count() == fd_base + 1 + sched_fd(plugin) + wake_fd(plugin) + netlink_fd(plugin)   # watcher + scheduler + wake + netlink fds
    finally:
        await plugin._unload()
    assert fd_count() == fd_base
    await assert_no_stray_tasks()


@integration("fail")
async def test_sync_failure(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    plugin = make_plugin(mod, transcript, {"NEXTDECK_FAKE_EXIT": "1"})
    await plugin._main()
    try:
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
        assert await wait_until(lambda: plugin.status["state"] == "error")
        assert plugin.status["last_sync_at"] is None, \
            "failure must not stamp last_sync"
        assert any("[Docs]" in l and "simulated failure" in l
                   for l in log_lines(plugin))
    finally:
        await plugin._unload()


@integration("worknet")
async def test_worker_crash_net(mod, settings):
    """An unexpected exception inside the worker must never die silently:
    the cause goes to the log ring, the status flips to error (never
    stuck at syncing), and the loop survives to run the next request."""
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    etags = {"/Docs": '"root-1"'}
    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = lambda base_url, user, password, dav_path: (
        etags.get(dav_path), None)
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        orig_run_pair = plugin.engine._run_pair

        async def crash(*args, **kwargs):
            raise RuntimeError("injected crash")

        plugin.engine._run_pair = crash
        await plugin.sync_now()
        assert await wait_until(lambda: plugin.status["state"] == "error")
        assert any("sync worker crashed" in l and "injected crash" in l
                   for l in log_lines(plugin))
        assert not plugin.engine.running
        # the loop survives: a fresh worker runs the next request normally
        plugin.engine._run_pair = orig_run_pair
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
    finally:
        mod.webdav.webdav_etag = orig
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("boot")
async def test_sync_on_boot(mod, settings):
    a = os.path.join(settings, "A"); os.mkdir(a)
    pairs = [pair("Docs", a, "/Docs")]

    # enabled + complete config: one sync fires on load, no sync_now
    transcript = os.path.join(settings, "t.jsonl")
    write_config(mod, settings, make_config(sync_on_boot=True, pairs=pairs))
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 1)
        assert await wait_until(lambda: plugin.status["last_sync_at"])
        assert any("sync on boot" in l for l in log_lines(plugin))
    finally:
        await plugin._unload()

    # disabled: a plugin load must not sync on its own
    transcript2 = os.path.join(settings, "t2.jsonl")
    write_config(mod, settings, make_config(sync_on_boot=False, pairs=pairs))
    plugin = make_plugin(mod, transcript2)
    await plugin._main()
    try:
        await asyncio.sleep(0.4)
        assert not os.path.exists(transcript2), \
            "sync_on_boot=false must not sync on load"
    finally:
        await plugin._unload()

    # enabled but no complete pair: nothing to sync, nothing logged
    transcript3 = os.path.join(settings, "t3.jsonl")
    write_config(mod, settings, make_config(sync_on_boot=True, pairs=[]))
    plugin = make_plugin(mod, transcript3)
    await plugin._main()
    try:
        await asyncio.sleep(0.4)
        assert not os.path.exists(transcript3), \
            "boot sync with no complete pair must do nothing"
        assert not any("sync on boot" in l for l in log_lines(plugin))
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("echo")
async def test_echo_guard(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    plugin = make_plugin(mod, transcript, {"NEXTDECK_FAKE_WRITE": "1"})
    await plugin._main()
    try:
        await plugin.sync_now()
        # initial run + exactly one trailing re-check for the write it made
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 2, timeout=15)
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript)) == 2, \
            "echo guard must not loop: {} runs".format(
                len(read_transcript(transcript)))
        assert await wait_until(lambda: plugin.status["state"] == "idle")
    finally:
        await plugin._unload()

    # journal-only writes are client state files: ignored entirely
    transcript2 = os.path.join(settings, "t2.jsonl")
    plugin = make_plugin(mod, transcript2, {"NEXTDECK_FAKE_JOURNAL": "1"})
    await plugin._main()
    try:
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript2)) == 1)
        assert os.path.exists(os.path.join(a, ".sync_testhash.db"))
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript2)) == 1, \
            "journal writes must not schedule follow-up syncs"
    finally:
        await plugin._unload()


@integration("bigout")
async def test_big_stdout_line(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    plugin = make_plugin(mod, transcript, {"NEXTDECK_FAKE_STDOUT": "1"})
    await plugin._main()
    try:
        await plugin.sync_now()
        # state is "idle" before the worker starts — wait for the run itself
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 1, timeout=15)
        assert await wait_until(lambda: plugin.status["last_sync_at"], timeout=15)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        assert not any("unreadable output" in l for l in log_lines(plugin))
    finally:
        await plugin._unload()


@integration("killpg")
async def test_killpg_on_unload(mod, settings):
    pids_path = os.path.join(settings, "pids.json")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    plugin = make_plugin(mod, fake_env={
        "NEXTDECK_FAKE_SPAWN": "1",
        "NEXTDECK_FAKE_SLEEP": "30",
        "NEXTDECK_FAKE_PIDS": pids_path,
    })
    await plugin._main()
    try:
        await plugin.sync_now()
        assert await wait_until(lambda: os.path.exists(pids_path))
        with open(pids_path, encoding="utf-8") as fh:
            pids = json.load(fh)
        await asyncio.sleep(0.2)   # let the process group settle
        await plugin._unload()     # must killpg the whole group
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if (not alive(pids["parent"])
                    and not any(alive(c) for c in pids["children"])):
                break
            await asyncio.sleep(0.1)
        assert not alive(pids["parent"]), "parent survived the killpg"
        assert not any(alive(c) for c in pids["children"]), \
            "grandchild survived the killpg (the flatpak route would orphan it)"
    finally:
        await plugin._unload()


# --------------------------------------------------------------------------
# symlink handling
# --------------------------------------------------------------------------

def _make_link_tree(settings, with_target=True):
    """Pair root with a directory link, a file link and a broken link."""
    a = os.path.join(settings, "A"); os.mkdir(a)
    os.mkdir(os.path.join(a, "realdir"))
    with open(os.path.join(a, "realdir", "f.txt"), "w", encoding="utf-8") as fh:
        fh.write("x")
    target = os.path.join(settings, "target")
    if with_target:
        os.mkdir(target)
        with open(os.path.join(target, "data.bin"), "w", encoding="utf-8") as fh:
            fh.write("d")
    os.symlink(target, os.path.join(a, "sub"))
    os.symlink(os.path.join(target, "data.bin"), os.path.join(a, "flink"))
    os.symlink(os.path.join(settings, "nope"), os.path.join(a, "broken"))
    return a, target


@integration("symsync")
async def test_symlink_sync(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))

    mkcol_calls = []

    def fake_mkcol(url, user, password, dav_path):
        mkcol_calls.append(dav_path)
        return True, None
    mod.symlinks.webdav_mkcol = fake_mkcol

    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        await plugin.sync_now()
        # main run + exactly one run for the directory link
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        recs = read_transcript(transcript)
        tree_rec = rec_for(recs, "/Docs")
        link_rec = rec_for(recs, "/Docs/sub")
        assert tree_rec["argv"][-2] == a, \
            "the tree run must sync the whole tree: {!r}".format(tree_rec)
        assert link_rec["argv"][-2] == target, \
            "link run must map to the matching cloud subfolder and sync " \
            "the link's real target: {!r}".format(link_rec)
        # the fake refuses symlink sources, so a transcript record at
        # all proves both runs were fed real paths
        assert not os.path.islink(tree_rec["argv"][-2])
        assert not os.path.islink(link_rec["argv"][-2])
        # the fresh remote subfolder was ensured segment by segment
        assert mkcol_calls == ["Docs", "Docs/sub"], mkcol_calls
        logs = log_lines(plugin)
        assert any("syncing target" in l and "sub" in l for l in logs), logs
        assert any("file symlinks are not synced" in l and "flink" in l
                   for l in logs), logs
        assert any("broken link" in l and "broken" in l for l in logs), logs
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        assert plugin.status["last_sync_at"], "success must stamp last_sync"
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("symsync-mkcolskip")
async def test_mkcol_skipped_when_probe_proves_folder(mod, settings):
    """A successful gate probe proves the cloud folder exists, so the
    link run skips its MKCOL ensure phase entirely."""
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    mkcol_calls = []

    def fake_mkcol(url, user, password, dav_path):
        mkcol_calls.append(dav_path)
        return True, None
    mod.symlinks.webdav_mkcol = fake_mkcol
    etags = {"/Docs": '"root-1"', "/Docs/sub": '"link-1"'}
    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = lambda base_url, user, password, dav_path: (
        etags.get(dav_path), None)

    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        recs = read_transcript(transcript)
        rec_for(recs, "/Docs")
        rec_for(recs, "/Docs/sub")
        assert mkcol_calls == [], \
            "a successful probe proves the folder exists — no MKCOL " \
            "round-trips: {}".format(mkcol_calls)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
    finally:
        mod.webdav.webdav_etag = orig
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("symsync-mkcol404")
async def test_mkcol_runs_when_probe_404s(mod, settings):
    """A 404 probe (the cloud folder does not exist) answers (None,
    None): without an etag there is no proof of existence, so the link
    run must still ensure the cloud folder."""
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    mkcol_calls = []

    def fake_mkcol(url, user, password, dav_path):
        mkcol_calls.append(dav_path)
        return True, None
    mod.symlinks.webdav_mkcol = fake_mkcol
    # the root exists; the link's cloud folder does not (404 shape)
    etags = {"/Docs": '"root-1"'}
    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = lambda base_url, user, password, dav_path: (
        etags.get(dav_path), None)

    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        recs = read_transcript(transcript)
        rec_for(recs, "/Docs")
        rec_for(recs, "/Docs/sub")
        assert mkcol_calls == ["Docs", "Docs/sub"], \
            "a 404 probe must not skip the ensure phase: {}".format(
                mkcol_calls)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
    finally:
        mod.webdav.webdav_etag = orig
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("symsync-overlap")
async def test_tree_and_link_runs_overlap(mod, settings):
    """The tree run no longer gates the link runs: hold the tree open and
    the link run finishes first (transcript records are written at exit;
    sequentially the tree would have to exit first)."""
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    plugin = make_plugin(mod, transcript, fake_env={
        "NEXTDECK_FAKE_SLEEP": "1.0",
        "NEXTDECK_FAKE_SLEEP_PATH": "/Docs",
    })
    await plugin._main()
    try:
        await plugin.sync_now()
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 1, timeout=0.7), \
            "the link run must not wait for the tree run"
        assert remote_of(read_transcript(transcript)[0]) == "/Docs/sub"
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        assert remote_of(read_transcript(transcript)[1]) == "/Docs"
        assert await wait_until(lambda: plugin.status["state"] == "idle")
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("symsync-mkcolfail")
async def test_symlink_mkcol_failure(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a, _target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    mod.symlinks.webdav_mkcol = lambda url, user, password, dav_path: (
        False, "HTTP 409 creating remote folder '{}'".format(dav_path))

    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        await plugin.sync_now()
        # only the main run happens: the link run is skipped
        assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript)) == 1, \
            "a failed MKCOL must not schedule more runs"
        assert await wait_until(lambda: plugin.status["state"] == "error")
        assert any("HTTP 409" in l for l in log_lines(plugin))
    finally:
        await plugin._unload()


@integration("symsync-mkcolcache")
async def test_symlink_mkcol_cache(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a, _target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    mkcol_calls = []

    def fake_mkcol(url, user, password, dav_path):
        mkcol_calls.append(dav_path)
        return True, None
    mod.symlinks.webdav_mkcol = fake_mkcol

    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        # first sync: the fresh cloud folder is ensured segment by segment
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        assert mkcol_calls == ["Docs", "Docs/sub"], mkcol_calls
        # second sync: the folder is cached — no MKCOL round-trips
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 4)
        assert mkcol_calls == ["Docs", "Docs/sub"], \
            "cached remote folders must not be re-ensured: {}".format(mkcol_calls)
        # a failed link run invalidates its cache entry (the folder may
        # have been deleted server-side)
        os.environ["NEXTDECK_FAKE_EXIT_PATH"] = "/Docs/sub"
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 6)
        assert mkcol_calls == ["Docs", "Docs/sub"], mkcol_calls
        # the next sync re-ensures the dropped path
        del os.environ["NEXTDECK_FAKE_EXIT_PATH"]
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 8)
        assert mkcol_calls == ["Docs", "Docs/sub", "Docs", "Docs/sub"], \
            mkcol_calls
    finally:
        await plugin._unload()


@integration("symsync-mkcolseg")
async def test_symlink_mkcol_segments(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    t1 = os.path.join(settings, "t1"); os.mkdir(t1)
    t2 = os.path.join(settings, "t2"); os.mkdir(t2)
    os.symlink(t1, os.path.join(a, "l1"))
    os.symlink(t2, os.path.join(a, "l2"))
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    mkcol_calls = []

    def fake_mkcol(url, user, password, dav_path):
        mkcol_calls.append(dav_path)
        return True, None
    mod.symlinks.webdav_mkcol = fake_mkcol

    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        await plugin.sync_now()
        # main run + one run per link
        assert await wait_until(lambda: len(read_transcript(transcript)) == 3)
        # the shared cloud prefix is ensured once, not once per link, and
        # each link ensures its own segment — concurrent runs may interleave
        # their calls, so the contract is the multiset, not the order
        assert sorted(mkcol_calls) == ["Docs", "Docs/l1", "Docs/l2"], mkcol_calls
        # second sync: everything cached, no MKCOL round-trips
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 6)
        assert sorted(mkcol_calls) == ["Docs", "Docs/l1", "Docs/l2"], mkcol_calls
    finally:
        await plugin._unload()


@integration("symsync-flatpak")
async def test_symlink_flatpak_filesystem(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    # an argv[0] ending in "flatpak" triggers the sandbox route
    fake_flatpak = os.path.join(settings, "flatpak")
    shutil.copy(FAKE, fake_flatpak)
    os.chmod(fake_flatpak, 0o755)
    os.environ["NEXTDECK_FAKE_TRANSCRIPT"] = transcript

    mod.engine.resolve = lambda: [fake_flatpak]
    plugin = mod.Plugin()
    await plugin._main()
    try:
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        recs = read_transcript(transcript)
        main_rec = rec_for(recs, "/Docs")
        link_rec = rec_for(recs, "/Docs/sub")
        main_fs = [x for x in main_rec["argv"] if x.startswith("--filesystem=")]
        link_fs = [x for x in link_rec["argv"] if x.startswith("--filesystem=")]
        assert main_fs == ["--filesystem={}".format(a)], main_rec
        assert link_fs == ["--filesystem={}".format(target)], \
            "the link run must open its own target to the sandbox: {!r}".format(link_rec)
    finally:
        await plugin._unload()


@integration("symltoggle")
async def test_symlink_toggle(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=False))
    allow_mkcol(mod)
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        w = plugin.watcher
        # toggle off: links are left to the client — one run only, and
        # no link runs are logged
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript)) == 1, \
            "the toggle must suppress link runs: {}".format(
                len(read_transcript(transcript)))
        assert not any("syncing target" in l for l in log_lines(plugin))
        # link targets are not watched while the toggle is off
        assert target not in watched(w), watched(w)
        # toggling back on rebuilds the watch tree and resumes link runs
        await plugin.save_config(make_config(
            pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
        assert await wait_until(lambda: target in watched(w), timeout=5), \
            watched(w)
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 3)
        recs = read_transcript(transcript)
        link_rec = rec_for(recs, "/Docs/sub")
        assert link_rec["argv"][-2] == target, link_rec
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("linkscope")
async def test_link_scoped_sync(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        w = plugin.watcher
        assert target in watched(w), watched(w)
        # a write inside the link target syncs ONLY that symlink: no
        # main-tree run, no other links, no pair-wide follow-up
        with open(os.path.join(target, "f.txt"), "w", encoding="utf-8") as fh:
            fh.write("x")
        assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
        rec = read_transcript(transcript)[0]
        assert remote_of(rec) == "/Docs/sub", rec
        assert rec["argv"][-2] == target, rec
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript)) == 1, \
            "a link-target change must not schedule a pair-wide sync: {}" \
            .format(len(read_transcript(transcript)))
        # a write in the pair's real tree syncs the tree only: symlinks
        # run when their own target changed (above) or on a full request
        with open(os.path.join(a, "g.txt"), "w", encoding="utf-8") as fh:
            fh.write("y")
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        rec = read_transcript(transcript)[1]
        assert remote_of(rec) == "/Docs" and rec["argv"][-2] == a, rec
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript)) == 2, \
            "the tree-only run must not loop: {}" \
            .format(len(read_transcript(transcript)))
        # a full request (Sync Now) syncs the tree plus the links
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 4)
        recs = read_transcript(transcript)[2:]
        tree_rec = rec_for(recs, "/Docs")
        link_rec = rec_for(recs, "/Docs/sub")
        assert tree_rec["argv"][-2] == a, tree_rec
        assert link_rec["argv"][-2] == target, link_rec
        assert await wait_until(lambda: plugin.status["state"] == "idle")
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("linkfanout")
async def test_link_batch_fans_out(mod, settings):
    """Several dirty links of one pair in the same watcher batch fan out
    concurrently: the runs overlap (transcript records are written at
    exit; sequentially the second link would land a full sleep later),
    each syncs only its own target, and the runs' own writes route as
    echoes through the group — one re-check each, no loop."""
    a = os.path.join(settings, "A"); os.mkdir(a)
    targets = []
    for name in ("t1", "t2"):
        t = os.path.join(settings, name)
        os.mkdir(t)
        with open(os.path.join(t, "data.bin"), "w", encoding="utf-8") as fh:
            fh.write("d")
        os.symlink(t, os.path.join(a, "l" + name))
        targets.append(t)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)

    # overlap: hold both runs open — both must exit within one sleep
    transcript = os.path.join(settings, "t.jsonl")
    plugin = make_plugin(mod, transcript,
                         fake_env={"NEXTDECK_FAKE_SLEEP": "1.0"})
    await plugin._main()
    try:
        for t in targets:
            with open(os.path.join(t, "f.txt"), "w", encoding="utf-8") as fh:
                fh.write("x")
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 2, timeout=1.9), \
            "dirty links of one pair must fan out concurrently"
        recs = read_transcript(transcript)
        assert {remote_of(r) for r in recs} == {"/Docs/lt1", "/Docs/lt2"}, recs
        assert rec_for(recs, "/Docs/lt1")["argv"][-2] == targets[0], recs
        assert rec_for(recs, "/Docs/lt2")["argv"][-2] == targets[1], recs
        assert not any(remote_of(r) == "/Docs" for r in recs), \
            "a link batch must not drag in the tree"
        assert await wait_until(lambda: plugin.status["state"] == "idle")
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()

    # the runs' own writes route through the group as echoes: exactly one
    # re-check per scope, then quiet
    transcript2 = os.path.join(settings, "t2.jsonl")
    plugin2 = make_plugin(mod, transcript2, {
        "NEXTDECK_FAKE_WRITE": "1", "NEXTDECK_FAKE_SLEEP": "0.2"})
    await plugin2._main()
    try:
        for t in targets:
            with open(os.path.join(t, "f.txt"), "w", encoding="utf-8") as fh:
                fh.write("x")
        assert await wait_until(
            lambda: len(read_transcript(transcript2)) == 4, timeout=15), \
            "expected 2 runs + one echo re-check each"
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript2)) == 4, \
            "the echo guard must hold under fan-out: {}".format(
                len(read_transcript(transcript2)))
        assert await wait_until(lambda: plugin2.status["state"] == "idle")
    finally:
        await plugin2._unload()
    await assert_no_stray_tasks()


@integration("linkmix")
async def test_watcher_mixed_batch(mod, settings):
    """A tree write plus two link-target writes inside one debounce window
    settle as ONE batch: the tree-only pair scope runs first, then the
    two-link group fans out — three runs, each to its own destination, and
    no pair-wide follow-up."""
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    os.mkdir(os.path.join(a, "realdir"))
    targets = []
    for name in ("t1", "t2"):
        t = os.path.join(settings, name)
        os.mkdir(t)
        os.symlink(t, os.path.join(a, "l" + name))
        targets.append(t)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        with open(os.path.join(a, "realdir", "x.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("t")
        for t in targets:
            with open(os.path.join(t, "f.txt"), "w", encoding="utf-8") as fh:
                fh.write("x")
        assert await wait_until(lambda: len(read_transcript(transcript)) == 3)
        recs = read_transcript(transcript)
        assert {remote_of(r) for r in recs} == \
            {"/Docs", "/Docs/lt1", "/Docs/lt2"}, recs
        assert rec_for(recs, "/Docs")["argv"][-2] == a, recs
        assert rec_for(recs, "/Docs/lt1")["argv"][-2] == targets[0], recs
        assert rec_for(recs, "/Docs/lt2")["argv"][-2] == targets[1], recs
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript)) == 3, \
            "the mixed batch must not schedule follow-ups: {}".format(
                len(read_transcript(transcript)))
        assert await wait_until(lambda: plugin.status["state"] == "idle")
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("etag-gate")
async def test_etag_gate(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))

    etags = {"/Docs": '"root-1"'}
    probes = []

    def fake_etag(base_url, user, password, dav_path):
        probes.append(dav_path)
        return etags.get(dav_path), None

    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = fake_etag
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        # first pass: no baselines yet -> full unfiltered run, root recorded;
        # the probes are the pre-run gate probe + the post-run warning ref
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        assert probes == ["/Docs", "/Docs"], probes
        assert plugin.engine._baselines.get("Docs") == '"root-1"'
        assert plugin.engine._warn_refs.get("Docs") == '"root-1"'

        # unchanged on both sides: the watcher covers the tree, so the
        # unchanged root etag skips the scope — and the worker survives
        # the skip (a scope function returning anything but a RunResult
        # kills the worker task and strands the status at "syncing")
        await plugin.sync_now()
        assert await wait_until(lambda: any(
            "nothing changed locally or on the server" in l
            for l in log_lines(plugin)))
        assert len(read_transcript(transcript)) == 1, "must not have run"
        assert await wait_until(lambda: plugin.status["state"] == "idle")

        # server-side change: the root etag moved -> tree runs, new baseline
        etags["/Docs"] = '"root-2"'
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        assert plugin.engine._baselines.get("Docs") == '"root-2"'

        # local change with a quiet server: the watcher's dirty mark forces
        # the tree-only run (watcher-driven scopes are not etag-gated)
        with open(os.path.join(a, "new.txt"), "w", encoding="utf-8") as fh:
            fh.write("x")
        assert await wait_until(lambda: len(read_transcript(transcript)) == 3)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
    finally:
        mod.webdav.webdav_etag = orig
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("etag-links")
async def test_etag_gate_links(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a, _target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)

    etags = {"/Docs": '"root-1"', "/Docs/sub": '"link-1"'}

    def fake_etag(base_url, user, password, dav_path):
        return etags.get(dav_path), None

    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = fake_etag
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        # first pass: no baselines -> tree + the directory link both run
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        assert plugin.engine._baselines.get("Docs") == '"root-1"'
        assert plugin.engine._baselines.get(("link", "Docs", "sub")) == '"link-1"'

        # server change elsewhere under the pair root: the tree runs (root
        # etag moved) while the unchanged link is skipped per-link
        etags["/Docs"] = '"root-2"'
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 3)
        assert await wait_until(lambda: any(
            "unchanged since the last sync" in l for l in log_lines(plugin)))

        # the link's cloud folder moved (NC propagates it upward, so the
        # root moved too): tree + that link both run
        etags["/Docs"] = '"root-3"'
        etags["/Docs/sub"] = '"link-2"'
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 5)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        assert plugin.engine._baselines.get(("link", "Docs", "sub")) == '"link-2"'
    finally:
        mod.webdav.webdav_etag = orig
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("etag-post-run")
async def test_link_baseline_is_post_run_state(mod, settings):
    """The watcher routes a change inside a link target to the link
    scope; its run saves the POST-RUN server state as the baseline —
    not the pre-run etag, which the run's own upload moves past. The
    upload also propagates up to the pair root, so the run refreshes
    the pair's root baseline with one root probe: the next full
    request must skip the whole pair — no link re-run, no tree
    catch-up, no toast."""
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    # hand-scripted server: the link run sleeps so pass 1's tree
    # post-run probe is deterministic; every run's upload moves its
    # folder's etag and — propagated upward — the pair root's
    seqs = {"/Docs": ['"root-1"', '"root-1"', '"root-2"', '"root-2"'],
            "/Docs/sub": ['"link-1"', '"link-2"', '"link-2"',
                          '"link-3"', '"link-3"']}
    counts = dict.fromkeys(seqs, 0)

    def fake_etag(base_url, user, password, dav_path):
        seq = seqs.get(dav_path)
        if seq is None:
            return None, None
        n = counts[dav_path]
        counts[dav_path] += 1
        return seq[min(n, len(seq) - 1)], None

    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = fake_etag
    orig_emit = decky.emit
    toasts = []

    async def fake_emit(event, *args):
        if event == "nextdeck/synced":
            toasts.append(args[0])

    decky.emit = fake_emit
    plugin = make_plugin(mod, transcript, {
        "NEXTDECK_FAKE_SLEEP": "0.5",
        "NEXTDECK_FAKE_SLEEP_PATH": "/Docs/sub"})
    await plugin._main()
    try:
        eng = plugin.engine
        link_scope = ("link", "Docs", "sub")
        # pass 1: full request — tree + link run; the link's baseline
        # is its post-run probe (link-2: the run's upload moved it)
        await plugin.sync_now()
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 2, timeout=15)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        assert eng._baselines.get(link_scope) == '"link-2"'
        # pass 2: a change INSIDE the link target — the watcher routes
        # it to the link scope, which syncs alone; its baseline becomes
        # the post-run state (link-3), not the pre-run etag (link-2)
        with open(os.path.join(target, "f.txt"), "w", encoding="utf-8") as fh:
            fh.write("x")
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 3, timeout=15)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript)) == 3, \
            "the link run must not drag in the tree"
        assert eng._baselines.get(link_scope) == '"link-3"'
        # the run's upload propagated up: the refresh probed the pair
        # root once and recorded the post-upload state as its baseline
        assert eng._baselines.get("Docs") == '"root-2"'
        # pass 3: full request, nothing changed since pass 2 — the
        # pair skips entirely: no link re-run, no tree catch-up,
        # no toast
        toasts.clear()
        await plugin.sync_now()
        def skip_lines():
            return sum("nothing changed locally or on the server" in l
                       for l in log_lines(plugin))
        assert await wait_until(lambda: skip_lines() >= 1), \
            "the unchanged pair must skip with a log line"
        assert [remote_of(r) for r in read_transcript(transcript)] == [
            "/Docs", "/Docs/sub", "/Docs/sub"], \
            "the pair must skip, not chase its own upload with a " \
            "tree catch-up"
        assert toasts == [], "a skipped pair must not notify"
        # pass 4: still nothing changed — silent again
        await plugin.sync_now()
        assert await wait_until(lambda: skip_lines() >= 2)
        assert len(read_transcript(transcript)) == 3
        assert toasts == []
    finally:
        decky.emit = orig_emit
        mod.webdav.webdav_etag = orig
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("etag-fanout")
async def test_fanout_saves_pair_state_after_gather(mod, settings):
    """A fan-out's link uploads propagate their etags up to the pair
    root; the tree's state save waits for the gather so its post-run
    root probe sees them all — one probe, no re-probe after the
    fan-out. The next full request then skips the whole pair."""
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    # the link run sleeps: the tree run exits while the link upload is
    # still in flight, so the tree's post-run probe only sees the
    # propagated root etag when the save waits for the gather
    plugin = make_plugin(mod, transcript, {
        "NEXTDECK_FAKE_SLEEP": "0.5",
        "NEXTDECK_FAKE_SLEEP_PATH": "/Docs/sub"})
    counts = {"/Docs": 0, "/Docs/sub": 0}

    def sub_ran():
        return any(remote_of(r) == "/Docs/sub"
                   for r in read_transcript(transcript))

    def fake_etag(base_url, user, password, dav_path):
        counts[dav_path] += 1
        if dav_path == "/Docs/sub":
            # pre-run probe: link-1; the post-run probe (after the
            # run's upload): link-2
            return ('"link-1"' if counts[dav_path] == 1
                    else '"link-2"'), None
        # the root: the first probe sees root-1; later probes see the
        # propagated root-2 only once the link's upload has landed
        # (its transcript record is written at exit)
        if counts[dav_path] == 1:
            return '"root-1"', None
        return ('"root-2"' if sub_ran() else '"root-1"'), None

    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = fake_etag
    await plugin._main()
    try:
        eng = plugin.engine
        # pass 1: full request — tree + link run concurrently
        await plugin.sync_now()
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 2, timeout=15)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        # the tree's baseline is the POST-FAN-OUT root (the link
        # upload's etag propagated up before the probe), not the
        # mid-fan-out root
        assert eng._baselines.get("Docs") == '"root-2"', \
            eng._baselines.get("Docs")
        assert eng._baselines.get(("link", "Docs", "sub")) == '"link-2"'
        # pass 2: nothing changed — the root probe matches the
        # post-fan-out baseline, the pair skips with one probe
        await plugin.sync_now()
        assert await wait_until(
            lambda: any("nothing changed locally or on the server" in l
                        for l in log_lines(plugin))), \
            "the unchanged pair must skip with a log line"
        assert len(read_transcript(transcript)) == 2
    finally:
        mod.webdav.webdav_etag = orig
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("etag-notreerefresh")
async def test_notree_fanout_refreshes_pair_root(mod, settings):
    """Sync Now racing the watcher debounce: the root is quiet but a
    link is dirty, so the fan-out runs the link alone — no tree run,
    and no tree state save follows that would keep the pair's root
    baseline current. The link's upload propagates up, and its refresh
    records the post-upload root state: the next full request must
    skip the pair, not chase the sync's own echo with a tree
    catch-up."""
    transcript = os.path.join(settings, "t.jsonl")
    a, _target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    # transcript-driven fake server: every link run's upload moves its
    # folder's etag and — propagated upward — the pair root's (the
    # fake client writes the run's record at exit)
    def sub_runs():
        return sum(1 for r in read_transcript(transcript)
                   if remote_of(r) == "/Docs/sub")

    def fake_etag(base_url, user, password, dav_path):
        if dav_path == "/Docs/sub":
            return '"link-{}"'.format(min(sub_runs() + 1, 3)), None
        return '"root-{}"'.format(min(sub_runs() + 1, 3)), None

    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = fake_etag
    orig_emit = decky.emit
    toasts = []

    async def fake_emit(event, *args):
        if event == "nextdeck/synced":
            toasts.append(args[0])

    decky.emit = fake_emit
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        eng = plugin.engine
        link_scope = ("link", "Docs", "sub")
        # pass 1: full request — tree + link run; the tree's state
        # save lands after the gather, so its root probe sees the
        # link upload's propagated etag
        await plugin.sync_now()
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 2, timeout=15)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        assert eng._baselines.get("Docs") == '"root-2"'
        assert eng._baselines.get(link_scope) == '"link-2"'
        assert len(toasts) == 1
        # pass 2: the fan-out with a quiet root and a dirty link —
        # the link runs alone; its refresh records the post-upload
        # root state (nothing else would: no tree save follows)
        eng._dirty.add(link_scope)
        ok, runs, failed = await eng._run_pair("Docs", None, link_runs=True)
        assert ok and runs == 1 and failed == 0
        assert len(read_transcript(transcript)) == 3
        assert eng._baselines.get("Docs") == '"root-3"'
        assert eng._baselines.get(link_scope) == '"link-3"'
        # pass 3: full request, nothing changed — the pair skips: no
        # tree catch-up chasing its own propagated upload
        await plugin.sync_now()

        def skip_lines():
            return sum("nothing changed locally or on the server" in l
                       for l in log_lines(plugin))

        assert await wait_until(lambda: skip_lines() >= 1), \
            "the unchanged pair must skip with a log line"
        assert len(read_transcript(transcript)) == 3, \
            "the pair must skip, not chase its own upload with a " \
            "tree catch-up"
        assert len(toasts) == 1, "a skipped pair must not notify"
    finally:
        decky.emit = orig_emit
        mod.webdav.webdav_etag = orig
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("etag-newlink")
async def test_new_link_gets_baseline_on_first_sync(mod, settings):
    """A new directory symlink's first probe 404s (the cloud folder
    does not exist yet); the run creates it and uploads — the post-run
    probe records a baseline, so the link does not re-run on the next
    full request although its upload moved the root etag upward."""
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    counts = {"/Docs": 0, "/Docs/sub": 0}

    def fake_etag(base_url, user, password, dav_path):
        counts[dav_path] += 1
        if dav_path == "/Docs/sub":
            # first probe: 404 shape — the folder does not exist yet;
            # after the run created it and uploaded, it exists
            return ((None, None) if counts[dav_path] == 1
                    else '"link-1"', None)
        # the root: the new link's upload propagates up from pass 2 on
        return ('"root-1"' if counts[dav_path] <= 2 else '"root-2"'), None

    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = fake_etag
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        eng = plugin.engine
        link_scope = ("link", "Docs", "sub")
        # pass 1: tree + link run; the link's 404 probe forces the
        # MKCOL ensure, and its post-run probe records a baseline
        await plugin.sync_now()
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 2)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        assert eng._baselines.get(link_scope) == '"link-1"'
        # pass 2: the new link's upload moved the root upward -> the
        # tree runs its bounded catch-up, but the link (baselined on
        # its FIRST sync) must not re-run
        await plugin.sync_now()
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 3, timeout=8), \
            "the tree's catch-up must run although the link must not"
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        recs = read_transcript(transcript)
        assert remote_of(recs[2]) == "/Docs", recs
        assert eng._baselines.get(link_scope) == '"link-1"'
    finally:
        mod.webdav.webdav_etag = orig
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("conflicts-unit")
def test_conflicts_module(mod, settings):
    import backend.conflicts as cf
    assert cf.is_conflict_name("save (conflicted copy 2026-12-10 110000).sav")
    assert cf.is_conflict_name("save (conflicted copy deck 2026-12-10 110000).sav")
    assert cf.is_conflict_name("legacy_conflict-20261210.sav")
    assert not cf.is_conflict_name("save.sav")
    assert not cf.is_conflict_name(".sync_abc.db")

    root = os.path.join(settings, "root")
    os.makedirs(os.path.join(root, "emu"))
    conflict_rel = "emu/save (conflicted copy 2026-12-10 110000).sav"
    with open(os.path.join(root, "emu", "save.sav"), "w", encoding="utf-8") as fh:
        fh.write("server")

    assert cf.scan_conflicts(root) == []
    with open(os.path.join(root, conflict_rel), "w", encoding="utf-8") as fh:
        fh.write("local")
    assert cf.scan_conflicts(root) == [conflict_rel]

    assert cf.base_path(conflict_rel) == "emu/save.sav"
    assert cf.base_path("emu/save (conflicted copy deck 2026-12-10 110000).sav") \
        == "emu/save.sav"
    assert cf.base_path("emu/legacy_conflict-20261210.sav") == "emu/legacy.sav"
    assert cf.base_path("emu/save.sav") is None

    old = 1_000_000_000
    os.utime(os.path.join(root, conflict_rel), (old, old))
    ok, err = cf.resolve(root, conflict_rel, "local")
    assert ok and err is None
    assert not os.path.exists(os.path.join(root, conflict_rel))
    with open(os.path.join(root, "emu", "save.sav"), encoding="utf-8") as fh:
        assert fh.read() == "local"
    assert os.path.getmtime(os.path.join(root, "emu", "save.sav")) != old

    with open(os.path.join(root, conflict_rel), "w", encoding="utf-8") as fh:
        fh.write("local2")
    ok, err = cf.resolve(root, conflict_rel, "cloud")
    assert ok and err is None
    assert not os.path.exists(os.path.join(root, conflict_rel))
    with open(os.path.join(root, "emu", "save.sav"), encoding="utf-8") as fh:
        assert fh.read() == "local"

    ok, err = cf.resolve(root, "emu/save.sav", "local")
    assert not ok and "no conflict tag" in err
    ok, err = cf.resolve(root, "emu/save.sav", "sideways")
    assert not ok and "unknown resolution" in err


@integration("conflicts-detect")
async def test_conflict_detection(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    conflict_rel = "save (conflicted copy 2026-12-10 110000).sav"
    with open(os.path.join(a, conflict_rel), "w", encoding="utf-8") as fh:
        fh.write("local")
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    orig_emit = decky.emit
    events = []

    async def fake_emit(event, *args):
        events.append((event, args))

    decky.emit = fake_emit
    try:
        plugin = make_plugin(mod, transcript)
        await plugin._main()
        try:
            await plugin.sync_now()
            assert await wait_until(lambda: plugin.status["conflicts"] == [
                {"pair": "Docs", "rel": None, "path": conflict_rel}])
            assert await wait_until(lambda: any(
                e == "nextdeck/conflicts" and args[0] == {"count": 1}
                for e, args in events))
            assert any("conflicted file(s)" in l for l in log_lines(plugin))
            # a later run re-detects the unresolved file but does not re-notify
            await plugin.sync_now()
            assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
            assert await wait_until(lambda: plugin.status["state"] == "idle")
            assert plugin.status["conflicts"] == [
                {"pair": "Docs", "rel": None, "path": conflict_rel}]
            assert [args[0] for e, args in events
                    if e == "nextdeck/conflicts"] == [{"count": 1}]
            got = await plugin.get_conflicts()
            assert got == {"conflicts": [
                {"pair": "Docs", "rel": None, "path": conflict_rel}]}
        finally:
            await plugin._unload()
    finally:
        decky.emit = orig_emit
    await assert_no_stray_tasks()


@integration("conflicts-resolve")
async def test_conflict_resolution(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    conflict_rel = "save (conflicted copy 2026-12-10 110000).sav"
    with open(os.path.join(a, conflict_rel), "w", encoding="utf-8") as fh:
        fh.write("local")
    with open(os.path.join(a, "save.sav"), "w", encoding="utf-8") as fh:
        fh.write("server")
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        await plugin.sync_now()
        assert await wait_until(lambda: plugin.status["conflicts"])
        assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
        assert await wait_until(lambda: plugin.status["state"] == "idle")

        # keep-local: the copy is renamed back over the original and the
        # scope is re-requested, so the next run uploads the local version
        result = await plugin.resolve_conflicts(
            [{"pair": "Docs", "rel": None, "path": conflict_rel,
              "keep": "local"}])
        assert result["resolved"] == [
            {"pair": "Docs", "rel": None, "path": conflict_rel}]
        assert not result["failed"]
        assert not os.path.exists(os.path.join(a, conflict_rel))
        with open(os.path.join(a, "save.sav"), encoding="utf-8") as fh:
            assert fh.read() == "local"
        assert plugin.status["conflicts"] == []
        assert await wait_until(lambda: len(read_transcript(transcript)) >= 2)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        await asyncio.sleep(DEBOUNCE * 4)
        n = len(read_transcript(transcript))
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript)) == n, \
            "resolution must not loop into runaway re-syncs"

        # keep-cloud: the copy is deleted (the server version already sits
        # at the original name) and no re-run is requested
        with open(os.path.join(a, conflict_rel), "w", encoding="utf-8") as fh:
            fh.write("local2")
        await plugin.sync_now()
        assert await wait_until(lambda: len(plugin.status["conflicts"]) == 1)
        result = await plugin.resolve_conflicts(
            [{"pair": "Docs", "rel": None, "path": conflict_rel,
              "keep": "cloud"}])
        assert result["resolved"] == [
            {"pair": "Docs", "rel": None, "path": conflict_rel}]
        assert not os.path.exists(os.path.join(a, conflict_rel))
        assert plugin.status["conflicts"] == []
        n = len(read_transcript(transcript))
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript)) == n, \
            "keep-cloud must not request a re-run"

        # a copy deleted outside the dialog self-heals: the entry drops
        # and the decision reports resolved — there is nothing left to
        # keep or discard, and the entry could never clear otherwise
        with open(os.path.join(a, conflict_rel), "w", encoding="utf-8") as fh:
            fh.write("local3")
        await plugin.sync_now()
        assert await wait_until(lambda: len(plugin.status["conflicts"]) == 1)
        os.remove(os.path.join(a, conflict_rel))
        result = await plugin.resolve_conflicts(
            [{"pair": "Docs", "rel": None, "path": conflict_rel,
              "keep": "cloud"}])
        assert result["resolved"] == [
            {"pair": "Docs", "rel": None, "path": conflict_rel}]
        assert not result["failed"]
        assert plugin.status["conflicts"] == []
        assert any("no longer exists" in l for l in log_lines(plugin))

        # unknown decisions are ignored; invalid payloads are rejected
        result = await plugin.resolve_conflicts(
            [{"pair": "Docs", "rel": None, "path": "ghost.sav",
              "keep": "local"}])
        assert result == {"resolved": [], "failed": []}
        try:
            await plugin.resolve_conflicts([{"pair": "Docs", "keep": "local"}])
            raise AssertionError("invalid decision must raise")
        except mod.ConfigError:
            pass
        # decisions must stay inside the pair: relative paths, no ".." escape
        for bad in ([{"pair": "Docs", "rel": None, "path": "../escape",
                      "keep": "local"}],
                    [{"pair": "Docs", "rel": "a/../../b", "path": "f",
                      "keep": "local"}],
                    [{"pair": "Docs", "rel": None, "path": "/abs",
                      "keep": "local"}]):
            try:
                await plugin.resolve_conflicts(bad)
                raise AssertionError(
                    "escaping decision must raise: {!r}".format(bad))
            except mod.ConfigError:
                pass
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("conflicts-keeplocal-toast")
async def test_keeplocal_resolution_toasts(mod, settings):
    """The keep-local rename IS the local change: the resolution must
    dirty-mark the scope itself. The watcher's event for the rename can
    land while the scope is active and route to the echo set — hiding
    the change from the gate and the provably-empty check, so the
    upload would run and report the cycle provably empty: silently,
    without the synced toast. Pin the observable outcome: the
    resolution's upload notifies like any other sync."""
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    conflict_rel = "save (conflicted copy 2026-12-10 110000).sav"
    with open(os.path.join(a, conflict_rel), "w", encoding="utf-8") as fh:
        fh.write("local")
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    # stable etag: the quiet path must be AVAILABLE, else every probe
    # failure would run the tree and the toast could never be missing
    orig_etag = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = (
        lambda base_url, user, password, dav_path: ('"e1"', None))
    orig_emit = decky.emit
    toasts = []

    async def fake_emit(event, *args):
        if event == "nextdeck/synced":
            toasts.append(args[0])

    decky.emit = fake_emit
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        eng = plugin.engine
        # prime: a sync already happened (baseline == warn-ref) and the
        # conflict was detected after it — the state keep-local resolves
        eng._baselines["Docs"] = '"e1"'
        eng._warn_refs["Docs"] = '"e1"'
        eng._dirty.discard("Docs")
        eng._conflicts[("Docs", None, conflict_rel)] = a
        result = await plugin.resolve_conflicts(
            [{"pair": "Docs", "rel": None, "path": conflict_rel,
              "keep": "local"}])
        assert result["resolved"] == [
            {"pair": "Docs", "rel": None, "path": conflict_rel}]
        assert not result["failed"]
        with open(os.path.join(a, "save.sav"), encoding="utf-8") as fh:
            assert fh.read() == "local", "the copy must be renamed back"
        assert await wait_until(
            lambda: len(read_transcript(transcript)) >= 1, timeout=15), \
            "the resolution's upload must run"
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        await asyncio.sleep(DEBOUNCE * 4)
        assert toasts == [{"pair": "Docs", "ok": True}], \
            "keep-local's upload must notify like any other sync, got: {}" \
            .format(toasts)
    finally:
        decky.emit = orig_emit
        mod.webdav.webdav_etag = orig_etag
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("conflicts-no-synced-toast")
async def test_conflict_cycle_suppresses_synced_toast(mod, settings):
    """A cycle that creates a conflict notifies ONCE: the conflict
    toast IS the cycle's notification — a "synced" toast on top of
    it would contradict "action needed" (the local version sits in
    the conflicted copy waiting for the user's decision). The
    conflict toast still fires; the synced toast for that pair in
    that cycle does not."""
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    conflict_rel = "save (conflicted copy 2026-12-10 110000).sav"
    with open(os.path.join(a, conflict_rel), "w", encoding="utf-8") as fh:
        fh.write("local")
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    orig_emit = decky.emit
    synced = []
    conflict_toasts = []

    async def fake_emit(event, *args):
        if event == "nextdeck/synced":
            synced.append(args[0])
        elif event == "nextdeck/conflicts":
            conflict_toasts.append(args[0])

    decky.emit = fake_emit
    try:
        plugin = make_plugin(mod, transcript)
        await plugin._main()
        try:
            await plugin.sync_now()
            assert await wait_until(lambda: plugin.status["conflicts"])
            assert await wait_until(lambda: conflict_toasts == [{"count": 1}])
            assert await wait_until(lambda: plugin.status["state"] == "idle")
            await asyncio.sleep(DEBOUNCE * 4)
            assert synced == [], \
                "a conflict cycle must not also toast 'synced'"
        finally:
            await plugin._unload()
    finally:
        decky.emit = orig_emit
    await assert_no_stray_tasks()


@integration("watcher-conflicts")
async def test_watcher_conflict_filter(mod, settings):
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    plugin = make_plugin(mod, None)
    await plugin._main()
    try:
        recorded = []
        plugin.on_fs_change = lambda scopes: recorded.append(set(scopes))
        # a conflicted copy inside a link target routes nothing (the client
        # excludes such names from syncing; the engine owns them)
        with open(os.path.join(
                target, "save (conflicted copy 2026-12-10 110000).sav"),
                "w", encoding="utf-8") as fh:
            fh.write("x")
        with open(os.path.join(a, "marker.txt"), "w", encoding="utf-8") as fh:
            fh.write("x")
        assert await wait_until(lambda: any("Docs" in s for s in recorded))
        await asyncio.sleep(DEBOUNCE)
        assert all(s == {"Docs"} for s in recorded), recorded
        # an ordinary new file in the same target still routes to the link
        recorded.clear()
        with open(os.path.join(target, "fresh.bin"), "w", encoding="utf-8") as fh:
            fh.write("x")
        assert await wait_until(
            lambda: any(("link", "Docs", "sub") in s for s in recorded))
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("both-sides")
async def test_both_sides_warning(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    etags = {"/Docs": '"root-1"'}

    def fake_etag(base_url, user, password, dav_path):
        return etags.get(dav_path), None

    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = fake_etag
    try:
        plugin = make_plugin(mod, transcript)
        await plugin._main()
        try:
            await plugin.sync_now()
            assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
            assert await wait_until(lambda: plugin.status["state"] == "idle")
            assert plugin.engine._baselines.get("Docs") == '"root-1"'
            assert not any("changed on the server and locally" in l
                           for l in log_lines(plugin))

            # server-side change + local change: the watcher settle probes
            # the moved root, warns, and still runs (dirty forces it)
            etags["/Docs"] = '"root-2"'
            with open(os.path.join(a, "new.txt"), "w", encoding="utf-8") as fh:
                fh.write("x")
            assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
            assert await wait_until(lambda: any(
                "changed on the server and locally" in l
                for l in log_lines(plugin)))
        finally:
            await plugin._unload()
    finally:
        mod.webdav.webdav_etag = orig
    await assert_no_stray_tasks()


@integration("both-sides-fp")
async def test_both_sides_no_false_positive(mod, settings):
    # regression: watcher-driven runs left the baseline None (tree) or
    # stale (link), so every following dirty scope was warned about as
    # "changed on the server" — although the only thing that moved the
    # etag was the plugin's own upload. The warning now reads the
    # post-run reference instead.
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    probes = []
    external = [False]

    def fake_etag(base_url, user, password, dav_path):
        probes.append(dav_path)
        n = probes.count(dav_path)
        if external[0]:
            return '"root-3"', None
        if n == 1:
            return '"root-1"', None
        return '"root-2"', None

    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = fake_etag
    try:
        plugin = make_plugin(mod, transcript)
        await plugin._main()
        try:
            # run 1 (watcher-driven, like a game exit): the pre-run probe
            # sees root-1, the run's upload moves the server to root-2,
            # and the post-run probe records that as the reference.
            with open(os.path.join(a, "s1.txt"), "w", encoding="utf-8") as fh:
                fh.write("x")
            assert await wait_until(
                lambda: len(read_transcript(transcript)) == 1)
            await asyncio.sleep(DEBOUNCE * 2)
            assert plugin.engine._warn_refs.get("Docs") == '"root-2"'
            assert not any("changed on the server and locally" in l
                           for l in log_lines(plugin))

            # run 2 with NO external change: the probe still sees root-2
            # (== the reference) — the old code warned here.
            with open(os.path.join(a, "s2.txt"), "w", encoding="utf-8") as fh:
                fh.write("x")
            assert await wait_until(
                lambda: len(read_transcript(transcript)) == 2)
            await asyncio.sleep(DEBOUNCE * 2)
            assert not any("changed on the server and locally" in l
                           for l in log_lines(plugin))

            # a genuine external change (root-3) + a local change warns.
            external[0] = True
            with open(os.path.join(a, "s3.txt"), "w", encoding="utf-8") as fh:
                fh.write("x")
            assert await wait_until(
                lambda: len(read_transcript(transcript)) == 3)
            await asyncio.sleep(DEBOUNCE * 2)
            assert any("changed on the server and locally" in l
                       for l in log_lines(plugin))
        finally:
            await plugin._unload()
    finally:
        mod.webdav.webdav_etag = orig
    await assert_no_stray_tasks()


@integration("probe-skip")
async def test_link_probe_skip(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a, _target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    etags = {"/Docs": '"root-1"', "/Docs/sub": '"link-1"'}
    probes = []

    def fake_etag(base_url, user, password, dav_path):
        probes.append(dav_path)
        return etags.get(dav_path), None

    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = fake_etag
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        # no baselines: root + link both probed, tree + link both run;
        # each run then probes once more for its warning reference
        ok, runs, failed = await plugin.engine._run_pair(
            "Docs", None, link_runs=True)
        assert ok and runs == 2 and failed == 0
        assert probes[:2] == ["/Docs", "/Docs/sub"], probes
        assert sorted(probes[2:]) == ["/Docs", "/Docs/sub"], probes

        # root quiet + link dirty: the root etag proves every link
        # folder unchanged, so the dirty link runs with no per-link
        # probe; its upload propagates up to the root, so the refresh
        # spends one root probe (never a per-link one) to keep the
        # pair's recorded root state current
        probes.clear()
        plugin.engine._dirty.add(("link", "Docs", "sub"))
        ok, runs, failed = await plugin.engine._run_pair(
            "Docs", None, link_runs=True)
        assert ok and runs == 1 and failed == 0
        assert probes == ["/Docs", "/Docs/sub", "/Docs"], probes
        assert ("link", "Docs", "sub") not in plugin.engine._dirty
        assert len(read_transcript(transcript)) == 3
    finally:
        mod.webdav.webdav_etag = orig
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("env-pin")
async def test_conflict_upload_pin(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
        rec = read_transcript(transcript)[0]
        assert rec["upload_conflict_files"] == "0"
        assert rec["nc_user"] == USER
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("net")
async def test_network_gate(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], sync_on_boot=True,
        follow_symlinks=True))
    allow_mkcol(mod)

    # no network: the boot sync is deferred — nothing spawns, the
    # scopes stay pending for the next request
    mod.network.available = lambda: False
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        await asyncio.sleep(0.4)
        assert not os.path.exists(transcript), \
            "a deferred sync must not spawn nextcloudcmd"
        assert plugin.engine.pending, "deferred scopes must stay pending"
        assert plugin.status["state"] == "idle"
        assert any("network unavailable" in l for l in log_lines(plugin))
        # network back: the next request runs the deferred scopes
        mod.network.available = lambda: True
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        recs = read_transcript(transcript)
        rec_for(recs, "/Docs")
        rec_for(recs, "/Docs/sub")
        assert await wait_until(lambda: plugin.status["state"] == "idle")
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("netrecover")
async def test_network_recovery(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], sync_on_boot=True))
    allow_mkcol(mod)

    # the device wakes with no network yet: the boot catch-up defers
    mod.network.available = lambda: False
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        assert await wait_until(
            lambda: any("network unavailable" in l
                        for l in log_lines(plugin)))
        assert plugin.engine.pending and plugin.status["state"] == "idle"
        # a route event while the network is still down fires nothing
        plugin.route_listener._retry()
        await asyncio.sleep(0.2)
        assert not os.path.exists(transcript), \
            "a route event without a default route must not sync"
        # the network is back: the same event fires the deferred scopes
        mod.network.available = lambda: True
        plugin.route_listener._retry()
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 1, timeout=5)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        assert not plugin.engine.pending
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("netrecovoff")
async def test_network_recovery_unavailable(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")]))
    allow_mkcol(mod)

    real_socket = mod.network.socket

    class BrokenNetlink:
        """A socket module failing the way a blocked netlink does in
        production: the constants exist, creation raises."""
        AF_NETLINK = real_socket.AF_NETLINK
        SOCK_RAW = real_socket.SOCK_RAW
        NETLINK_ROUTE = real_socket.NETLINK_ROUTE

        @staticmethod
        def socket(*args, **kwargs):
            raise OSError("netlink blocked")

    mod.network.socket = BrokenNetlink
    fd_base = fd_count()
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        assert any("network-recovery listener unavailable" in l
                   for l in log_lines(plugin))
        assert plugin.route_listener._sock is None
        assert fd_count() == fd_base + 1 + sched_fd(plugin) + wake_fd(plugin)
        # degraded mode: manual sync still works
        await plugin.sync_now()
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 1)
    finally:
        mod.network.socket = real_socket
        await plugin._unload()
    assert fd_count() == fd_base
    await assert_no_stray_tasks()


@integration("game")
async def test_game_gate(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], sync_on_boot=True))
    allow_mkcol(mod)
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        # RPC validation
        try:
            await plugin.set_game_running("yes")
            raise AssertionError("non-boolean game state accepted")
        except mod.ConfigError:
            pass
        # no signal: the boot sync runs
        assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
        assert await wait_until(lambda: plugin.status["state"] == "idle")
        # the frontend signal gates: requests defer, nothing spawns
        await plugin.set_game_running(True)
        await plugin.sync_now()
        await asyncio.sleep(0.3)
        assert len(read_transcript(transcript)) == 1, \
            "the game signal must defer: {}" \
            .format(len(read_transcript(transcript)))
        assert plugin.engine.pending and plugin.status["gaming"] is True
        assert any("game running" in l for l in log_lines(plugin))
        # game exited: the push runs the deferred catch-up at once
        await plugin.set_game_running(False)
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 2, timeout=5)
        assert await wait_until(lambda: plugin.status["gaming"] is False)
        assert any("game exited" in l for l in log_lines(plugin))
        assert plugin.status["last_sync_at"]
    finally:
        await plugin._unload()

    # the toggle off resumes deferred scopes at once (save_config)
    transcript2 = os.path.join(settings, "t2.jsonl")
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    plugin2 = make_plugin(mod, transcript2)
    await plugin2._main()
    try:
        await plugin2.set_game_running(True)
        await plugin2.sync_now()
        await asyncio.sleep(0.3)
        assert not os.path.exists(transcript2), \
            "a deferred sync must not spawn nextcloudcmd"
        assert plugin2.engine.pending
        await plugin2.save_config(make_config(
            pairs=[pair("Docs", a, "/Docs")], pause_sync_on_game=False))
        assert await wait_until(
            lambda: len(read_transcript(transcript2)) == 1, timeout=5)
        assert plugin2.status["gaming"] is False
        assert any("pause-on-game disabled" in l for l in log_lines(plugin2))
    finally:
        await plugin2._unload()
    await assert_no_stray_tasks()


@integration("statusgate")
async def test_gate_exit_status(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], sync_on_boot=True))
    plugin = make_plugin(mod, transcript)
    os.environ["NEXTDECK_FAKE_SLEEP"] = "0.6"
    await plugin._main()
    try:
        assert await wait_until(lambda: plugin.engine.running)
        # a write during the run re-queues the scope as an echo...
        with open(os.path.join(a, "x.txt"), "w", encoding="utf-8") as fh:
            fh.write("x")
        # ...and the network drops before the echo re-check's gate
        mod.network.available = lambda: False
        assert await wait_until(lambda: not plugin.engine.running)
        assert plugin.status["state"] == "idle", \
            "a gate exit must not leave the status stuck on syncing"
        assert plugin.engine.pending, "the deferred scope must stay pending"
        assert any("network unavailable" in l for l in log_lines(plugin))
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("notify")
async def test_sync_notifications(mod, settings):
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    orig_emit = decky.emit
    try:
        # success: ONE notification per pair per cycle — the cycle's
        # scopes aggregate into it
        events = []

        async def fake_emit(event, *args):
            events.append((event, args))

        decky.emit = fake_emit
        transcript = os.path.join(settings, "t.jsonl")
        plugin = make_plugin(mod, transcript)
        await plugin._main()

        def synced():
            return [args[0] for e, args in events
                    if e == "nextdeck/synced"]

        try:
            # a pair scope runs tree + its links as ONE scope: one
            # notification for the whole pair
            await plugin.sync_now()
            assert await wait_until(
                lambda: len(read_transcript(transcript)) == 2)
            assert await wait_until(
                lambda: synced() == [{"pair": "Docs", "ok": True}])
            # a change inside the link target syncs just that link —
            # its own cycle, its own single notification
            with open(os.path.join(target, "f.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("x")
            assert await wait_until(
                lambda: len(read_transcript(transcript)) == 3)
            assert await wait_until(
                lambda: synced() == [{"pair": "Docs", "ok": True},
                                     {"pair": "Docs", "ok": True}])
            # a tree file and a link target changing in the SAME settle
            # batch = one cycle with two scopes = still one notification
            with open(os.path.join(a, "t.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("y")
            with open(os.path.join(target, "g.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("z")
            assert await wait_until(
                lambda: len(read_transcript(transcript)) == 5, timeout=8)
            assert await wait_until(
                lambda: synced() == [{"pair": "Docs", "ok": True}] * 3)
        finally:
            await plugin._unload()

        # a failed sync notifies once too, with ok=False — even when
        # several of the pair's runs failed
        events2 = []

        async def fake_emit2(event, *args):
            events2.append((event, args))

        decky.emit = fake_emit2
        transcript2 = os.path.join(settings, "t2.jsonl")
        plugin2 = make_plugin(mod, transcript2, {"NEXTDECK_FAKE_EXIT": "1"})
        await plugin2._main()
        try:
            await plugin2.sync_now()
            assert await wait_until(lambda: any(
                e == "nextdeck/synced"
                and args[0] == {"pair": "Docs", "ok": False}
                for e, args in events2))
            assert not any(
                e == "nextdeck/synced"
                and args[0] != {"pair": "Docs", "ok": False}
                for e, args in events2)
        finally:
            await plugin2._unload()
    finally:
        decky.emit = orig_emit
    await assert_no_stray_tasks()


@integration("noopsilence")
async def test_noop_silence(mod, settings):
    """A pass after a watcher sync with nothing changed must be silent
    AND run nothing: the baseline is the POST-RUN server state (the
    run's own upload moved the cloud after the pre-run probe), so the
    next probe matching it skips the pair with a single probe — the old
    afterglow no-op pass is gone. A real local change still notifies."""
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    # the fake etag source moves after the first probe of /Docs: run 1's
    # pre-run probe sees root-1, the run's upload moves the server to
    # root-2, and the post-run probe records that as the baseline
    probes = []

    def fake_etag(base_url, user, password, dav_path):
        probes.append(dav_path)
        n = probes.count(dav_path)
        return '"root-1"' if n == 1 else '"root-2"', None

    orig = mod.webdav.webdav_etag
    mod.webdav.webdav_etag = fake_etag
    orig_emit = decky.emit
    events = []

    async def fake_emit(event, *args):
        events.append((event, args))

    decky.emit = fake_emit
    try:
        plugin = make_plugin(mod, transcript)
        await plugin._main()

        def synced():
            return [args[0] for e, args in events
                    if e == "nextdeck/synced"]

        def skip_lines():
            return sum("nothing changed locally or on the server" in l
                       for l in log_lines(plugin))

        try:
            # first full request: no baselines, no reference -> the tree
            # runs and notifies (a real first pass)
            await plugin.sync_now()
            assert await wait_until(
                lambda: len(read_transcript(transcript)) == 1)
            assert await wait_until(
                lambda: synced() == [{"pair": "Docs", "ok": True}])

            # the pass after: the baseline IS the post-run state (root-2,
            # recorded by the run's own post-run probe), the probe still
            # sees root-2 and nothing is dirty -> the pair skips: one
            # probe, no run, no toast (the afterglow pass is retired)
            await plugin.sync_now()
            assert await wait_until(lambda: skip_lines() >= 1), \
                "the unchanged pair must skip with a log line"
            assert len(read_transcript(transcript)) == 1, \
                "an unchanged pair must not re-run: {}" \
                .format(len(read_transcript(transcript)))
            assert synced() == [{"pair": "Docs", "ok": True}]

            # a real local change still notifies (dirty -> real work)
            with open(os.path.join(a, "f.txt"), "w", encoding="utf-8") as fh:
                fh.write("x")
            assert await wait_until(
                lambda: len(read_transcript(transcript)) == 2, timeout=8)
            assert await wait_until(
                lambda: synced() == [{"pair": "Docs", "ok": True}] * 2)

            # the watcher-driven run left the post-run state as the
            # baseline too: the next full request skips again, silently
            await plugin.sync_now()
            assert await wait_until(lambda: skip_lines() >= 2)
            assert len(read_transcript(transcript)) == 2
            assert synced() == [{"pair": "Docs", "ok": True}] * 2
        finally:
            await plugin._unload()
    finally:
        mod.webdav.webdav_etag = orig
        decky.emit = orig_emit
    await assert_no_stray_tasks()


@integration("periolinks")
async def test_periodic_sync_includes_links(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a, target = _make_link_tree(settings)
    write_config(mod, settings, make_config(
        sync_interval_value=60, sync_interval_unit="s",
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    # the configured 60 s interval would outlast the test: re-arm the
    # timerfd directly at 1 s to observe a real tick
    plugin.scheduler._timerfd.arm(1.0)
    try:
        # the periodic tick is a full request: tree + every link
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 2, timeout=8)
        recs = read_transcript(transcript)
        tree_rec = rec_for(recs, "/Docs")
        link_rec = rec_for(recs, "/Docs/sub")
        assert tree_rec["argv"][-2] == a
        assert link_rec["argv"][-2] == target
        assert await wait_until(lambda: plugin.status["state"] == "idle")
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


def test_fake_no_symlink_follow():
    """The fake mirrors the real client: a symlinked source is refused, so
    the harness forces the backend to feed it real paths."""
    with tempfile.TemporaryDirectory() as tmp:
        real = os.path.join(tmp, "real"); os.mkdir(real)
        link = os.path.join(tmp, "link")
        os.symlink(real, link)
        base = ["--non-interactive", "--silent", "--path", "/Docs"]
        proc = subprocess.run(
            [PY, FAKE] + base + [link, "https://cloud.example.com"],
            capture_output=True, text=True)
        assert proc.returncode != 0, "a symlinked source must be refused"
        assert "refusing to follow symlink" in proc.stderr
        # control: a real source runs fine
        proc = subprocess.run(
            [PY, FAKE] + base + [real, "https://cloud.example.com"],
            capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr


class _QuietHandler(BaseHTTPRequestHandler):
    """Base for the fake WebDAV endpoints: request logging silenced."""

    def log_message(self, format, *args):
        pass


class _FakeWebDavHandler(_QuietHandler):
    """MKCOL-only WebDAV endpoint for the _webdav_mkcol tests."""

    created = []
    attempts = []
    last_auth = None

    def do_MKCOL(self):
        _FakeWebDavHandler.attempts.append(self.path)
        if self.path.startswith("/remote.php/dav/files/deck/fail"):
            self.send_response(500)
            self.end_headers()
            return
        if self.path in _FakeWebDavHandler.created:
            self.send_response(405)   # collection already exists
            self.end_headers()
            return
        _FakeWebDavHandler.created.append(self.path)
        _FakeWebDavHandler.last_auth = self.headers.get("Authorization")
        self.send_response(201)
        self.end_headers()


class _FakeEtagHandler(_QuietHandler):
    """PROPFIND-etag WebDAV endpoint for the webdav_etag tests."""

    def do_PROPFIND(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        if "/files/deck/missing" in self.path:
            self.send_response(404)
            self.end_headers()
            return
        if "/files/deck/error" in self.path:
            self.send_response(500)
            self.end_headers()
            return
        if "/files/deck/empty" in self.path:
            prop = b"<d:getetag></d:getetag>"
        elif "/files/deck/notag" in self.path:
            prop = b"<d:content-type>httpd/unix-directory</d:content-type>"
        else:
            prop = b"<d:getetag>&quot;abc123&quot;</d:getetag>"
        body = (b'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">'
                b"<d:response><d:propstat><d:prop>" + prop +
                b"</d:prop></d:propstat></d:response></d:multistatus>")
        self.send_response(207)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _ensure_only_plugin():
    """The minimal plugin SyncEngine.__init__ tolerates (it only stores
    it): the ensure-phase unit test drives _ensure_remote_dirs directly."""
    class _P:
        pass
    return _P()


@integration("webdav")
async def test_webdav_mkcol(mod, settings):
    """The MKCOL layer and the engine's ensure phase: segments are created
    top-down with the auth header, 405 (exists) counts as success, segments
    are URL-quoted, a failing segment stops the walk — and the ensure
    phase reserves segments under a lock, so concurrent runs create a
    shared prefix exactly once while their round trips overlap."""
    _FakeWebDavHandler.created = []
    _FakeWebDavHandler.attempts = []
    _FakeWebDavHandler.last_auth = None
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeWebDavHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = "http://127.0.0.1:{}".format(server.server_address[1])
        cfg = {"url": base, "user": "deck", "password": PASSWORD}
        # the primitive: one segment, quoted, with the auth header
        ok, err = mod.symlinks.mkcol_segment(cfg, "Docs/sub")
        assert ok, err
        assert _FakeWebDavHandler.created == [
            "/remote.php/dav/files/deck/Docs/sub"], _FakeWebDavHandler.created
        assert _FakeWebDavHandler.last_auth == "Basic " + base64.b64encode(
            "{}:{}".format("deck", PASSWORD).encode("utf-8")).decode("ascii")
        # re-running: 405 (exists) counts as success
        ok, err = mod.symlinks.mkcol_segment(cfg, "Docs/sub")
        assert ok, err
        # URL quoting: spaces and unicode in segments are escaped
        mod.symlinks.mkcol_segment(cfg, "Emu Saves/retro arch")
        assert "/remote.php/dav/files/deck/Emu%20Saves/retro%20arch" in \
            _FakeWebDavHandler.created, _FakeWebDavHandler.created

        # the engine's ensure phase: the segments top-down, from a clean
        # cache
        _FakeWebDavHandler.created = []
        _FakeWebDavHandler.attempts = []
        engine = mod.engine.SyncEngine(_ensure_only_plugin())
        ok, err = await engine._ensure_remote_dirs(cfg, "/Docs/sub")
        assert ok, err
        assert _FakeWebDavHandler.created == [
            "/remote.php/dav/files/deck/Docs",
            "/remote.php/dav/files/deck/Docs/sub"], _FakeWebDavHandler.created
        # the ensured set is the session cache: the second path creates
        # only its own segment
        before = len(_FakeWebDavHandler.attempts)
        ok, err = await engine._ensure_remote_dirs(cfg, "/Docs/other")
        assert ok, err
        assert _FakeWebDavHandler.attempts[before:] == [
            "/remote.php/dav/files/deck/Docs/other"], \
            _FakeWebDavHandler.attempts[before:]
        # a failing segment stops the walk; later segments are not attempted
        ok, err = await engine._ensure_remote_dirs(cfg, "/fail/x")
        assert not ok and "HTTP 500" in err, (ok, err)
        assert "/remote.php/dav/files/deck/fail/x" not in \
            _FakeWebDavHandler.attempts, _FakeWebDavHandler.attempts
        # concurrent runs sharing a prefix: the prefix is created exactly
        # once (reservation), the child segments overlap, and each child
        # waits for the parent's creation instead of MKCOLing behind it
        engine2 = mod.engine.SyncEngine(_ensure_only_plugin())
        _FakeWebDavHandler.attempts = []
        await asyncio.gather(
            engine2._ensure_remote_dirs(cfg, "/Docs/x"),
            engine2._ensure_remote_dirs(cfg, "/Docs/y"))
        segs = [p.rsplit("/deck/", 1)[1]
                for p in _FakeWebDavHandler.attempts]
        assert segs.count("Docs") == 1, segs
        assert sorted(segs) == ["Docs", "Docs/x", "Docs/y"], segs
    finally:
        server.shutdown()
        server.server_close()


@integration("etag")
def test_webdav_etag(mod, settings):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeEtagHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = "http://127.0.0.1:{}".format(server.server_address[1])
        # raw text kept (HTML-escaped quotes included): exact comparison is
        # what matters, not parsing
        assert mod.webdav.webdav_etag(base, "deck", PASSWORD, "Docs") == (
            "&quot;abc123&quot;", None)
        # 404 (collection not created yet) -> (None, None): fail safe, run
        assert mod.webdav.webdav_etag(base, "deck", PASSWORD, "missing/x") == (
            None, None)
        etag, err = mod.webdav.webdav_etag(base, "deck", PASSWORD, "error")
        assert etag is None and "HTTP 500" in err, (etag, err)
        etag, err = mod.webdav.webdav_etag(base, "deck", PASSWORD, "empty")
        assert etag is None and "empty etag" in err, (etag, err)
        etag, err = mod.webdav.webdav_etag(base, "deck", PASSWORD, "notag")
        assert etag is None and "no etag" in err, (etag, err)
    finally:
        server.shutdown()
        server.server_close()


@integration("cactx")
def test_ca_context(mod, settings):
    # no candidate exists: fail loudly, never trust the runtime defaults
    mod.webdav.CA_FILE_CANDIDATES = ()
    mod.webdav.CA_DIR_CANDIDATES = ()
    mod.webdav.ca_context_cache = None
    try:
        mod.webdav.ca_context()
    except OSError:
        pass
    else:
        raise AssertionError("a missing CA store must raise, not default")
    # a reachable store resolves once and is cached
    cadir = os.path.join(settings, "cadir")
    os.mkdir(cadir)
    mod.webdav.CA_DIR_CANDIDATES = (cadir,)
    mod.webdav.ca_context_cache = None
    ctx = mod.webdav.ca_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert mod.webdav.ca_context() is ctx, "the context resolves once and is cached"


class _FakeWebDavBrowseHandler(_QuietHandler):
    """PROPFIND-only endpoint for the folder-picker tests."""

    tree = {}
    requests = []
    prefix = "d"   # namespace prefix the responses use ("d", or "" for none)

    def _tag(self, name):
        return "{}:{}".format(_FakeWebDavBrowseHandler.prefix, name) \
            if _FakeWebDavBrowseHandler.prefix else name

    def _response(self, href, is_dir):
        t = self._tag
        if is_dir:
            res = "<{0}><{1} /></{0}>".format(t("resourcetype"), t("collection"))
        else:
            res = "<{0} />".format(t("resourcetype"))
        return ("<{response}><{href}>{value}</{href}><{propstat}><{prop}>"
                "{res}</{prop}><{status}>HTTP/1.1 200 OK</{status}>"
                "</{propstat}></{response}>").format(
            value=href, res=res,
            response=t("response"), href=t("href"), propstat=t("propstat"),
            prop=t("prop"), status=t("status"))

    def do_PROPFIND(self):
        _FakeWebDavBrowseHandler.requests.append({
            "path": self.path,
            "depth": self.headers.get("Depth"),
            "auth": self.headers.get("Authorization"),
        })
        prefix = "/remote.php/dav/files/deck"
        if not self.path.startswith(prefix):
            self.send_response(404)
            self.end_headers()
            return
        rel = unquote(self.path[len(prefix):]).strip("/")
        segs = [s for s in rel.split("/") if s]
        key = "/" + "/".join(segs) if segs else "/"
        children = _FakeWebDavBrowseHandler.tree.get(key)
        if children is None:
            self.send_response(404)
            self.end_headers()
            return
        t = self._tag
        self_href = prefix + "/" + (rel + "/" if rel else "")
        xml = ['<?xml version="1.0"?><{} xmlns:{}="DAV:">'.format(t("multistatus"), t("d"))
               if self.prefix else
               '<?xml version="1.0"?><{} xmlns="DAV:">'.format(t("multistatus")),
               self._response(self_href, True)]
        for name, is_dir in children:
            xml.append(self._response(
                self_href + name + ("/" if is_dir else ""), is_dir))
        xml.append("</{}>".format(t("multistatus")))
        body = "".join(xml).encode("utf-8")
        self.send_response(207)
        self.send_header("Content-Type", "text/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


_BROWSE_TREE = {
    "/": [("Docs", True), ("Photos", True), ("notes.txt", False)],
    "/Docs": [("sub", True), ("a.txt", False)],
    "/Docs/sub": [("deep", True)],
}


@integration("browse")
def test_webdav_browse(mod, settings):
    _FakeWebDavBrowseHandler.tree = _BROWSE_TREE
    _FakeWebDavBrowseHandler.requests = []
    _FakeWebDavBrowseHandler.prefix = "d"
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeWebDavBrowseHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = "http://127.0.0.1:{}".format(server.server_address[1])
        cfg = {"url": base, "user": "deck", "password": PASSWORD}
        # root listing: directories only, sorted, files filtered out
        path, entries = mod.webdav.browse_sync(cfg, "/")
        assert (path, entries) == ("/", ["Docs", "Photos"]), (path, entries)
        # subfolder listing
        path, entries = mod.webdav.browse_sync(cfg, "/Docs")
        assert (path, entries) == ("/Docs", ["sub"]), (path, entries)
        # duplicate slashes normalize to the same listing
        path, entries = mod.webdav.browse_sync(cfg, "/Docs//")
        assert (path, entries) == ("/Docs", ["sub"])
        # depth-1 PROPFIND with Basic auth, never in the URL
        last = _FakeWebDavBrowseHandler.requests[-1]
        assert last["depth"] == "1"
        assert last["auth"] == "Basic " + base64.b64encode(
            "deck:{}".format(PASSWORD).encode("utf-8")).decode("ascii")
        assert PASSWORD not in last["path"]
        assert len(_FakeWebDavBrowseHandler.requests) == 3
        # invalid paths are rejected before any request goes out
        for bad in ("Docs", "/Docs/..", "/.."):
            try:
                mod.webdav.browse_sync(cfg, bad)
                raise AssertionError("accepted invalid path {!r}".format(bad))
            except mod.webdav.WebDavError:
                pass
        assert len(_FakeWebDavBrowseHandler.requests) == 3
        # unknown folder: user-facing 404
        try:
            mod.webdav.browse_sync(cfg, "/Nope")
            raise AssertionError("accepted a missing folder")
        except mod.webdav.WebDavError as exc:
            assert "404" in str(exc), str(exc)
    finally:
        server.shutdown()
        server.server_close()


@integration("browse-noprefix")
def test_webdav_browse_no_prefix(mod, settings):
    """A server emitting the DAV namespace without a prefix must parse too."""
    _FakeWebDavBrowseHandler.tree = _BROWSE_TREE
    _FakeWebDavBrowseHandler.requests = []
    _FakeWebDavBrowseHandler.prefix = ""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeWebDavBrowseHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = "http://127.0.0.1:{}".format(server.server_address[1])
        cfg = {"url": base, "user": "deck", "password": PASSWORD}
        path, entries = mod.webdav.browse_sync(cfg, "/Docs")
        assert (path, entries) == ("/Docs", ["sub"]), (path, entries)
    finally:
        _FakeWebDavBrowseHandler.prefix = "d"
        server.shutdown()
        server.server_close()


def test_backend_imports_without_xml():
    """The ArmadaOS loader's frozen runtime ships without the xml package:
    no backend module may import it (the PROPFIND parser is a string scan)."""
    import sys

    class _NoXml:
        def find_spec(self, name, path=None, target=None):
            if name == "xml" or name.startswith("xml."):
                raise ImportError("No module named {!r}".format(name))
            return None

    def _purge():
        for name in [n for n in sys.modules
                     if n == "backend" or n.startswith("backend.")]:
            del sys.modules[name]

    blocker = _NoXml()
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    sys.meta_path.insert(0, blocker)
    _purge()
    try:
        import backend.config      # noqa: F401
        import backend.engine      # noqa: F401
        import backend.logring     # noqa: F401
        import backend.network     # noqa: F401
        import backend.nextcloudcmd  # noqa: F401
        import backend.scheduler   # noqa: F401
        import backend.symlinks    # noqa: F401
        import backend.watcher     # noqa: F401
        import backend.webdav      # noqa: F401
    finally:
        sys.meta_path.remove(blocker)
        _purge()


@integration("browse-rpc")
async def test_browse_rpc(mod, settings):
    _FakeWebDavBrowseHandler.tree = _BROWSE_TREE
    _FakeWebDavBrowseHandler.requests = []
    _FakeWebDavBrowseHandler.prefix = "d"
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeWebDavBrowseHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:{}".format(server.server_address[1])
    try:
        plugin = make_plugin(mod)
        await plugin._main()
        try:
            # not configured yet: user-facing rejection, no request sent
            try:
                await plugin.browse_remote("/")
                raise AssertionError("browse accepted without server settings")
            except mod.ConfigError as exc:
                assert "server settings" in str(exc), str(exc)
            assert not _FakeWebDavBrowseHandler.requests
            # saved settings: the picker listing comes back
            await plugin.save_config(make_config(url=base))
            result = await plugin.browse_remote("/Docs")
            assert result == {"path": "/Docs", "entries": ["sub"]}, result
            result = await plugin.browse_remote("/")
            assert result["entries"] == ["Docs", "Photos"], result
        finally:
            await plugin._unload()
        await assert_no_stray_tasks()
    finally:
        server.shutdown()
        server.server_close()


def _gen_selfsigned_cert(directory):
    """Self-signed cert/key for localhost + 127.0.0.1 (openssl, dev-only)."""
    cert = os.path.join(directory, "cert.pem")
    key = os.path.join(directory, "key.pem")
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048",
         "-keyout", key, "-out", cert, "-days", "1", "-nodes",
         "-subj", "/CN=localhost",
         "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
        check=True, capture_output=True)
    return cert


@integration("webdav-tls")
def test_webdav_mkcol_https(mod, settings):
    """The MKCOL TLS path: the probed CA store decides trust."""
    if not shutil.which("openssl"):
        print("    (skipped: openssl not available)")
        return
    _FakeWebDavHandler.created = []
    _FakeWebDavHandler.last_auth = None
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeWebDavHandler)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(certfile=_gen_selfsigned_cert(settings),
                        keyfile=os.path.join(settings, "key.pem"))
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "https://127.0.0.1:{}".format(server.server_address[1])
    try:
        # the self-signed cert is trusted when it is a probe candidate
        mod.webdav.CA_FILE_CANDIDATES = (os.path.join(settings, "cert.pem"),)
        mod.webdav.ca_context_cache = None
        ok, err = mod.symlinks.webdav_mkcol(base, "deck", PASSWORD, "Docs")
        assert ok, err
        assert _FakeWebDavHandler.created == ["/remote.php/dav/files/deck/Docs"]
        # without any candidate the run fails loudly — no runtime-default trust
        mod.webdav.CA_FILE_CANDIDATES = ()
        mod.webdav.CA_DIR_CANDIDATES = ()
        mod.webdav.ca_context_cache = None
        ok, err = mod.symlinks.webdav_mkcol(base, "deck", PASSWORD, "Docs2")
        assert not ok and "ca store" in err.lower(), err
    finally:
        server.shutdown()
        server.server_close()


@integration("watchlink")
async def test_watcher_symlinks(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    os.mkdir(os.path.join(a, "sub"))
    target = os.path.join(settings, "target"); os.mkdir(target)
    os.mkdir(os.path.join(target, "inner"))
    os.symlink(target, os.path.join(a, "link"))
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs")], follow_symlinks=True))
    allow_mkcol(mod)
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        w = plugin.watcher
        # the link's target is watched through its real path, subtree included
        assert target in watched(w), watched(w)
        assert os.path.join(target, "inner") in watched(w), watched(w)
        # a link created later is picked up too (the kernel does not
        # set IN_ISDIR for symlinks)
        target2 = os.path.join(settings, "target2"); os.mkdir(target2)
        os.symlink(target2, os.path.join(a, "link2"))
        assert await wait_until(lambda: target2 in watched(w), timeout=5), \
            watched(w)
        # a write inside the target schedules only that link's sync
        before = len(read_transcript(transcript))
        with open(os.path.join(target, "f.txt"), "w", encoding="utf-8") as fh:
            fh.write("z")
        assert await wait_until(
            lambda: len(read_transcript(transcript)) > before)
        # deleting the target dir drops its watches
        shutil.rmtree(target)
        assert await wait_until(
            lambda: target not in watched(w), timeout=5)
        assert a in watched(w) and os.path.join(a, "sub") in watched(w)
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


# --------------------------------------------------------------------------
# watcher
# --------------------------------------------------------------------------

@integration("no-close-write")
async def test_watcher_ignores_contentless_closes(mod, settings):
    """CLOSE_WRITE is not watched at all: a file opened with write intent
    and closed WITHOUT a byte written (what an emulator does at launch)
    produces no event and never dirty-marks — there is no content filter,
    the noise is simply not listened for. A real write still syncs via
    IN_MODIFY."""
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    f = os.path.join(a, "save.bin")
    with open(f, "wb") as fh:
        fh.write(b"v1")
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        # IN_CLOSE_WRITE (0x00000008) is deliberately not watched
        assert not (mod.watcher._WATCH_MASK & 0x00000008), \
            "CLOSE_WRITE must not be watched"
        # contentless close: no event at all -> silent
        fd = os.open(f, os.O_RDWR)
        os.close(fd)
        await asyncio.sleep(DEBOUNCE * 4)
        assert len(read_transcript(transcript)) == 0, \
            "a contentless close must not dirty-mark or sync"
        # a real write still syncs
        with open(f, "wb") as fh:
            fh.write(b"v2")
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 1)
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("watcher")
async def test_watcher(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A")
    sub1 = os.path.join(a, "sub1")
    sub2 = os.path.join(a, "sub2")
    os.makedirs(sub1)
    os.makedirs(sub2)
    b = os.path.join(settings, "B"); os.mkdir(b)
    pairs = [pair("Docs", a, "/Docs"), pair("Photos", b, "/Photos")]
    write_config(mod, settings, make_config(pairs=pairs))
    fd_base = fd_count()
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        w = plugin.watcher
        assert w.ino is not None and w.available
        assert watched(w) == {a, sub1, sub2, b}, watched(w)
        assert plugin.status["watcher"] == "on"
        assert fd_count() == fd_base + 1 + sched_fd(plugin) + wake_fd(plugin) + netlink_fd(plugin)

        # burst -> exactly one debounced sync
        f1 = os.path.join(a, "f1.txt")
        open(f1, "w").write("x")
        open(os.path.join(sub1, "f2.txt"), "w").write("y")
        os.remove(f1)
        assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
        await asyncio.sleep(DEBOUNCE * 3)
        assert len(read_transcript(transcript)) == 1, \
            "burst must coalesce into one run"

        # new subdirectory is auto-watched
        new = os.path.join(a, "new")
        os.mkdir(new)
        assert await wait_until(lambda: new in watched(w), timeout=5)

        # a change inside it syncs again
        before = len(read_transcript(transcript))
        open(os.path.join(new, "f3.txt"), "w").write("z")
        assert await wait_until(
            lambda: len(read_transcript(transcript)) > before)
        await asyncio.sleep(DEBOUNCE * 3)
        assert all(remote_of(r) == "/Docs" for r in read_transcript(transcript))

        # deleting a watched subtree drops its watches
        shutil.rmtree(sub1)
        assert await wait_until(
            lambda: not any(p == sub1 or p.startswith(sub1 + os.sep)
                            for p in watched(w)), timeout=5)
        assert a in watched(w) and sub2 in watched(w)
        assert any("dropped" in l and "watch" in l for l in log_lines(plugin))
        assert fd_count() == fd_base + 1 + sched_fd(plugin) + wake_fd(plugin) + netlink_fd(plugin), "dropping watches must not leak fds"

        # toggle off/on via save_config
        await plugin.save_config(make_config(pairs=pairs, watch_changes=False))
        assert w.ino is None and not w._wds
        assert plugin.status["watcher"] == "off"
        assert fd_count() == fd_base + sched_fd(plugin) + wake_fd(plugin) + netlink_fd(plugin), "disarm must close the inotify fd"
        await plugin.save_config(make_config(pairs=pairs, watch_changes=True))
        assert w.ino is not None and a in watched(w)
        assert plugin.status["watcher"] == "on"
        assert fd_count() == fd_base + 1 + sched_fd(plugin) + wake_fd(plugin) + netlink_fd(plugin), "re-arm must open exactly one new fd"
    finally:
        await plugin._unload()
    assert fd_count() == fd_base
    await assert_no_stray_tasks()


@integration("unavail")
async def test_watcher_unavailable(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))

    def boom():
        raise OSError("proc not mounted")

    mod.watcher.inotify_limits = boom
    fd_base = fd_count()
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        assert not plugin.watcher.available
        assert plugin.watcher.ino is None
        assert plugin.status["watcher"] == "unavailable"
        assert any("watcher disabled" in l for l in log_lines(plugin))
        assert fd_count() == fd_base + sched_fd(plugin) + wake_fd(plugin) + netlink_fd(plugin)
        # degraded mode: manual sync still works
        await plugin.sync_now()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
        assert plugin.status["last_sync_at"]
    finally:
        await plugin._unload()


@integration("overflow")
async def test_overflow_resync(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    b = os.path.join(settings, "B"); os.mkdir(b)
    write_config(mod, settings, make_config(
        pairs=[pair("Docs", a, "/Docs"), pair("Photos", b, "/Photos")]))
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        plugin.watcher._on_overflow()
        assert await wait_until(lambda: len(read_transcript(transcript)) == 2)
        assert sorted(remote_of(r) for r in read_transcript(transcript)) == \
            ["/Docs", "/Photos"]
        assert any("overflow" in l for l in log_lines(plugin))
    finally:
        await plugin._unload()


@integration("transient")
async def test_watcher_transient_error(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A")
    sub1 = os.path.join(a, "sub1")
    os.makedirs(sub1)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))

    real_add_watch = mod.watcher.Inotify.add_watch

    def flaky_add_watch(ino, path, mask):
        if path == sub1:
            raise OSError(errno.ENOENT, "No such file or directory")
        return real_add_watch(ino, path, mask)

    mod.watcher.Inotify.add_watch = flaky_add_watch
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        assert plugin.watcher._limit_hit is False, \
            "a transient add_watch error must not latch the watch limit"
        paths = watched(plugin.watcher)
        assert a in paths and sub1 not in paths
        assert any("cannot watch" in l for l in log_lines(plugin))
        assert not any("limit reached" in l for l in log_lines(plugin))
        # new directories are still watched after a transient error
        sub3 = os.path.join(a, "sub3")
        os.mkdir(sub3)
        assert await wait_until(lambda: sub3 in watched(plugin.watcher))
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


# --------------------------------------------------------------------------
# scheduler
# --------------------------------------------------------------------------

@integration("sched")
async def test_scheduler(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    pairs = [pair("Docs", a, "/Docs")]
    write_config(mod, settings, make_config(
        sync_interval_value=60, sync_interval_unit="s", pairs=pairs))
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        # the configured 60 s interval would outlast the test: re-arm
        # the timerfd directly at 1 s to observe a real tick
        t0 = time.monotonic()
        plugin.scheduler._timerfd.arm(1.0)
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 1, timeout=5)
        elapsed = time.monotonic() - t0
        assert elapsed >= 0.9, \
            "first tick fired at {:.2f}s (interval 1 s)".format(elapsed)

        # ticks landing mid-run are dropped (no pile-up)
        os.environ["NEXTDECK_FAKE_SLEEP"] = "3"
        plugin.engine.request(["Docs"])
        assert plugin.engine.running
        plugin.scheduler._tick()
        plugin.scheduler._tick()
        await asyncio.sleep(0.1)
        assert len(read_transcript(transcript)) == 1, \
            "mid-run ticks must be skipped"

        # restart() picks up the new interval
        await plugin.save_config(make_config(
            sync_interval_value=30, sync_interval_unit="m", pairs=pairs))
        assert any("interval set to 30 m" in l for l in log_lines(plugin))
    finally:
        await plugin._unload()
    assert len(read_transcript(transcript)) == 1, \
        "the killed mid-run must not produce a transcript record"


@integration("schedoff")
async def test_scheduler_disabled(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    pairs = [pair("Docs", a, "/Docs")]
    write_config(mod, settings, make_config(
        sync_interval_value=0, sync_interval_unit="m", pairs=pairs))
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        assert any("periodic sync: disabled" in l for l in log_lines(plugin))
        assert sched_fd(plugin) == 1
        await asyncio.sleep(1.2)
        assert not os.path.exists(transcript), \
            "a disabled interval must never tick"
        # a save with a real interval re-arms the timer
        await plugin.save_config(make_config(
            sync_interval_value=30, sync_interval_unit="m", pairs=pairs))
        assert any("interval set to 30 m" in l for l in log_lines(plugin))
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


@integration("wake")
async def test_sync_on_wake(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    pairs = [pair("Docs", a, "/Docs")]
    write_config(mod, settings, make_config(pairs=pairs, sync_on_wake=True))
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    import backend.scheduler as sched
    real_delta = sched._suspend_delta
    deltas = [100.0]
    sched._suspend_delta = lambda: deltas[0]
    try:
        wake = plugin.wake
        assert any("sync on wake: enabled" in l for l in log_lines(plugin))
        wake._delta = 100.0
        wake._timerfd.arm(0.05)
        # fires with no sleep in between: no sync
        await asyncio.sleep(0.3)
        assert not os.path.exists(transcript), \
            "a fire without suspend must not sync"
        # a fire after a simulated suspend: one full sync of every pair
        deltas[0] = 160.0
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 1)
        assert any("device resumed from suspend" in l
                   for l in log_lines(plugin))
        await asyncio.sleep(DEBOUNCE * 3)
        assert len(read_transcript(transcript)) == 1, \
            "quiet fires must not re-sync"
        # the option off: save_config disarms; a simulated suspend never
        # syncs
        await plugin.save_config(make_config(pairs=pairs, sync_on_wake=False))
        assert any("sync on wake: disabled" in l for l in log_lines(plugin))
        deltas[0] = 300.0
        await asyncio.sleep(0.3)
        assert len(read_transcript(transcript)) == 1, \
            "a disarmed detector must never sync"
        # re-arm: the comparison is level-triggered, so the sleep that
        # happened while disarmed is caught by the first fire
        await plugin.save_config(make_config(pairs=pairs, sync_on_wake=True))
        wake._timerfd.arm(0.05)
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 2)
    finally:
        sched._suspend_delta = real_delta
        await plugin._unload()
    await assert_no_stray_tasks()


# --------------------------------------------------------------------------
# pair / config RPCs
# --------------------------------------------------------------------------

@integration("rpcs")
async def test_pair_rpcs(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    b = os.path.join(settings, "B"); os.mkdir(b)
    write_config(mod, settings, make_config())
    fd_base = fd_count()
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    try:
        # add: empty row, persisted
        row = await plugin.add_pair("Docs")
        assert row == {"name": "Docs", "local": "", "remote_path": ""}
        with open(plugin.config_store.path, encoding="utf-8") as fh:
            assert json.load(fh)["pairs"][-1]["name"] == "Docs"
        try:
            await plugin.add_pair("Docs")
            raise AssertionError("duplicate pair name accepted")
        except mod.ConfigError:
            pass

        # update local -> watcher covers the new root; change swaps it
        await plugin.update_pair(0, {"local": a, "remote_path": "/Docs"})
        assert a in watched(plugin.watcher)
        await plugin.update_pair(0, {"local": b})
        assert b in watched(plugin.watcher) and a not in watched(plugin.watcher)

        # index/type guards
        for bad_idx in (-1, 5, True):
            try:
                await plugin.update_pair(bad_idx, {})
                raise AssertionError("accepted bad idx {!r}".format(bad_idx))
            except mod.ConfigError:
                pass
        try:
            await plugin.update_pair(0, "nope")
            raise AssertionError("accepted non-dict patch")
        except mod.ConfigError:
            pass

        # save_config: empty password keeps the saved one; status emitted
        events = []
        orig_emit = decky.emit

        async def fake_emit(event, *args):
            events.append(event)

        decky.emit = fake_emit
        try:
            # empty password in the payload must keep the saved one
            await plugin.save_config(make_config(
                sync_interval_value=30,
                password="",
                pairs=[pair("Docs", b, "/Docs")]))
            await asyncio.sleep(0.05)   # let the scheduled status emit run
        finally:
            decky.emit = orig_emit
        with open(plugin.config_store.path, encoding="utf-8") as fh:
            on_disk = json.load(fh)
        assert on_disk["password"] == PASSWORD, \
            "empty password must keep the saved one; on-disk: {!r}".format(on_disk)
        assert on_disk["sync_interval_value"] == 30
        assert "nextdeck/status" in events, "save_config must emit status"
        assert any("interval set to 30 m" in l for l in log_lines(plugin))

        # mid-run save: the in-flight run keeps its request-time snapshot
        os.environ["NEXTDECK_FAKE_SLEEP"] = "2"
        await plugin.sync_now()
        assert plugin.engine.running
        await asyncio.sleep(0.3)
        await plugin.save_config(make_config(
            url="https://other.example.com",
            pairs=[pair("Docs", b, "/Docs")]))
        assert await wait_until(
            lambda: len(read_transcript(transcript)) == 1, timeout=10)
        rec = read_transcript(transcript)[0]
        assert rec["argv"][-1] == "https://cloud.example.com", \
            "in-flight run must keep its request-time url"
        assert rec["argv"][-2] == b, \
            "in-flight run must keep its request-time local dir"

        # remove
        await plugin.remove_pair(0)
        assert not plugin.config["pairs"]
        assert not watched(plugin.watcher)
        assert plugin.status["watcher"] == "off"
        try:
            await plugin.remove_pair(0)
            raise AssertionError("out-of-range remove accepted")
        except mod.ConfigError:
            pass
    finally:
        await plugin._unload()
    assert fd_count() == fd_base
    await assert_no_stray_tasks()


@integration("invalidate")
async def test_pair_crud_invalidates_only_touched_pair(mod, settings):
    a = os.path.join(settings, "A"); os.mkdir(a)
    b = os.path.join(settings, "B"); os.mkdir(b)
    write_config(mod, settings, make_config(
        pairs=[pair("A", a, "/A"), pair("B", b, "/B")]))
    plugin = make_plugin(mod)
    await plugin._main()
    try:
        eng = plugin.engine
        eng._baselines.update({"A": '"a1"', "B": '"b1"'})
        eng._warn_refs.update({"A": '"a1"', "B": '"b1"'})
        eng._dirty.update({"B", ("link", "A", "sub"), ("link", "B", "sub")})

        # editing pair B's cloud path leaves pair A's skip state alone
        await plugin.update_pair(1, {"remote_path": "/B2"})
        assert eng._baselines.get("A") == '"a1"'
        assert eng._warn_refs.get("A") == '"a1"'
        assert eng._dirty == {("link", "A", "sub")}
        assert eng._baselines.get("B") is None
        assert eng._warn_refs.get("B") is None

        # the no-arg clear (a server change) still drops everything
        eng.invalidate_sync_state()
        assert eng._baselines == {} and eng._warn_refs == {}
        assert eng._dirty == set()

        # removing pair A leaves pair B alone
        eng._baselines["B"] = '"b1"'
        await plugin.remove_pair(0)
        assert eng._baselines.get("B") == '"b1"'
    finally:
        await plugin._unload()
    await assert_no_stray_tasks()


# --------------------------------------------------------------------------
# lifecycle
# --------------------------------------------------------------------------

@integration("unload")
async def test_clean_unload(mod, settings):
    transcript = os.path.join(settings, "t.jsonl")
    a = os.path.join(settings, "A"); os.mkdir(a)
    write_config(mod, settings, make_config(pairs=[pair("Docs", a, "/Docs")]))
    fd_base = fd_count()
    plugin = make_plugin(mod, transcript)
    await plugin._main()
    await plugin.sync_now()
    assert await wait_until(lambda: len(read_transcript(transcript)) == 1)
    await plugin._unload()
    assert fd_count() == fd_base, "unload must close every fd"
    await asyncio.sleep(0.05)
    await assert_no_stray_tasks()
    assert any("plugin unloaded" in l for l in log_lines(plugin))
    assert not any(f.startswith("sync.log") for f in os.listdir(settings))


def strip_comments(src):
    """Source with comments and docstrings/strings removed (for greps)."""
    import io
    import tokenize
    out = []
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type in (tokenize.COMMENT, tokenize.STRING):
            continue
        out.append(tok.string)
    return " ".join(out)


def test_static_greps():
    sources = [os.path.join(ROOT, "main.py")]
    sources += sorted(glob.glob(os.path.join(ROOT, "backend", "*.py")))
    assert sources, "no backend sources found"
    code = ""
    for path in sources:
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        assert re.search(r"^\s*(import|from)\s+threading", src, re.M) is None, \
            "backend must never import threading ({})".format(path)
        code += strip_comments(src) + "\n"
    assert "time.sleep(" not in code and "asyncio.sleep(" not in code, \
        "no sleep-polling loops allowed"
    assert code.count("create_subprocess_exec") == 1, \
        "exactly one subprocess call site"
    assert "find_library" not in code, \
        "libc must load by soname, never find_library"
    assert "os.system(" not in code and "Popen(" not in code
    frontend = []
    for dirpath, dirnames, filenames in os.walk(os.path.join(ROOT, "src")):
        dirnames[:] = [d for d in dirnames if d != "armada-control"]
        frontend += [os.path.join(dirpath, f) for f in filenames
                     if f.endswith((".ts", ".tsx"))]
    assert frontend, "no frontend sources found"
    for path in frontend:
        with open(path, encoding="utf-8") as fh:
            fe = fh.read()
        assert "setInterval" not in fe and "setTimeout" not in fe, \
            "frontend must be event-driven only ({})".format(path)


# --------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------

TESTS = [
    test_config_roundtrip,
    test_config_validation,
    test_symlink_and_corrupt_config,
    test_log_buffer,
    test_sync_engine,
    test_sync_failure,
    test_sync_on_boot,
    test_echo_guard,
    test_big_stdout_line,
    test_killpg_on_unload,
    test_symlink_sync,
    test_mkcol_skipped_when_probe_proves_folder,
    test_mkcol_runs_when_probe_404s,
    test_tree_and_link_runs_overlap,
    test_symlink_mkcol_failure,
    test_symlink_mkcol_cache,
    test_symlink_mkcol_segments,
    test_symlink_flatpak_filesystem,
    test_symlink_toggle,
    test_link_scoped_sync,
    test_link_batch_fans_out,
    test_watcher_mixed_batch,
    test_network_gate,
    test_network_recovery,
    test_network_recovery_unavailable,
    test_game_gate,
    test_gate_exit_status,
    test_sync_notifications,
    test_noop_silence,
    test_worker_crash_net,
    test_periodic_sync_includes_links,
    test_etag_gate,
    test_etag_gate_links,
    test_link_baseline_is_post_run_state,
    test_fanout_saves_pair_state_after_gather,
    test_notree_fanout_refreshes_pair_root,
    test_new_link_gets_baseline_on_first_sync,
    test_conflicts_module,
    test_conflict_detection,
    test_conflict_resolution,
    test_keeplocal_resolution_toasts,
    test_conflict_cycle_suppresses_synced_toast,
    test_watcher_conflict_filter,
    test_both_sides_warning,
    test_both_sides_no_false_positive,
    test_link_probe_skip,
    test_conflict_upload_pin,
    test_fake_no_symlink_follow,
    test_webdav_mkcol,
    test_webdav_mkcol_https,
    test_webdav_etag,
    test_ca_context,
    test_webdav_browse,
    test_webdav_browse_no_prefix,
    test_backend_imports_without_xml,
    test_browse_rpc,
    test_watcher,
    test_watcher_symlinks,
    test_watcher_ignores_contentless_closes,
    test_watcher_unavailable,
    test_overflow_resync,
    test_watcher_transient_error,
    test_scheduler,
    test_scheduler_disabled,
    test_sync_on_wake,
    test_pair_rpcs,
    test_pair_crud_invalidates_only_touched_pair,
    test_clean_unload,
    test_static_greps,
]


def run_all():
    failed = []
    for test in TESTS:
        print("--- {} ...".format(test.__name__), flush=True)
        try:
            test()
            print("    OK", flush=True)
        except Exception:
            failed.append(test.__name__)
            traceback.print_exc()
    if failed:
        print("FAILED: {}".format(", ".join(failed)), file=sys.stderr)
        raise SystemExit(1)
    print("all {} tests passed".format(len(TESTS)))


if __name__ == "__main__":
    run_all()
