"""inotify(7) via ctypes — libc loaded by soname, never find_library (which
can spawn ldconfig at plugin load). The event struct is a fixed kernel ABI
on every arch; no raw syscall numbers.
"""
import ctypes
import os
import struct


class Inotify:
    IN_MODIFY = 0x00000002
    IN_ATTRIB = 0x00000004
    IN_CLOSE_WRITE = 0x00000008
    IN_MOVED_FROM = 0x00000040
    IN_MOVED_TO = 0x00000080
    IN_CREATE = 0x00000100
    IN_DELETE = 0x00000200
    IN_DELETE_SELF = 0x00000400
    IN_MOVE_SELF = 0x00000800
    IN_Q_OVERFLOW = 0x00004000
    IN_IGNORED = 0x00008000
    IN_ONLYDIR = 0x01000000
    IN_DONT_FOLLOW = 0x02000000
    IN_ISDIR = 0x40000000

    _HEADER = struct.Struct("iIII")
    _libc_soname = None

    def __init__(self):
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        Inotify._libc_soname = "libc.so.6"
        self._init1 = libc.inotify_init1
        self._init1.argtypes = [ctypes.c_int]
        self._init1.restype = ctypes.c_int
        self._add = libc.inotify_add_watch
        self._add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self._add.restype = ctypes.c_int
        self._rm = libc.inotify_rm_watch
        self._rm.argtypes = [ctypes.c_int, ctypes.c_int]
        self._rm.restype = ctypes.c_int
        self.fd = self._check(self._init1(os.O_NONBLOCK | os.O_CLOEXEC))

    @staticmethod
    def _check(ret, path=None):
        if ret < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), path)
        return ret

    def add_watch(self, path, mask):
        return self._check(self._add(self.fd, os.fsencode(path), mask), path)

    def rm_watch(self, wd):
        self._rm(self.fd, wd)

    def read(self):
        """All queued events without blocking: [(wd, mask, name), ...]."""
        events = []
        while True:
            try:
                buf = os.read(self.fd, 64 * 1024)
            except BlockingIOError:
                return events
            off = 0
            while off < len(buf):
                wd, mask, _cookie, size = self._HEADER.unpack_from(buf, off)
                off += self._HEADER.size
                name = buf[off:off + size].rstrip(b"\0")
                off += size
                events.append((wd, mask, os.fsdecode(name)))

    def close(self):
        os.close(self.fd)
        self.fd = -1