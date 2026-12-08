"""Config validation and atomic persistence (config.json, mode 0600)."""
import json
import os
import tempfile
from datetime import datetime
from urllib.parse import urlparse

import decky


class ConfigError(ValueError):
    """Invalid config; the message is user-facing (frontend toast)."""


INTERVAL_UNITS = {"s": 1, "m": 60, "h": 3600}


def _default_config():
    return {
        "user": "",
        "password": "",
        "url": "",
        "sync_interval_value": 15,
        "sync_interval_unit": "m",
        "watch_changes": True,
        "follow_symlinks": False,
        "sync_on_boot": True,
        "pause_sync_on_game": True,
        "pairs": [],
    }


def validate_config(cfg):
    """Validate a raw config dict; return a normalized copy or raise.

    The single validation point: every persisting RPC builds a candidate and
    lets ConfigStore.save() validate here, so memory is only committed after
    validation passes. Unknown keys are ignored (forward compatible).
    """
    if not isinstance(cfg, dict):
        raise ConfigError("Config must be an object")
    out = {}

    user = cfg.get("user", "")
    if not isinstance(user, str) or not user.strip():
        raise ConfigError("User is required (non-empty)")
    out["user"] = user

    password = cfg.get("password", "")
    if not isinstance(password, str):
        raise ConfigError("Password must be a string")
    out["password"] = password

    url = cfg.get("url", "")
    if not isinstance(url, str) or not url.strip():
        raise ConfigError("Server URL is required (non-empty)")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigError("Server URL must be an http(s)://host address")
    if parsed.path.endswith("/"):
        raise ConfigError("Server URL must not end with '/'")
    if "remote" in [s for s in parsed.path.split("/") if s]:
        raise ConfigError("Use the server URL only — do not include a /remote/... endpoint")
    out["url"] = url

    value = cfg.get("sync_interval_value", 15)
    unit = cfg.get("sync_interval_unit", "m")
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or (isinstance(value, float) and not float(value).is_integer())):
        raise ConfigError("Sync interval must be a whole number")
    value = int(value)
    if unit not in INTERVAL_UNITS:
        raise ConfigError('Sync interval unit must be "s", "m" or "h"')
    if value * INTERVAL_UNITS[unit] < 1:
        raise ConfigError("Sync interval must be at least 1 second")
    out["sync_interval_value"] = value
    out["sync_interval_unit"] = unit

    watch_changes = cfg.get("watch_changes", True)
    if not isinstance(watch_changes, bool):
        raise ConfigError('"Sync on directory change" must be a boolean')
    out["watch_changes"] = watch_changes

    follow_symlinks = cfg.get("follow_symlinks", False)
    if not isinstance(follow_symlinks, bool):
        raise ConfigError('"Follow symlinks" must be a boolean')
    out["follow_symlinks"] = follow_symlinks

    sync_on_boot = cfg.get("sync_on_boot", True)
    if not isinstance(sync_on_boot, bool):
        raise ConfigError('"Sync on boot" must be a boolean')
    out["sync_on_boot"] = sync_on_boot

    pause_sync_on_game = cfg.get("pause_sync_on_game", True)
    if not isinstance(pause_sync_on_game, bool):
        raise ConfigError('"Pause sync during gameplay" must be a boolean')
    out["pause_sync_on_game"] = pause_sync_on_game

    pairs_in = cfg.get("pairs", [])
    if not isinstance(pairs_in, list):
        raise ConfigError("Pairs must be a list")
    seen = set()
    pairs_out = []
    for i, pair in enumerate(pairs_in):
        w = "Pair {}".format(i + 1)
        if not isinstance(pair, dict):
            raise ConfigError("{}: entry must be an object".format(w))
        name = pair.get("name", "")
        local = pair.get("local", "")
        remote_path = pair.get("remote_path", "")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("{}: name is required (non-empty)".format(w))
        if name in seen:
            raise ConfigError("Pair names must be unique ({!r} used twice)".format(name))
        seen.add(name)
        if not isinstance(local, str):
            raise ConfigError("{} ({}): local path must be a string".format(w, name))
        if local != "" and not os.path.isabs(local):
            raise ConfigError("{} ({}): local path must be an absolute path".format(w, name))
        if not isinstance(remote_path, str):
            raise ConfigError("{} ({}): remote path must be a string".format(w, name))
        if remote_path != "" and not remote_path.startswith("/"):
            raise ConfigError("{} ({}): remote path must start with '/' (e.g. /Documents)"
                              .format(w, name))
        local = os.path.realpath(local) if local else ""
        pairs_out.append({"name": name, "local": local, "remote_path": remote_path})
    out["pairs"] = pairs_out
    return out


class ConfigStore:
    """config.json in the plugin dir: atomic writes (tmp + os.replace), 0600."""

    def __init__(self, path):
        self.path = path

    @staticmethod
    def defaults():
        return _default_config()

    def load(self):
        """Stored config, or defaults on a fresh install.

        A corrupt file is quarantined next to it so a bad write can never
        brick plugin startup.
        """
        if not os.path.exists(self.path):
            return self.defaults()
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                cfg = validate_config(json.load(fh))
        except (OSError, ValueError):
            quarantine = "{}.corrupt-{}".format(
                self.path, datetime.now().strftime("%Y%m%d-%H%M%S"))
            try:
                os.replace(self.path, quarantine)
            except OSError:
                pass
            decky.logger.error("config.json unreadable; moved to %s; using defaults",
                               quarantine)
            return self.defaults()
        return cfg

    def save(self, cfg):
        """Validate (the single point), then write atomically.

        Raises ConfigError before touching the filesystem on invalid input,
        so callers commit memory only after a successful save.
        """
        clean = validate_config(cfg)
        directory = os.path.dirname(os.path.abspath(self.path))
        fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(clean, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return clean