import json
import subprocess
import sys

import pytest

from photo_cull import deletion, filesystem
from photo_cull.filesystem import TRASH_NAME, rename_exclusive
from photo_cull.scanner import scan_folder


@pytest.fixture
def reviewed_folder(tmp_path):
    folder = tmp_path / "review"
    folder.mkdir()
    (folder / "photo.JPG").write_bytes(b"JPEG fixture")
    (folder / "photo.ARW").write_bytes(b"RAW fixture")
    (folder / "photo.xmp").write_bytes(b"sidecar")
    pair, = scan_folder(folder).pairs
    return folder, deletion.folder_identity(folder), pair


def files_in(folder):
    return {path.name: path.read_bytes() for path in folder.iterdir()}


@pytest.fixture
def fake_trash(tmp_path, monkeypatch):
    folder = tmp_path / "trash"
    folder.mkdir()
    monkeypatch.setattr(deletion, "trash_rollback_directory", lambda: folder)
    return folder


def trash_file(path, trash_folder):
    target = trash_folder / path.name
    rename_exclusive(path, target)
    return str(target)


def test_success_moves_only_the_pair_directly_to_trash(reviewed_folder, fake_trash):
    folder, identity, pair = reviewed_folder
    calls = []

    def trash(path):
        assert path.parent == folder and path.is_file()
        assert not any(p.is_dir() for p in folder.iterdir())
        calls.append(path)
        return trash_file(path, fake_trash)

    deletion.delete_pair(folder, identity, pair, trash=trash)

    assert calls == [pair.jpeg.path, pair.raw.path]
    assert files_in(fake_trash) == {"photo.JPG": b"JPEG fixture", "photo.ARW": b"RAW fixture"}
    assert files_in(folder) == {"photo.xmp": b"sidecar"}


@pytest.mark.parametrize("step", [".jpg", ".arw"])
def test_recovers_for_each_failure(reviewed_folder, fake_trash, step):
    folder, identity, pair = reviewed_folder
    before = files_in(folder)

    def trash(path):
        if path.suffix.lower() == step:
            error = PermissionError("File in use")
            setattr(error, "winerror", 32)
            raise error
        return trash_file(path, fake_trash)

    with pytest.raises(OSError, match="Both originals") as failure:
        deletion.delete_pair(folder, identity, pair, trash=trash)

    assert not isinstance(failure.value, deletion.RecoveryRequired)
    assert files_in(folder) == before
    assert not list(fake_trash.iterdir())


@pytest.mark.parametrize("moves", [0, 1, 2])
def test_reopening_recovers_after_process_exit(reviewed_folder, fake_trash, moves):
    folder, identity, _ = reviewed_folder
    before = files_in(folder)
    script = """
import os
from pathlib import Path
import sys
from photo_cull import deletion
from photo_cull.filesystem import rename_exclusive
from photo_cull.scanner import scan_folder

folder = Path(sys.argv[1])
interrupt_after = int(sys.argv[2])
bin = Path(sys.argv[3])
moves = 0
write_journal = deletion._write_journal

def trash(source):
    global moves
    if moves == interrupt_after:
        os._exit(17)
    target = bin / source.name
    rename_exclusive(source, target)
    moves += 1
    return str(target)

def write_and_interrupt(*args, **kwargs):
    write_journal(*args, **kwargs)
    if moves == interrupt_after == 2:
        os._exit(17)

deletion._write_journal = write_and_interrupt
deletion.delete_pair(folder, deletion.folder_identity(folder), scan_folder(folder).pairs[0], trash=trash)
"""
    process = subprocess.run(
        [sys.executable, "-c", script, str(folder), str(moves), str(fake_trash)], timeout=10
    )
    assert process.returncode == 17
    assert len(list(folder.glob(".photo-cull-*.json"))) == 1
    assert len(list(fake_trash.iterdir())) == moves

    deletion.recover_folder(folder, identity)
    deletion.recover_folder(folder, identity)

    if moves == 2:
        assert files_in(folder) == {"photo.xmp": before["photo.xmp"]}
        assert files_in(fake_trash) == {name: before[name] for name in ("photo.JPG", "photo.ARW")}
    else:
        assert files_in(folder) == before
        assert not list(fake_trash.iterdir())


def test_rollback_preserves_replacements_and_retries_when_path_is_clear(reviewed_folder, fake_trash):
    folder, identity, pair = reviewed_folder

    def trash(path):
        if path == pair.jpeg.path:
            return trash_file(path, fake_trash)
        pair.jpeg.path.write_bytes(b"replacement")
        raise OSError("Trash unavailable")

    with pytest.raises(deletion.RecoveryRequired, match="photo.JPG"):
        deletion.delete_pair(folder, identity, pair, trash=trash)

    assert files_in(fake_trash) == {"photo.JPG": b"JPEG fixture"}
    assert pair.jpeg.path.read_bytes() == b"replacement"
    assert pair.raw.path.read_bytes() == b"RAW fixture"
    with pytest.raises(deletion.RecoveryRequired):
        deletion.recover_folder(folder, identity)
    pair.jpeg.path.rename(folder / "keep-replacement.jpg")

    deletion.recover_folder(folder, identity)

    assert pair.jpeg.path.read_bytes() == b"JPEG fixture"
    assert (folder / "keep-replacement.jpg").read_bytes() == b"replacement"
    assert not list(fake_trash.iterdir())


def test_failed_trash_without_receipt_stays_blocked(reviewed_folder, fake_trash):
    folder, identity, pair = reviewed_folder
    def trash(path):
        trash_file(path, fake_trash)
        raise OSError("Lost the Trash result")

    with pytest.raises(deletion.RecoveryRequired, match=f"Restore .* from {TRASH_NAME}"):
        deletion.delete_pair(folder, identity, pair, trash=trash)
    with pytest.raises(deletion.RecoveryRequired, match=f"Restore .* from {TRASH_NAME}"):
        deletion.recover_folder(folder, identity)

    for path in fake_trash.iterdir():
        rename_exclusive(path, folder / path.name)
    deletion.recover_folder(folder, identity)

    assert not list(folder.glob(".photo-cull-*.json"))
    assert pair.jpeg.path.read_bytes() == b"JPEG fixture"
    assert pair.raw.path.read_bytes() == b"RAW fixture"


def test_rollback_uses_renamed_trash_receipt_without_touching_existing_file(reviewed_folder, fake_trash):
    folder, identity, pair = reviewed_folder
    existing = fake_trash / pair.jpeg.path.name
    existing.write_bytes(b"earlier Trash item")
    renamed = fake_trash / "photo 2.JPG"

    def trash(path):
        if path == pair.raw.path:
            raise OSError("Trash rejected RAW")
        rename_exclusive(path, renamed)
        return str(renamed)

    with pytest.raises(OSError, match="Both originals"):
        deletion.delete_pair(folder, identity, pair, trash=trash)

    assert pair.jpeg.path.read_bytes() == b"JPEG fixture"
    assert files_in(fake_trash) == {existing.name: b"earlier Trash item"}


def test_platform_without_safe_rollback_keeps_receipt_for_manual_restore(
    reviewed_folder, fake_trash, monkeypatch
):
    folder, identity, pair = reviewed_folder
    monkeypatch.setattr(deletion, "trash_rollback_directory", lambda: None)

    def trash(path):
        if path == pair.raw.path:
            raise OSError("Trash rejected RAW")
        return trash_file(path, fake_trash)

    with pytest.raises(deletion.RecoveryRequired, match=f"Restore photo.JPG from {TRASH_NAME}"):
        deletion.delete_pair(folder, identity, pair, trash=trash)

    assert not pair.jpeg.path.exists()
    assert pair.raw.path.read_bytes() == b"RAW fixture"
    assert files_in(fake_trash) == {"photo.JPG": b"JPEG fixture"}
    journal, = folder.glob(".photo-cull-*.json")
    assert json.loads(journal.read_text(encoding="utf-8"))["receipts"] == {
        "photo.JPG": str(fake_trash / "photo.JPG")
    }
    rename_exclusive(fake_trash / "photo.JPG", pair.jpeg.path)
    deletion.recover_folder(folder, identity)
    assert not journal.exists()


def test_competing_instance_cannot_recover_or_delete_active_transaction(reviewed_folder):
    folder, identity, pair = reviewed_folder

    def trash(_stage):
        with pytest.raises(deletion.RecoveryRequired, match="Another Photo Cull operation"):
            deletion.recover_folder(folder, identity)
        with pytest.raises(deletion.RecoveryRequired, match="Another Photo Cull operation"):
            deletion.delete_pair(folder, identity, pair, trash=trash)
        raise OSError("Test canceled")

    with pytest.raises(OSError, match="Both originals"):
        deletion.delete_pair(folder, identity, pair, trash=trash)


@pytest.mark.parametrize("change", ["replacement", "missing", "ambiguous", "folder"])
def test_stale_reviews_cannot_trash_files(reviewed_folder, change):
    folder, identity, pair = reviewed_folder
    if change == "replacement":
        pair.jpeg.path.rename(folder / "moved.jpg")
        pair.jpeg.path.write_bytes(b"new file")
    elif change == "missing":
        pair.raw.path.rename(folder / "moved.ARW")
    elif change == "ambiguous":
        (folder / "photo.nef").write_bytes(b"new RAW")
    else:
        folder.rename(folder.with_name("old"))
        folder.mkdir()
    before = files_in(folder)

    with pytest.raises(deletion.StalePairError):
        deletion.delete_pair(folder, identity, pair, trash=lambda _: pytest.fail("Trashed a stale pair"))

    assert files_in(folder) == before


def test_exclusive_rename_preserves_source_and_destination(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"original")
    target.write_bytes(b"replacement")

    with pytest.raises(FileExistsError):
        rename_exclusive(source, target)

    assert source.read_bytes() == b"original"
    assert target.read_bytes() == b"replacement"


def test_invalid_recovery_journal_leaves_original_files_in_place(reviewed_folder):
    folder, identity, pair = reviewed_folder

    class Interrupted(BaseException):
        pass

    def interrupt(_stage):
        raise Interrupted()

    with pytest.raises(Interrupted):
        deletion.delete_pair(folder, identity, pair, trash=interrupt)

    journal = next(folder.glob(".photo-cull-*.json"))
    data = json.loads(journal.read_text(encoding="utf-8"))
    data["files"][0][0] = "../photo.JPG"
    journal.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(deletion.RecoveryRequired, match="Invalid file entry"):
        deletion.recover_folder(folder, identity)

    assert journal.is_file()
    assert pair.jpeg.path.read_bytes() == b"JPEG fixture"
    assert pair.raw.path.read_bytes() == b"RAW fixture"


def test_platform_gate_leaves_files_unchanged(reviewed_folder, monkeypatch):
    folder, identity, pair = reviewed_folder
    before = files_in(folder)
    monkeypatch.setattr(deletion, "trash_unavailable_reason", lambda _: "Trash has not been verified")

    with pytest.raises(OSError, match="Trash has not been verified"):
        deletion.delete_pair(folder, identity, pair)

    assert files_in(folder) == before


@pytest.mark.parametrize("qt_success", [False, True])
def test_native_trash_failure_preserves_pair(reviewed_folder, monkeypatch, qt_success):
    folder, identity, pair = reviewed_folder
    before = files_in(folder)
    calls = []

    class UnavailableTrash:
        def __init__(self, path):
            assert str(pair.jpeg.path) == path

        def moveToTrash(self):
            calls.append(pair.jpeg.path.read_bytes())
            return qt_success  # Exercise both an error and a no-op reported as success.

        def fileName(self):
            return ""

        def errorString(self):
            return "System trash is unavailable"

    monkeypatch.setattr(deletion, "trash_unavailable_reason", lambda _: None)
    monkeypatch.setattr(filesystem, "QFile", UnavailableTrash)

    with pytest.raises(OSError, match="Both originals"):
        deletion.delete_pair(folder, identity, pair)

    assert calls == [b"JPEG fixture"]
    assert files_in(folder) == before


def test_recovers_legacy_staging_journal(reviewed_folder):
    folder, identity, pair = reviewed_folder
    before = files_in(folder)
    token = "a" * 32
    stage = folder / f"Photo Cull {token}"
    stage.mkdir()
    (folder / f".photo-cull-{token}.json").write_text(json.dumps({
        "version": 1,
        "folder_inode": identity[1],
        "stage_inode": stage.stat().st_ino,
        "files": [[f.path.name, f.inode, f.size, f.modified_ns] for f in (pair.jpeg, pair.raw)],
    }), encoding="utf-8")
    rename_exclusive(pair.jpeg.path, stage / pair.jpeg.path.name)

    deletion.recover_folder(folder, identity)

    assert files_in(folder) == before


def test_undo_restores_both_exact_originals(reviewed_folder, fake_trash):
    folder, identity, pair = reviewed_folder
    before = files_in(folder)
    deleted = deletion.delete_pair(folder, identity, pair, trash=lambda path: trash_file(path, fake_trash))

    deletion.undo_delete(deleted)

    assert files_in(folder) == before
    assert not list(fake_trash.iterdir())


@pytest.mark.parametrize("obstacle", ["occupied", "missing", "unverified"])
def test_undo_preflights_both_files_before_restoring_either(
    reviewed_folder, fake_trash, monkeypatch, obstacle
):
    folder, identity, pair = reviewed_folder
    deleted = deletion.delete_pair(folder, identity, pair, trash=lambda path: trash_file(path, fake_trash))
    raw_in_trash = fake_trash / pair.raw.path.name
    if obstacle == "occupied":
        pair.raw.path.write_bytes(b"replacement")
    elif obstacle == "missing":
        raw_in_trash.rename(fake_trash / "unavailable")
    else:
        monkeypatch.setattr(deletion, "trash_rollback_directory", lambda: None)

    originals, trashed = files_in(folder), files_in(fake_trash)
    with pytest.raises(OSError, match="occupied|verify"):
        deletion.undo_delete(deleted)

    assert files_in(folder) == originals
    assert files_in(fake_trash) == trashed


@pytest.mark.parametrize("restore_count", [0, 1])
def test_reopening_folder_resumes_interrupted_undo(reviewed_folder, fake_trash, monkeypatch, restore_count):
    folder, identity, pair = reviewed_folder
    before = files_in(folder)
    deleted = deletion.delete_pair(folder, identity, pair, trash=lambda path: trash_file(path, fake_trash))
    restored = 0

    class Interrupted(BaseException):
        pass

    def interrupt_rename(source, destination):
        nonlocal restored
        if source.parent == fake_trash:
            if restored == restore_count:
                raise Interrupted()
            restored += 1
        rename_exclusive(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(deletion, "rename_exclusive", interrupt_rename)
        with pytest.raises(Interrupted):
            deletion.undo_delete(deleted)

    deletion.recover_folder(folder, identity)

    assert files_in(folder) == before
    assert not list(fake_trash.iterdir())
