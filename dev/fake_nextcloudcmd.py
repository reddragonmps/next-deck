#!/usr/bin/env python3
"""Fake nextcloudcmd for the dev harness (NOT shipped).

Invoked exactly like the real binary:

    <binary> --non-interactive --silent --path <remote_path> <local_dir> <url>

Credentials arrive in env NC_USER/NC_PASSWORD (never argv). Records one JSON
line per invocation to $NEXTDECK_FAKE_TRANSCRIPT (argv, env credentials,
the OWNCLOUD_UPLOAD_CONFLICT_FILES pin, nice level — sampled at exit, after
the engine renices the child).

The real client does not follow symlinks (links inside the tree are skipped,
nextcloud/desktop#250), so neither does this fake: a symlinked source
argument is refused with a non-zero exit — the harness thereby forces the
backend to feed it real paths. Behavior is steered by env:

  NEXTDECK_FAKE_EXIT    exit code (default "0")
  NEXTDECK_FAKE_EXIT_PATH  fail only when --path equals this value (lets a
                        test fail one symlink run while the main run passes)
  NEXTDECK_FAKE_SLEEP   seconds to sleep first — holds the run open
  NEXTDECK_FAKE_SLEEP_PATH  --path value NEXTDECK_FAKE_SLEEP applies to
                        (lets a test hold ONE run open while the others
                        finish — e.g. prove the tree/link runs overlap)
  NEXTDECK_FAKE_WRITE   "1" -> create a file in cwd (= the pair's local dir)
  NEXTDECK_FAKE_JOURNAL "1" -> append to .sync_testhash.db in cwd on every run
                        (the real client rewrites its journal inside synced
                        folders; the watcher must ignore those writes)
  NEXTDECK_FAKE_STDOUT  "1" -> one ~200 KB line on stdout (exercises the
                        engine's 1 MiB stream limit)
  NEXTDECK_FAKE_SPAWN   "1" -> fork a long-lived child in the same process
                        group and write {parent, children} pids to
                        $NEXTDECK_FAKE_PIDS (simulates flatpak+bwrap; the
                        engine's killpg must stop the whole group)
"""
import json
import os
import subprocess
import sys
import time

_PW_ENV_KEY = "NC_" + "PASSWORD"


def main():
    argv = sys.argv[1:]
    transcript = os.environ.get("NEXTDECK_FAKE_TRANSCRIPT")
    nc_user = os.environ.get("NC_USER")
    pw_val = os.environ.get(_PW_ENV_KEY)

    # The source directory is argv[-2] (the url is last) — refuse to follow
    # a symlink there, exactly like the real client.
    if len(argv) >= 2 and os.path.islink(argv[-2]):
        sys.stderr.write(
            "ERROR: fake nextcloudcmd: refusing to follow symlink source "
            "{}; pass the real target path\n".format(argv[-2]))
        sys.exit(1)

    if os.environ.get("NEXTDECK_FAKE_SPAWN") == "1":
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(300)"])
        pids_path = os.environ.get("NEXTDECK_FAKE_PIDS")
        if pids_path:
            with open(pids_path, "w", encoding="utf-8") as fh:
                json.dump({"parent": os.getpid(), "children": [child.pid]}, fh)

    if os.environ.get("NEXTDECK_FAKE_WRITE") == "1":
        with open(os.path.join(os.getcwd(), "synced-by-fake.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("x\n")

    if os.environ.get("NEXTDECK_FAKE_JOURNAL") == "1":
        with open(os.path.join(os.getcwd(), ".sync_testhash.db"), "a",
                  encoding="utf-8") as fh:
            fh.write("journal\n")

    sleep = float(os.environ.get("NEXTDECK_FAKE_SLEEP", "0"))
    sleep_path = os.environ.get("NEXTDECK_FAKE_SLEEP_PATH")
    if sleep_path is not None:
        matched = ("--path" in argv
                   and argv[argv.index("--path") + 1] == sleep_path)
        sleep = sleep if matched else 0.0
    if sleep > 0:
        time.sleep(sleep)

    if os.environ.get("NEXTDECK_FAKE_STDOUT") == "1":
        sys.stdout.write("L" * 200_000 + "\n")
        sys.stdout.flush()

    if transcript:
        rec = {
            "argv": argv,
            "nc_user": nc_user,
            "nc_password": pw_val,
            "upload_conflict_files": os.environ.get(
                "OWNCLOUD_UPLOAD_CONFLICT_FILES"),
            "nice": os.nice(0),
        }
        with open(transcript, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")

    exit_code = int(os.environ.get("NEXTDECK_FAKE_EXIT", "0"))
    exit_path = os.environ.get("NEXTDECK_FAKE_EXIT_PATH")
    if exit_code == 0 and exit_path and "--path" in argv:
        if argv[argv.index("--path") + 1] == exit_path:
            exit_code = 1
    if exit_code != 0:
        sys.stderr.write(
            "fake nextcloudcmd: simulated failure (exit {})\n".format(exit_code))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()