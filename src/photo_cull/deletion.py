"""Move each original to system Trash and journal the pair for recovery."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
from tempfile import mkstemp
from uuid import uuid4

from PySide6.QtCore import QLockFile

from .filesystem import (
    TRASH_NAME, move_to_trash, rename_exclusive, trash_rollback_directory, trash_unavailable_reason,
)
from .scanner import FileRecord, JPEG_EXTENSIONS, PhotoPair, RAW_EXTENSIONS, scan_folder


JOURNAL_NAME = re.compile(r"\.photo-cull-([0-9a-f]{32})\.json")
Move = Callable[[Path, Path], None]


class StalePairError(OSError):
    """The reviewed folder or pair changed since it was scanned."""


class RecoveryRequired(OSError):
    """The transaction still needs attention before another pair can be trashed."""


@dataclass(frozen=True)
class Transaction:
    """A recovery journal created by the previous staging-directory workflow."""

    journal: Path
    stage: Path
    stage_inode: int
    files: tuple[FileRecord, FileRecord]


@dataclass(frozen=True)
class DirectTransaction:
    journal: Path
    files: tuple[FileRecord, FileRecord]
    receipts: dict[str, str]
    restoring: bool = False


@dataclass(frozen=True)
class DeletedPair:
    pair: PhotoPair
    folder_identity: tuple[int, int]
    receipts: tuple[str, str]

    @property
    def folder(self) -> Path:
        return self.pair.jpeg.path.parent


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _is_reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def folder_identity(folder: Path) -> tuple[int, int]:
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or _is_reparse(info) or not info.st_ino:
        raise OSError(f"Could not verify the identity of {folder}.")
    return info.st_dev, info.st_ino


def _check_folder(folder: Path, expected: tuple[int, int]) -> None:
    try:
        matches = folder_identity(folder) == expected
    except OSError as error:
        raise StalePairError(f"The selected folder is unavailable. {error}") from error
    if not matches:
        raise StalePairError("The selected folder has changed since it was opened.")


@contextmanager
def _folder_lock(folder: Path, expected: tuple[int, int]) -> Iterator[None]:
    _check_folder(folder, expected)
    lock = QLockFile(str(folder / ".photo-cull.lock"))
    lock.setStaleLockTime(0)  # A live app can hold the lock as long as Trash needs.
    if not lock.tryLock(0):
        if lock.error() == QLockFile.LockError.LockFailedError:
            raise RecoveryRequired("Another Photo Cull operation is using this folder. Reopen it to retry.")
        raise PermissionError(f"Could not lock {folder} for a pair move.")
    try:
        _check_folder(folder, expected)
        yield
    finally:
        lock.unlock()


def _pending(folder: Path) -> list[Path]:
    return sorted(path for path in folder.iterdir() if JOURNAL_NAME.fullmatch(path.name))


def _sync_folder(folder: Path) -> None:
    if os.name != "nt":
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _matches(record: FileRecord, info: os.stat_result | None) -> bool:
    return info is not None and stat.S_ISREG(info.st_mode) and not _is_reparse(info) and (
        record.device, record.inode, record.size, record.modified_ns
    ) == (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _write_journal(transaction: DirectTransaction, folder_inode: int, *, update: bool = False) -> None:
    folder = transaction.journal.parent
    data = {
        "version": 2,
        "folder_inode": folder_inode,
        "files": [[f.path.name, f.inode, f.size, f.modified_ns] for f in transaction.files],
        "receipts": transaction.receipts,
        "restoring": transaction.restoring,
    }
    descriptor, temporary_name = mkstemp(dir=folder, prefix=".photo-cull-")
    temp = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(data, output)
            output.flush()
            os.fsync(output.fileno())
        if update:
            os.replace(temp, transaction.journal)
        else:
            rename_exclusive(temp, transaction.journal)
        _sync_folder(folder)
    finally:
        temp.unlink(missing_ok=True)


def _read_journal(journal: Path, expected: tuple[int, int]) -> Transaction | DirectTransaction:
    match = JOURNAL_NAME.fullmatch(journal.name)
    assert match is not None
    stage = journal.parent / f"Photo Cull {match[1]}"
    try:
        info = journal.lstat()
        if not stat.S_ISREG(info.st_mode) or _is_reparse(info) or info.st_size > 65536:
            raise ValueError("Expected a small regular recovery file")
        with journal.open(encoding="utf-8") as source:
            if not os.path.samestat(info, os.fstat(source.fileno())):
                raise ValueError("Recovery file changed while it was being opened")
            data = json.loads(source.read(65537))
        if data["version"] not in (1, 2) or data["folder_inode"] != expected[1]:
            raise ValueError("Recovery file version or folder identity does not match")

        records = []
        for name, inode, size, modified_ns in data["files"]:
            if (
                not isinstance(name, str) or Path(name).name != name or "\x00" in name
                or (os.name == "nt" and ":" in name)
                or any(type(value) is not int for value in (inode, size, modified_ns))
                or inode <= 0 or size < 0
            ):
                raise ValueError("Invalid file entry in recovery file")
            records.append(FileRecord(journal.parent / name, expected[0], inode, size, modified_ns))
        jpeg, raw = records
        if (
            jpeg.path.stem != raw.path.stem or jpeg.path.name.startswith(".")
            or jpeg.path.suffix[1:].lower() not in JPEG_EXTENSIONS
            or raw.path.suffix[1:].lower() not in RAW_EXTENSIONS
        ):
            raise ValueError("Recovery file does not describe a JPEG/RAW pair")
        if data["version"] == 2:
            receipts = data["receipts"]
            restoring = data.get("restoring", False)
            names = (jpeg.path.name, raw.path.name)
            if (
                not isinstance(receipts, dict) or set(receipts) != set(names[:len(receipts)])
                or any(not isinstance(path, str) or "\x00" in path for path in receipts.values())
                or not isinstance(restoring, bool) or (restoring and len(receipts) != 2)
            ):
                raise ValueError("Invalid Trash receipts in recovery file")
            return DirectTransaction(journal, (jpeg, raw), receipts, restoring)
        stage_inode = data["stage_inode"]
        if type(stage_inode) is not int or stage_inode <= 0:
            raise ValueError("Staging directory identity is invalid")
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise RecoveryRequired(f"Check the recovery journal {journal} manually. {error}") from error
    return Transaction(journal, stage, stage_inode, (jpeg, raw))


def _stage_present(transaction: Transaction) -> bool:
    info = _lstat(transaction.stage)
    if info is None:
        return False
    if (
        not stat.S_ISDIR(info.st_mode) or _is_reparse(info)
        or (info.st_dev, info.st_ino) != (transaction.files[0].device, transaction.stage_inode)
    ):
        raise RecoveryRequired(f"The staging directory changed. Check {transaction.stage} manually.")
    return True


def _restore(transaction: Transaction, expected: tuple[int, int], move: Move) -> None:
    folder = transaction.journal.parent
    _check_folder(folder, expected)
    stage_present = _stage_present(transaction)
    issues = []
    for record in transaction.files:
        staged = transaction.stage / record.path.name
        try:
            original_info = _lstat(record.path)
            staged_info = _lstat(staged) if stage_present else None
            if staged_info is None and _matches(record, original_info):
                continue
            if original_info is not None or not _matches(record, staged_info):
                issues.append(f"Check {record.path} and {staged}.")
                continue
            _check_folder(folder, expected)
            if not _stage_present(transaction):
                raise RecoveryRequired(f"The staging directory disappeared. Check {staged}.")
            move(staged, record.path)
            if not _matches(record, _lstat(record.path)):
                issues.append(f"Could not verify the recovered file at {record.path}.")
        except OSError as error:
            issues.append(f"Could not restore {staged} to {record.path}. {error}")

    if issues:
        if not stage_present:
            issues.append(
                f"Look for {transaction.stage.name} in {TRASH_NAME} and restore the originals to {folder}."
            )
        raise RecoveryRequired("\n".join(issues))
    _check_folder(folder, expected)
    if any(not _matches(record, _lstat(record.path)) for record in transaction.files):
        raise RecoveryRequired(f"The recovered files changed. Check {folder} and {transaction.stage}.")
    if stage_present and _stage_present(transaction):
        try:
            transaction.stage.rmdir()
        except OSError as error:
            raise RecoveryRequired(f"Check the remaining contents of {transaction.stage}. {error}") from error
    _sync_folder(folder)
    transaction.journal.unlink()
    _sync_folder(folder)


def _clear_journal(journal: Path) -> None:
    _sync_folder(journal.parent)
    journal.unlink()
    _sync_folder(journal.parent)


def _verified_trash_path(record: FileRecord, receipt: str | None) -> Path | None:
    root = trash_rollback_directory()
    if root is None or not receipt:
        return None
    trashed = Path(receipt)
    if trashed.parent != root:
        return None
    root_info = _lstat(root)
    if root_info is not None and stat.S_ISDIR(root_info.st_mode) and _matches(record, _lstat(trashed)):
        return trashed
    return None


def _restore_direct(transaction: DirectTransaction, expected: tuple[int, int]) -> None:
    folder = transaction.journal.parent
    trash_root = trash_rollback_directory()
    issues = []
    for record in transaction.files:
        _check_folder(folder, expected)
        original = _lstat(record.path)
        if _matches(record, original):
            continue
        name = record.path.name
        if original is not None:
            issues.append(
                f"{record.path} is occupied. Move the replacement aside before restoring {name} from {TRASH_NAME}."
            )
            continue

        receipt = transaction.receipts.get(name)
        try:
            trashed = _verified_trash_path(record, receipt)
            if trashed is not None:
                rename_exclusive(trashed, record.path)
                if _matches(record, _lstat(record.path)):
                    continue
        except OSError:
            # Finder or the OS may deny direct access even when its restore UI works.
            pass
        reported = Path(receipt) if receipt else None
        trash_name = reported.name if reported is not None and trash_root == reported.parent else name
        issues.append(f"Restore {trash_name} from {TRASH_NAME} to {record.path}, then reopen the folder.")

    if issues:
        raise RecoveryRequired("\n".join(issues))
    _check_folder(folder, expected)
    if any(not _matches(record, _lstat(record.path)) for record in transaction.files):
        raise RecoveryRequired(f"The original files changed. Reopen {folder} to check recovery.")
    _clear_journal(transaction.journal)


def recover_folder(folder: Path, expected: tuple[int, int]) -> None:
    """Restore journaled pairs before displaying the review queue."""
    if not _pending(folder):
        return
    with _folder_lock(folder, expected):
        for journal in _pending(folder):
            transaction = _read_journal(journal, expected)
            if isinstance(transaction, Transaction):
                _restore(transaction, expected, rename_exclusive)
            elif (
                not transaction.restoring and len(transaction.receipts) == 2
                and all(_lstat(f.path) is None for f in transaction.files)
            ):
                # Both Trash calls completed before the app could remove the journal.
                _clear_journal(transaction.journal)
            else:
                _restore_direct(transaction, expected)


def delete_pair(
    folder: Path,
    expected: tuple[int, int],
    pair: PhotoPair,
    *,
    trash: Callable[[Path], str] | None = None,
) -> DeletedPair:
    """Send both original files directly to Trash, one system move per file."""
    if trash is None:
        reason = trash_unavailable_reason(folder)
        if reason is not None:
            raise OSError(reason)
        trash = move_to_trash

    with _folder_lock(folder, expected):
        if _pending(folder):
            raise RecoveryRequired("A pair still needs recovery. Reopen the folder to check it.")
        files = (pair.jpeg, pair.raw)
        still_paired = any(
            current == pair
            and current.jpeg.path.name == pair.jpeg.path.name
            and current.raw.path.name == pair.raw.path.name
            for current in scan_folder(folder).pairs
        )
        if not still_paired or any(f.device != expected[0] or not f.inode for f in files):
            raise StalePairError("The files changed or no longer form a unique, verifiable pair.")

        journal = folder / f".photo-cull-{uuid4().hex}.json"
        transaction = DirectTransaction(journal, files, {})
        try:
            _write_journal(transaction, expected[1])
        except OSError as error:
            if _lstat(journal) is not None:
                raise RecoveryRequired(f"Reopen the folder to check recovery. {error}") from error
            raise

        try:
            for record in files:
                _check_folder(folder, expected)
                if not _matches(record, _lstat(record.path)):
                    raise StalePairError(f"{record.path.name} changed before the move.")
                receipt = trash(record.path)
                if _lstat(record.path) is not None:
                    raise OSError(f"{TRASH_NAME} did not move {record.path.name}.")
                transaction.receipts[record.path.name] = receipt
                _write_journal(transaction, expected[1], update=True)
            _check_folder(folder, expected)
            if any(_lstat(record.path) is not None for record in files):
                raise RecoveryRequired("An original path was occupied during the move.")
        except OSError as error:
            try:
                _restore_direct(transaction, expected)
            except OSError as recovery_error:
                raise RecoveryRequired(f"{error}\n{recovery_error}") from error
            if isinstance(error, StalePairError):
                raise
            raise OSError(
                f"Could not move the pair to {TRASH_NAME}. Both originals are in {folder}.\n{error}"
            ) from error

        try:
            _clear_journal(journal)
        except OSError as error:
            raise RecoveryRequired(
                f"Both files moved to {TRASH_NAME} but cleanup failed. Reopen the folder. {error}"
            ) from error
        return DeletedPair(pair, expected, (
            transaction.receipts[pair.jpeg.path.name], transaction.receipts[pair.raw.path.name]
        ))


def undo_delete(deleted: DeletedPair) -> None:
    """Restore the exact originals represented by a successful pair deletion."""
    folder, expected = deleted.folder, deleted.folder_identity
    files = (deleted.pair.jpeg, deleted.pair.raw)
    receipts = {record.path.name: receipt for record, receipt in zip(files, deleted.receipts, strict=True)}
    with _folder_lock(folder, expected):
        if _pending(folder):
            raise RecoveryRequired("A pair still needs recovery. Reopen the folder to check it.")

        needs_restore = False
        for record in files:
            original = _lstat(record.path)
            if _matches(record, original):
                continue
            if original is not None:
                raise FileExistsError(f"Could not undo deletion. {record.path} is occupied.")
            try:
                trashed = _verified_trash_path(record, receipts[record.path.name])
            except OSError:
                trashed = None
            if trashed is None:
                raise OSError(
                    f"Photo Cull could not verify {record.path.name} for automatic undo. "
                    f"Check {TRASH_NAME} and restore the originals to {folder}."
                )
            needs_restore = True
        if not needs_restore:
            return

        journal = folder / f".photo-cull-{uuid4().hex}.json"
        transaction = DirectTransaction(journal, files, receipts, restoring=True)
        try:
            _write_journal(transaction, expected[1])
            _restore_direct(transaction, expected)
        except OSError as error:
            if _lstat(journal) is not None:
                raise RecoveryRequired(f"Undo needs recovery. {error}") from error
            raise
