"""Conflict-file handling: what nextcloudcmd does when the same file
changed on both sides, and how the user's choice is applied.

The client auto-resolves such conflicts: the server version takes the
original filename and the local version is renamed to
"<name> (conflicted copy [user ]yyyy-MM-dd hhmmss)<ext>" (the marker is a
literal, not localized), and the run still exits 0 — so the engine
detects the renamed files after each successful run and offers the user
keep-local / keep-cloud. Keep-cloud deletes the copy (the server version
already occupies the original name, so nothing else is needed); keep-local
renames it back over the downloaded version and touches it, so the next
sync sees a local change and uploads the local version.
"""
import os

CONFLICT_MARKERS = ("(conflicted copy", "_conflict-")


def is_conflict_name(name):
    """True when a basename carries a conflict marker — the same test the
    client applies to exclude conflict files from syncing."""
    return any(marker in name for marker in CONFLICT_MARKERS)


def is_relative_safe(rel):
    """True when ``rel`` is a plain relative path under a root: non-empty,
    not absolute, no ``..`` segment — the RPC boundary must never let a
    decision escape the pair's tree."""
    if not rel or os.path.isabs(rel):
        return False
    return ".." not in rel.split(os.sep)


def scan_conflicts(root):
    """Root-relative paths of conflict files under ``root``; symlinks are
    never followed and unreadable directories are skipped."""
    found = []
    stack = [root]
    while stack:
        path = stack.pop()
        try:
            with os.scandir(path) as it:
                entries = list(it)
        except OSError:
            continue
        for e in entries:
            if e.is_symlink():
                continue
            if e.is_dir(follow_symlinks=False):
                stack.append(e.path)
            elif is_conflict_name(e.name):
                found.append(os.path.relpath(e.path, root))
    found.sort()
    return found


def base_path(rel):
    """The original path a conflict file was renamed from: strips the
    rightmost conflict tag — the space before "(conflicted copy" included,
    up to the closing parenthesis — a port of the client's
    conflictFileBaseNameFromPattern. None when no marker is present."""
    start_old = rel.rfind("_conflict-")
    start_new = rel.rfind("(conflicted copy")
    if start_new > 0 and rel[start_new - 1] == " ":
        start_new -= 1
    tag_start = max(start_old, start_new)
    if tag_start == -1:
        return None
    tag_end = len(rel)
    dot = rel.rfind(".")
    if dot > tag_start:
        tag_end = dot
    if tag_start == start_new:
        paren = rel.find(")", tag_start)
        if paren != -1:
            tag_end = paren + 1
    base = rel[:tag_start] + rel[tag_end:]
    return base or None


def resolve(root, rel, keep):
    """Apply one user decision; (ok, error message). ``keep`` is "cloud"
    (delete the copy) or "local" (rename it back over the original and
    touch it so the next sync uploads it)."""
    full = os.path.join(root, rel)
    if keep == "cloud":
        try:
            os.remove(full)
            return True, None
        except OSError as exc:
            return False, "{}".format(exc)
    if keep != "local":
        return False, "unknown resolution {!r}".format(keep)
    base = base_path(rel)
    if not base:
        return False, "no conflict tag in {!r}".format(rel)
    try:
        os.replace(full, os.path.join(root, base))
        os.utime(os.path.join(root, base), None)
        return True, None
    except OSError as exc:
        return False, "{}".format(exc)