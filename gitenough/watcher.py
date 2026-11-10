"""Recursive file watching of the repositories, debounced into one refresh per repository.

Windows uses ReadDirectoryChangesW directly: one thread per repository sleeps in the kernel and wakes up
with a whole batch of changes at once. A build writing thousands of files costs a few wake-ups, not one
Python object per file event. Linux uses inotify the same way, with one watch per folder.
"""

import ctypes
import ctypes.util
import errno
import os
import select
import struct
import sys
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal

QUIET_DELAY = 0.8  # seconds without events before refreshing
MIN_INTERVAL = 2.5  # never refresh the same repository more often than this
# Changes that never affect what GitEnough shows: git's object store, logs and lock files, IDE caches.
# Prefixes also match the folder itself: creating a file there reports the folder as modified too.
NOISE_PREFIXES = (".git\\objects", ".git\\logs", ".git\\lfs", ".git\\fetch_head", ".git\\index.lock",
                  ".git\\gitk.cache", ".vs", ".idea", "node_modules")
NOISE_PARTS = ("\\.vs", "\\.idea", "\\node_modules")


def is_noise(name: str) -> bool:
    name = name.lower()
    # Only git's own lock files: yarn.lock, Cargo.lock... are real project files.
    git_lock = name.startswith(".git\\") and name.endswith(".lock")
    return (name == ".git" or git_lock or name.startswith(NOISE_PREFIXES)
            or any(part in name for part in NOISE_PARTS))


class _InotifyWatch(threading.Thread):
    """One inotify instance per repository, one watch per folder (inotify is not recursive)."""

    MASK = 0x2 | 0x8 | 0x40 | 0x80 | 0x100 | 0x200  # modify, close_write, moved from/to, create, delete
    IN_ISDIR, IN_Q_OVERFLOW, IN_IGNORED = 0x40000000, 0x4000, 0x8000
    HEADER = struct.Struct("iIII")  # wd, mask, cookie, len

    def __init__(self, path: str, touch):
        super().__init__(daemon=True, name=f"watch:{os.path.basename(path)}")
        self.path, self.touch = path, touch
        self.stopped = False
        self.fd = _libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), f"cannot watch {path}")
        self.wake_r, self.wake_w = os.pipe()
        self.dirs: dict[int, str] = {}  # watch descriptor -> folder relative to the repository
        self.full = False  # out of inotify watches: the rest is left to the focus refresh
        self._add_tree("")

    def _add(self, rel: str) -> bool:
        if self.full:
            return False
        wd = _libc.inotify_add_watch(self.fd, os.path.join(self.path, rel).encode(), self.MASK)
        if wd < 0:
            self.full = ctypes.get_errno() == errno.ENOSPC
            return False
        self.dirs[wd] = rel
        return True

    def _add_tree(self, rel: str):
        if not self._add(rel):
            return
        try:
            entries = list(os.scandir(os.path.join(self.path, rel)))
        except OSError:
            return
        for entry in entries:
            sub = os.path.join(rel, entry.name) if rel else entry.name
            # .git itself is "noise" as an event but holds HEAD, index and refs, which matter.
            if entry.is_dir(follow_symlinks=False) and (sub == ".git" or not is_noise(sub.replace("/", "\\"))):
                self._add_tree(sub)

    def run(self):
        while not self.stopped:
            ready = select.select([self.fd, self.wake_r], [], [])[0]
            if self.stopped or self.wake_r in ready:
                break
            try:
                raw = os.read(self.fd, BUFFER_SIZE)
            except BlockingIOError:
                continue
            except OSError:
                break
            if self._relevant(raw):
                self.touch(self.path)
        os.close(self.fd)
        os.close(self.wake_r)

    def _relevant(self, raw: bytes) -> bool:
        relevant, offset = False, 0
        while offset + self.HEADER.size <= len(raw):
            wd, mask, _cookie, length = self.HEADER.unpack_from(raw, offset)
            name = raw[offset + self.HEADER.size:offset + self.HEADER.size + length].rstrip(b"\0")
            offset += self.HEADER.size + length
            if mask & self.IN_Q_OVERFLOW:
                relevant = True  # events were lost: something changed, details unknown
                continue
            if mask & self.IN_IGNORED:
                self.dirs.pop(wd, None)
                continue
            parent = self.dirs.get(wd)
            if parent is None:
                continue
            rel = os.path.join(parent, os.fsdecode(name)) if parent else os.fsdecode(name)
            if is_noise(rel.replace("/", "\\")):
                continue
            if mask & self.IN_ISDIR and mask & 0x180:  # a new folder: watch it and what it already holds
                self._add_tree(rel)
            relevant = True
        return relevant

    def stop(self):
        self.stopped = True
        try:
            os.write(self.wake_w, b"x")
            os.close(self.wake_w)
        except OSError:
            pass


if sys.platform == "win32":
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.HANDLE]
    _k32.ReadDirectoryChangesW.restype = wintypes.BOOL
    _k32.ReadDirectoryChangesW.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.BOOL,
                                           wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
                                           wintypes.LPVOID]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.OpenThread.restype = wintypes.HANDLE
    _k32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.CancelSynchronousIo.argtypes = [wintypes.HANDLE]

    FILE_LIST_DIRECTORY = 0x0001
    SHARE_ALL = 0x7
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    NOTIFY_FILTER = 0x1 | 0x2 | 0x8 | 0x10  # file name, dir name, size, last write
    THREAD_TERMINATE = 0x0001
    INVALID_HANDLE = wintypes.HANDLE(-1).value
    BUFFER_SIZE = 64 * 1024


    class _DirWatch(threading.Thread):
        def __init__(self, path: str, touch):
            super().__init__(daemon=True, name=f"watch:{os.path.basename(path)}")
            self.path, self.touch = path, touch
            self.stopped = False
            self.handle = _k32.CreateFileW(path, FILE_LIST_DIRECTORY, SHARE_ALL, None, OPEN_EXISTING,
                                           FILE_FLAG_BACKUP_SEMANTICS, None)
            if not self.handle or self.handle == INVALID_HANDLE:
                raise OSError(f"cannot watch {path}")

        def run(self):
            buf = ctypes.create_string_buffer(BUFFER_SIZE)
            returned = wintypes.DWORD()
            while not self.stopped:
                ok = _k32.ReadDirectoryChangesW(self.handle, buf, BUFFER_SIZE, True, NOTIFY_FILTER,
                                                ctypes.byref(returned), None, None)
                if self.stopped or not ok:
                    break
                if returned.value == 0 or self._relevant(buf.raw, returned.value):
                    # 0 bytes = the kernel buffer overflowed: something changed, details unknown.
                    self.touch(self.path)
            _k32.CloseHandle(self.handle)

        @staticmethod
        def _relevant(raw: bytes, size: int) -> bool:
            """True as soon as one entry of the batch is outside the noise list."""
            offset = 0
            while offset < size:
                # FILE_NOTIFY_INFORMATION: NextEntryOffset, Action, FileNameLength (DWORDs), then the UTF-16 name.
                next_entry = int.from_bytes(raw[offset:offset + 4], "little")
                length = int.from_bytes(raw[offset + 8:offset + 12], "little")
                name = raw[offset + 12:offset + 12 + length].decode("utf-16-le", errors="replace")
                if not is_noise(name):
                    return True
                if not next_entry:
                    return False
                offset += next_entry
            return False

        def stop(self):
            self.stopped = True
            # The thread is blocked in a synchronous ReadDirectoryChangesW: cancel it from here.
            th = _k32.OpenThread(THREAD_TERMINATE, False, self.native_id or 0)
            if th:
                _k32.CancelSynchronousIo(th)
                _k32.CloseHandle(th)
else:
    _libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    _libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    BUFFER_SIZE = 64 * 1024
    _DirWatch = _InotifyWatch


class RepoWatcher(QObject):
    changed = Signal(str)  # repository path, on the main thread

    def __init__(self, parent=None):
        super().__init__(parent)
        self.watches: dict[str, _DirWatch] = {}
        self._lock = threading.Lock()
        self.pending: dict[str, float] = {}
        self.last: dict[str, float] = {}
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self._flush)
        self.timer.start()

    def touch(self, path: str):
        # Called from watch threads: only a timestamp, the main thread polls it.
        with self._lock:
            self.pending[path] = time.monotonic()

    def set_paths(self, paths: list[str]):
        wanted = {os.path.normpath(p) for p in paths if os.path.isdir(p)}
        for path in list(self.watches):
            if path not in wanted:
                self.watches.pop(path).stop()
        for path in wanted - set(self.watches):
            try:
                watch = _DirWatch(path, self.touch)
                watch.start()
                self.watches[path] = watch
            except OSError:
                pass  # Unwatchable folder (network drive, permissions): focus refresh still covers it.

    def _flush(self):
        now = time.monotonic()
        with self._lock:
            ready = [p for p, stamp in self.pending.items()
                     if now - stamp >= QUIET_DELAY and now - self.last.get(p, 0) >= MIN_INTERVAL]
            for path in ready:
                del self.pending[path]
                self.last[path] = now
        for path in ready:
            self.changed.emit(path)

    def stop(self):
        self.timer.stop()
        for watch in self.watches.values():
            watch.stop()
        self.watches.clear()
