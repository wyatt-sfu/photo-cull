"""Move photo pairs to Trash and undo the last successful deletion."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import stat

from .filesystem import TRASH_NAME, move_to_trash, rename_exclusive, trash_restore_directory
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
        root = trash_restore_directory()
        return root is not None and all(receipt and Path(receipt).parent == root for receipt in self.receipts)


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
            receipts.append(trash(record.path))
        except OSError as error:
            raise OSError(f"Could not move {record.path.name} to {TRASH_NAME}. {error}") from error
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


def undo_delete(deleted: DeletedPair) -> None:
    """Restore the last pair without overwriting existing files."""
    folder = deleted.folder.stat()
    if (folder.st_dev, folder.st_ino) != deleted.folder_identity:
        raise OSError(f"The original photo folder has changed. Restore the files using {TRASH_NAME}.")
    root = trash_restore_directory()
    moves = []
    for record, receipt in zip((deleted.pair.jpeg, deleted.pair.raw), deleted.receipts, strict=True):
        if _matches(record, record.path):
            continue
        if record.path.exists() or record.path.is_symlink():
            raise FileExistsError(f"Could not undo deletion. {record.path} is occupied.")
        trashed = Path(receipt) if receipt else None
        if root is None or trashed is None or trashed.parent != root or not _matches(record, trashed):
            raise OSError(f"Restore {record.path.name} from {TRASH_NAME} to {deleted.folder}.")
        moves.append((trashed, record.path))
    for source, destination in moves:
        rename_exclusive(source, destination)
