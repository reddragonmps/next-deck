# inotify binding — `backend/inotify_linux.py`

The thinnest possible binding to Linux's inotify(7) API — about 70 lines of
ctypes. All the watching *policy* lives in [watcher.md](watcher.md); this
file is only the pipe to the kernel.

## What it exposes

One class, `Inotify`:

- `__init__` — `inotify_init1(O_NONBLOCK | O_CLOEXEC)`: the watch
  descriptor, non-blocking so the event loop can poll it, close-on-exec so
  no spawned process ever inherits it.
- `add_watch(path, mask)` / `rm_watch(wd)` — watch a directory, stop
  watching it. Returns/handles the kernel's watch descriptor.
- `read()` — drain every queued event without blocking: `[(wd, mask,
  name), ...]`. Events are unpacked from the kernel's fixed binary struct
  (watch descriptor, event mask, cookie, name length, name).

## Two deliberate choices

- **libc is loaded by soname** (`ctypes.CDLL("libc.so.6")`), never via
  `ctypes.util.find_library` — that helper can spawn `ldconfig` at plugin
  load, which is exactly the kind of surprise a plugin shouldn't cause.
- **No raw syscall numbers.** The inotify event struct is a fixed kernel
  ABI on every architecture, so struct unpacking is portable; syscall
  numbers are not.

Error handling converts negative returns into `OSError` with the kernel's
errno message, carrying the path that failed — so a failed watch says
*which* directory.