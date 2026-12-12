"""Launch Photo Cull or the disposable Trash check."""

import argparse
from os.path import samestat
from pathlib import Path
from stat import S_ISDIR, S_ISREG
import sys
from tempfile import mkdtemp

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .filesystem import TRASH_NAME, move_to_trash
from .viewer import ViewerWindow


class TrashProbe:
    def __init__(self, parent: Path | None = None) -> None:
        self.folder = Path(mkdtemp(prefix="Photo Cull test ", dir=parent)).resolve()
        self.staging = self.folder / self.folder.name
        self.staging.mkdir(mode=0o700)
        self.jpeg = self.staging / "sample.jpg"
        raw = self.staging / "sample.dng"
        image = QImage(320, 200, QImage.Format.Format_RGB32)
        image.fill(0xFF286C75)
        if not image.save(str(self.jpeg)):
            raise OSError(f"Could not create a JPEG fixture in {self.folder}.")
        raw.write_bytes(b"Photo Cull disposable RAW placeholder\n")
        self.staging_identity = self.staging.lstat()
        self.fixtures = {path: path.lstat() for path in (self.jpeg, raw)}

    def read_jpeg(self) -> QImage:
        reader = QImageReader(str(self.jpeg), b"jpeg")
        reader.setAutoTransform(True)
        image = reader.read()
        if image.isNull():
            raise OSError(reader.errorString())
        return image

    def move_to_trash(self) -> str:
        stage = self.staging.lstat()
        if (
            not S_ISDIR(stage.st_mode)
            or not stage.st_ino
            or not samestat(self.staging_identity, stage)
        ):
            raise OSError("The original test directory could not be verified.")
        if set(self.staging.iterdir()) != self.fixtures.keys():
            raise OSError("The test directory contents have changed.")
        for path, original in self.fixtures.items():
            current = path.lstat()
            if (
                not S_ISREG(current.st_mode)
                or not current.st_ino
                or not samestat(original, current)
                or (original.st_size, original.st_mtime_ns)
                != (current.st_size, current.st_mtime_ns)
            ):
                raise OSError(f"The test file {path.name} has changed.")

        return move_to_trash(self.staging)


class ProbeWindow(QWidget):
    def __init__(self, probe: TrashProbe) -> None:
        super().__init__()
        self.probe = probe
        self.setWindowTitle("Photo Cull Trash Check")
        self.resize(520, 360)

        path = QLabel(str(probe.folder))
        path.setTextFormat(Qt.TextFormat.PlainText)
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        path.setWordWrap(True)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status = QLabel("Open the generated test folder to check its JPEG.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.open_button = QPushButton("Open Test Folder…")
        self.open_button.clicked.connect(self.open_folder)
        self.trash_button = QPushButton(f"Move Test Pair to {TRASH_NAME}")
        self.trash_button.setEnabled(False)
        self.trash_button.clicked.connect(self.trash_fixture)

        layout = QVBoxLayout(self)
        for widget in (
            path,
            self.preview,
            self.status,
            self.open_button,
            self.trash_button,
        ):
            layout.addWidget(widget)

    def open_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, "Open Test Folder", str(self.probe.folder)
        )
        if not selected:
            return
        if Path(selected).resolve() != self.probe.folder:
            self.status.setText("Choose the generated test folder shown above.")
            return
        try:
            image = self.probe.read_jpeg()
        except OSError as error:
            self.status.setText(f"JPEG check failed. {error}")
            return
        self.preview.setPixmap(QPixmap.fromImage(image))
        self.status.setText(f"Decoded sample.jpg ({image.width()} × {image.height()}).")
        self.trash_button.setEnabled(True)

    def trash_fixture(self) -> None:
        self.trash_button.setEnabled(False)
        try:
            trash_path = self.probe.move_to_trash()
        except OSError as error:
            self.status.setText(
                f"Trash check failed. {error}\nCheck {self.probe.staging}."
            )
            return
        self.open_button.setEnabled(False)
        self.status.setText(
            f"Moved {self.probe.staging.name} to Trash or Recycle Bin. "
            f"Restore that folder to check both files.\n{trash_path}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trash-check", action="store_true", help="Run the disposable Trash check")
    parser.add_argument(
        "--fixture-parent", type=Path, help="Run the Trash check in this directory or volume"
    )
    args = parser.parse_args()
    app = QApplication([sys.argv[0]])
    window: QWidget
    if args.trash_check or args.fixture_parent is not None:
        try:
            window = ProbeWindow(TrashProbe(args.fixture_parent))
        except OSError as error:
            QMessageBox.critical(None, "Photo Cull Trash Check", str(error))
            return 1
    else:
        window = ViewerWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
