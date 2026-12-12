from types import SimpleNamespace

import pytest

from photo_cull import filesystem


@pytest.mark.parametrize("platform", ["win32", "linux"])
@pytest.mark.parametrize("read_only", [False, True])
def test_windows_and_linux_enable_deletion_on_writable_folders(
    tmp_path, monkeypatch, platform, read_only
):
    monkeypatch.setattr(filesystem, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(filesystem, "QFile", SimpleNamespace(supportsMoveToTrash=lambda: True))
    monkeypatch.setattr(
        filesystem, "QStorageInfo", lambda _: SimpleNamespace(isReadOnly=lambda: read_only)
    )

    def statvfs(folder):
        assert platform == "linux" and folder == tmp_path
        return SimpleNamespace(f_flag=int(read_only))

    monkeypatch.setattr(
        filesystem, "os", SimpleNamespace(statvfs=statvfs, ST_RDONLY=1, W_OK=2, access=lambda *_: True)
    )

    reason = filesystem.trash_unavailable_reason(tmp_path)

    assert reason == ("The selected folder is read-only." if read_only else None)


def test_qt_without_capability_query_can_attempt_trash(tmp_path, monkeypatch):
    monkeypatch.setattr(filesystem, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(filesystem, "QFile", object())
    monkeypatch.setattr(filesystem, "QStorageInfo", lambda _: SimpleNamespace(isReadOnly=lambda: False))

    assert filesystem.trash_unavailable_reason(tmp_path) is None


def test_qt_unavailable_trash_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(filesystem, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(filesystem, "QFile", SimpleNamespace(supportsMoveToTrash=lambda: False))

    assert "unavailable" in filesystem.trash_unavailable_reason(tmp_path)
