"""What differs between Windows and Linux: folders, file manager, terminal, trash."""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

WINDOWS = sys.platform == "win32"
FILE_MANAGER = "Explorer" if WINDOWS else "file manager"
TRASH = "Recycle Bin" if WINDOWS else "Trash"
SHELL = "Git Bash" if WINDOWS else "Terminal"


def config_home() -> Path:
    if WINDOWS:
        return Path(os.environ.get("APPDATA") or Path.home())
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def cache_home() -> Path:
    if WINDOWS:
        import tempfile
        return Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")


def _detached(cmd: list[str], cwd: str | None = None) -> None:
    # Own session: closing GitEnough must not take the opened program down with it.
    subprocess.Popen(cmd, cwd=cwd, start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_path(path: str) -> bool:
    """Open a file or folder with its default application."""
    if not os.path.exists(path):
        return False
    try:
        if WINDOWS:
            os.startfile(path)
        else:
            _detached(["xdg-open", path])
        return True
    except OSError:
        return False


def reveal(path: str) -> None:
    """Show a file selected in the file manager (its folder when the file manager cannot select)."""
    if WINDOWS:
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        return
    uri = "file://" + quote(os.path.abspath(path))
    try:
        # The freedesktop interface Nautilus, Dolphin, Nemo and Thunar implement.
        done = subprocess.run(["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.FileManager1",
                               "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1.ShowItems",
                               f"array:string:{uri}", "string:"], capture_output=True, timeout=5)
        if done.returncode == 0:
            return
    except (OSError, subprocess.SubprocessError):
        pass
    open_path(os.path.dirname(path))


def terminal_command() -> list[str] | None:
    """A terminal emulator to start in the current directory (Linux)."""
    for cmd in ([os.environ.get("TERMINAL", "")], ["x-terminal-emulator"], ["gnome-terminal"], ["konsole"],
                ["xfce4-terminal"], ["mate-terminal"], ["tilix"], ["kitty"], ["alacritty"], ["wezterm", "start"],
                ["foot"], ["xterm"]):
        if cmd[0] and shutil.which(cmd[0]):
            return cmd
    return None


def open_terminal(path: str) -> bool:
    cmd = terminal_command()
    if not cmd:
        return False
    try:
        _detached(cmd, cwd=path)
        return True
    except OSError:
        return False


def move_to_trash(path: str) -> None:
    """Send a folder to the Recycle Bin / Trash (restorable), raising OSError on failure."""
    if WINDOWS:
        _windows_recycle(path)
        return
    for cmd in (["gio", "trash", "--"], ["kioclient", "move"], ["trash-put", "--"]):
        if not shutil.which(cmd[0]):
            continue
        args = cmd + [path] + (["trash:/"] if cmd[0] == "kioclient" else [])
        try:
            subprocess.run(args, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            continue
        if not os.path.exists(path):
            return
    _freedesktop_trash(path)


def _freedesktop_trash(path: str) -> None:
    """The home trash of the freedesktop.org specification, for systems without gio or kioclient."""
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    files, info = data / "Trash" / "files", data / "Trash" / "info"
    files.mkdir(parents=True, exist_ok=True)
    info.mkdir(parents=True, exist_ok=True)
    src = Path(path).resolve()
    name, n = src.name, 1
    while (files / name).exists() or (info / f"{name}.trashinfo").exists():
        n += 1
        name = f"{src.name}.{n}"
    (info / f"{name}.trashinfo").write_text(
        f"[Trash Info]\nPath={quote(str(src))}\nDeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n",
        encoding="utf-8")
    try:
        os.rename(src, files / name)  # same file system only: a trash must not copy a whole clone
    except OSError as exc:
        (info / f"{name}.trashinfo").unlink(missing_ok=True)
        raise OSError(f"Could not move {path} to the Trash: {exc}") from exc


def _windows_recycle(path: str) -> None:
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", wintypes.LPVOID), ("lpszProgressTitle", wintypes.LPCWSTR)]

    fo_delete = 3
    fof_silent, fof_noconfirmation, fof_allowundo, fof_noerrorui = 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW()
    op.wFunc = fo_delete
    op.pFrom = os.path.abspath(path) + "\0"  # The API wants a double-NUL-terminated list.
    op.fFlags = fof_allowundo | fof_noconfirmation | fof_silent | fof_noerrorui
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if result != 0 or op.fAnyOperationsAborted or os.path.exists(path):
        raise OSError(f"Could not move {path} to the Recycle Bin (code {result}). Is a file open in another app?")
