"""Inotify watcher: a recursive watch tree over the pairs' local roots.

Events route to the engine as scopes: a pair name for changes in the pair's
real tree, or a ("link", pair, rel) tuple for changes inside a directory
symlink's target — those sync only the changed symlink, not the whole pair.
Client-state files (sync journals) and conflict files ("(conflicted copy
...)" ) are filtered by name: the client excludes conflict files from
syncing itself, and the engine owns them through detection + the user's
keep-local / keep-cloud choice, so they never dirty a scope.

Close-write events are additionally filtered by CONTENT: a per-path sha256
cache tells "the file closed with bytes it already had" (an emulator
opening a save without writing) from a real change — the former never
dirty-marks a scope, so a game session with unchanged saves costs no sync.
The filter is content-exact and fails safe (uncached, unreadable or
oversized files always dirty-mark): it can only ever drop verified-no-op
events, never a change.
"""
import asyncio
import errno
import hashlib
import os

from backend import conflicts, symlinks
from backend.inotify_linux import Inotify


def inotify_limits():
    """Read /proc/sys/fs/inotify limits; raises OSError if unreadable."""
    values = []
    for path in ("/proc/sys/fs/inotify/max_user_watches",
                 "/proc/sys/fs/inotify/max_queued_events"):
        with open(path, "r") as fh:
            values.append(int(fh.read().strip()))
    return tuple(values)


_WATCH_MASK = (Inotify.IN_CREATE | Inotify.IN_DELETE | Inotify.IN_MOVED_FROM
               | Inotify.IN_MOVED_TO | Inotify.IN_MODIFY | Inotify.IN_ATTRIB
               | Inotify.IN_CLOSE_WRITE | Inotify.IN_DELETE_SELF
               | Inotify.IN_MOVE_SELF | Inotify.IN_ONLYDIR | Inotify.IN_DONT_FOLLOW)

_CLIENT_STATE_PREFIXES = (".nextcloudsync", ".owncloudsync", ".sync_", "._sync_",
                          ".csync_journal.db")

_CONTENT_HASH_MAX = 16 * 1024 * 1024


def _is_client_state_file(name):
    return any(name.startswith(p) for p in _CLIENT_STATE_PREFIXES)


class InotifyWatcher:
    """Recursive watch tree: one watch per directory, owner-set map.

    _wds is {wd: (path, set of pair names)} — a directory shared by overlapping
    pairs is ONE watch with O(1) event-to-pairs mapping. New subdirectories
    are watched on IN_CREATE|IN_ISDIR (a fresh directory symlink is caught by
    IN_CREATE plus an islink check — the kernel never sets IN_ISDIR for
    links); deleting/moving a watched dir drops its subtree. Events route
    through plugin.on_fs_change; IN_Q_OVERFLOW triggers a debounced full
    resync (the backstop for bursty activity).
    """

    def __init__(self, plugin):
        self._plugin = plugin
        self.ino = None
        self._wds = {}
        self._link_targets = {}
        self._link_wds = {}
        self._content_cache = {}
        self.available = True
        self._max_watches = None
        self._limit_hit = False
        self._loop = None

    async def start(self):
        self._loop = asyncio.get_running_loop()
        log = self._plugin.log_buffer
        try:
            max_w, max_q = inotify_limits()
        except OSError as exc:
            self.available = False
            log.log("inotify limits unreadable ({}); watcher disabled — "
                    "manual and periodic sync still work".format(exc), host="warning")
            self._set_watcher_status("unavailable")
            return
        self._max_watches = max_w
        log.log("inotify limits: max_user_watches={} max_queued_events={}".format(
            max_w, max_q))
        if not self._plugin.config["watch_changes"]:
            self._set_watcher_status("off")
            return
        await self._arm()

    async def _arm(self):
        """Create the inotify fd, register the reader, build the watch tree."""
        log = self._plugin.log_buffer
        try:
            self.ino = Inotify()
        except OSError as exc:
            self.available = False
            log.log("inotify_init1 failed ({}); watcher disabled — "
                    "manual and periodic sync still work".format(exc), host="warning")
            self._set_watcher_status("unavailable")
            return
        self._loop.add_reader(self.ino.fd, self._on_readable)
        self._limit_hit = False
        self._link_targets = {}
        self._link_wds = {}
        self._content_cache = {}
        for pair in self._plugin.config["pairs"]:
            if not pair["local"]:
                continue
            root = os.path.abspath(pair["local"])
            if not os.path.isdir(root):
                log.log("pair {!r}: local directory {} does not exist; no watches"
                        .format(pair["name"], root))
                continue
            if self._follows_symlinks():
                dir_links, _file_links, _broken = symlinks.scan_link_dirs(root)
                for rel, target in dir_links:
                    self._link_targets.setdefault(target, set()).add(
                        (pair["name"], rel))
            self._add_tree({pair["name"]}, root)
        if self._limit_hit:
            log.log("warning: inotify watch limit reached (max_user_watches={}); "
                    "{} directories watched — changes under unwatched dirs wait for "
                    "the next periodic or manual sync".format(
                        self._max_watches, len(self._wds)), host="warning")
        self._set_watcher_status("on" if self._wds else "off")

    async def _disarm(self):
        """Remove reader + all watches, close the fd."""
        ino = self.ino
        if ino is None:
            return
        if self._loop is not None:
            self._loop.remove_reader(ino.fd)
        for wd in list(self._wds):
            try:
                ino.rm_watch(wd)
            except OSError:
                pass
        self._wds.clear()
        self._link_wds.clear()
        ino.close()
        self.ino = None

    async def stop(self):
        await self._disarm()

    async def rebuild(self):
        """Re-arm from scratch with the current config's pairs."""
        was_armed = self.ino is not None
        if was_armed:
            await self._disarm()
        if self.available and self._plugin.config["watch_changes"]:
            await self._arm()
        elif was_armed:
            self._set_watcher_status("off")

    def _follows_symlinks(self):
        """The Config tab toggle: link targets are watched only when on."""
        return self._plugin.config["follow_symlinks"]

    def covers(self):
        """True when the watch tree proves the local side: armed, usable,
        watch limit not latched, watching on. The sync engine skips a scope
        on an unchanged etag only while this holds — without complete local
        coverage it runs every full request unfiltered."""
        return (self.ino is not None and self.available
                and not self._limit_hit
                and self._plugin.config["watch_changes"])

    def _add_tree(self, names, top):
        """Watch ``top`` and every real subdirectory under it. Shared
        ancestors across pairs resolve to the same wd; owner sets grow.
        Directory symlinks are never followed by the kernel (DONT_FOLLOW),
        so each link's target directory is watched on its own real path —
        that is where the saves actually live — while the follow-symlinks
        toggle is on."""
        stack = [top]
        queued = {top}
        while stack:
            if self._limit_hit:
                return
            path = stack.pop()
            if (self._max_watches is not None
                    and len(self._wds) >= self._max_watches):
                self._limit_hit = True
                return
            try:
                wd = self.ino.add_watch(path, _WATCH_MASK)
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    self._limit_hit = True
                    self._plugin.log_buffer.log(
                        "inotify watch limit reached ({}); {} not watched"
                        .format(exc, path), host="warning")
                    return
                self._plugin.log_buffer.log(
                    "cannot watch {}: {} (skipped)".format(path, exc),
                    host="warning")
                continue
            existing = self._wds.get(wd)
            if existing is None:
                self._wds[wd] = (path, set(names))
                ctx = self._link_ctx_for(path)
                if ctx:
                    self._link_wds[wd] = ctx
            else:
                _root, owners = existing
                owners.update(names)
            try:
                with os.scandir(path) as it:
                    entries = list(it)
            except OSError as exc:
                self._plugin.log_buffer.log(
                    "cannot scan {}: {} (skipped)".format(path, exc))
                entries = []
            for e in entries:
                if e.is_dir(follow_symlinks=False):
                    child = e.path
                elif (self._follows_symlinks() and e.is_symlink()
                        and e.is_dir(follow_symlinks=True)):
                    child = os.path.realpath(e.path)
                else:
                    continue
                if child not in queued:
                    queued.add(child)
                    stack.append(child)

    def _link_ctx_for(self, path):
        """Link contexts whose target is ``path`` itself or an ancestor of
        it — every watch at or under a link target carries that context."""
        ctx = []
        for target, entries in self._link_targets.items():
            if (path == target
                    or path.startswith(target.rstrip(os.sep) + os.sep)):
                ctx.extend(entries)
        return ctx

    def _pair_root(self, name):
        for p in self._plugin.config["pairs"]:
            if p["name"] == name and p["local"]:
                return os.path.abspath(p["local"])
        return None

    def _register_link(self, owners, link_path):
        """Record a directory symlink found while watching: its target is
        mapped to (pair, root-relative path) for every owning pair whose
        tree contains the link."""
        target = os.path.realpath(link_path)
        for owner in owners:
            root = self._pair_root(owner)
            if root and (link_path == root
                         or link_path.startswith(root + os.sep)):
                self._link_targets.setdefault(target, set()).add(
                    (owner, os.path.relpath(link_path, root)))

    def _scopes_for(self, wd, owners):
        """Event routing: watches under a link target route to that link's
        scope (only the changed symlink syncs); the rest route pair-level."""
        ctx = self._link_wds.get(wd)
        if not ctx:
            return set(owners)
        ctx_pairs = {pair for pair, _rel in ctx}
        scopes = {("link", pair, rel) for pair, rel in ctx}
        scopes.update(o for o in owners if o not in ctx_pairs)
        return scopes

    def _drop_watches_under(self, path):
        """Drop ``path``'s watch plus every descendant watch, and evict the
        content-cache entries under ``path`` — file-level DELETE/MOVED_FROM
        eviction never sees files inside a dropped subtree, so without
        this their entries would linger until the next watch-tree rebuild."""
        prefix = path.rstrip(os.sep) + os.sep
        victims = [wd for wd, (p, _owners) in list(self._wds.items())
                   if p == path or p.startswith(prefix)]
        if not victims:
            return
        stale = [key for key in self._content_cache if key.startswith(prefix)]
        for key in stale:
            del self._content_cache[key]
        for wd in victims:
            del self._wds[wd]
            self._link_wds.pop(wd, None)
            try:
                self.ino.rm_watch(wd)
            except OSError:
                pass
        self._plugin.log_buffer.log(
            "dropped {} watch(es) under {} (directory deleted or moved)".format(
                len(victims), path), host="warning")

    def _on_readable(self):
        changed = self.drain()
        if changed:
            self._plugin.on_fs_change(changed)

    def drain(self):
        """Handle everything queued right now; return the pairs it touched.

        Called by the reader callback and by the sync engine right after a
        run exits (draining while ``active`` still marks routes the run's own
        writes to the echo set).
        """
        changed = set()
        for wd, mask, name in self.ino.read():
            try:
                touched = self._handle_event(wd, mask, name)
                if touched:
                    changed |= touched
            except Exception as exc:
                self._plugin.log_buffer.log(
                    "event handler error: {!r}".format(exc), host="warning")
        return changed

    def _content_unchanged(self, path):
        """True when ``path``'s content hashes to the last observed value —
        a close-write that changed nothing (an emulator opening a save file
        without writing to it). The cache is per-path content state,
        refreshed on every observed close-write; uncached, unreadable and
        oversized files are never filtered — the over-sync direction is
        safe, a wrongly-dropped change is not."""
        try:
            if os.path.getsize(path) > _CONTENT_HASH_MAX:
                return False
            with open(path, "rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
        except OSError:
            return False
        known = self._content_cache.get(path)
        self._content_cache[path] = digest
        return known == digest

    def _handle_event(self, wd, mask, name):
        if mask & Inotify.IN_Q_OVERFLOW:
            return self._on_overflow()
        if mask & Inotify.IN_IGNORED:
            self._wds.pop(wd, None)
            self._link_wds.pop(wd, None)
            return set()
        if name and (_is_client_state_file(name)
                     or conflicts.is_conflict_name(name)):
            return set()
        entry = self._wds.get(wd)
        if entry is None:
            return set()
        path, owners = entry
        if mask & (Inotify.IN_DELETE_SELF | Inotify.IN_MOVE_SELF):
            scopes = self._scopes_for(wd, owners)
            self._drop_watches_under(path)
            return scopes
        if name and mask & Inotify.IN_ISDIR:
            child = os.path.join(path, name)
            if mask & (Inotify.IN_CREATE | Inotify.IN_MOVED_TO):
                self._add_tree(set(owners), child)
            elif mask & (Inotify.IN_MOVED_FROM | Inotify.IN_DELETE):
                self._drop_watches_under(child)
        elif name and mask & (Inotify.IN_CREATE | Inotify.IN_MOVED_TO):
            child = os.path.join(path, name)
            if self._follows_symlinks() and os.path.islink(child):
                try:
                    if os.path.isdir(child):
                        self._register_link(owners, child)
                        self._add_tree(set(owners), os.path.realpath(child))
                except OSError:
                    pass
        if name and mask & Inotify.IN_CLOSE_WRITE:
            if self._content_unchanged(os.path.join(path, name)):
                return set()
        if name and mask & (Inotify.IN_DELETE | Inotify.IN_MOVED_FROM):
            self._content_cache.pop(os.path.join(path, name), None)
        return self._scopes_for(wd, owners)

    def _on_overflow(self):
        """Events were lost -> debounced full resync of all pairs."""
        self._plugin.log_buffer.log(
            "inotify queue overflow; scheduling a full resync of all pairs",
            host="warning")
        names = {p["name"] for p in self._plugin.config["pairs"] if p["local"]}
        if names:
            self._plugin.on_fs_change(names)
        return set()

    def _set_watcher_status(self, mode):
        """status["watcher"] is on | off | unavailable (frontend hint)."""
        self._plugin.status["watcher"] = mode
        self._plugin.emit_status()