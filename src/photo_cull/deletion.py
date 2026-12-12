"""Stage, trash, and recover a JPEG/RAW pair using a durable folder journal."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
from tempfile import mkstemp
from uuid import uuid4

from PySide6.QtCore import QLockFile

from .filesystem import TRASH_NAME, move_to_trash, rename_exclusive, trash_unavailable_reason
from .scanner import FileRecord, JPEG_EXTENSIONS, PhotoPair, RAW_EXTENSIONS, scan_folder


JOURNAL_NAME = re.compile(r"\.photo-cull-([0-9a-f]{32})\.json")
Move = Callable[[Path, Path], None]


class StalePairError(OSError):
    """The reviewed folder or pair changed since it was scanned."""


class RecoveryRequired(OSError):
    """The transaction still needs attention before another pair can be trashed."""


@dataclass(frozen=True)
class Transaction:
    journal: Path
    stage: Path
    stage_inode: int
    files: tuple[FileRecord, FileRecord]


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


def _write_journal(transaction: Transaction, folder_inode: int) -> None:
    folder = transaction.journal.parent
    data = {
        "version": 1,
        "folder_inode": folder_inode,
        "stage_inode": transaction.stage_inode,
        "files": [[f.path.name, f.inode, f.size, f.modified_ns] for f in transaction.files],
    }
    descriptor, temporary_name = mkstemp(dir=folder, prefix=".photo-cull-")
    temp = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(data, output)
            output.flush()
            os.fsync(output.fileno())
        rename_exclusive(temp, transaction.journal)
        _sync_folder(folder)
    finally:
        temp.unlink(missing_ok=True)


def _read_journal(journal: Path, expected: tuple[int, int]) -> Transaction:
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
        if data["version"] != 1 or data["folder_inode"] != expected[1]:
            raise ValueError("Recovery file version or folder identity does not match")
        stage_inode = data["stage_inode"]
        if type(stage_inode) is not int or stage_inode <= 0:
            raise ValueError("Staging directory identity is invalid")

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
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise RecoveryRequired(f"Check {journal} and {stage} manually. {error}") from error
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


def recover_folder(folder: Path, expected: tuple[int, int]) -> None:
    """Restore journaled pairs before displaying the review queue."""
    if not _pending(folder):
        return
    with _folder_lock(folder, expected):
        for journal in _pending(folder):
            _restore(_read_journal(journal, expected), expected, rename_exclusive)


def delete_pair(
    folder: Path,
    expected: tuple[int, int],
    pair: PhotoPair,
    *,
    move: Move = rename_exclusive,
    trash: Callable[[Path], str] | None = None,
) -> str:
    """Move both originals to Trash together or attempt to put both back."""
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

        token = uuid4().hex
        stage = folder / f"Photo Cull {token}"
        journal = folder / f".photo-cull-{token}.json"
        stage.mkdir(mode=0o700)
        try:
            transaction = Transaction(journal, stage, folder_identity(stage)[1], files)
            _write_journal(transaction, expected[1])
        except OSError as error:
            if _lstat(journal) is not None:
                raise RecoveryRequired(f"Reopen the folder to recover {stage}. {error}") from error
            with suppress(OSError):
                stage.rmdir()
            raise

        try:
            for record in files:
                _check_folder(folder, expected)
                if not _stage_present(transaction) or not _matches(record, _lstat(record.path)):
                    raise StalePairError(f"The staging directory or {record.path.name} changed.")
                move(record.path, stage / record.path.name)
            _check_folder(folder, expected)
            if not _stage_present(transaction) or set(stage.iterdir()) != {stage / f.path.name for f in files}:
                raise RecoveryRequired(f"Unexpected contents in {stage}.")
            if any(not _matches(record, _lstat(stage / record.path.name)) for record in files):
                raise RecoveryRequired(f"Could not verify both originals in {stage}.")
            if any(_lstat(record.path) is not None for record in files):
                raise RecoveryRequired("An original path was occupied during staging.")
            _sync_folder(stage)
            _sync_folder(folder)
            trash(stage)
            if _lstat(stage) is not None:
                raise OSError(f"{TRASH_NAME} did not move {stage}.")
        except OSError as error:
            try:
                _restore(transaction, expected, move)
            except OSError as recovery_error:
                raise RecoveryRequired(f"{error}\n{recovery_error}") from error
            if isinstance(error, StalePairError):
                raise
            raise OSError(
                f"Could not move the pair to {TRASH_NAME}. Both originals are in {folder}.\n{error}"
            ) from error

        try:
            journal.unlink()
            _sync_folder(folder)
        except OSError as error:
            raise RecoveryRequired(
                f"The pair moved to {TRASH_NAME} but cleanup failed. Check {stage.name} in {TRASH_NAME}. {error}"
            ) from error
        return stage.name
