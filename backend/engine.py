"""The sync engine: runs nextcloudcmd one pair at a time."""
import asyncio
import copy
import os
import signal
import time
from typing import NamedTuple

from backend import conflicts, in_executor, network, symlinks, webdav
from backend.nextcloudcmd import NICE, SYNC_TIMEOUT_S, now_iso, resolve


class RunResult(NamedTuple):
    """One scope's outcome: ok, nextcloudcmd runs executed, runs failed."""

    ok: bool
    runs: int
    failed: int


def _sync_argv(binary, filesystem, remote_path, source, url):
    """The nextcloudcmd argv for one run. On the flatpak route the
    --filesystem grant goes before the app id (index 3)."""
    argv = list(binary)
    if argv and argv[0].endswith("flatpak"):
        argv.insert(3, "--filesystem={}".format(filesystem))
    return argv + ["--non-interactive", "--silent",
                   "--path", remote_path, source, url]


class SyncEngine:
    """Runs nextcloudcmd one pair at a time; the worker is the single-flight.

    Scopes are pair names or ("link", pair, rel) tuples; every trigger
    follows the same pipeline — network, etag probe, sync only what
    changed — with both-sides conflicts detected after every run. The
    child runs in its own session and is killed via os.killpg on
    timeout/unload, so no sync survives a plugin unload. Full design:
    docs/components/sync-engine.md.
    """

    DEBOUNCE_S = 5.0

    def __init__(self, plugin):
        self._plugin = plugin
        self.binary = resolve()
        self.pending = {}
        self._settling = set()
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
        # the MKCOL ensure reservations: check-and-reserve must not
        # interleave, or two runs sharing a cloud prefix would each
        # create it; the MKCOL round trips themselves run unlocked
        self._ensure_lock = asyncio.Lock()
        # dav path -> future of the run that reserved it (its MKCOL in
        # flight); a child segment awaits the parent's future instead of
        # the lock, so links with disjoint prefixes overlap
        self._ensuring = {}
        # per-scope cloud state, keyed by scope (pair name for a tree run,
        # ("link", pair, rel) for a symlink run): the skip baseline and the
        # both-sides warning reference — both recorded from the run's
        # post-run probe, the server state the run left behind
        self._baselines = {}
        self._warn_refs = {}
        self._dirty = set()
        self._conflicts = {}
        self._cycle_notify = {}
        self._cycle_noop = {}
        self._cycle_conflicted = set()
        self._scope_noop = {}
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
        self._settling.clear()
        self.echo.clear()
        self.echo_guard.clear()
        self._echo_group.clear()
        self._tree_only.clear()
        self._scope_noop.clear()
        self._ensuring.clear()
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
        new = resolve()
        if new != self.binary:
            self.binary = new
            self._reprobe_log()

    def forget_ensured_dirs(self):
        """Drop the MKCOL session cache: a saved config may point at a
        different server, user or paths, so nothing ensured before still
        holds."""
        self._ensured_segments.clear()

    def invalidate_sync_state(self, pair_name=None):
        """Drop etag baselines, warning references and dirty marks: a config
        or pair change may move the cloud paths these describe, and a stale
        baseline would skip a sync that is now needed. With ``pair_name`` only
        that pair's scopes go — its own scope plus every ("link", pair_name,
        ...) scope — since one pair's CRUD moves no other pair's cloud path;
        without it every scope goes (a server change moves all of them).
        Conflict files are real files on disk — the registry describing them
        survives a config change."""
        if pair_name is None:
            self._baselines.clear()
            self._warn_refs.clear()
            self._dirty.clear()
            return

        def belongs(scope):
            return (scope == pair_name
                    or (isinstance(scope, tuple) and scope[1] == pair_name))

        for store in (self._baselines, self._warn_refs):
            for key in [k for k in store if belongs(k)]:
                del store[key]
        self._dirty = {s for s in self._dirty if not belongs(s)}

    def _forget_remote(self, remote_path):
        """Drop every segment of ``remote_path`` from the ensure-cache: a
        failed run may mean a folder was deleted server-side."""
        for dav in symlinks.dav_paths(remote_path):
            self._ensured_segments.discard(dav)

    def request(self, scopes, link_runs=True):
        """Queue syncs; start the worker when none runs. ``scopes`` mixes
        pair names and ("link", pair, rel) tuples; ``link_runs`` decides
        whether pair scopes include their symlink runs. Scope subsumption,
        row snapshotting and drop rules: sync-engine.md.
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
        set_game_frontend() calls it on every frontend push,
        save_config calls it so flipping the pause toggle off resumes
        deferred scopes at once, and RouteListener calls it when the
        network route returns so deferred scopes resume.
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
                self._plugin.set_status(gaming=False)
            return False
        if not paused:
            self._game_paused = True
            self._plugin.log_buffer.log(
                "game running; sync paused: {} scope(s) deferred "
                "until it exits".format(len(self.pending)))
            self._plugin.set_status(gaming=True)
        return True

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
        rest are dirty and settle through one shared timer. Non-echo scopes
        also mark their scope dirty, so the etag gate may skip a scope only
        while nothing was seen on the local side since its last sync."""
        for scope in scopes:
            if self._is_echo(scope):
                if scope not in self.echo_guard:
                    self.echo.add(scope)
            else:
                self._settling.add(scope)
                self._dirty.add(scope)
        if self._settling and self._settle is None:
            self._settle = self._loop.call_later(self.DEBOUNCE_S, self._settled)

    def _settled(self):
        self._settle = None
        batch, self._settling = self._settling, set()
        self.request(batch, link_runs=False)

    async def _work(self):
        failed = False
        self._cycle_notify = {}
        self._cycle_noop = {}
        self._cycle_conflicted = set()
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
                        result = await self._run_link(
                            scope[1], scope[2], batch.get(scope))
                        pair_name = scope[1]
                        noop = self._scope_noop.pop(scope, False)
                    else:
                        result = await self._run_pair(
                            scope, batch.get(scope),
                            link_runs=scope not in self._tree_only)
                        pair_name = scope
                        noop = self._scope_noop.pop(scope, False)
                    self._drain_watcher()
                    self._record_run(result, pair_name, noop=noop)
                    failed = failed or not result.ok
                for scope in self.echo:
                    if scope not in self.pending:
                        if isinstance(scope, str):
                            self._tree_only.add(scope)
                        self.pending[scope] = None
                self.echo_guard, self.echo = self.echo, set()
            self._flush_notify()
            self._set_status("error" if failed else "idle")
        except Exception as exc:
            self._plugin.log_buffer.log(
                "sync worker crashed: {!r}".format(exc), host="warning")
            self._set_status("error")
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
        per directory symlink; a RunResult.

        ``row`` is the request-time snapshot (None = look the row up now, as
        echo re-checks do). A pair removed from the config is skipped, not
        failed; an incomplete row (no local dir) has nothing to sync yet.
        ``link_runs`` False (a watcher-driven pair scope) syncs the tree
        only: symlinks sync when their own target changed — a link scope —
        or on the next full request.

        The pair protocol, whatever triggered it: probe the cloud root,
        compare with the local state (baseline + dirty marks), run what is
        out of sync, skip what is in sync, save the new state. A full
        request's root probe gates every item — a quiet root proves all
        link folders unchanged (Nextcloud propagates folder etags upward),
        so their runs need no per-link probe; a watcher-driven run (dirty
        by definition) always runs — the probe only feeds the both-sides
        warning. The tree run and the link runs overlap and report
        independently; every link runs through _run_link, the same executor
        a standalone link scope uses (sync-engine.md).
        """
        cfg = self._plugin.config
        log = self._plugin.log_buffer
        pair = self._pair_row(pair_name, row)
        if pair is None:
            return RunResult(True, 0, 0)
        if self._no_binary(pair_name):
            return RunResult(False, 0, 1)

        dir_links = []
        if link_runs and cfg["follow_symlinks"]:
            dir_links, file_links, broken = await in_executor(
                symlinks.scan_link_dirs, pair["local"])
            for rel in file_links:
                log.log("symlink {!r}: file symlinks are not synced "
                        "(the client syncs directories only); skipped".format(rel),
                        pair=pair_name, host="warning")
            for rel in broken:
                log.log("symlink {!r}: broken link (target missing); skipped"
                        .format(rel), pair=pair_name, host="warning")

        root_etag, root_err = await self._probe(cfg, pair["remote_path"])
        root_base = self._baselines.get(pair_name)
        root_cloud_quiet = (root_base is not None and root_err is None
                            and root_etag == root_base)
        self._warn_both_sides(pair_name, root_etag, root_err)

        if not link_runs:
            tree_noop = self._provably_empty(pair_name, root_etag, root_err)
            result = await self._tree_run(cfg, pair_name, pair)
            if result.ok:
                await self._save_run_state(pair_name, cfg,
                                           pair["remote_path"], pair["local"])
            self._scope_noop[pair_name] = tree_noop
            return result

        scanned = {rel for rel, _target in dir_links}
        tree_quiet = self._in_sync_gate(pair_name, root_etag, root_err)
        links_quiet = not any(("link", pair_name, rel) in self._dirty
                              for rel in scanned)
        if tree_quiet and links_quiet:
            log.log("pair {!r}: nothing changed locally or on the server "
                    "since the last sync; skipped".format(pair_name),
                    pair=pair_name)
            return RunResult(True, 0, 0)
        run_tree = not tree_quiet
        tree_noop = self._provably_empty(pair_name, root_etag, root_err)
        # the tree run depends only on the root probe: start it now, so the
        # per-link probes below overlap with it instead of delaying it
        tree_task = (asyncio.create_task(
            self._tree_run(cfg, pair_name, pair))
            if run_tree else None)

        to_run = []
        if dir_links:
            probed = not root_cloud_quiet
            if probed:
                probes = await asyncio.gather(*(
                    self._probe(cfg, symlinks.remote_join(
                        pair["remote_path"], rel))
                    for rel, _target in dir_links))
            else:
                probes = [(None, None)] * len(dir_links)
            for (rel, _target), (etag, err) in zip(dir_links, probes):
                link_scope = ("link", pair_name, rel)
                if self._in_sync_gate(link_scope, etag, err,
                                      root_quiet=not probed):
                    log.log("symlink {!r}: unchanged since the last sync; "
                            "skipped".format(rel), pair=pair_name)
                else:
                    to_run.append((rel, etag, err))

        tasks = [tree_task] if tree_task is not None else []
        tasks.extend(self._run_link(pair_name, rel, pair, probed=(etag, err),
                                    root_quiet=root_cloud_quiet)
                     for rel, etag, err in to_run)
        outcomes = await asyncio.gather(*tasks) if tasks else []
        # one protocol: every outcome is a RunResult, the tree's first
        tree_result = outcomes.pop(0) if run_tree else RunResult(True, 0, 0)
        runs = tree_result.runs + sum(r.runs for r in outcomes)
        n_failed = sum(1 for r in [tree_result, *outcomes] if not r.ok)
        # the tree's state save waits for the gather: its post-run root
        # probe must see the etags the link runs' uploads propagated up
        # to the pair root — one probe, no re-probe after the fan-out
        if run_tree and tree_result.ok:
            await self._save_run_state(pair_name, cfg,
                                       pair["remote_path"], pair["local"])
        pair_noop = not run_tree or tree_noop
        for rel, _etag, _err in to_run:
            noop = self._scope_noop.pop(("link", pair_name, rel), False)
            pair_noop = pair_noop and noop
        self._scope_noop[pair_name] = pair_noop
        return RunResult(tree_result.ok and n_failed == 0, runs, n_failed)

    async def _tree_run(self, cfg, pair_name, pair):
        """One tree run: spawn the client, a RunResult — ok, runs 1,
        failed 1 when the client failed. A failure drops the pair's state,
        so the next full request retries the tree. The successful run's
        state save belongs to the CALLER (_run_pair): in a fan-out it must
        wait for the gather — the link runs' uploads propagate their etags
        up to the pair root, so the post-run root probe inside
        _save_run_state has to see them all (sync-engine.md).
        """
        ok = await self._spawn_sync(cfg, pair_name,
                                    pair["local"], pair["remote_path"],
                                    pair["local"])
        if not ok:
            self._drop_run_state(pair_name)
            return RunResult(False, 1, 1)
        return RunResult(True, 1, 0)

    def _covers_clean(self, scope):
        """The local half of both decisions: the watcher covers the local
        side (watch tree armed, complete and switched on) and nothing
        changed locally since the last sync."""
        return self._covers() and scope not in self._dirty

    def _quiet_against(self, scope, etag, err, refs):
        """The full quiet predicate behind _in_sync_gate and
        _provably_empty: the local half plus a clean probe whose etag
        matches ``refs`` for the scope."""
        return (self._covers_clean(scope) and err is None
                and etag is not None and etag == refs.get(scope))

    def _in_sync_gate(self, scope, etag, err, root_quiet=False):
        """True when the scope is provably in sync and can be skipped: the
        watcher proves the local side while its watch tree is armed,
        complete and switched on, and the cloud etag matches the last run's
        baseline. A link the fan-out never probed (``root_quiet``: the
        quiet root proved its folder unchanged) skips on its baseline
        alone. Without that coverage every full request runs unfiltered."""
        if root_quiet:
            return (self._covers_clean(scope)
                    and self._baselines.get(scope) is not None)
        return self._quiet_against(scope, etag, err, self._baselines)

    def _provably_empty(self, scope, etag, err, root_quiet=False):
        """True when a run had provably nothing to sync: the watcher covers
        the local side, nothing local changed since the last sync, and the
        cloud etag matches the post-run warning reference. An unprobed link
        (``root_quiet``: the quiet root proved its folder unchanged) leans
        on the root's quietness instead of an etag comparison — the same
        assumption the quiet-pair skip makes. The run still happens (the
        skip gate is untouched) — only the pair's notification can go quiet
        on it (sync-engine.md)."""
        if root_quiet:
            return self._covers_clean(scope)
        return self._quiet_against(scope, etag, err, self._warn_refs)

    @staticmethod
    def _scope_pair_rel(scope):
        """(pair_name, rel) of one scope: a pair scope's rel is None."""
        return (scope[1], scope[2]) if isinstance(scope, tuple) else (scope, None)

    @staticmethod
    def _scope_where(pair_name, rel):
        """A warning's subject label: 'symlink {rel}' or 'pair {name}'."""
        return ("symlink {!r}".format(rel) if rel is not None
                else "pair {!r}".format(pair_name))

    def _warn_both_sides(self, scope, etag, err):
        """The both-sides warning: the server moved since the last sync's
        post-run reference AND the local side changed since the last sync —
        the sync may create conflicted copies. Warning-only: the skip
        decisions read the baseline, never this reference (sync-engine.md)."""
        warn_ref = self._warn_refs.get(scope)
        if (warn_ref is not None and err is None and etag is not None
                and etag != warn_ref and scope in self._dirty):
            pair_name, rel = self._scope_pair_rel(scope)
            where = self._scope_where(pair_name, rel)
            self._plugin.log_buffer.log(
                "{}: changed on the server and locally since the last sync; "
                "the sync may create conflicted copies".format(where),
                host="warning")

    async def _save_run_state(self, scope, cfg, remote_path, source):
        """Save the local state after a successful run: drop the scope's
        dirty mark, record the skip baseline AND the both-sides warning
        reference from ONE post-run probe — the server state the run left
        behind. A pre-run baseline predates the run's own upload (and, in
        a fan-out, the uploads running alongside it), so it goes stale the
        moment a run moves the cloud; the post-run probe is the state the
        next request's probe is compared against. No extra probe: the
        reference probe the warning already needed carries the baseline
        too. A failed or empty probe drops both — fail safe, the next full
        request re-decides with fresh probes — and then the conflicted
        copies the client may have left behind are detected. Returns the
        recorded etag (None when the probe failed): the link executor uses
        it to tell "the run uploaded" from "the run moved nothing"."""
        self._dirty.discard(scope)
        etag, err = await self._probe(cfg, remote_path)
        recorded = etag if err is None and etag is not None else None
        if recorded is not None:
            self._baselines[scope] = recorded
            self._warn_refs[scope] = recorded
        else:
            self._baselines.pop(scope, None)
            self._warn_refs.pop(scope, None)
        pair_name, rel = self._scope_pair_rel(scope)
        await self._detect_conflicts(pair_name, rel, source)
        return recorded

    def _drop_run_state(self, scope, remote_path=None):
        """Drop a failed scope's state: the baseline (the next full request
        retries it) and the warning reference. A symlink run's cloud folder
        may have been deleted server-side, so when ``remote_path`` is given
        its ensure-cache segments go too."""
        self._baselines.pop(scope, None)
        self._warn_refs.pop(scope, None)
        if remote_path is not None:
            self._forget_remote(remote_path)

    async def _probe(self, cfg, dav_path):
        """(etag, err) of one cloud folder."""
        return await in_executor(webdav.webdav_etag, cfg["url"], cfg["user"],
                                 cfg["password"], dav_path)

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
            log.log("skipping sync of {!r}: no local directory set yet"
                    .format(pair_name), pair=pair_name)
            return None
        return pair

    def _no_binary(self, pair_name):
        """True when sync cannot run; logs the missing binary each attempt."""
        if self.binary is not None:
            return False
        self._plugin.log_buffer.log(
            "cannot sync {!r}: nextcloudcmd not found".format(pair_name),
            pair=pair_name, host="warning")
        return True

    async def _run_link(self, pair_name, rel, row=None, probed=None,
                        root_quiet=False):
        """Sync ONE directory symlink: the link's real target to the matching
        cloud subfolder — the pair protocol narrowed to one link: probe the
        link's cloud folder, compare with the local state, run what is out
        of sync, save the new state. The single link executor: a standalone
        link scope (a watcher-driven link change, an echo re-check) and the
        pair fan-out both run through here. ``probed`` carries the pair
        protocol's gate probe of the link's cloud folder when it already
        made it (a quiet root skips the per-link probes); without it the
        link probes its own folder first. ``root_quiet`` True — the quiet
        root proved this folder unchanged without probing it — lets the
        notification-suppression decision lean on the root's quietness.

        A RunResult — a link that is gone, or the toggle is off, is
        RunResult(True, 0, 0): nothing to sync. Like every scope the probe
        feeds the both-sides warning; the state saved after the run comes
        from its own post-run probe (baseline + warning reference). When
        the run uploaded, the folder's etag moved the pair root's with it
        (Nextcloud propagates folder etags upward): one root probe then
        refreshes the pair's recorded root state, so the next full request
        skips instead of chasing the sync's own echo — but only when the
        pair already has a baseline, and never resurrecting a state a
        failed tree run or a config change dropped meanwhile. A real
        conflict is auto-resolved by the client and left as a
        "(conflicted copy ...)" file, which the post-run scan turns into a
        keep-local / keep-cloud choice."""
        cfg = self._plugin.config
        log = self._plugin.log_buffer
        pair = self._pair_row(pair_name, row)
        if pair is None:
            return RunResult(True, 0, 0)
        if not cfg["follow_symlinks"]:
            return RunResult(True, 0, 0)
        if self._no_binary(pair_name):
            return RunResult(False, 0, 1)
        link = os.path.join(pair["local"], rel)
        scope = ("link", pair_name, rel)
        if not os.path.islink(link) or not os.path.isdir(link):
            log.log("symlink {!r}: link vanished or changed; skipped".format(rel),
                    pair=pair_name, host="warning")
            self._dirty.discard(scope)
            self._warn_refs.pop(scope, None)
            return RunResult(True, 0, 0)
        target = os.path.realpath(link)
        sub_remote = symlinks.remote_join(pair["remote_path"], rel)
        if probed is None:
            etag, err = await self._probe(cfg, sub_remote)
        else:
            etag, err = probed
        self._warn_both_sides(scope, etag, err)
        self._scope_noop[scope] = self._provably_empty(
            scope, etag, err, root_quiet=root_quiet)
        log.log("symlink {!r}: syncing target {} -> cloud {!r}".format(
            rel, target, sub_remote), pair=pair_name)
        # a gate probe that returned an etag proved the cloud folder
        # exists, so the run skips its MKCOL ensure (MKCOL on an existing
        # folder is a no-op anyway; a 404 probe yields (None, None): no
        # etag, no ensure skip)
        if err is not None or etag is None:
            ok, merr = await self._ensure_remote_dirs(cfg, sub_remote)
            if not ok:
                log.log("symlink {!r}: {}".format(rel, merr),
                        pair=pair_name, host="warning")
                self._drop_run_state(scope)
                return RunResult(False, 1, 1)
        ok = await self._spawn_sync(cfg, pair_name, target, sub_remote, target)
        if not ok:
            self._drop_run_state(scope, sub_remote)
            return RunResult(False, 1, 1)
        saved = await self._save_run_state(scope, cfg, sub_remote, target)
        if (saved is not None and saved != etag and err is None
                and pair_name in self._baselines):
            # this run uploaded: the folder's etag moved, and with it the
            # pair root's (Nextcloud propagates folder etags upward). One
            # root probe refreshes the pair's recorded root state so the
            # next full request skips instead of chasing the sync's own
            # echo with a tree catch-up. The baseline check rides AFTER
            # the probe, with no await between check and write: a pair
            # state dropped meanwhile (a failed tree run, a config change)
            # is not resurrected, and a pair that never tree-synced keeps
            # its "no baseline" re-decision.
            root_etag, root_err = await self._probe(cfg, pair["remote_path"])
            if (root_err is None and root_etag is not None
                    and pair_name in self._baselines):
                self._baselines[pair_name] = root_etag
                self._warn_refs[pair_name] = root_etag
        return RunResult(True, 1, 0)

    async def _run_link_batch(self, group, batch):
        """Run a group of same-pair link scopes CONCURRENTLY — the fan-out
        the single-scope loop cannot express. The runs touch disjoint local
        targets and sibling cloud folders, so they overlap exactly like the
        pair-scope link runs do; the server queues whatever it cannot
        process at once. ``_echo_group`` covers every scope of the group
        until the post-gather drain, so each run's own writes — a remote
        change pulled into any target, say — route to the echo set instead
        of dirtying a re-sync. The group's results feed the pair's one
        cycle notification (``_flush_notify``); returns True when every
        run in the group succeeded."""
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
        for result, scope in zip(results, group):
            self._record_run(result, scope[1],
                             noop=self._scope_noop.pop(scope, False))
            all_ok = all_ok and result.ok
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

    def _record_run(self, result, pair_name, noop=False):
        """Bookkeeping for one completed scope: stamp a successful run's
        timestamp and aggregate the pair's failed runs and provably empty
        runs — the cycle's notification is one per pair
        (``_flush_notify``), not per scope. ``noop`` True marks a run that
        provably had nothing to sync; a pair's notification goes quiet
        only when EVERY run of the cycle was such a no-op."""
        if result.ok:
            self._plugin.status["last_sync_at"] = now_iso()
        if result.runs or result.failed:
            self._cycle_notify[pair_name] = (
                self._cycle_notify.get(pair_name, 0) + result.failed)
            if result.failed or not noop:
                self._cycle_noop[pair_name] = False
            else:
                self._cycle_noop.setdefault(pair_name, True)

    def _flush_notify(self):
        """Push ONE frontend notification per pair that ran this cycle: a
        pair's tree and link scopes aggregate into a single toast (ok
        False when any of the pair's runs failed). Skipped scopes never
        reach the accumulator, so they notify nothing; a pair whose runs
        were ALL provably empty — nothing dirty, the watcher covering,
        the probe matching the post-run warning reference — also stays
        silent, with one log line naming it. A pair that CREATED a
        conflict this cycle stays silent too — the conflict toast is its
        notification — unless a run failed, which always notifies. The
        runs themselves still happened (the skip gate is untouched);
        only the notification is suppressed (sync-engine.md)."""
        for pair_name in sorted(self._cycle_notify):
            if (pair_name in self._cycle_conflicted
                    and self._cycle_notify[pair_name] == 0):
                continue
            if self._cycle_noop.get(pair_name, False):
                self._plugin.log_buffer.log(
                    "pair {!r}: nothing to sync; no notification"
                    .format(pair_name), pair=pair_name)
                continue
            self._plugin.notify_synced(
                {"pair": pair_name, "ok": self._cycle_notify[pair_name] == 0})
        self._cycle_notify = {}
        self._cycle_noop = {}
        self._cycle_conflicted = set()

    async def _detect_conflicts(self, pair_name, rel, root):
        """Scan a finished run's source tree for the conflicted copies the
        client left behind and register the new ones; the frontend is
        notified once per detection batch (the payload count is the total
        pending). Unresolved conflicts are re-detected by later runs of
        the scope."""
        found = await in_executor(conflicts.scan_conflicts, root)
        if not found:
            return
        new = 0
        for path in found:
            key = (pair_name, rel, path)
            if key not in self._conflicts:
                self._conflicts[key] = root
                new += 1
        if not new:
            return
        # the conflict toast IS this cycle's notification: suppress the
        # pair's synced toast — "synced" on top of "action needed"
        # contradicts itself (the local version sits in the conflicted
        # copy until the user decides). A failed run still notifies.
        self._cycle_conflicted.add(pair_name)
        where = self._scope_where(pair_name, rel)
        self._plugin.log_buffer.log(
            "{}: {} conflicted file(s) — changed on the server and locally; "
            "choose keep-local or keep-cloud".format(where, new),
            host="warning")
        self._update_conflict_status()
        self._plugin.notify_conflicts({"count": len(self._conflicts)})

    def _update_conflict_status(self):
        self._plugin.set_status(conflicts=[
            {"pair": p, "rel": r, "path": path}
            for (p, r, path) in sorted(self._conflicts)])

    def resolve_conflicts(self, decisions):
        """Apply keep-local / keep-cloud decisions; (resolved, failed)
        lists of {pair, rel, path}. Keep-cloud deletes the conflicted copy
        (the server version already occupies the original name); keep-local
        renames it back over the downloaded version, dirty-marks the scope
        itself — the rename IS the local change, and the watcher's event
        for it can route to the echo set during the active window — and
        requests the scope, so the next run uploads the local version and
        the cycle notifies like any other sync. An unknown decision is
        ignored (the conflict was already resolved or never detected); a
        copy that vanished from disk (deleted outside the dialog) is
        dropped and reported resolved — there is nothing left to keep or
        discard, and the entry could never clear otherwise."""
        resolved, failed, resync = [], [], []
        for decision in decisions:
            pair_name = decision["pair"]
            rel = decision["rel"]
            path = decision["path"]
            keep = decision["keep"]
            key = (pair_name, rel, path)
            root = self._conflicts.pop(key, None)
            if root is None:
                continue
            if not os.path.exists(os.path.join(root, path)):
                self._plugin.log_buffer.log(
                    "conflict {!r} no longer exists; dropped".format(path),
                    pair=pair_name)
                resolved.append({"pair": pair_name, "rel": rel, "path": path})
                continue
            ok, err = conflicts.resolve(root, path, keep)
            if not ok:
                self._conflicts[key] = root
                failed.append({"pair": pair_name, "rel": rel, "path": path,
                               "error": err})
                self._plugin.log_buffer.log(
                    "conflict {!r} could not be resolved: {}".format(path, err),
                    pair=pair_name, host="warning")
                continue
            resolved.append({"pair": pair_name, "rel": rel, "path": path})
            self._plugin.log_buffer.log(
                "conflict {!r}: keeping the {} version".format(path, keep),
                pair=pair_name)
            if keep == "local":
                scope = (pair_name if rel is None
                         else ("link", pair_name, rel))
                resync.append(scope)
                # the rename IS the local change: dirty-mark the scope
                # itself. The watcher's event for it can land while the
                # scope is active and route to the echo set — hiding the
                # change from the gate and the provably-empty check, so
                # the upload would run and report the cycle provably
                # empty: silently, without the synced toast.
                self._dirty.add(scope)
        self._update_conflict_status()
        if resync:
            self.request(resync)
        return resolved, failed

    async def _ensure_remote_dirs(self, cfg, remote_path):
        """MKCOL the segments of a remote path not yet ensured this session;
        (ok, error). Each segment is reserved under the lock — exactly one
        run per session creates it — while the MKCOL round trips themselves
        run without the lock, so links with disjoint prefixes overlap."""
        async with self._ensure_lock:
            todo = [dav for dav in symlinks.dav_paths(remote_path)
                    if dav not in self._ensured_segments
                    and dav not in self._ensuring]
            loop = asyncio.get_running_loop()
            for dav in todo:
                self._ensuring[dav] = loop.create_future()
        for dav in todo:
            ok, err = await self._mkcol_segment(cfg, dav)
            if not ok:
                return False, err
        return True, None

    async def _mkcol_segment(self, cfg, dav):
        """MKCOL one reserved segment; (ok, error). A parent another run
        is still creating is awaited first — the server needs it to exist.
        A failed segment drops its reservation so the next sync retries;
        a created one stays in the session cache. The reservation's future
        resolves with the outcome so child runs waiting on it proceed or
        fail with the same error."""
        fut = self._ensuring[dav]
        parent_fut = (self._ensuring.get(dav.rsplit("/", 1)[0])
                      if "/" in dav else None)
        if parent_fut is not None:
            perr = await parent_fut
            if perr is not None:
                self._ensuring.pop(dav, None)
                fut.set_result(perr)
                return False, perr
        ok, err = await in_executor(symlinks.mkcol_segment, cfg, dav)
        self._ensuring.pop(dav, None)
        if ok:
            self._ensured_segments.add(dav)
            fut.set_result(None)
        else:
            fut.set_result(err)
        return ok, err

    async def _spawn_sync(self, cfg, pair_name, source, remote_path, filesystem):
        """One nextcloudcmd run: spawn, pump output, wait, kill on timeout.

        ``source`` is the directory to sync — always a real path, never a
        symlink (the client does not follow links). Returns True on exit 0.
        The single create_subprocess_exec call site. Conflicted copies are
        kept local (the client's own exclude rule) so the engine's
        detection + the user's keep-local / keep-cloud choice own them;
        they are never uploaded as extra server versions.
        """
        if self.binary is None:
            return False
        log = self._plugin.log_buffer
        argv = _sync_argv(self.binary, filesystem, remote_path, source,
                          cfg["url"])
        env = os.environ.copy()
        env["NC_USER"] = cfg["user"]
        env["NC_PASSWORD"] = cfg["password"]
        env["OWNCLOUD_UPLOAD_CONFLICT_FILES"] = "0"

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
        self._plugin.set_status(
            state=state,
            current_pair=(self.active[1] if isinstance(self.active, tuple)
                          else self.active),
            queued=len(self.pending))