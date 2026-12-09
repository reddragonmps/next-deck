"""Dev-only stand-in for decky-loader's ``decky`` module (NOT shipped).

Lets main.py run as an ordinary script on a dev machine: the backend only
reads the settings dir, the host logger and emit. Reload this module to
re-resolve the env (the test harness does, per test).
"""
import logging
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_DEV_DIR = os.path.join(os.path.dirname(_HERE), ".dev")

DECKY_PLUGIN_SETTINGS_DIR = (
    os.environ.get("DECKY_PLUGIN_SETTINGS_DIR", "")
    or os.path.join(_DEV_DIR, "settings"))

logger = logging.getLogger("next-deck")
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("[%(asctime)s][%(levelname)s]: %(message)s"))
    logger.addHandler(_handler)
logger.setLevel(logging.INFO)


async def emit(event, *args):
    """Stand-in for decky.emit: print the event (no frontend in standalone)."""
    print("[decky-stub] emit {!r} args={!r}".format(event, args), flush=True)