"""The sync engine: runs nextcloudcmd one pair at a time."""
import asyncio
import copy
import os
import signal
import time

from backend import network, symlinks, webdav
from backend.nextcloudcmd import NICE, SYNC_TIMEOUT_S, now_iso, resolve


class SyncEngine:
    """Runs nextcloudcmd one pair at a time; the worker is the single-flight.

    Scopes: a pair name (whole pair: tree + — on manual, boot and periodic
    requests — every directory symlink) or a ("link", pair, rel) tuple
    (only that symlink's target). The watcher routes changes inside a link
    target to the link scope, so a save in a linked folder syncs just that
    link; a watcher-driven pair scope syncs the tree only. Several dirty
    links of one pair arriving in the same batch fan out concurrently;
    a lone link scope runs alone.

    Every batch is gated on network availability: with no network the
    pending scopes are deferred, not run — the route listener
    (backend/network.py) retries them the moment the default route is
    back, as does the next request. While the pause-sync-on-game toggle
    is on and the frontend reports a running game, the scopes are
    deferred the same way; the game-exit push resumes them at once.

    request() snapshots pair rows and hands the pending scopes to
    maybe_run(), the single worker start point: no queue, no lock, no
    wakeup event. Re-entrancy uses the echo
    model: scopes matching the run in flight get exactly one re-check after
    the batch, and that re-check's own echoes are ignored, so it can never
    loop. The child runs in its own session and is killed via os.killpg
    (SIGTERM -> 10 s -> SIGKILL): on the flatpak route that stops bwrap and
    the client too, so no sync survives a plugin unload.

    Full requests gate on etag probes before spending runs: the cloud
    root's etag (propagated upward by Nextcloud from everything under the
    pair) plus each link's cloud-folder etag, against baselines taken at
    the last sync, plus the watcher's dirty marks for the local side. An
    unchanged scope on both sides is skipped; every decided link run
    starts concurrently — the server queues what it cannot process at
    once.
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
        self._echo_group = set()
        self._tree_only = set()
        self.active = None
        self.running = False
        self._procs = []
        self._worker = None
        self._settle = None
        self._game_paused = False
        self._game_frontend = False
        self._ensured_segments = set()
        self._root_etags = {}
        self._link_etags = {}
        self._pair_dirty = set()
        self._link_dirty = set()
        self._loop = None

    async def start(self):
        self._loop = asyncio.get_running_loop()
        self._reprobe_log()

    async def stop(self):
        for proc in list(self._procs):
            if proc.returncode is None:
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
        self._echo_group.clear()
        self._tree_only.clear()
        self.invalidate_sync_state()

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

    def invalidate_sync_state(self):
        """Drop every etag baseline and dirty mark: a config or pair change
        may move the cloud paths these describe, and a stale baseline would
        skip a sync that is now needed."""
        self._root_etags.clear()
        self._link_etags.clear()
        self._pair_dirty.clear()
        self._link_dirty.clear()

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
        toggle_on = self._plugin.config["pause_sync_on_game"]
        if not toggle_on or not self._game_frontend:
            self._game_paused = False
            if paused:
                reason = ("pause-on-game disabled" if not toggle_on
                          else "game exited")
                self._plugin.log_buffer.log(
                    "{}; syncing {} deferred scope(s)".format(
                        reason, len(self.pending)))
                self._set_gaming_status(False)
            return False
        if not paused:
            self._game_paused = True
            self._plugin.log_buffer.log(
                "game running; sync paused: {} scope(s) deferred "
                "until it exits".format(len(self.pending)))
            self._set_gaming_status(True)
        return True

    def _set_gaming_status(self, active):
        self._plugin.status["gaming"] = active
        self._plugin.emit_status()

    def _is_echo(self, scope):
        """True when the scope belongs to the run in flight: the active
        scope itself, any scope of the concurrent link group, or — during
        a pair-wide run — a link scope of the same pair (the run's own link
        writes are not external changes)."""
        if scope in self._echo_group:
            return True
        if self.active is None:
            return False
        if isinstance(self.active, str):
            return (scope == self.active
                    or (isinstance(scope, tuple) and scope[1] == self.active))
        return scope == self.active

    def on_fs_change(self, scopes):
        """Watcher routing: scopes matching a run in flight — the active
        scope or any scope of the concurrent link group — are echoes, the
        rest are dirty and settle through one shared timer. Non-echo link
        scopes also mark their symlink dirty, and non-echo pair scopes mark
        their pair — the etag gate may skip a scope only while nothing was
        seen on the local side since its last sync."""
        for scope in scopes:
            if self._is_echo(scope):
                if scope not in self.echo_guard:
                    self.echo.add(scope)
            else:
                self.dirty.add(scope)
                if isinstance(scope, tuple):
                    self._link_dirty.add(scope)
                else:
                    self._pair_dirty.add(scope)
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
                    break
                if self._game_gate():
                    break
                batch, self.pending = self.pending, {}
                ordered = self._config_order(batch)
                idx = 0
                while idx < len(ordered):
                    scope = ordered[idx]
                    if isinstance(scope, tuple):
                        group = self._link_group_at(ordered, idx)
                        idx += len(group)
                        if len(group) > 1:
                            ok = await self._run_link_batch(group, batch)
                            failed = failed or not ok
                            continue
                        scope = group[0]
                    else:
                        idx += 1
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
                    self._drain_watcher()
                    self._record_run(ok, runs, n_failed, pair_name, rel)
                    failed = failed or not ok
                for scope in self.echo:
                    if scope not in self.pending:
                        if isinstance(scope, str):
                            self._tree_only.add(scope)
                        self.pending[scope] = None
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

    @staticmethod
    def _link_group_at(ordered, idx):
        """The consecutive run of same-pair link scopes starting at idx.

        Config order keeps each pair's scopes together (pair-wide first),
        so a run of tuples is exactly one pair's link scopes — the group a
        batch fans out.
        """
        pair_name = ordered[idx][1]
        group = [ordered[idx]]
        nxt = idx + 1
        while (nxt < len(ordered)
               and isinstance(ordered[nxt], tuple)
               and ordered[nxt][1] == pair_name):
            group.append(ordered[nxt])
            nxt += 1
        return group

    async def _run_pair(self, pair_name, row=None, link_runs=True):
        """Sync one pair: the whole tree plus — on a full request — one run
        per directory symlink; (ok, runs, failed).

        ``row`` is the request-time snapshot (None = look the row up now, as
        echo re-checks do). A pair removed from the config is skipped, not
        failed; an incomplete row (no local dir) has nothing to sync yet.
        ``link_runs`` False (a watcher-driven pair scope) syncs the tree
        only: symlinks sync when their own target changed — a link scope —
        or on the next full request.

        A full request gates on etag probes before spending any run. The
        cloud root's etag proves the whole remote side (Nextcloud
        propagates folder etags upward), each link's cloud-folder etag
        proves its own; the dirty sets prove nothing was seen locally since
        the last sync. Only a scope that changed on either side runs.

        The tree run and the link runs overlap — they touch different
        local directories and sibling cloud paths — so the tree no longer
        delays the links, and a failed tree run does not skip them: each
        side reports its own result. A link run whose gate probe already
        succeeded skips its MKCOL ensure phase (the probe proves the
        cloud folder exists).
        """
        cfg = self._plugin.config
        log = self._plugin.log_buffer
        pair = self._pair_row(pair_name, row)
        if pair is None:
            return True, 0, 0
        if self._no_binary(pair_name):
            return False, 0, 1

        dir_links = []
        if link_runs and cfg["follow_symlinks"]:
            dir_links, file_links, broken = symlinks.scan_link_dirs(pair["local"])
            for rel in file_links:
                log.log("symlink {!r}: file symlinks are not synced "
                        "(the client syncs directories only); skipped".format(rel),
                        pair=pair_name, host="warning")
            for rel in broken:
                log.log("symlink {!r}: broken link (target missing); skipped"
                        .format(rel), pair=pair_name, host="warning")

        run_tree, root_etag, to_run = True, None, []
        if link_runs:
            covering = self._covers()
            root_etag, root_err = await self._probe(cfg, pair["remote_path"])
            root_base = self._root_etags.get(pair_name)
            scanned = {rel for rel, _target in dir_links}
            tree_quiet = (covering and root_base is not None
                          and root_err is None and root_etag == root_base
                          and pair_name not in self._pair_dirty)
            links_quiet = not any(s[1] == pair_name and s[2] in scanned
                                  for s in self._link_dirty)
            if tree_quiet and links_quiet:
                log.log("pair {!r}: nothing changed locally or on the server "
                        "since the last sync; skipped".format(pair_name),
                        pair=pair_name)
                return True, 0, 0
            run_tree = not tree_quiet
            if dir_links:
                probes = await asyncio.gather(*(
                    self._probe(cfg, symlinks.remote_join(pair["remote_path"], rel))
                    for rel, _target in dir_links))
                for (rel, target), (etag, err) in zip(dir_links, probes):
                    base = self._link_etags.get((pair_name, rel))
                    if ((pair_name, rel) in self._link_dirty or base is None
                            or err is not None or etag != base or not covering):
                        to_run.append((rel, target, etag,
                                       err is None and etag is not None))
                    else:
                        log.log("symlink {!r}: unchanged since the last sync; "
                                "skipped".format(rel), pair=pair_name)

        tasks = []
        if run_tree:
            tasks.append(self._tree_run(cfg, pair_name, pair, root_etag))
        if to_run:
            tasks.append(self._run_link_runs(cfg, log, pair_name,
                                             to_run, pair))
        outcomes = await asyncio.gather(*tasks) if tasks else []
        tree_ok = outcomes[0] if run_tree else True
        results = outcomes[1] if to_run else None
        runs = (1 if run_tree else 0) + (len(results) if results else 0)
        n_failed = sum(1 for link_ok in (results or []) if not link_ok)
        return (tree_ok and n_failed == 0), runs, n_failed

    async def _tree_run(self, cfg, pair_name, pair, root_etag):
        """One tree run with its etag bookkeeping; True on success.

        A failure drops the root baseline and keeps the pair dirty, so the
        next full request retries the tree.
        """
        ok = await self._spawn_sync(cfg, pair_name,
                                    pair["local"], pair["remote_path"],
                                    pair["local"])
        if not ok:
            self._root_etags.pop(pair_name, None)
            return False
        self._pair_dirty.discard(pair_name)
        if root_etag is not None:
            self._root_etags[pair_name] = root_etag
        else:
            self._root_etags.pop(pair_name, None)
        return True

    async def _probe(self, cfg, dav_path):
        """(etag, err) of one cloud folder. Runs in the loop's default
        executor: urllib blocks and the event loop must not."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, webdav.webdav_etag, cfg["url"], cfg["user"], cfg["password"],
            dav_path)

    def _covers(self):
        """The watcher proves the local side while its watch tree is armed,
        complete and switched on — then an unchanged etag is enough to skip
        a scope. Without it, every full request runs unfiltered."""
        watcher = self._plugin.watcher
        return watcher is not None and watcher.covers()

    def _pair_row(self, pair_name, row):
        """The pair row to sync, or None when the scope is skippable.

        A pair removed from the config, or without a local directory yet,
        is skipped (logged), not failed. ``row`` is the request-time
        snapshot; None looks the row up now (as echo re-checks do).
        """
        current = next((p for p in self._plugin.config["pairs"]
                        if p["name"] == pair_name), None)
        log = self._plugin.log_buffer
        if current is None:
            log.log("skipping sync of {!r}: no longer in config".format(pair_name))
            return None
        pair = row if row is not None else current
        if not pair["local"]:
            log.log("skipping sync of {!r}: no local directory set yet".format(
                pair_name), pair=pair_name)
            return None
        return pair

    def _no_binary(self, pair_name):
        """Log the missing binary once; True when sync cannot run."""
        if self.binary is not None:
            return False
        self._plugin.log_buffer.log(
            "cannot sync {!r}: nextcloudcmd not found".format(pair_name),
            pair=pair_name, host="warning")
        return True

    async def _run_link_runs(self, cfg, log, pair_name, to_run, pair):
        """Run ALL decided symlink runs concurrently — each is ~3 s of
        client startup and server round trips that overlap well, and the
        server queues whatever it cannot process at once (measured: it
        degrades gracefully, zero errors even at 16 concurrent requests).
        On success a run records its probed etag as the new baseline and
        drops its dirty mark; a failed run drops the baseline so the next
        full request retries it. ``to_run`` entries are
        ``(rel, target, etag, known_exists)`` — a gate probe that
        succeeded already proved the cloud folder exists, so that run
        skips its MKCOL ensure phase.
        """
        async def one(rel, target, etag, known_exists):
            ok = await self._sync_link(cfg, log, pair_name, rel, target, pair,
                                       known_exists=known_exists)
            key = (pair_name, rel)
            if ok:
                if etag is not None:
                    self._link_etags[key] = etag
                else:
                    self._link_etags.pop(key, None)
                self._link_dirty.discard(key)
            else:
                self._link_etags.pop(key, None)
            return ok

        return await asyncio.gather(*(one(rel, target, etag, known_exists)
                                      for rel, target, etag, known_exists
                                      in to_run))

    async def _run_link(self, pair_name, rel, row=None):
        """Sync ONE directory symlink: the link's real target to the matching
        cloud subfolder. (ok, runs, failed) — a link that is gone, or the
        toggle is off, is (True, 0, 0): nothing to sync."""
        cfg = self._plugin.config
        log = self._plugin.log_buffer
        pair = self._pair_row(pair_name, row)
        if pair is None:
            return True, 0, 0
        if not cfg["follow_symlinks"]:
            return True, 0, 0
        if self._no_binary(pair_name):
            return False, 0, 1
        link = os.path.join(pair["local"], rel)
        if not os.path.islink(link) or not os.path.isdir(link):
            log.log("symlink {!r}: link vanished or changed; skipped".format(rel),
                    pair=pair_name, host="warning")
            self._link_dirty.discard((pair_name, rel))
            return True, 0, 0
        target = os.path.realpath(link)
        ok = await self._sync_link(cfg, log, pair_name, rel, target, pair)
        if ok:
            self._link_dirty.discard((pair_name, rel))
        return ok, 1, (0 if ok else 1)

    async def _run_link_batch(self, group, batch):
        """Run a group of same-pair link scopes CONCURRENTLY — the fan-out
        the single-scope loop cannot express. The runs touch disjoint local
        targets and sibling cloud folders, so they overlap exactly like the
        pair-scope link runs do; the server queues whatever it cannot
        process at once. ``_echo_group`` covers every scope of the group
        until the post-gather drain, so each run's own writes — a remote
        change pulled into any target, say — route to the echo set instead
        of dirtying a re-sync. Each scope still notifies on its own;
        returns True when every run in the group succeeded."""
        self.active = group[0]
        self._echo_group = set(group)
        self._set_status("syncing")
        try:
            results = await asyncio.gather(*(
                self._run_link(scope[1], scope[2], batch.get(scope))
                for scope in group))
            self._drain_watcher()
        finally:
            self._echo_group = set()
        all_ok = True
        for (ok, runs, n_failed), scope in zip(results, group):
            self._record_run(ok, runs, n_failed, scope[1], scope[2])
            all_ok = all_ok and ok
        return all_ok

    def _drain_watcher(self):
        """Route whatever the watcher queued during a run back through
        on_fs_change — while ``active`` still covers the run, the run's own
        writes land in the echo set instead of dirtying a re-sync."""
        watcher = self._plugin.watcher
        if watcher is not None and watcher.ino is not None:
            touched = watcher.drain()
            if touched:
                self._plugin.on_fs_change(touched)

    def _record_run(self, ok, runs, n_failed, pair_name, rel):
        """Bookkeeping for one completed scope: stamp a successful run's
        timestamp, toast the frontend when anything actually ran."""
        if ok:
            self._plugin.status["last_sync_at"] = now_iso()
        if runs or n_failed:
            self._plugin.notify_synced(
                {"pair": pair_name, "rel": rel, "ok": ok})

    async def _sync_link(self, cfg, log, pair_name, rel, target, pair,
                         known_exists=False):
        """One symlink run: MKCOL-ensure the cloud subfolder (the client
        aborts when its --path target does not exist on the server), then
        sync the link's real target to it. ``known_exists`` True — a gate
        probe returned an etag, proving the cloud folder exists — skips
        the ensure phase: MKCOL on an existing folder is a no-op anyway
        (a 404 probe yields (None, None): no etag, no ensure skip)."""
        sub_remote = symlinks.remote_join(pair["remote_path"], rel)
        log.log("symlink {!r}: syncing target {} -> cloud {!r}".format(
            rel, target, sub_remote), pair=pair_name)
        if not known_exists:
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
        self._procs.append(proc)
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
            if proc in self._procs:
                self._procs.remove(proc)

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
            line = await stream.readline()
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