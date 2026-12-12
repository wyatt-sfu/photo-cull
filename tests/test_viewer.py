import struct
from threading import Event
from time import monotonic, sleep

import pytest
from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from photo_cull import viewer
from photo_cull.deletion import delete_pair
from photo_cull.filesystem import rename_exclusive
from photo_cull.preview import load_preview


@pytest.fixture
def window(qt_app):
    window = viewer.ViewerWindow()
    window.show()
    qt_app.processEvents()
    yield window
    window.close()
    window.deleteLater()
    qt_app.processEvents()


def wait_until(check):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        QApplication.processEvents()
        if check():
            return
        sleep(0.005)
    assert check()


def make_pair(folder, stem, color="teal"):
    image = QImage(320, 200, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    assert image.save(str(folder / f"{stem}.jpg"))
    (folder / f"{stem}.arw").write_bytes(b"RAW placeholder")


def has_preview(window):
    pixmap = window.preview.pixmap()
    return pixmap is not None and not pixmap.isNull()


def test_preview_applies_exif_orientation_within_viewport(qt_app, tmp_path):
    make_pair(tmp_path, "rotated")
    path = tmp_path / "rotated.jpg"
    original = path.read_bytes()
    # TIFF IFD0 with one SHORT entry. EXIF orientation 6 rotates 90° clockwise.
    tiff = b"II" + struct.pack("<HIHHHIHI", 42, 8, 1, 0x0112, 3, 1, 6, 0)
    exif = b"Exif\0\0" + tiff
    path.write_bytes(original[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + original[2:])

    preview = load_preview(path, QSize(100, 80))

    assert preview.size() == QSize(50, 80)


def test_thin_jpeg_preview_keeps_one_pixel_on_short_axis(qt_app, tmp_path):
    path = tmp_path / "thin.jpg"
    image = QImage(1, 2000, QImage.Format.Format_RGB32)
    image.fill(QColor("teal"))
    assert image.save(str(path))

    assert load_preview(path, QSize(100, 60)).size() == QSize(1, 60)


def test_navigates_large_folder_and_skips_corrupt_preview(window, tmp_path, monkeypatch):
    make_pair(tmp_path, "IMG_1")
    make_pair(tmp_path, "IMG_3")
    jpeg = (tmp_path / "IMG_1.jpg").read_bytes()
    for index in range(2, 302):
        if index == 3:
            continue
        (tmp_path / f"IMG_{index}.jpg").write_bytes(b"invalid JPEG" if index == 2 else jpeg)
        (tmp_path / f"IMG_{index}.dng").touch()
    (tmp_path / "incomplete.jpg").touch()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))

    window.open_button.click()
    wait_until(lambda: has_preview(window))
    assert window.position.text() == "1 of 301"
    assert "1 incomplete, 0 ambiguous" in window.skipped.text()
    QTest.keyClick(window, Qt.Key.Key_Left)
    assert window.position.text() == "1 of 301"
    QTest.keyClick(window, Qt.Key.Key_Right)
    wait_until(lambda: "Could not preview" in window.preview.text())
    assert window.jpeg_label.text().endswith("IMG_2.jpg")
    assert window.raw_label.text().endswith("IMG_2.dng")
    assert not has_preview(window)
    assert not window.delete_button.isEnabled()
    window.next.click()
    wait_until(lambda: has_preview(window))
    assert window.jpeg_label.text().endswith("IMG_3.jpg")
    QTest.keyClick(window, Qt.Key.Key_Left)
    wait_until(lambda: window.position.text() == "2 of 301")
    for _ in range(20):
        QTest.keyClick(window, Qt.Key.Key_Right)
    wait_until(lambda: window.position.text() == "22 of 301")
    assert window.position.text() == "22 of 301"
    assert window.jpeg_label.text().endswith("IMG_22.jpg")
    assert window.raw_label.text().endswith("IMG_22.dng")


def test_navigation_keeps_current_preview_until_next_is_ready(window, tmp_path, monkeypatch):
    make_pair(tmp_path, "IMG_1")
    make_pair(tmp_path, "IMG_2")
    started, release = Event(), Event()

    def delayed_preview(path, bounds):
        if path.name == "IMG_2.jpg":
            started.set()
            if not release.wait(timeout=5):
                raise OSError("Timed out waiting for the test to release the preview")
        return load_preview(path, bounds)

    monkeypatch.setattr(viewer, "load_preview", delayed_preview)
    monkeypatch.setattr(viewer, "trash_unavailable_reason", lambda _: None)
    try:
        window.open_folder(tmp_path)
        wait_until(window.delete_button.isEnabled)
        window.next.click()
        wait_until(started.is_set)
        assert has_preview(window)
        assert window.jpeg_label.text().endswith("IMG_1.jpg")
        assert not window.delete_button.isEnabled()
    finally:
        release.set()

    wait_until(window.delete_button.isEnabled)
    assert window.jpeg_label.text().endswith("IMG_2.jpg")


@pytest.mark.parametrize("switch_folder", [False, True])
def test_late_preview_cannot_replace_current_pair(window, qt_app, tmp_path, monkeypatch, switch_folder):
    destination = tmp_path / "other" if switch_folder else tmp_path
    destination.mkdir(exist_ok=True)
    make_pair(tmp_path, "IMG_1", "red")
    make_pair(destination, "IMG_2", "blue")
    started, release = Event(), Event()

    def delayed_preview(path, bounds):
        if path.name == "IMG_1.jpg":
            started.set()
            if not release.wait(timeout=5):
                raise OSError("Timed out waiting for the test to release the preview")
        return load_preview(path, bounds)

    monkeypatch.setattr(viewer, "load_preview", delayed_preview)
    try:
        window.open_folder(tmp_path)
        wait_until(started.is_set)
        if switch_folder:
            window.open_folder(destination)
        else:
            window.next.click()
        wait_until(lambda: has_preview(window))
        assert window.jpeg_label.text().endswith("IMG_2.jpg")
    finally:
        release.set()
    assert window._preview_pool.waitForDone(3000)
    qt_app.processEvents()
    color = window.preview.pixmap().toImage().pixelColor(20, 20)
    assert color.blue() > 200 and color.red() < 30
    assert window.raw_label.text().endswith("IMG_2.arw")


def test_late_scan_cannot_replace_new_folder(window, qt_app, tmp_path, monkeypatch):
    first = tmp_path / "first"
    first.mkdir()
    make_pair(first, "old")
    started, release = Event(), Event()
    scan_folder = viewer.scan_folder

    def delayed_scan(folder):
        if folder == first:
            started.set()
            if not release.wait(timeout=5):
                raise OSError("Timed out waiting for the test to release the scan")
        return scan_folder(folder)

    monkeypatch.setattr(viewer, "scan_folder", delayed_scan)
    try:
        window.open_folder(first)
        wait_until(started.is_set)
        window.open_folder(tmp_path)
        wait_until(lambda: "No matched" in window.preview.text())
    finally:
        release.set()
    assert window._scan_pool.waitForDone(3000)
    qt_app.processEvents()
    assert "No matched" in window.preview.text()
    assert window.jpeg_label.text() == ""
    assert not window.next.isEnabled()


def test_scan_error_stays_visible_when_folder_picker_is_canceled(window, tmp_path, monkeypatch):
    window.open_folder(tmp_path / "missing")
    wait_until(lambda: "Could not scan" in window.preview.text())
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: "")
    window.open_button.click()
    assert "Could not scan" in window.preview.text()
    assert not window.previous.isEnabled()
    assert not window.next.isEnabled()


def test_delete_key_button_and_repeat_keep_selection_in_sync(window, tmp_path, monkeypatch):
    folder, trash = tmp_path / "review", tmp_path / "trash"
    folder.mkdir()
    trash.mkdir()
    for stem in ("IMG_1", "IMG_2", "IMG_3"):
        make_pair(folder, stem)
    started, release = Event(), Event()
    moved = []

    def move_to_fake_trash(path):
        if path.name == "IMG_2.jpg":
            started.set()
            if not release.wait(timeout=5):
                raise OSError("Timed out waiting for the test to release Trash")
        target = trash / path.name
        rename_exclusive(path, target)
        if path.suffix == ".arw":
            moved.append(path.stem)
        return str(target)

    monkeypatch.setattr(viewer, "trash_unavailable_reason", lambda _: None)
    monkeypatch.setattr(
        viewer, "delete_pair",
        lambda pair: delete_pair(pair, trash=move_to_fake_trash),
    )
    try:
        window.open_folder(folder)
        wait_until(window.delete_button.isEnabled)
        QTest.keyClick(window, Qt.Key.Key_Right)
        wait_until(window.delete_button.isEnabled)
        QTest.keyClick(window, Qt.Key.Key_D)
        wait_until(started.is_set)
        assert window.jpeg_label.text().endswith("IMG_2.jpg")
        assert not window.open_button.isEnabled()
        assert not window.previous.isEnabled()
        assert not window.next.isEnabled()
        assert not window.delete_button.isEnabled()
        QTest.keyClick(window, Qt.Key.Key_Delete)
    finally:
        release.set()

    wait_until(window.delete_button.isEnabled)
    assert window.jpeg_label.text().endswith("IMG_3.jpg")
    repeat = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier, "", True)
    QApplication.sendEvent(window, repeat)
    assert window.delete_button.isEnabled()
    assert moved == ["IMG_2"]
    window.delete_button.click()
    wait_until(window.delete_button.isEnabled)
    assert window.jpeg_label.text().endswith("IMG_1.jpg")
    assert window.position.text() == "1 of 1"
    window.delete_button.click()
    wait_until(lambda: "No pairs left" in window.preview.text())
    assert not window.delete_button.isEnabled()
    assert moved == ["IMG_2", "IMG_3", "IMG_1"]


def test_u_restores_only_the_latest_pair_and_selects_it(window, tmp_path, monkeypatch):
    folder, trash, other = (tmp_path / name for name in ("review", "trash", "other"))
    for path in (folder, trash, other):
        path.mkdir()
    for stem in ("IMG_1", "IMG_2", "IMG_3"):
        make_pair(folder, stem)
    make_pair(other, "another")

    def move_to_fake_trash(path):
        target = trash / path.name
        rename_exclusive(path, target)
        return str(target)

    monkeypatch.setattr("photo_cull.filesystem.trash_restore_directory", lambda: trash)
    monkeypatch.setattr(viewer, "trash_unavailable_reason", lambda _: None)
    monkeypatch.setattr(
        viewer, "delete_pair",
        lambda pair: delete_pair(pair, trash=move_to_fake_trash),
    )
    window.open_folder(folder)
    wait_until(window.delete_button.isEnabled)
    assert not window.undo_button.isEnabled()
    window.delete_button.click()
    wait_until(window.delete_button.isEnabled)
    window.delete_button.click()
    wait_until(window.delete_button.isEnabled)
    assert window.jpeg_label.text().endswith("IMG_3.jpg")

    window.open_folder(other)
    wait_until(window.delete_button.isEnabled)
    QTest.keyClick(window, Qt.Key.Key_U)
    wait_until(lambda: window.jpeg_label.text().endswith("IMG_2.jpg") and window.delete_button.isEnabled())

    assert window.folder_label.text() == str(folder)
    assert window.raw_label.text().endswith("IMG_2.arw")
    assert window.position.text() == "1 of 2"
    assert not window.undo_button.isEnabled()
    QTest.keyClick(window, Qt.Key.Key_U)
    assert {path.name for path in trash.iterdir()} == {"IMG_1.jpg", "IMG_1.arw"}


def test_backend_exception_does_not_leave_viewer_busy(window, tmp_path, monkeypatch):
    make_pair(tmp_path, "photo")

    def fail(_):
        raise RuntimeError("Trash backend failed")

    monkeypatch.setattr(viewer, "trash_unavailable_reason", lambda _: None)
    monkeypatch.setattr(viewer, "delete_pair", fail)
    window.open_folder(tmp_path)
    wait_until(window.delete_button.isEnabled)

    QTest.keyClick(window, Qt.Key.Key_D)

    wait_until(lambda: window.delete_button.isEnabled() and window.status.text() == "Trash backend failed")
    assert window.open_button.isEnabled()
    assert window.position.text() == "1 of 1"
