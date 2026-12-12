"""Move photo pairs to Trash and undo the last successful deletion."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
import stat
import sys

from .filesystem import (
    TRASH_NAME, move_to_trash, rename_exclusive, trash_entry,
    windows_recycle_candidates, windows_recycle_original,
)
from .scanner import FileRecord, PhotoPair


@dataclass(frozen=True)
class DeletedPair:
    pair: PhotoPair
    receipts: tuple[str, str]
    folder_identity: tuple[int, int]

    @property
    def folder(self) -> Path:
        return self.pair.jpeg.path.parent

    @property
    def can_undo(self) -> bool:
        return all(trash_entry(receipt) is not None for receipt in self.receipts)


def delete_pair(pair: PhotoPair, *, trash: Callable[[Path], str] = move_to_trash) -> DeletedPair:
    """Move the JPG and RAW directly to system Trash."""
    folder = pair.jpeg.path.parent.stat()
    records = (pair.jpeg, pair.raw)
    # Check both paths before moving either file.
    for record in records:
        _check_original(record)

    receipts = []
    for record in records:
        _check_original(record)
        try:
            receipt = trash(record.path)
        except OSError as error:
            raise OSError(f"Could not move {record.path.name} to {TRASH_NAME}. {error}") from error
        if sys.platform == "win32" and trash_entry(receipt) is None:
            receipt = _find_windows_receipt(record)
        receipts.append(receipt)
    return DeletedPair(pair, (receipts[0], receipts[1]), (folder.st_dev, folder.st_ino))


def _check_original(record: FileRecord) -> None:
    if not _matches(record, record.path):
        raise OSError(f"{record.path.name} changed or disappeared. Review the refreshed folder.")


def _matches(record: FileRecord, path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return (
        record.device, record.inode, record.size, record.modified_ns
    ) == (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _find_windows_receipt(record: FileRecord) -> str:
    if not record.inode:
        return ""
    original = PureWindowsPath(record.path)
    matches = []
    for candidate in windows_recycle_candidates(record.path):
        entry = trash_entry(str(candidate))
        if entry is None or entry[1] is None or windows_recycle_original(entry[1]) != original:
            continue
        try:
            if _matches(record, candidate):
                matches.append(candidate)
        except OSError:
            continue
    return str(matches[0]) if len(matches) == 1 else ""


def undo_delete(deleted: DeletedPair) -> None:
    """Restore the last pair without overwriting existing files."""
    folder = deleted.folder.stat()
    if (folder.st_dev, folder.st_ino) != deleted.folder_identity:
        raise OSError(f"The original photo folder has changed. Restore the files using {TRASH_NAME}.")
    moves = []
    for record, receipt in zip((deleted.pair.jpeg, deleted.pair.raw), deleted.receipts, strict=True):
        if _matches(record, record.path):
            continue
        if record.path.exists() or record.path.is_symlink():
            raise FileExistsError(f"Could not undo deletion. {record.path} is occupied.")
        entry = trash_entry(receipt)
        if entry is None or not _matches(record, entry[0]):
            raise OSError(f"Restore {record.path.name} from {TRASH_NAME} to {deleted.folder}.")
        source, metadata = entry
        if metadata is not None and metadata.parent.is_symlink():
            raise OSError(f"Restore {record.path.name} from {TRASH_NAME} to {deleted.folder}.")
        moves.append((source, record.path, metadata))
    cleanup_errors = []
    for source, destination, metadata in moves:
        rename_exclusive(source, destination)
        if metadata is not None:
            try:
                metadata.unlink(missing_ok=True)
            except OSError as error:
                cleanup_errors.append(str(error))
    if cleanup_errors:
        raise OSError(f"Files restored. Could not clean up {TRASH_NAME} metadata. " + " ".join(cleanup_errors))
