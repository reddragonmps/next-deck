"""Next Deck backend — decky plugin entry point (class Plugin).

Syncs local folders with a Nextcloud server via nextcloudcmd: manual,
periodic or inotify-driven. The machinery lives in the backend/ package;
this module only wires the components and exposes the RPC surface.
Stdlib only; the only subprocess ever spawned is nextcloudcmd itself, and
credentials travel via environment, never argv.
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
from backend import webdav
from backend.config import ConfigError, ConfigStore
from backend.engine import SyncEngine
from backend.inotify_linux import Inotify
from backend.logring import LogBuffer
from backend.scheduler import Scheduler
from backend.watcher import InotifyWatcher


class Plugin:
    """decky plugin backend: lifecycle, RPC surface, component wiring."""

    def __init__(self, engine_binary=None):
        self._engine_binary = engine_binary

    async def _main(self):
        self.loop = asyncio.get_running_loop()

        settings_dir = decky.DECKY_PLUGIN_SETTINGS_DIR
        os.makedirs(settings_dir, exist_ok=True)

        self.log_buffer = LogBuffer(loop=self.loop)
        self.config_store = ConfigStore(os.path.join(settings_dir, "config.json"))
        self.config = self.config_store.load()
        self.status = {"state": "idle", "last_sync_at": None,
                       "current_pair": None, "queued": 0, "watcher": "off",
                       "gaming": False}

        uid = os.getuid()
        self.log_buffer.log(
            "plugin loaded (uid={} user={})".format(uid, pwd.getpwuid(uid).pw_name),
            host="info")

        self.engine = SyncEngine(self, binary=self._engine_binary)
        await self.engine.start()
        self.watcher = InotifyWatcher(self)
        await self.watcher.start()
        self.scheduler = Scheduler(self)
        await self.scheduler.start()

        self._sync_on_boot()
        self._log_platform_probe()

    def _sync_on_boot(self):
        if not self.config.get("sync_on_boot", True):
            return
        if not self.config["url"]:
            return
        pairs = [p["name"] for p in self.config["pairs"] if p["local"]]
        if not pairs:
            return
        self.log_buffer.log(
            "sync on boot: syncing {} pair(s)".format(len(pairs)), host="info")
        self.engine.request(pairs)

    def _log_platform_probe(self):
        """One greppable line with the per-target platform facts."""
        self.log_buffer.log(
            "platform probe: python={} arch={} libc={}".format(
                sys.version.split()[0], os.uname().machine,
                Inotify._libc_soname or "not loaded"), host="info")

    async def _unload(self):
        """Reverse construction order: zero tasks, readers and fds left."""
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

    def emit_status(self):
        """Push the current status snapshot as nextdeck/status."""
        st = self.status
        payload = {"state": st["state"], "last_sync_at": st["last_sync_at"],
                   "current_pair": st["current_pair"], "queued": st["queued"],
                   "watcher": st.get("watcher", "off"),
                   "gaming": st.get("gaming", False)}
        loop = getattr(self, "loop", None)
        if loop is not None and not loop.is_closed():
            try:
                loop.create_task(self._emit_status_event(payload))
            except RuntimeError:
                pass

    async def _emit_status_event(self, payload):
        await decky.emit("nextdeck/status", payload)

    def notify_synced(self, info):
        """Push a sync-completed notification to the frontend (toast)."""
        loop = getattr(self, "loop", None)
        if loop is not None and not loop.is_closed():
            try:
                loop.create_task(self._emit_synced_event(info))
            except RuntimeError:
                pass

    async def _emit_synced_event(self, info):
        await decky.emit("nextdeck/synced", info)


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
        self.engine.request(p["name"] for p in self.config["pairs"] if p["local"])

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
        candidate = copy.deepcopy(self.config)
        candidate["pairs"].append({"name": name, "local": "", "remote_path": ""})
        clean = self.config_store.save(candidate)
        self.config = clean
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
        candidate = copy.deepcopy(self.config)
        candidate["pairs"][idx].update(
            {k: v for k, v in patch.items()
             if k in ("name", "local", "remote_path")})
        clean = self.config_store.save(candidate)
        self.config = clean
        new = clean["pairs"][idx]
        if (new["name"] != old["name"]) or (new["local"] != old["local"]):
            await self.watcher.rebuild()
        self.log_buffer.log("pair {!r} updated".format(new["name"]),
                            pair=new["name"], host="info")

    async def remove_pair(self, idx):
        self._check_pair_index(idx)
        candidate = copy.deepcopy(self.config)
        removed = candidate["pairs"].pop(idx)
        clean = self.config_store.save(candidate)
        self.config = clean
        await self.watcher.rebuild()
        self.log_buffer.log("pair {!r} removed".format(removed["name"]),
                            pair=removed["name"], host="info")

    def _check_pair_index(self, idx):
        pairs = self.config["pairs"]
        if isinstance(idx, bool) or not isinstance(idx, int):
            raise ConfigError("Pair index must be an integer")
        if idx < 0 or idx >= len(pairs):
            raise ConfigError(
                "Pair index {} out of range ({} pair(s))".format(idx, len(pairs)))

    async def save_config(self, cfg):
        """Validate -> atomic write -> hot-swap everything.

        An empty password keeps the saved one. Sequence: persist, re-probe
        the binary, restart the scheduler with the new interval, rebuild the
        watch tree if pairs/watch_changes changed, emit status.
        """
        if isinstance(cfg, dict) and not cfg.get("password"):
            cfg = dict(cfg)
            cfg["password"] = self.config["password"]
        clean = self.config_store.save(cfg)
        old_pairs = self._pair_signature(self.config["pairs"])
        old_watch = self.config.get("watch_changes", True)
        old_follow = self.config.get("follow_symlinks", False)
        self.config = clean

        if getattr(self, "engine", None) is not None:
            self.engine.reprobe()
            self.engine.forget_ensured_dirs()
            self.engine.maybe_run()
        scheduler = getattr(self, "scheduler", None)
        if scheduler is not None:
            scheduler.restart()
        watcher = getattr(self, "watcher", None)
        if (watcher is not None
                and (self._pair_signature(clean["pairs"]) != old_pairs
                     or clean.get("watch_changes") != old_watch
                     or clean.get("follow_symlinks", False) != old_follow)):
            await watcher.rebuild()
        self.log_buffer.log("config saved", host="info")
        self.emit_status()

    @staticmethod
    def _pair_signature(pairs):
        return tuple((p["name"], p["local"], p["remote_path"]) for p in pairs)

    async def get_logs(self, since=0):
        """Lines with sequence >= since (clamped to the ring): {end, lines}."""
        return self.log_buffer.get_logs(since)

    async def browse_remote(self, path="/"):
        """Depth-1 listing of a cloud folder for the folder picker.

        Directories only; credentials come from the saved config and never
        leave the backend. Runs in the executor: urllib blocks.
        """
        cfg = self.config
        if not (cfg["user"] and cfg["password"] and cfg["url"]):
            raise ConfigError(
                "Save the server settings (user, password, URL) before browsing")
        loop = asyncio.get_running_loop()
        resolved, entries = await loop.run_in_executor(
            None, webdav.browse_sync, cfg, path)
        return {"path": resolved, "entries": entries}

    async def set_log_stream(self, enabled):
        """Open/close the log viewer: pings flow only while one is open."""
        self.log_buffer.set_log_stream(enabled)