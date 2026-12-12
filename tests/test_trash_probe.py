import pytest
from PySide6.QtWidgets import QFileDialog

from photo_cull import app, filesystem


def test_opens_only_the_generated_folder(qt_app, tmp_path, monkeypatch):
    probe = app.TrashProbe(tmp_path)
    window = app.ProbeWindow(probe)
    selected_folders = iter(["", str(tmp_path), str(probe.folder)])
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: next(selected_folders))

    window.open_button.click()
    assert not window.trash_button.isEnabled()
    window.open_button.click()
    assert not window.trash_button.isEnabled()
    window.open_button.click()
    assert window.trash_button.isEnabled()
    assert window.preview.pixmap().size().toTuple() == (320, 200)


def test_trash_rejection_preserves_both_fixtures(qt_app, tmp_path, monkeypatch):
    probe = app.TrashProbe(tmp_path)
    originals = {path: path.read_bytes() for path in probe.fixtures}

    class FailedTrash:
        def __init__(self, path):
            assert path == str(probe.staging)

        def moveToTrash(self):
            return False

        def errorString(self):
            return "Trash unavailable"

    monkeypatch.setattr(filesystem, "QFile", FailedTrash)
    with pytest.raises(OSError, match="Trash unavailable"):
        probe.move_to_trash()
    assert {path: path.read_bytes() for path in originals} == originals


def test_refuses_to_trash_added_files(qt_app, tmp_path):
    probe = app.TrashProbe(tmp_path)
    extra = probe.staging / "unrelated.txt"
    extra.write_text("Keep me", encoding="utf-8")

    with pytest.raises(OSError, match="contents have changed"):
        probe.move_to_trash()
    assert extra.read_text(encoding="utf-8") == "Keep me"
