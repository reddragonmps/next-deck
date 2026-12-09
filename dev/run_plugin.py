"""Run main.py outside decky-loader, the way decky-loader loads it.

Usage:  python3 dev/run_plugin.py [hold_seconds=5]
Exit 0 = clean load + unload.
"""
import asyncio
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)   # dev-only decky stub (not shipped)

from harness import load_main


async def run(hold):
    plugin = load_main().Plugin()
    await plugin._main()
    print("[harness] loaded; holding loop for {:.1f}s".format(hold), flush=True)
    try:
        await asyncio.sleep(hold)
    finally:
        await plugin._unload()
    print("[harness] unloaded cleanly", flush=True)


if __name__ == "__main__":
    hold = float(sys.argv[1]) if len(sys.argv) > 1 else 5.0
    try:
        asyncio.run(run(hold))
    except Exception as exc:
        print("[harness] FAILED: {!r}".format(exc), file=sys.stderr, flush=True)
        raise SystemExit(1)