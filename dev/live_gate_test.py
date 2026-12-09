#!/usr/bin/env python3
"""Live-server validation of the etag gate (dev-only, NOT shipped).

Runs the real backend primitives and the real SyncEngine against a real
Nextcloud server, sandboxed in throwaway folders under /test. Everything
created is deleted again at the end.

    python3 dev/live_gate_test.py /path/to/plugin-config.json

Phase 1 checks the webdav_etag primitive and the folder-etag propagation
contract the gate relies on (a change anywhere under a folder changes
that folder's etag — verified at two levels of depth, and on delete).

Phase 2 drives the engine against the server with the fake nextcloudcmd:
the first pass runs everything (no baselines yet), the next pass
re-baselines (the cloud folders were just created), an idle tick runs
nothing, a server-side change runs exactly the changed link plus the
tree, and a local change syncs through the watcher — after which an idle
tick runs nothing again.
"""
import asyncio
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from harness import (FAKE, LiveServer, check, failures, load_cfg, load_main,
                     read_transcript, remote_of, source_of, start_live_plugin,
                     wait_until)

PY = sys.executable
TRANSCRIPT_NAME = "t.jsonl"


def phase1(server, sandbox):
    print("\n== phase 1: webdav_etag primitive + etag propagation ==")
    etag_probe, err = server.etag(sandbox)
    check("sandbox starts absent (404)", etag_probe is None and err is None,
          (etag_probe, err))
    check("mkcol sandbox", server.mkcol(sandbox))

    root0, err = server.etag(sandbox)
    check("root etag readable", root0 not in (None, "") and err is None,
          (root0, err))

    check("mkcol alpha", server.mkcol(sandbox + "/alpha"))
    check("mkcol beta", server.mkcol(sandbox + "/beta"))
    beta0, err = server.etag(sandbox + "/beta")
    check("beta etag readable", beta0 not in (None, "") and err is None)

    check("put alpha/file1", server.put(sandbox + "/alpha/file1.txt"))
    check("put alpha/deep/deeper (auto-mkcol)",
          server.put(sandbox + "/alpha/deep/deeper.txt"))

    root1, _ = server.etag(sandbox)
    alpha1, _ = server.etag(sandbox + "/alpha")
    beta1, _ = server.etag(sandbox + "/beta")
    check("root etag changed by a nested write", root1 != root0,
          (root0, root1))
    check("alpha etag changed", alpha1 != beta0 and alpha1 not in (None, ""))
    check("beta etag unchanged (per-link gating is possible)", beta1 == beta0,
          (beta0, beta1))

    missing_etag, missing_err = server.etag(sandbox + "/does-not-exist-xyz")
    check("missing folder -> (None, None)", missing_etag is None
          and missing_err is None, (missing_etag, missing_err))

    alpha2, _ = server.etag(sandbox + "/alpha")
    check("etag stable when nothing changes", alpha2 == alpha1,
          (alpha1, alpha2))

    check("delete deep file", server.delete(sandbox + "/alpha/deep/deeper.txt"))
    check("delete deep collection", server.delete(sandbox + "/alpha/deep"))
    check("delete alpha file", server.delete(sandbox + "/alpha/file1.txt"))
    root2, _ = server.etag(sandbox)
    check("root etag changed by deletes", root2 != root1, (root1, root2))
    check("cleanup alpha collection", server.delete(sandbox + "/alpha"))
    check("cleanup beta collection", server.delete(sandbox + "/beta"))


async def phase2(server, sandbox, cfg, mod, local):
    print("\n== phase 2: SyncEngine gate against the live server ==")
    remote = "/" + sandbox
    plugin, settings = start_live_plugin(
        mod, cfg, local, remote, "Live",
        fake_binary=[PY, FAKE], transcript_name=TRANSCRIPT_NAME)
    transcript = os.path.join(settings, TRANSCRIPT_NAME)
    await plugin._main()
    try:
        # tick 1: no baselines and the cloud folders do not exist yet —
        # everything runs once and becomes the baseline source
        await plugin.sync_now()
        ok = await wait_until(
            lambda: len(read_transcript(transcript)) == 3, timeout=30)
        recs = read_transcript(transcript)
        check("tick 1 runs tree + both links", ok,
              sorted(remote_of(r) for r in recs))
        check("tick 1 cloud paths", sorted(remote_of(r) for r in recs) ==
              sorted([remote, remote + "/alpha", remote + "/beta"]),
              [remote_of(r) for r in recs])

        # tick 2: the tick-1 MKCOLs changed the cloud etags after the tick-1
        # probes, so the afterglow pass re-baselines (tree + links again)
        await plugin.sync_now()
        ok = await wait_until(
            lambda: len(read_transcript(transcript)) == 6, timeout=30)
        check("tick 2 re-baselines (afterglow pass)", ok,
              len(read_transcript(transcript)))

        # tick 3: idle — nothing changed on either side, nothing runs
        before = len(read_transcript(transcript))
        await plugin.sync_now()
        await asyncio.sleep(1.5)
        after = len(read_transcript(transcript))
        check("idle tick runs nothing", after == before, (before, after))
        check("idle tick logged the skip",
              any("nothing changed locally or on the server" in l
                  for l in plugin.log_buffer.get_logs(0)["lines"]))

        # server-side change inside the alpha target: exactly alpha + tree
        check("server-side write into alpha",
              server.put(remote + "/alpha/from-another-computer.txt"))
        before = len(read_transcript(transcript))
        await plugin.sync_now()
        ok = await wait_until(
            lambda: len(read_transcript(transcript)) == before + 2, timeout=30)
        new = read_transcript(transcript)[before:]
        check("remote change runs tree + alpha only", ok and
              sorted(remote_of(r) for r in new) ==
              sorted([remote, remote + "/alpha"]),
              [remote_of(r) for r in new])
        check("beta stayed skipped",
              not any(remote_of(r) == remote + "/beta" for r in new))

        # local change inside the alpha target: the watcher routes it to the
        # link scope; the link syncs alone
        with open(os.path.join(local, "alpha", "local-save.bin"), "w",
                  encoding="utf-8") as fh:
            fh.write("x")
        before = len(read_transcript(transcript))
        ok = await wait_until(
            lambda: len(read_transcript(transcript)) == before + 1, timeout=30)
        new = read_transcript(transcript)[before:]
        check("local change syncs the link via the watcher", ok and
              remote_of(new[0]) == remote + "/alpha" and
              source_of(new[0]) == os.path.realpath(
                  os.path.join(local, "alpha")),
              [(remote_of(r), source_of(r)) for r in new])

        # and the next full request is idle again
        before = len(read_transcript(transcript))
        await plugin.sync_now()
        await asyncio.sleep(1.5)
        check("tick after the local change is idle",
              len(read_transcript(transcript)) == before,
              (before, len(read_transcript(transcript))))
    finally:
        await plugin._unload()
        shutil.rmtree(settings, ignore_errors=True)


async def main():
    if len(sys.argv) < 2:
        print("usage: python3 dev/live_gate_test.py /path/to/config.json")
        return 2
    cfg = load_cfg(sys.argv[1])
    server = LiveServer(cfg)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    sandbox = "test/nd-gate-" + stamp

    # phase 1 runs against the raw primitive (backend.webdav) without the
    # plugin machinery; phase 2 loads main.py fresh like the test suite does
    phase1(server, sandbox)

    local_base = tempfile.mkdtemp(prefix="nextdeck-live-local-")
    local = os.path.join(local_base, "pair")
    os.mkdir(local)
    os.mkdir(os.path.join(local_base, "alpha-target"))
    os.mkdir(os.path.join(local_base, "beta-target"))
    os.symlink(os.path.join(local_base, "alpha-target"),
               os.path.join(local, "alpha"))
    os.symlink(os.path.join(local_base, "beta-target"),
               os.path.join(local, "beta"))

    mod = load_main()
    try:
        await phase2(server, sandbox, cfg, mod, local)
    finally:
        shutil.rmtree(local_base, ignore_errors=True)
        for path in (sandbox + "/alpha/from-another-computer.txt",
                     sandbox + "/alpha", sandbox + "/beta", sandbox):
            server.delete(path)

    print()
    if failures():
        print("{} check(s) FAILED: {}".format(len(failures()), failures()))
        return 1
    print("all live checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))