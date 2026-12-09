# inotify binding — `backend/inotify_linux.py`

inotify(7) via ctypes. `libc` is loaded by soname (`libc.so.6`, falling
back to the loaded image), never `find_library` — that can spawn
`ldconfig` at plugin load, which the backend must never do.

## Why ctypes

No raw syscall numbers and no third-party deps: the `struct inotify_event`
layout is a fixed kernel ABI on every arch, so a small `struct.Struct`
(`iIII` — wd, mask, cookie, len) parses events portably.

## Surface

- Event-mask constants (`IN_MODIFY` … `IN_ISDIR`) used by the watcher.
- `Inotify()` — `inotify_init1(O_NONBLOCK | O_CLOEXEC)`
  (`IN_NONBLOCK == O_NONBLOCK` and `IN_CLOEXEC == O_CLOEXEC` on Linux).
  Negative returns raise `OSError` with the real errno.
- `add_watch(path, mask)` → wd; `rm_watch(wd)` (EINVAL if the kernel
  already dropped it is fine — the watcher treats removals as idempotent).
- `read()` — all queued events without blocking: loops `os.read` on the fd
  until `BlockingIOError`, unpacking each event header + NUL-padded name
  into `(wd, mask, name)` tuples. The watcher's loop reader calls this.
- `_libc_soname` records which soname loaded libc — asserted by the dev
  smoke test (`dev/smoke_inotify.py`).