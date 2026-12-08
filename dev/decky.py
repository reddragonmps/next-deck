"""Dev-only stand-in for decky-loader's ``decky`` module (NOT shipped).

Lets main.py run as an ordinary script on a dev machine. Honors the same env
vars the real module reads, with local-dev fallbacks. Reload this module to
re-resolve env (the test harness does, per test).
"""
import logging
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)
_DEV_DIR = os.path.join(_REPO_ROOT, ".dev")


def _env(name, fallback):
    return os.environ.get(name, "") or fallback


DECKY_USER = _env("DECKY_USER", os.getenv("USER", "dev"))
DECKY_USER_HOME = _env("DECKY_USER_HOME", os.path.expanduser("~"))
DECKY_HOME = _env("DECKY_HOME", os.path.join(_DEV_DIR, "home"))
DECKY_PLUGIN_SETTINGS_DIR = _env(
    "DECKY_PLUGIN_SETTINGS_DIR", os.path.join(_DEV_DIR, "settings"))
DECKY_PLUGIN_RUNTIME_DIR = _env(
    "DECKY_PLUGIN_RUNTIME_DIR", os.path.join(_DEV_DIR, "runtime"))
DECKY_PLUGIN_LOG_DIR = _env("DECKY_PLUGIN_LOG_DIR", os.path.join(_DEV_DIR, "logs"))
DECKY_PLUGIN_DIR = _env("DECKY_PLUGIN_DIR", _REPO_ROOT)
DECKY_PLUGIN_NAME = _env("DECKY_PLUGIN_NAME", "next-deck")
DECKY_PLUGIN_VERSION = _env("DECKY_PLUGIN_VERSION", "0.0.0")
DECKY_PLUGIN_AUTHOR = _env("DECKY_PLUGIN_AUTHOR", "")

logger = logging.getLogger("next-deck")
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("[%(asctime)s][%(levelname)s]: %(message)s"))
    logger.addHandler(_handler)
logger.setLevel(logging.INFO)


async def emit(event, *args):
    """Stand-in for decky.emit: print the event (no frontend in standalone)."""
    print("[decky-stub] emit {!r} args={!r}".format(event, args), flush=True)