from types import SimpleNamespace

import pytest

from photo_cull import filesystem


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
@pytest.mark.parametrize("read_only", [False, True])
def test_deletion_on_writable_volumes(
    tmp_path, monkeypatch, platform, read_only
):
    monkeypatch.setattr(filesystem, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(filesystem, "QFile", SimpleNamespace(supportsMoveToTrash=lambda: True))
    monkeypatch.setattr(
        filesystem, "QStorageInfo", lambda _: SimpleNamespace(isReadOnly=lambda: read_only)
    )

    def statvfs(folder):
        assert platform in {"darwin", "linux"} and folder == tmp_path
        return SimpleNamespace(f_flag=int(read_only))

    monkeypatch.setattr(
        filesystem, "os", SimpleNamespace(statvfs=statvfs, ST_RDONLY=1, W_OK=2, access=lambda *_: True)
    )

    reason = filesystem.trash_unavailable_reason(tmp_path)

    assert reason == ("The selected folder is read-only." if read_only else None)


def test_macos_recognizes_external_volume_trash(tmp_path, monkeypatch):
    monkeypatch.setattr(filesystem, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(filesystem.os, "getuid", lambda: 501, raising=False)
    card = tmp_path / "SD Card"
    trashed = card / ".Trashes" / "501" / "photo.jpg"

    assert filesystem.trash_entry(str(trashed)) == (trashed, None)
    assert filesystem.trash_entry(str(card / ".Trashes" / "502" / "photo.jpg")) is None


def test_qt_without_capability_query_can_attempt_trash(tmp_path, monkeypatch):
    monkeypatch.setattr(filesystem, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(filesystem, "QFile", object())
    monkeypatch.setattr(filesystem, "QStorageInfo", lambda _: SimpleNamespace(isReadOnly=lambda: False))

    assert filesystem.trash_unavailable_reason(tmp_path) is None


def test_qt_unavailable_trash_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(filesystem, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(filesystem, "QFile", SimpleNamespace(supportsMoveToTrash=lambda: False))

    assert "unavailable" in filesystem.trash_unavailable_reason(tmp_path)


def test_windows_receipt_lookup_uses_the_selected_volume_and_current_user(tmp_path, monkeypatch):
    sid = "S-1-5-21-123-456-789-1001"
    volume = tmp_path / "volume"
    bin_folder = volume / "$Recycle.Bin" / sid
    bin_folder.mkdir(parents=True)
    (bin_folder / "$Rphoto.JPG").touch()
    (bin_folder / "$Iphoto.JPG").touch()
    (bin_folder / "$Rother.ARW").touch()
    windows = tmp_path / "Windows"
    monkeypatch.setenv("SystemRoot", str(windows))
    monkeypatch.setattr(
        filesystem, "QStorageInfo",
        lambda _: SimpleNamespace(isValid=lambda: True, rootPath=lambda: str(volume)),
    )

    def whoami(command, **_):
        assert command == [str(windows / "System32" / "whoami.exe"), "/user", "/fo", "csv", "/nh"]
        return b'"machine\\\xe9ric","' + sid.encode() + b'"\r\n'

    monkeypatch.setattr(filesystem.subprocess, "check_output", whoami)

    assert list(filesystem.windows_recycle_candidates(volume / "photos" / "photo.jpg")) == [
        bin_folder / "$Rphoto.JPG"
    ]
