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


def test_success_moves_only_the_pair_to_trash(reviewed_folder, tmp_path):
    folder, identity, pair = reviewed_folder
    fake_trash = tmp_path / "trash"

    def trash(stage):
        assert files_in(stage) == {"photo.JPG": b"JPEG fixture", "photo.ARW": b"RAW fixture"}
        rename_exclusive(stage, fake_trash)
        return str(fake_trash)

    name = deletion.delete_pair(folder, identity, pair, trash=trash)

    assert name.startswith("Photo Cull ")
    assert files_in(fake_trash) == {"photo.JPG": b"JPEG fixture", "photo.ARW": b"RAW fixture"}
    assert files_in(folder) == {"photo.xmp": b"sidecar"}


@pytest.mark.parametrize("step", [".jpg", ".arw", "trash"])
def test_recovers_for_each_failure(reviewed_folder, step):
    folder, identity, pair = reviewed_folder
    before = files_in(folder)

    def move(source, target):
        if source.parent == folder and source.suffix.lower() == step:
            error = PermissionError("File in use")
            setattr(error, "winerror", 32)
            raise error
        rename_exclusive(source, target)

    def trash(_stage):
        raise PermissionError("Trash unavailable")

    with pytest.raises(OSError, match="Both originals") as failure:
        deletion.delete_pair(folder, identity, pair, move=move, trash=trash)

    assert not isinstance(failure.value, deletion.RecoveryRequired)
    assert files_in(folder) == before


@pytest.mark.parametrize("moves", [0, 1, 2])
def test_reopening_recovers_after_process_exit(reviewed_folder, moves):
    folder, identity, _ = reviewed_folder
    before = files_in(folder)
    script = """
import os
from pathlib import Path
import sys
from photo_cull.deletion import delete_pair, folder_identity
from photo_cull.filesystem import rename_exclusive
from photo_cull.scanner import scan_folder

folder = Path(sys.argv[1])
interrupt_after = int(sys.argv[2])
moves = 0

def move(source, target):
    global moves
    if moves == interrupt_after:
        os._exit(17)
    rename_exclusive(source, target)
    moves += 1

def trash(_stage):
    os._exit(17)

delete_pair(folder, folder_identity(folder), scan_folder(folder).pairs[0], move=move, trash=trash)
"""
    process = subprocess.run([sys.executable, "-c", script, str(folder), str(moves)], timeout=10)
    assert process.returncode == 17
    assert len(list(folder.glob(".photo-cull-*.json"))) == 1
    assert len(list(next(folder.glob("Photo Cull *")).iterdir())) == moves

    deletion.recover_folder(folder, identity)
    deletion.recover_folder(folder, identity)

    assert files_in(folder) == before


def test_rollback_preserves_replacements_and_retries_when_path_is_clear(reviewed_folder):
    folder, identity, pair = reviewed_folder

    def trash(_stage):
        pair.jpeg.path.write_bytes(b"replacement")
        raise OSError("Trash unavailable")

    with pytest.raises(deletion.RecoveryRequired, match="photo.JPG"):
        deletion.delete_pair(folder, identity, pair, trash=trash)

    stage = next(folder.glob("Photo Cull *"))
    assert files_in(stage) == {"photo.JPG": b"JPEG fixture"}
    assert pair.jpeg.path.read_bytes() == b"replacement"
    assert pair.raw.path.read_bytes() == b"RAW fixture"
    with pytest.raises(deletion.RecoveryRequired):
        deletion.recover_folder(folder, identity)
    pair.jpeg.path.rename(folder / "keep-replacement.jpg")

    deletion.recover_folder(folder, identity)

    assert pair.jpeg.path.read_bytes() == b"JPEG fixture"
    assert (folder / "keep-replacement.jpg").read_bytes() == b"replacement"
    assert not stage.exists()


def test_failed_trash_after_stage_disappeared_stays_blocked(reviewed_folder, tmp_path):
    folder, identity, pair = reviewed_folder
    fake_trash = tmp_path / "trash"

    def trash(stage):
        rename_exclusive(stage, fake_trash)
        raise OSError("Lost the Trash result")

    with pytest.raises(deletion.RecoveryRequired, match=f"Look for .* in {TRASH_NAME}"):
        deletion.delete_pair(folder, identity, pair, trash=trash)
    with pytest.raises(deletion.RecoveryRequired, match=f"Look for .* in {TRASH_NAME}"):
        deletion.recover_folder(folder, identity)

    for path in fake_trash.iterdir():
        rename_exclusive(path, folder / path.name)
    deletion.recover_folder(folder, identity)

    assert not list(folder.glob(".photo-cull-*.json"))
    assert pair.jpeg.path.read_bytes() == b"JPEG fixture"
    assert pair.raw.path.read_bytes() == b"RAW fixture"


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
def test_stale_reviews_cannot_stage_files(reviewed_folder, change):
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


def test_invalid_recovery_journal_leaves_staged_files_in_place(reviewed_folder):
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
    stage = next(folder.glob("Photo Cull *"))

    with pytest.raises(deletion.RecoveryRequired, match="Invalid file entry"):
        deletion.recover_folder(folder, identity)

    assert journal.is_file()
    assert files_in(stage) == {"photo.JPG": b"JPEG fixture", "photo.ARW": b"RAW fixture"}
    assert not pair.jpeg.path.exists()
    assert not pair.raw.path.exists()


def test_platform_gate_leaves_files_unchanged(reviewed_folder, monkeypatch):
    folder, identity, pair = reviewed_folder
    before = files_in(folder)
    monkeypatch.setattr(deletion, "trash_unavailable_reason", lambda _: "Trash has not been verified")

    with pytest.raises(OSError, match="Trash has not been verified"):
        deletion.delete_pair(folder, identity, pair)

    assert files_in(folder) == before


@pytest.mark.parametrize("qt_success", [False, True])
def test_native_trash_failure_restores_staged_pair(reviewed_folder, monkeypatch, qt_success):
    folder, identity, pair = reviewed_folder
    before = files_in(folder)
    calls = []

    class UnavailableTrash:
        def __init__(self, path):
            self.stage = next(folder.glob("Photo Cull *"))
            assert str(self.stage) == path

        def moveToTrash(self):
            calls.append(files_in(self.stage))
            return qt_success  # Exercise both an error and a no-op reported as success.

        def fileName(self):
            return ""

        def errorString(self):
            return "System trash is unavailable"

    monkeypatch.setattr(deletion, "trash_unavailable_reason", lambda _: None)
    monkeypatch.setattr(filesystem, "QFile", UnavailableTrash)

    with pytest.raises(OSError, match="Both originals"):
        deletion.delete_pair(folder, identity, pair)

    assert calls == [{"photo.JPG": b"JPEG fixture", "photo.ARW": b"RAW fixture"}]
    assert files_in(folder) == before
