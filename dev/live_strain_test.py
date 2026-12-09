#!/usr/bin/env python3
"""Live-server strain test: 16 directory symlinks, real client, real server
(dev-only, NOT shipped).

Runs the real SyncEngine with the REAL nextcloudcmd binary (resolved like
production) against a real Nextcloud server, sandboxed in a throwaway
folder under /test — everything created is deleted again at the end.

    python3 dev/live_strain_test.py /path/to/plugin-config.json

The strain: a pair root with 16 directory symlinks (3 files each) plus real
tree content. Phase 1 is a full request on a fresh sandbox — tree run + 16
link runs start at once (the overlap contract), the link folders do not
exist yet, so their probes answer 404 and each link run pays its MKCOL
chain (the 404 contract). Phase 2 is the afterglow re-baseline pass, then
an idle tick must run nothing. Phase 3 writes into 4 link targets and the
watcher must sync exactly those 4 links, pair-wide untouched.

Every phase verifies the server side by listing each link's cloud folder
and hash-comparing one file per link, and reports wall-clock plus per-run
durations so the server's concurrency ceiling is measurable.
"""
import asyncio
import hashlib
import os
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from harness import (LiveServer, check, failures, load_cfg, load_main,
                     start_live_plugin, wait_until)

N_LINKS = 16
FILES_PER_TARGET = 3
FILE_SIZE = 64 * 1024
VERIFY_WORKERS = 16
RUN_LINE = "nextcloudcmd run for"


def target_content(link_idx, file_idx):
    return ("strain-{:02d}-file{}-".format(link_idx, file_idx).encode()
            * (FILE_SIZE // 22 + 1))[:FILE_SIZE]


def build_local_tree(local):
    """Pair root with N_LINKS directory symlinks (FILES_PER_TARGET files
    each, deterministic content) plus real tree content."""
    os.mkdir(local)
    targets = []
    for i in range(N_LINKS):
        target = os.path.abspath(os.path.join(
            os.path.dirname(local), "targets", "target{:02d}".format(i)))
        os.makedirs(target, exist_ok=True)
        for j in range(FILES_PER_TARGET):
            with open(os.path.join(target, "save{:02d}-{}.bin".format(i, j)),
                      "wb") as fh:
                fh.write(target_content(i, j))
        os.symlink(target, os.path.join(local, "link{:02d}".format(i)))
        targets.append(target)
    for d in ("realdir-a", "realdir-b"):
        os.mkdir(os.path.join(local, d))
        for j in range(2):
            with open(os.path.join(local, d, "tree-{}-{}.bin".format(d, j)),
                      "wb") as fh:
                fh.write(("tree-{}-{}-".format(d, j).encode() * 4096))
    return targets


def run_lines(plugin):
    return [l for l in plugin.log_buffer.get_logs(0)["lines"]
            if RUN_LINE in l]


def run_durations(plugin):
    import re
    tooks = []
    for l in run_lines(plugin):
        m = re.search(r"took ([\d.]+)s", l)
        if m:
            tooks.append(float(m.group(1)))
    return tooks


def failure_lines(plugin):
    return [l for l in plugin.log_buffer.get_logs(0)["lines"]
            if "exited with code" in l or "failed to start" in l]


async def main():
    if len(sys.argv) < 2:
        print("usage: python3 dev/live_strain_test.py /path/to/config.json")
        return 2
    cfg = load_cfg(sys.argv[1])
    server = LiveServer(cfg)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    sandbox = "test/nd-strain-" + stamp

    local_base = tempfile.mkdtemp(prefix="nextdeck-strain-local-")
    local = os.path.join(local_base, "pair")
    targets = build_local_tree(local)

    mod = load_main()
    plugin, settings = start_live_plugin(
        mod, cfg, local, "/" + sandbox, "Strain")
    try:
        print("== setup: sandbox {} on {}".format(sandbox, cfg["url"]))
        check("sandbox starts absent (404 shape)",
              server.children(sandbox) is None)
        check("mkcol sandbox root (tree run needs --path to exist)",
              server.mkcol(sandbox))
        check("sandbox exists and is empty", server.children(sandbox) == [])

        await plugin._main()
        check("real binary resolved",
              plugin.engine.binary is not None, plugin.engine.binary)

        # -- phase 1: cold strain, fresh sandbox -------------------------
        print("\n== phase 1: full request, {} symlinks (fresh sandbox) =="
              .format(N_LINKS))
        t0 = time.monotonic()
        await plugin.sync_now()
        ok = await wait_until(
            lambda: len(run_lines(plugin)) >= N_LINKS + 1,
            timeout=180, interval=0.2)
        wall1 = time.monotonic() - t0
        check("phase 1 ran tree + {} links".format(N_LINKS), ok,
              len(run_lines(plugin)))
        check("phase 1: no failed runs", not failure_lines(plugin),
              failure_lines(plugin)[:3])
        check("phase 1 reached idle",
              await wait_until(lambda: plugin.status["state"] == "idle"),
              plugin.status["state"])
        tooks = run_durations(plugin)
        print("     wall {:.1f}s | {} runs | per-run min {:.1f}s "
              "median {:.1f}s max {:.1f}s".format(
                  wall1, len(tooks), min(tooks), sorted(tooks)[len(tooks)//2],
                  max(tooks)))

        def verify_link(i):
            """(check_name, ok, detail) for one link's cloud folder."""
            kids = server.children("{}/link{:02d}".format(sandbox, i))
            if kids is None or len(kids) != FILES_PER_TARGET:
                return ("link{:02d} cloud folder has {} files".format(
                    i, FILES_PER_TARGET), False, kids)
            remote = server.get("{}/link{:02d}/save{:02d}-{}.bin".format(
                sandbox, i, i, 0))
            with open(os.path.join(targets[i],
                                   "save{:02d}-0.bin".format(i)),
                      "rb") as fh:
                local_data = fh.read()
            if hashlib.sha256(remote or b"").hexdigest() != \
                    hashlib.sha256(local_data).hexdigest():
                return ("link{:02d} content matches".format(i), False, None)
            return (None, True, None)

        # the checks are independent DAV round trips (~0.7-1.0s of server
        # processing each): fan them out, the server handles ~8 at once
        with ThreadPoolExecutor(max_workers=VERIFY_WORKERS) as pool:
            results = list(pool.map(verify_link, range(N_LINKS)))
        bad = [r for r in results if not r[1]]
        for name, _ok, detail in bad:
            check(name, False, detail)
        if not bad:
            check("all {} links: file counts + content hashes match".format(
                N_LINKS), True)
        tree_kids = server.children(sandbox)
        check("tree content synced (realdir-a, realdir-b)",
              tree_kids is not None
              and {"realdir-a", "realdir-b"} <= set(tree_kids), tree_kids)

        # -- phase 2: afterglow re-baseline, then idle -------------------
        print("\n== phase 2: afterglow re-baseline + idle tick ==")
        before = len(run_lines(plugin))
        t0 = time.monotonic()
        await plugin.sync_now()
        ok = await wait_until(
            lambda: plugin.status["state"] == "idle"
            and len(run_lines(plugin)) >= before + 1,
            timeout=120, interval=0.2)
        wall2 = time.monotonic() - t0
        check("phase 2 re-baseline pass runs (pass-1 MKCOLs moved etags)",
              ok, len(run_lines(plugin)) - before)
        check("phase 2: no failed runs", not failure_lines(plugin))
        # the re-baseline pass is fully done (idle) — now a tick must skip
        before = len(run_lines(plugin))
        t0 = time.monotonic()
        await plugin.sync_now()
        ok = await wait_until(
            lambda: any("nothing changed locally or on the server" in l
                        for l in plugin.log_buffer.get_logs(0)["lines"]),
            timeout=30, interval=0.2)
        await asyncio.sleep(0.5)
        wall3 = time.monotonic() - t0
        check("idle tick logged the skip", ok)
        check("idle tick runs nothing",
              len(run_lines(plugin)) == before,
              len(run_lines(plugin)) - before)
        print("     re-baseline wall {:.1f}s | idle tick wall {:.1f}s "
              "(no spawns)".format(wall2, wall3))

        # -- phase 3: watcher strain on 4 links --------------------------
        print("\n== phase 3: watcher routes 4 link-target writes ==")
        dirty = (0, 5, 10, 15)
        before = len(run_lines(plugin))
        t0 = time.monotonic()
        for i in dirty:
            with open(os.path.join(targets[i], "strain-extra.bin"), "wb") as fh:
                fh.write(b"strain-extra\n")
        ok = await wait_until(
            lambda: len(run_lines(plugin)) == before + len(dirty),
            timeout=60.0, interval=0.2)
        wall4 = time.monotonic() - t0
        check("exactly the {} dirty links synced".format(len(dirty)), ok,
              len(run_lines(plugin)) - before)
        check("phase 3: no failed runs", not failure_lines(plugin))
        with ThreadPoolExecutor(max_workers=len(dirty)) as pool:
            extras = list(pool.map(
                lambda i: server.get(
                    "{}/link{:02d}/strain-extra.bin".format(sandbox, i)),
                dirty))
        extra_ok = all(e == b"strain-extra\n" for e in extras)
        check("the {} new files reached the cloud".format(len(dirty)),
              extra_ok)
        print("     watcher strain wall {:.1f}s".format(wall4))
    finally:
        try:
            await plugin._unload()
        except Exception:
            pass
        shutil.rmtree(settings, ignore_errors=True)
        shutil.rmtree(local_base, ignore_errors=True)
        print("\n== cleanup ==")
        print("deleted remote sandbox:", server.delete_tree(sandbox))

    print()
    if failures():
        print("{} check(s) FAILED: {}".format(len(failures()), failures()))
        return 1
    print("all strain checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))