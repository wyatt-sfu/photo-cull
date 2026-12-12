"""Native moves used by the pair deletion transaction."""

import ctypes
import errno
import os
from pathlib import Path
import sys

from PySide6.QtCore import QFile, QStorageInfo


TRASH_NAME = "Recycle Bin" if sys.platform == "win32" else "Trash"


def trash_rollback_directory() -> Path | None:
    # The local macOS Trash supports a verified rename back to the original folder.
    # Use the system restore UI elsewhere to preserve the Trash metadata.
    return Path.home() / ".Trash" if sys.platform == "darwin" else None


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
