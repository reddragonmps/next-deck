"""Shared dev-test infrastructure (dev-only, NOT shipped).

One home for what the harnesses used to duplicate: the fresh main.py
loader, the transcript helpers, the wait loop, the live-server WebDAV
wrapper, the live-harness pass/fail reporter, and the live plugin launch
sequence. Stdlib only; nothing here imports the backend at module level —
load_main() is the gateway to the backend, so each consumer controls when
it loads.
"""
import asyncio
import base64
import importlib
import importlib.util
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FAKE = os.path.join(HERE, "fake_nextcloudcmd.py")


def load_main():
    """Fresh main + backend modules: main.py is re-executed per test, and
    cached backend modules would leak monkeypatches between tests."""
    for name in [n for n in sys.modules
                 if n == "backend" or n.startswith("backend.")]:
        del sys.modules[name]
    path = os.path.join(ROOT, "main.py")
    spec = importlib.util.spec_from_file_location("nextdeck_main", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # tests patch the backend modules through main's namespace
    for name in ("engine", "nextcloudcmd", "network", "symlinks", "watcher",
                 "webdav"):
        setattr(module, name, importlib.import_module("backend." + name))
    return module


async def wait_until(fn, timeout=10.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        await asyncio.sleep(interval)
    return fn()


def read_transcript(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def remote_of(rec):
    return rec["argv"][rec["argv"].index("--path") + 1]


def source_of(rec):
    return rec["argv"][-2]


_failures = []


def check(name, cond, detail=None):
    status = "PASS" if cond else "FAIL"
    print("[{}] {}{}".format(status, name,
                             (" — " + str(detail)) if detail is not None else ""))
    if not cond:
        _failures.append(name)


def failures():
    return _failures


def load_cfg(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


class LiveServer:
    """Thin urllib wrapper for the WebDAV operations the live tests need."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.auth = "Basic " + base64.b64encode(
            (cfg["user"] + ":" + cfg["password"]).encode()).decode()

    def url(self, dav_path):
        base = self.cfg["url"].rstrip("/")
        user = quote(self.cfg["user"], safe="")
        segs = "/".join(quote(seg, safe="") for seg in dav_path.split("/") if seg)
        return "{}/remote.php/dav/files/{}/{}".format(base, user, segs)

    def request(self, dav_path, method, data=None, headers=None):
        h = {"Authorization": self.auth}
        if headers:
            h.update(headers)
        req = urllib.request.Request(self.url(dav_path), method=method,
                                     data=data, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def mkcol(self, dav_path):
        cur = ""
        for seg in [s for s in dav_path.split("/") if s]:
            cur = cur + "/" + seg
            code, _ = self.request(cur, "MKCOL")
            if code not in (201, 405):
                return False
        return True

    def put(self, dav_path, data=b"live-harness-test\n", auto_mkcol=True):
        headers = {"X-NC-WebDAV-Auto-Mkcol": "1"} if auto_mkcol else None
        code, _ = self.request(dav_path, "PUT", data, headers)
        return code in (200, 201, 204)

    def delete(self, dav_path):
        code, _ = self.request(dav_path, "DELETE")
        return code in (200, 204, 404)

    def etag(self, dav_path):
        from backend import webdav
        return webdav.webdav_etag(self.cfg["url"], self.cfg["user"],
                                  self.cfg["password"], dav_path)

    def children(self, dav_path):
        """Direct child names of a collection (files + dirs). The server's
        hrefs are full paths: /remote.php/dav/files/<user>/..."""
        req = urllib.request.Request(
            self.url(dav_path), method="PROPFIND",
            headers={"Authorization": self.auth, "Depth": "1",
                     "Content-Type": "text/xml"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError:
            return None
        segs = "/".join(quote(seg, safe="") for seg in dav_path.split("/") if seg)
        self_href = "/remote.php/dav/files/{}/{}".format(
            quote(self.cfg["user"], safe=""), segs)
        if not self_href.endswith("/"):
            self_href += "/"
        names = []
        for chunk in body.split("<d:response>")[1:]:
            start = chunk.find("<d:href>")
            end = chunk.find("</d:href>")
            if start < 0 or end < 0:
                continue
            href = chunk[start + len("<d:href>"):end]
            if href == self_href:
                continue
            names.append(href.rstrip("/").split("/")[-1])
        return names

    def get(self, dav_path):
        code, body = self.request(dav_path, "GET")
        return body if code in (200, 201, 206) else None

    def delete_tree(self, dav_path):
        """Delete a collection and everything under it.

        Nextcloud deletes non-empty collections recursively (measured
        2026-12: 204 for a tree of 8 subfolders with files, 0.93s), and
        every DAV op costs the server ~0.7-1.0s of PHP processing, so
        the per-child walk made cleanup the test's dominant phase
        (~87 serial requests). One DELETE + a 404 check covers the
        common case; the walk remains as the fallback for servers that
        refuse a non-empty collection.
        """
        code, _ = self.request(dav_path, "DELETE")
        if code in (200, 204, 404) and self.children(dav_path) is None:
            return True
        kids = self.children(dav_path)
        if kids:
            for kid in kids:
                self.delete_tree(dav_path + "/" + kid)
        return self.delete(dav_path)


def start_live_plugin(mod, cfg, local, remote, pair_name,
                      fake_binary=None, transcript_name=None):
    """Launch the plugin against a live-server config; returns (plugin, settings).

    mod must come from load_main() (the decky stub must exist to reload).
    fake_binary: argv prefix the test patches into the engine's resolve
    (None: the production binary); transcript_name: the fake client's
    run-transcript filename inside the settings dir (None: no transcript).
    """
    settings = tempfile.mkdtemp(prefix="nextdeck-live-")
    os.environ["DECKY_PLUGIN_SETTINGS_DIR"] = settings
    importlib.reload(sys.modules["decky"])
    if transcript_name:
        os.environ["NEXTDECK_FAKE_TRANSCRIPT"] = os.path.join(
            settings, transcript_name)
    mod.ConfigStore(os.path.join(settings, "config.json")).save({
        "user": cfg["user"], "password": cfg["password"], "url": cfg["url"],
        "sync_interval_value": 0, "sync_interval_unit": "s",
        "watch_changes": True, "follow_symlinks": True,
        "sync_on_boot": False, "pause_sync_on_game": False,
        "pairs": [{"name": pair_name, "local": local, "remote_path": remote}],
    })
    mod.SyncEngine.DEBOUNCE_S = 0.25
    if fake_binary is not None:
        mod.engine.resolve = lambda: list(fake_binary)
    return mod.Plugin(), settings