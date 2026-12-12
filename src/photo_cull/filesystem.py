"""System Trash paths and native file moves."""

from collections.abc import Iterator
import ctypes
import errno
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess
import sys

from PySide6.QtCore import QFile, QStorageInfo


TRASH_NAME = "Recycle Bin" if sys.platform == "win32" else "Trash"


def trash_restore_directory() -> Path | None:
    return Path.home() / ".Trash" if sys.platform == "darwin" else None


def trash_entry(receipt: str) -> tuple[Path, Path | None] | None:
    """Return the trashed file and its companion metadata, if any."""
    if not receipt:
        return None
    source = Path(receipt)
    if not source.is_absolute() or ".." in source.parts:
        return None
    parent = source.parent
    if parent == trash_restore_directory():
        return source, None
    if sys.platform == "win32" and (
        parent.parent.name.casefold() == "$recycle.bin"
        and re.fullmatch(r"S-1(?:-\d+)+", parent.name, re.IGNORECASE)
        and source.name.upper().startswith("$R")
    ):
        return source, source.with_name("$I" + source.name[2:])
    if sys.platform == "linux" and parent.name == "files":
        root = parent.parent
        data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        user_id = str(os.getuid())
        if (
            root == data_home / "Trash"
            or root.name == f".Trash-{user_id}"
            or (root.name == user_id and root.parent.name == ".Trash")
        ):
            return source, root / "info" / (source.name + ".trashinfo")
    return None


def windows_recycle_candidates(original: Path) -> Iterator[Path]:
    """Find entries on the original volume when Qt returns an empty receipt."""
    storage = QStorageInfo(str(original.parent))
    if not storage.isValid() or not storage.rootPath():
        return
    try:
        whoami = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe"
        output = subprocess.check_output(
            [str(whoami), "/user", "/fo", "csv", "/nh"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=5,
        )
        sid = re.search(rb',\s*"(S-1(?:-\d+)+)"\s*$', output)
        if sid is None:
            return
        directory = Path(storage.rootPath()) / "$Recycle.Bin" / sid[1].decode("ascii")
        for entry in directory.iterdir():
            if entry.name.upper().startswith("$R") and entry.suffix.lower() == original.suffix.lower():
                yield entry
    except (OSError, subprocess.SubprocessError):
        return


def windows_recycle_original(metadata: Path) -> PureWindowsPath | None:
    """Read the original path from a version 1 or 2 Recycle Bin record."""
    try:
        with metadata.open("rb") as record:
            data = record.read(65566)
        version = int.from_bytes(data[:8], "little")
        if version == 1 and len(data) >= 24:
            path = data[24:544]
        elif version == 2 and len(data) >= 28:
            length = 2 * int.from_bytes(data[24:28], "little")
            if not 0 < length <= len(data) - 28:
                return None
            path = data[28:28 + length]
        else:
            return None
        return PureWindowsPath(path.decode("utf-16-le").split("\0", 1)[0])
    except (OSError, UnicodeError):
        return None


def rename_exclusive(source: Path, destination: Path) -> None:
    """Rename on the same volume, failing if any destination entry exists."""
    if sys.platform == "win32":
        os.rename(source, destination)
        return

    libc = ctypes.CDLL(None, use_errno=True)
    source_bytes, destination_bytes = os.fsencode(source), os.fsencode(destination)
    try:
        if sys.platform == "darwin":
            rename = libc.renamex_np
            rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
            result = rename(source_bytes, destination_bytes, 0x00000004)  # RENAME_EXCL
        elif sys.platform == "linux":
            rename = libc.renameat2
            rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            result = rename(-100, source_bytes, -100, destination_bytes, 1)  # AT_FDCWD, RENAME_NOREPLACE
        else:
            raise AttributeError("No exclusive rename for this platform")
    except AttributeError as error:
        raise OSError(errno.ENOTSUP, "This system does not support no-overwrite moves") from error
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


def trash_unavailable_reason(folder: Path) -> str | None:
    if sys.platform not in {"darwin", "win32", "linux"}:
        return "Pair deletion is unavailable on this platform."
    # Qt 6.9 added the capability query. Qt 6.8 reports failure at move time.
    supports_trash = getattr(QFile, "supportsMoveToTrash", None)
    if supports_trash is not None and not supports_trash():
        return f"The system {TRASH_NAME} is unavailable."
    try:
        if sys.platform == "win32":
            read_only = QStorageInfo(str(folder)).isReadOnly()
        else:
            read_only = bool(os.statvfs(folder).f_flag & os.ST_RDONLY)
        if read_only or not os.access(folder, os.W_OK):
            return "The selected folder is read-only."
        if sys.platform == "darwin":
            data_device = Path("/System/Volumes/Data").stat().st_dev
            if (
                folder.stat().st_dev != data_device
                or Path.home().stat().st_dev != data_device
                or QStorageInfo(str(folder)).fileSystemType() != b"apfs"
            ):
                return "Pair deletion is currently available on the Mac’s local APFS data volume."
    except OSError as error:
        return f"Could not check access to {TRASH_NAME}. {error}"
    return None


def move_to_trash(path: Path) -> str:
    # Qt's Windows backend rejects permanent deletion in PreDeleteItem.
    # The Linux backend returns an error if no freedesktop Trash accepts the move.
    item = QFile(str(path))
    if not item.moveToTrash():
        raise OSError(item.errorString())
    return item.fileName()
