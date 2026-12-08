"""The sync engine: runs nextcloudcmd one pair at a time."""
import asyncio
import copy
import os
import signal
import time

from backend import network, symlinks
from backend.nextcloudcmd import NICE, SYNC_TIMEOUT_S, now_iso, resolve


class SyncEngine:
    """Runs nextcloudcmd one pair at a time; the worker is the single-flight.

    Scopes: a pair name (whole pair: tree + — on manual, boot and periodic
    requests — every directory symlink) or a ("link", pair, rel) tuple
    (only that symlink's target). The watcher routes changes inside a link
    target to the link scope, so a save in a linked folder syncs just that
    link; a watcher-driven pair scope syncs the tree only.

    Every batch is gated on network availability: with no network the
    pending scopes are deferred to the next request, not run. While the
    pause-sync-on-game toggle is on and the frontend reports a running
    game, the scopes are deferred the same way; the game-exit push
    resumes them at once.

    request() snapshots pair rows and hands the pending scopes to
    maybe_run(), the single worker start point: no queue, no lock, no
    wakeup event. Re-entrancy uses the echo
    model: scopes matching the run in flight get exactly one re-check after
    the batch, and that re-check's own echoes are ignored, so it can never
    loop. The child runs in its own session and is killed via os.killpg
    (SIGTERM -> 10 s -> SIGKILL): on the flatpak route that stops bwrap and
    the client too, so no sync survives a plugin unload.
    """

    DEBOUNCE_S = 5.0

    def __init__(self, plugin, binary=None):
        self._plugin = plugin
        self.binary = list(binary) if binary is not None else resolve()
        self._binary_injected = binary is not None
        self.pending = {}
        self.dirty = set()
        self.echo = set()
        self.echo_guard = set()
        self._tree_only = set()
        self.active = None
        self.running = False
        self._proc = None
        self._worker = None
        self._settle = None
        self._game_paused = False
        self._game_frontend = False
        self._ensured_segments = set()
        self._loop = None

    async def start(self):
        self._loop = asyncio.get_running_loop()
        self._reprobe_log()

    async def stop(self):
        proc = self._proc
        if proc is not None and proc.returncode is None:
            await self._kill(proc)
        worker = self._worker
        if worker is not None and not worker.done():
            worker.cancel()
            try:
                await worker
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        self._cancel_settle()
        self._game_paused = False
        self._game_frontend = False
        self.pending.clear()
        self.dirty.clear()
        self.echo.clear()
        self.echo_guard.clear()
        self._tree_only.clear()

    def _cancel_settle(self):
        if self._settle is not None:
            self._settle.cancel()
        self._settle = None

    def _reprobe_log(self):
        """A missing binary is a log line, not a startup error: the plugin
        stays functional and a sync attempt logs the failure."""
        log = self._plugin.log_buffer
        if self.binary is None:
            log.log("nextcloudcmd not found; probed /usr/bin/nextcloudcmd, "
                    "PATH('nextcloudcmd'), flatpak — install one to enable sync",
                    host="warning")
            return
        log.log("using nextcloudcmd argv: {}".format(" ".join(self.binary)),
                host="info")

    def reprobe(self):
        """Re-resolve the binary (called from save_config)."""
        if self._binary_injected:
            return
        new = resolve()
        if new != self.binary:
            self.binary = new
            self._reprobe_log()

    def forget_ensured_dirs(self):
        """Drop the MKCOL session cache: a saved config may point at a
        different server, user or paths, so nothing ensured before still
        holds."""
        self._ensured_segments.clear()

    def _forget_remote(self, remote_path):
        """Drop every segment of ``remote_path`` from the ensure-cache: a
        failed run may mean a folder was deleted server-side."""
        for dav in symlinks.dav_paths(remote_path):
            self._ensured_segments.discard(dav)

    def request(self, scopes, link_runs=True):
        """Queue syncs; start the worker when none runs.

        ``scopes`` mixes pair names and ("link", pair, rel) tuples. A link
        scope always syncs its own link — that is how a change inside a
        link target reaches the cloud without a full pair sync. ``link_runs``
        decides whether PAIR scopes include directory-symlink runs: manual,
        boot and periodic requests (the default) sync the links too;
        watcher-driven requests settle as tree-only pair syncs.

        A full pair scope subsumes that pair's link scopes: adding one drops
        the pending link scopes for the pair, and a link scope arriving while
        the pair is pending as a full scope is a no-op. A tree-only pair
        scope does not subsume them — the pair run will not touch the links
        — so link scopes queue beside it, and a full request for a pair
        already queued tree-only upgrades it. The pair row is snapshotted
        here (config at request time) so a save landing mid-run cannot
        rewrite the argv of a run that started. Scopes whose pair is gone
        are dropped — a pair removed mid-flight is simply not synced.
        """
        known = {p["name"]: p for p in self._plugin.config["pairs"]}
        for scope in set(scopes):
            pair_name = scope[1] if isinstance(scope, tuple) else scope
            if pair_name not in known:
                continue
            if scope in self.pending:
                if link_runs and not isinstance(scope, tuple):
                    self._tree_only.discard(scope)
                continue
            row = copy.deepcopy(known[pair_name])
            if isinstance(scope, tuple):
                if pair_name in self.pending and pair_name not in self._tree_only:
                    continue
                self.pending[scope] = row
            else:
                self.pending[scope] = row
                if link_runs:
                    self._tree_only.discard(scope)
                    for s in [s for s in self.pending
                              if isinstance(s, tuple) and s[1] == pair_name]:
                        del self.pending[s]
                else:
                    self._tree_only.add(scope)
        self.maybe_run()

    def maybe_run(self):
        """Start the worker on the pending scopes when the gates allow.

        The single worker start point: request() calls it after queueing,
        set_game_frontend() calls it on every frontend push, and
        save_config calls it so flipping the pause toggle off resumes
        deferred scopes at once.
        """
        if not self.pending or self.running:
            return
        if self._game_gate():
            return
        self.running = True
        self._worker = self._loop.create_task(self._work())

    def set_game_frontend(self, running):
        """Store the frontend's game-session signal and re-evaluate.

        The frontend tracks Steam's app-lifetime notifications
        (src/lib/gameSessions.ts) and pushes the running state here: a
        false push resumes deferred scopes at once, a true push defers
        whatever is pending.
        """
        self._game_frontend = bool(running)
        self.maybe_run()

    def _game_gate(self):
        """True when a running game holds the pending scopes back.

        The pause toggle plus the frontend's game signal block the
        worker: the scopes stay pending until the game-exit push
        (set_game_frontend) or the toggle going off resumes them.
        Logging and the status flag fire on transitions only, so a long
        session stays quiet.
        """
        paused = self._game_paused
        log = self._plugin.log_buffer
        if not self._plugin.config.get("pause_sync_on_game", True):
            self._game_paused = False
            if paused:
                log.log("pause-on-game disabled; syncing {} deferred "
                        "scope(s)".format(len(self.pending)))
                self._set_gaming_status(False)
            return False
        if not self._game_frontend:
            self._game_paused = False
            if paused:
                log.log("game exited; syncing {} deferred scope(s)"
                        .format(len(self.pending)))
                self._set_gaming_status(False)
            return False
        if not paused:
            self._game_paused = True
            log.log("game running; sync paused: {} scope(s) deferred "
                    "until it exits".format(len(self.pending)))
            self._set_gaming_status(True)
        return True

    def _set_gaming_status(self, active):
        self._plugin.status["gaming"] = active
        self._plugin.emit_status()

    def _is_echo(self, scope):
        """True when the scope belongs to the run in flight: the active
        scope itself, or — during a pair-wide run — a link scope of the same
        pair (the run's own link writes are not external changes)."""
        if self.active is None:
            return False
        if isinstance(self.active, str):
            return (scope == self.active
                    or (isinstance(scope, tuple) and scope[1] == self.active))
        return scope == self.active

    def on_fs_change(self, scopes):
        """Watcher routing: scopes matching the active run are echoes, the
        rest are dirty and settle through one shared timer."""
        for scope in scopes:
            if self._is_echo(scope):
                if scope not in self.echo_guard:
                    self.echo.add(scope)
            else:
                self.dirty.add(scope)
        if self.dirty and self._settle is None:
            self._settle = self._loop.call_later(self.DEBOUNCE_S, self._settled)

    def _settled(self):
        self._settle = None
        batch, self.dirty = self.dirty, set()
        self.request(batch, link_runs=False)

    async def _work(self):
        failed = False
        try:
            while self.pending:
                if not network.available():
                    self._plugin.log_buffer.log(
                        "network unavailable; {} scope(s) deferred until "
                        "the next request".format(len(self.pending)),
                        host="warning")
                    return
                if self._game_gate():
                    return
                batch, self.pending = self.pending, {}
                for scope in self._config_order(batch):
                    self.active = scope
                    self._set_status("syncing")
                    if isinstance(scope, tuple):
                        ok, runs, n_failed = await self._run_link(
                            scope[1], scope[2], batch.get(scope))
                        pair_name, rel = scope[1], scope[2]
                    else:
                        ok, runs, n_failed = await self._run_pair(
                            scope, batch.get(scope),
                            link_runs=scope not in self._tree_only)
                        pair_name, rel = scope, None
                    watcher = self._plugin.watcher
                    if watcher is not None and watcher.ino is not None:
                        touched = watcher.drain()
                        if touched:
                            self._plugin.on_fs_change(touched)
                    if ok:
                        self._plugin.status["last_sync_at"] = now_iso()
                    failed = failed or not ok
                    if runs or n_failed:
                        self._plugin.notify_synced(
                            {"pair": pair_name, "rel": rel, "ok": ok})
                for scope in self.echo:
                    self.pending.setdefault(scope, None)
                self.echo_guard, self.echo = self.echo, set()
            self._set_status("error" if failed else "idle")
        except asyncio.CancelledError:
            raise
        finally:
            self.running = False
            self.active = None
            self.echo_guard = set()

    def _config_order(self, batch):
        """Scopes in config order: each pair's scopes together, pair-wide
        before its link scopes (a dict carries no order of its own)."""
        order = {p["name"]: i
                 for i, p in enumerate(self._plugin.config["pairs"])}

        def key(scope):
            if isinstance(scope, tuple):
                return (order.get(scope[1], len(order)), 1, scope[2])
            return (order.get(scope, len(order)), 0, "")

        return sorted(batch, key=key)

    async def _run_pair(self, pair_name, row=None, link_runs=True):
        """Sync one pair: the whole tree plus — on a full request — one run
        per directory symlink; (ok, runs, failed).

        ``row`` is the request-time snapshot (None = look the row up now, as
        echo re-checks do). A pair removed from the config is skipped, not
        failed; an incomplete row (no local dir) has nothing to sync yet.
        ``link_runs`` False (a watcher-driven pair scope) syncs the tree
        only: symlinks sync when their own target changed — a link scope —
        or on the next full request.
        """
        cfg = self._plugin.config
        current = next((p for p in cfg["pairs"] if p["name"] == pair_name), None)
        log = self._plugin.log_buffer
        if current is None:
            log.log("skipping sync of {!r}: no longer in config".format(pair_name))
            return True, 0, 0
        pair = row if row is not None else current
        if not pair["local"]:
            log.log("skipping sync of {!r}: no local directory set yet".format(
                pair_name), pair=pair_name)
            return True, 0, 0
        if self.binary is None:
            log.log("cannot sync {!r}: nextcloudcmd not found".format(pair_name),
                    pair=pair_name)
            return False, 0, 1

        dir_links = []
        if link_runs and cfg.get("follow_symlinks", False):
            dir_links, file_links, broken = symlinks.scan_link_dirs(pair["local"])
            for rel in file_links:
                log.log("symlink {!r}: file symlinks are not synced "
                        "(the client syncs directories only); skipped".format(rel),
                        pair=pair_name, host="warning")
            for rel in broken:
                log.log("symlink {!r}: broken link (target missing); skipped"
                        .format(rel), pair=pair_name, host="warning")

        ok = await self._spawn_sync(cfg, pair_name,
                                    pair["local"], pair["remote_path"],
                                    pair["local"])
        if not ok:
            return False, 1, 1

        runs, n_failed = 1, 0
        ok_all = True
        for rel, target in dir_links:
            link_ok = await self._sync_link(cfg, log, pair_name, rel, target, pair)
            runs += 1
            if not link_ok:
                n_failed += 1
                ok_all = False
        return ok_all, runs, n_failed

    async def _run_link(self, pair_name, rel, row=None):
        """Sync ONE directory symlink: the link's real target to the matching
        cloud subfolder. (ok, runs, failed) — a link that is gone, or the
        toggle is off, is (True, 0, 0): nothing to sync."""
        cfg = self._plugin.config
        current = next((p for p in cfg["pairs"] if p["name"] == pair_name), None)
        log = self._plugin.log_buffer
        if current is None:
            log.log("skipping sync of {!r}: no longer in config".format(pair_name))
            return True, 0, 0
        pair = row if row is not None else current
        if not pair["local"]:
            log.log("skipping sync of {!r}: no local directory set yet".format(
                pair_name), pair=pair_name)
            return True, 0, 0
        if not cfg.get("follow_symlinks", False):
            return True, 0, 0
        if self.binary is None:
            log.log("cannot sync {!r}: nextcloudcmd not found".format(pair_name),
                    pair=pair_name, host="warning")
            return False, 0, 1
        link = os.path.join(pair["local"], rel)
        if not os.path.islink(link) or not os.path.isdir(link):
            log.log("symlink {!r}: link vanished or changed; skipped".format(rel),
                    pair=pair_name, host="warning")
            return True, 0, 0
        target = os.path.realpath(link)
        ok = await self._sync_link(cfg, log, pair_name, rel, target, pair)
        return ok, 1, (0 if ok else 1)

    async def _sync_link(self, cfg, log, pair_name, rel, target, pair):
        """One symlink run: MKCOL-ensure the cloud subfolder (the client
        aborts when its --path target does not exist on the server), then
        sync the link's real target to it."""
        sub_remote = symlinks.remote_join(pair["remote_path"], rel)
        log.log("symlink {!r}: syncing target {} -> cloud {!r}".format(
            rel, target, sub_remote), pair=pair_name)
        ok, err = await self._ensure_remote_dirs(cfg, sub_remote)
        if not ok:
            log.log("symlink {!r}: {}".format(rel, err),
                    pair=pair_name, host="warning")
            return False
        ok = await self._spawn_sync(cfg, pair_name, target, sub_remote, target)
        if not ok:
            self._forget_remote(sub_remote)
        return ok

    async def _ensure_remote_dirs(self, cfg, remote_path):
        """MKCOL the segments of a remote path not yet ensured this session;
        (ok, error). Runs in the loop's default executor: urllib blocks and
        the event loop must not."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, symlinks.ensure_remote_dirs_sync,
                                          cfg, remote_path,
                                          self._ensured_segments)

    async def _spawn_sync(self, cfg, pair_name, source, remote_path, filesystem):
        """One nextcloudcmd run: spawn, pump output, wait, kill on timeout.

        ``source`` is the directory to sync — always a real path, never a
        symlink (the client does not follow links). Returns True on exit 0.
        The single create_subprocess_exec call site.
        """
        if self.binary is None:
            return False
        log = self._plugin.log_buffer
        argv = list(self.binary)
        if argv and argv[0].endswith("flatpak"):
            argv.insert(3, "--filesystem={}".format(filesystem))
        argv += ["--non-interactive", "--silent",
                 "--path", remote_path,
                 source,
                 cfg["url"]]
        env = os.environ.copy()
        env["NC_USER"] = cfg["user"]
        env["NC_PASSWORD"] = cfg["password"]

        t0 = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, env=env, cwd=source,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                limit=1 << 20,
                start_new_session=True,
            )
        except OSError as exc:
            log.log("failed to start nextcloudcmd for {!r}: {}".format(pair_name, exc),
                    pair=pair_name, host="warning")
            return False

        try:
            os.setpriority(os.PRIO_PROCESS, proc.pid, NICE)
        except OSError:
            pass
        self._proc = proc
        try:
            await asyncio.wait_for(self._pump(proc, pair_name), timeout=SYNC_TIMEOUT_S)
            rc = proc.returncode
        except (asyncio.TimeoutError, TimeoutError):
            log.log("sync of {!r} exceeded {}h; killed".format(
                pair_name, SYNC_TIMEOUT_S // 3600), pair=pair_name, host="warning")
            await self._kill(proc)
            return False
        except ValueError as exc:
            log.log("unreadable output from nextcloudcmd for {!r}: {}".format(
                pair_name, exc), pair=pair_name, host="warning")
            await self._kill(proc)
            return False
        finally:
            self._proc = None

        took = time.monotonic() - t0
        log.log("nextcloudcmd run for {!r} (cloud {!r}) took {:.1f}s".format(
            pair_name, remote_path, took), host="info")
        if rc == 0:
            return True
        log.log("nextcloudcmd exited with code {} (failure)".format(rc),
                pair=pair_name, host="warning")
        return False

    async def _pump(self, proc, pair_name):
        """Read merged stdout/stderr into the LogBuffer until the child exits."""
        stream = proc.stdout
        while True:
            try:
                line = await stream.readline()
            except ValueError:
                raise
            if not line:
                break
            text = line.decode("utf-8", "replace").rstrip("\n")
            if text:
                self._plugin.log_buffer.log(text, pair=pair_name)
        await proc.wait()

    async def _kill(self, proc):
        """SIGTERM the whole process group, wait 10 s, SIGKILL."""
        if proc.returncode is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=10.0)
        except (asyncio.TimeoutError, TimeoutError):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except (asyncio.TimeoutError, TimeoutError):
                pass

    def _set_status(self, state):
        st = self._plugin.status
        st["state"] = state
        st["current_pair"] = (self.active[1] if isinstance(self.active, tuple)
                              else self.active)
        st["queued"] = len(self.pending)
        self._plugin.emit_status()