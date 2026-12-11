"""Next Deck backend — decky plugin entry point (class Plugin).

Syncs local folders with a Nextcloud server via nextcloudcmd: manual,
periodic, on device wake, at boot or inotify-driven. The machinery lives
in the backend/ package; this module only wires the components and exposes
the RPC surface. Stdlib only; the only subprocess ever spawned is
nextcloudcmd itself, and credentials travel via environment, never argv.
"""
import asyncio
import copy
import os
import pwd
import sys

_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
if _PLUGIN_DIR not in sys.path:
    sys.path.insert(0, _PLUGIN_DIR)

import decky
from backend import conflicts, emit, in_executor, network, webdav
from backend.config import ConfigError, ConfigStore
from backend.engine import SyncEngine
from backend.logring import LogBuffer
from backend.scheduler import Scheduler, WakeSync
from backend.watcher import InotifyWatcher


class Plugin:
    """decky plugin backend: lifecycle, RPC surface, component wiring."""

    async def _main(self):
        self.loop = asyncio.get_running_loop()

        settings_dir = decky.DECKY_PLUGIN_SETTINGS_DIR
        os.makedirs(settings_dir, exist_ok=True)

        self.log_buffer = LogBuffer(loop=self.loop)
        self.config_store = ConfigStore(os.path.join(settings_dir, "config.json"))
        self.config = self.config_store.load()
        self.status = {"state": "idle", "last_sync_at": None,
                       "current_pair": None, "queued": 0, "watcher": "off",
                       "gaming": False, "conflicts": []}

        uid = os.getuid()
        self.log_buffer.log(
            "plugin loaded (uid={} user={})".format(uid, pwd.getpwuid(uid).pw_name),
            host="info")

        self.engine = SyncEngine(self)
        await self.engine.start()
        self.watcher = InotifyWatcher(self)
        await self.watcher.start()
        self.scheduler = Scheduler(self)
        await self.scheduler.start()
        self.wake = WakeSync(self)
        await self.wake.start()
        self.route_listener = network.RouteListener(self)
        await self.route_listener.start()

        self._sync_on_boot()

    def complete_pair_names(self):
        """The names of the pairs that have a local directory set — the
        scopes every bulk trigger (boot, periodic, wake, overflow, "Sync
        now") syncs."""
        return [p["name"] for p in self.config["pairs"] if p["local"]]

    def _sync_on_boot(self):
        if not self.config["sync_on_boot"] or not self.config["url"]:
            return
        pairs = self.complete_pair_names()
        if not pairs:
            return
        self.log_buffer.log(
            "sync on boot: syncing {} pair(s)".format(len(pairs)), host="info")
        self.engine.request(pairs)

    async def _unload(self):
        """Reverse construction order: zero tasks, readers and fds left."""
        route_listener = getattr(self, "route_listener", None)
        if route_listener is not None:
            route_listener.stop()
        wake = getattr(self, "wake", None)
        if wake is not None:
            wake.stop()
        scheduler = getattr(self, "scheduler", None)
        if scheduler is not None:
            scheduler.stop()
        watcher = getattr(self, "watcher", None)
        if watcher is not None:
            await watcher.stop()
        engine = getattr(self, "engine", None)
        if engine is not None:
            await engine.stop()
        buffer = getattr(self, "log_buffer", None)
        if buffer is not None:
            buffer.log("plugin unloaded", host="info")
        decky.logger.info("Next Deck unloaded")

    def on_fs_change(self, names):
        """Watcher -> engine routing point."""
        self.engine.on_fs_change(names)

    def set_status(self, **fields):
        """Merge status fields and push the snapshot as nextdeck/status.

        Every component updates its fields here instead of re-emitting
        the snapshot itself; the one exception is the engine stamping
        last_sync_at directly per successful run (routing that through
        here would emit a status per run instead of per cycle).
        """
        self.status.update(fields)
        emit(self.loop, "nextdeck/status", dict(self.status))

    def notify_synced(self, info):
        """Push a sync-completed notification to the frontend (toast)."""
        emit(self.loop, "nextdeck/synced", info)

    def notify_conflicts(self, info):
        """Push a conflict-detection notification to the frontend (toast)."""
        emit(self.loop, "nextdeck/conflicts", info)

    async def get_state(self):
        """Config + status snapshot for the frontend's initial render.

        The password never leaves the backend: the frontend sees
        password_set only, and save_config treats an empty password as
        "keep the saved one".
        """
        out = copy.deepcopy(self.config)
        out.pop("password", None)
        out["password_set"] = bool(self.config["password"])
        return {"config": out, "status": dict(self.status),
                "home_dir": os.path.expanduser("~")}

    async def sync_now(self):
        """Request every complete pair (the worker restores config order)."""
        self.engine.request(self.complete_pair_names())

    async def get_conflicts(self):
        """The pending conflict files (pairs changed on both the server and
        locally) for the resolve dialog."""
        return {"conflicts": [dict(c) for c in self.status["conflicts"]]}

    async def resolve_conflicts(self, decisions):
        """Apply keep-local / keep-cloud decisions for conflicted files."""
        if not isinstance(decisions, list):
            raise ConfigError("Decisions must be a list")
        clean = []
        for d in decisions:
            if (not isinstance(d, dict)
                    or not isinstance(d.get("pair"), str)
                    or not (d.get("rel") is None or isinstance(d.get("rel"), str))
                    or not isinstance(d.get("path"), str)
                    or d.get("keep") not in ("local", "cloud")):
                raise ConfigError(
                    "Each decision needs pair (string), rel (string or null), "
                    "path (string) and keep (local|cloud)")
            if not conflicts.is_relative_safe(d["path"]) or (
                    d["rel"] is not None
                    and not conflicts.is_relative_safe(d["rel"])):
                raise ConfigError(
                    "rel and path must stay inside the pair folder: relative "
                    "paths, never absolute, no '..' segments")
            clean.append({"pair": d["pair"], "rel": d["rel"],
                          "path": d["path"], "keep": d["keep"]})
        resolved, failed = self.engine.resolve_conflicts(clean)
        return {"resolved": resolved, "failed": failed}

    async def set_game_running(self, running):
        """Frontend game-session signal: Steam's app-lifetime
        notifications (src/lib/gameSessions.ts) pushed as running/not.
        Feeds the engine's game gate."""
        if not isinstance(running, bool):
            raise ConfigError("Game-running state must be a boolean")
        self.engine.set_game_frontend(running)

    async def add_pair(self, name):
        """Create an empty pair row; inert until filled in via update_pair."""
        if not isinstance(name, str):
            raise ConfigError("Pair name is required (non-empty)")
        clean = self._commit_config(
            lambda c: c["pairs"].append({"name": name, "local": "",
                                         "remote_path": ""}))
        pair = clean["pairs"][-1]
        self.log_buffer.log("pair {!r} added".format(pair["name"]),
                            pair=pair["name"], host="info")
        return dict(pair)

    async def update_pair(self, idx, patch):
        """Apply a field patch (name/local/remote_path) to pair idx.

        A changed local path or name swaps the watch tree for that pair.
        """
        self._check_pair_index(idx)
        if not isinstance(patch, dict):
            raise ConfigError("Patch must be an object")
        old = self.config["pairs"][idx]
        fields = {k: v for k, v in patch.items()
                  if k in ("name", "local", "remote_path")}
        self._commit_config(lambda c: c["pairs"][idx].update(fields))
        new = self.config["pairs"][idx]
        if (new["name"] != old["name"]) or (new["local"] != old["local"]):
            await self.watcher.rebuild()
        self.engine.invalidate_sync_state(old["name"])
        if new["name"] != old["name"]:
            self.engine.invalidate_sync_state(new["name"])
        self.log_buffer.log("pair {!r} updated".format(new["name"]),
                            pair=new["name"], host="info")

    async def remove_pair(self, idx):
        self._check_pair_index(idx)
        removed = self.config["pairs"][idx]
        self._commit_config(lambda c: c["pairs"].pop(idx))
        await self.watcher.rebuild()
        self.engine.invalidate_sync_state(removed["name"])
        self.log_buffer.log("pair {!r} removed".format(removed["name"]),
                            pair=removed["name"], host="info")

    def _check_pair_index(self, idx):
        pairs = self.config["pairs"]
        if isinstance(idx, bool) or not isinstance(idx, int):
            raise ConfigError("Pair index must be an integer")
        if idx < 0 or idx >= len(pairs):
            raise ConfigError(
                "Pair index {} out of range ({} pair(s))".format(idx, len(pairs)))

    def _commit_config(self, mutate):
        """The single config-mutation path: deepcopy the config, apply
        ``mutate``, validate + persist, then commit memory. ConfigStore
        validates before writing, so an invalid mutation raises ConfigError
        and the in-memory config is never replaced."""
        candidate = copy.deepcopy(self.config)
        mutate(candidate)
        clean = self.config_store.save(candidate)
        self.config = clean
        return clean

    async def save_config(self, cfg):
        """Validate -> atomic write -> hot-swap everything.

        An empty password keeps the saved one. Sequence: persist, re-probe
        the binary, restart the scheduler and the wake detector with the
        new settings, rebuild the watch tree if pairs, watch_changes or
        follow_symlinks changed, emit status.
        """
        if isinstance(cfg, dict) and not cfg.get("password"):
            cfg = dict(cfg)
            cfg["password"] = self.config["password"]
        clean = self.config_store.save(cfg)
        old_pairs = self._pair_signature(self.config["pairs"])
        old_watch = self.config["watch_changes"]
        old_follow = self.config["follow_symlinks"]
        self.config = clean

        engine = getattr(self, "engine", None)
        if engine is not None:
            engine.reprobe()
            engine.forget_ensured_dirs()
            engine.invalidate_sync_state()
            engine.maybe_run()
        scheduler = getattr(self, "scheduler", None)
        if scheduler is not None:
            scheduler.restart()
        wake = getattr(self, "wake", None)
        if wake is not None:
            wake.restart()
        watcher = getattr(self, "watcher", None)
        if (watcher is not None
                and (self._pair_signature(clean["pairs"]) != old_pairs
                     or clean["watch_changes"] != old_watch
                     or clean["follow_symlinks"] != old_follow)):
            await watcher.rebuild()
        self.log_buffer.log("config saved", host="info")
        self.set_status()

    @staticmethod
    def _pair_signature(pairs):
        return tuple((p["name"], p["local"], p["remote_path"]) for p in pairs)

    async def get_logs(self, since=0):
        """Lines with sequence >= since (clamped to the ring): {end, lines}."""
        return self.log_buffer.get_logs(since)

    async def browse_remote(self, path="/"):
        """Depth-1 listing of a cloud folder for the folder picker.

        Directories only; credentials come from the saved config and never
        leave the backend.
        """
        cfg = self.config
        if not (cfg["user"] and cfg["password"] and cfg["url"]):
            raise ConfigError(
                "Save the server settings (user, password, URL) before browsing")
        resolved, entries = await in_executor(webdav.browse_sync, cfg, path)
        return {"path": resolved, "entries": entries}

    async def set_log_stream(self, enabled):
        """Open/close the log viewer: pings flow only while one is open."""
        self.log_buffer.set_log_stream(enabled)