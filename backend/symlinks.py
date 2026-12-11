"""Symlink handling for synced trees.

nextcloudcmd ignores symlinks inside the tree (nextcloud/desktop#250), so
the backend interprets them: every directory symlink gets its own sync run
against the link's real target, mapped to the matching cloud subfolder.
The client also aborts when its --path target does not exist on the server
(only the GUI wizard creates remote folders, with MKCOL) — so the missing
remote folders are created first (the WebDAV primitives live in webdav.py).
File symlinks and broken links cannot be synced this way (the client's
source root must be a directory) and are reported.
"""
import os

from backend.webdav import webdav_mkcol


def remote_join(remote_path, rel):
    """Cloud subfolder for a symlink at root-relative path ``rel``."""
    base = remote_path.rstrip("/")
    return (base + "/" + rel) if base else "/" + rel


def dav_paths(remote_path):
    """Dav paths of every segment of ``remote_path``, top-down:
    "/Juegos/Emu Saves/x" -> ["Juegos", "Juegos/Emu Saves",
    "Juegos/Emu Saves/x"]."""
    out = []
    for seg in [s for s in remote_path.split("/") if s]:
        out.append(seg if not out else out[-1] + "/" + seg)
    return out


def scan_link_dirs(root):
    """Walk ``root`` without following symlinks; classify what it finds.

    Returns (dir_links, file_links, broken_links). dir_links is a list of
    (root-relative path, real target) for symlinks whose target is a
    directory — each gets its own sync run. The scandir walk never follows,
    so link cycles cannot recurse.
    """
    dir_links, file_links, broken = [], [], []
    stack = [root]
    while stack:
        path = stack.pop()
        try:
            with os.scandir(path) as it:
                entries = list(it)
        except OSError:
            continue
        for e in entries:
            if not e.is_symlink():
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                continue
            rel = os.path.relpath(e.path, root)
            if e.is_dir(follow_symlinks=True):
                dir_links.append((rel, os.path.realpath(e.path)))
            elif os.path.exists(e.path):
                file_links.append(rel)
            else:
                broken.append(rel)
    dir_links.sort()
    file_links.sort()
    broken.sort()
    return dir_links, file_links, broken


def mkcol_segment(cfg, dav):
    """MKCOL one segment of a remote path; (ok, error). The ensure phase's
    single MKCOL call site — the engine reserves segments and waits on
    parents before calling this (engine._ensure_remote_dirs)."""
    return webdav_mkcol(cfg["url"], cfg["user"], cfg["password"], dav)