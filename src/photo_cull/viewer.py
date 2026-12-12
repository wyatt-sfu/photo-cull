"""Review JPEG previews and move selected pairs to Trash."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QCloseEvent, QImage, QKeySequence, QPalette, QPixmap, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .deletion import (
    DeletedPair, RecoveryRequired, StalePairError, delete_pair, folder_identity, recover_folder, undo_delete,
)
from .filesystem import TRASH_NAME, trash_rollback_directory, trash_unavailable_reason
from .preview import load_preview
from .scanner import PhotoPair, ScanResult, scan_folder


@dataclass(frozen=True)
class FolderReview:
    scan: ScanResult
    identity: tuple[int, int] | None
    deletion_block: str | None


def load_folder(folder: Path) -> FolderReview:
    identity = None
    try:
        identity = folder_identity(folder)
        recover_folder(folder, identity)
    except OSError as error:
        block = str(error)
    else:
        block = trash_unavailable_reason(folder)
    scan = scan_folder(folder)
    if identity is not None and folder_identity(folder) != identity:
        raise StalePairError("The selected folder changed during the scan. Open it again to review it.")
    return FolderReview(scan, identity, block)


class WorkSignals(QObject):
    finished = Signal(int, object)


class BackgroundWork(QRunnable):
    def __init__(self, request: int, operation: Callable[[], FolderReview | QImage | DeletedPair | None]) -> None:
        super().__init__()
        self.request = request
        self.operation = operation
        self.signals = WorkSignals()

    def run(self) -> None:
        try:
            result = self.operation()
        except OSError as error:
            self.signals.finished.emit(self.request, error)
        else:
            self.signals.finished.emit(self.request, result)


class PreviewLabel(QLabel):
    viewport_resized = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._source = QPixmap()
        self.setAccessibleName("Photo preview")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setBackgroundRole(QPalette.ColorRole.Base)
        self.setAutoFillBackground(True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(160, 120)

    def pixel_size(self) -> QSize:
        return self.contentsRect().size() * self.devicePixelRatioF()

    def show_message(self, message: str) -> None:
        self._source = QPixmap()
        self.setText(message)

    def show_image(self, image: QImage) -> None:
        self._source = QPixmap.fromImage(image)
        self._scale_image()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._scale_image()
        self.viewport_resized.emit()

    def _scale_image(self) -> None:
        if self._source.isNull():
            return
        pixmap = self._source.scaled(
            self.pixel_size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        pixmap.setDevicePixelRatio(self.devicePixelRatioF())
        self.setPixmap(pixmap)


class ViewerWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Photo Cull")
        self.resize(900, 680)
        self._folder: Path | None = None
        self._folder_identity: tuple[int, int] | None = None
        self._scan: ScanResult | None = None
        self._index = 0
        self._scan_request = 0
        self._preview_request = 0
        self._requested_size = QSize()
        self._preview_ready = False
        self._file_action_pending = False
        self._last_deleted: DeletedPair | None = None
        self._selection_after_scan: PhotoPair | None = None
        self._deletion_block: str | None = None
        self._picker_open = False
        self._scan_pool = QThreadPool(self)
        self._preview_pool = QThreadPool(self)
        self._scan_pool.setMaxThreadCount(2)
        self._preview_pool.setMaxThreadCount(2)

        self.open_button = QPushButton("Open Folder…")
        self.open_button.clicked.connect(self.choose_folder)
        self.folder_label = self._text_label()
        self.preview = PreviewLabel()
        self.jpeg_label = self._text_label()
        self.raw_label = self._text_label()
        self.position = self._text_label()
        self.status = self._text_label()
        self.skipped = QPushButton()
        self.skipped.clicked.connect(self._show_skipped)
        self.previous = QPushButton("Previous")
        self.previous.clicked.connect(lambda: self._navigate(-1))
        self.next = QPushButton("Next")
        self.next.clicked.connect(lambda: self._navigate(1))
        self.delete_button = QPushButton(f"Move Pair to {TRASH_NAME}")
        self.delete_button.clicked.connect(self._delete_current_pair)
        self.undo_button = QPushButton("Undo Delete")
        self.undo_button.setToolTip("Restore the last deleted pair (U)")
        self.undo_button.clicked.connect(self._undo_last_delete)

        self._left = QShortcut(QKeySequence(Qt.Key.Key_Left), self)
        self._left.activated.connect(self.previous.click)
        self._right = QShortcut(QKeySequence(Qt.Key.Key_Right), self)
        self._right.activated.connect(self.next.click)
        self._open = QShortcut(QKeySequence(QKeySequence.StandardKey.Open), self)
        self._open.activated.connect(self.open_button.click)
        delete_keys = [QKeySequence(Qt.Key.Key_Delete)]
        if sys.platform == "darwin":
            delete_keys.append(QKeySequence(Qt.Key.Key_Backspace))
        self._delete_shortcut = QShortcut(self)
        self._delete_shortcut.setKeys(delete_keys)
        self._delete_shortcut.setAutoRepeat(False)
        self._delete_shortcut.activated.connect(self._delete_current_pair)
        self._undo_shortcut = QShortcut(QKeySequence(Qt.Key.Key_U), self)
        self._undo_shortcut.setAutoRepeat(False)
        self._undo_shortcut.activated.connect(self._undo_last_delete)

        header = QHBoxLayout()
        header.addWidget(self.open_button)
        header.addWidget(self.folder_label, 1)
        footer = QHBoxLayout()
        footer.addWidget(self.position)
        footer.addWidget(self.skipped)
        footer.addStretch()
        footer.addWidget(self.previous)
        footer.addWidget(self.next)
        footer.addWidget(self.undo_button)
        footer.addWidget(self.delete_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addLayout(header)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.jpeg_label)
        layout.addWidget(self.raw_label)
        layout.addWidget(self.status)
        layout.addLayout(footer)

        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(150)
        self._resize_timer.timeout.connect(self._refresh_preview_size)
        self.preview.viewport_resized.connect(self._resize_timer.start)

        self._show_pair()
        self.preview.show_message("Open a folder to review its JPEG and RAW pairs.")

    @staticmethod
    def _text_label() -> QLabel:
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    @Slot()
    def choose_folder(self) -> None:
        if self._file_action_pending:
            return
        start = str(self._folder) if self._folder is not None else str(Path.home())
        self._picker_open = True
        try:
            selected = QFileDialog.getExistingDirectory(self, "Open Photo Folder", start)
        finally:
            self._picker_open = False
        if selected:
            self.open_folder(Path(selected))

    def open_folder(self, folder: Path, *, notice: str = "", selection: PhotoPair | None = None) -> None:
        if self._file_action_pending:
            return
        folder = folder.absolute()
        self._folder = folder
        self._folder_identity = None
        self._deletion_block = None
        self._set_status(notice)
        self.folder_label.setText(str(folder))
        self._scan = None
        self._index = 0
        self._selection_after_scan = selection
        self._show_pair()
        self.preview.show_message("Scanning folder…")

        self._scan_request += 1
        self._scan_pool.clear()
        work = BackgroundWork(self._scan_request, lambda: load_folder(folder))
        work.signals.finished.connect(self._scan_finished, Qt.ConnectionType.QueuedConnection)
        self._scan_pool.start(work)

    @Slot(int, object)
    def _scan_finished(self, request: int, result: FolderReview | OSError) -> None:
        if request != self._scan_request:
            return
        selection = self._selection_after_scan
        self._selection_after_scan = None
        if isinstance(result, OSError):
            self.preview.show_message(f"Could not scan this folder.\n{result}")
            return
        self._scan = result.scan
        if selection is not None:
            self._index = next((i for i, pair in enumerate(result.scan.pairs) if pair == selection), 0)
        self._folder_identity = result.identity
        self._deletion_block = result.deletion_block
        if result.deletion_block is not None:
            self._set_status(result.deletion_block)
        self._show_pair()
        if not result.scan.pairs:
            self.preview.show_message("No matched JPEG and RAW pairs in this folder.")

    def _current_pair(self) -> PhotoPair | None:
        if self._scan is None or not self._scan.pairs:
            return None
        return self._scan.pairs[self._index]

    def _navigate(self, offset: int) -> None:
        if (
            not self._file_action_pending and self._scan is not None
            and 0 <= self._index + offset < len(self._scan.pairs)
        ):
            self._index += offset
            self._show_pair()

    def _show_pair(self) -> None:
        self._resize_timer.stop()
        self._preview_ready = False
        scan = self._scan
        pair = self._current_pair()
        total = len(scan.pairs) if scan is not None else 0
        self._update_controls()
        self.position.setText(f"{self._index + 1} of {total}" if pair else "")

        has_skipped = scan is not None and bool(scan.incomplete or scan.ambiguous)
        self.skipped.setVisible(has_skipped)
        if scan is not None and has_skipped:
            self.skipped.setText(
                f"Skipped · {scan.incomplete_count} incomplete, {scan.ambiguous_count} ambiguous"
            )
        self.jpeg_label.setText(f"JPEG  {pair.jpeg.path.name}" if pair else "")
        self.raw_label.setText(f"RAW  {pair.raw.path.name}" if pair else "")
        if pair is not None:
            self.preview.show_message("Loading preview…")
            self._request_preview(pair.jpeg.path)
        else:
            self._preview_request += 1
            self._preview_pool.clear()

    def _update_controls(self) -> None:
        total = len(self._scan.pairs) if self._scan is not None else 0
        idle = not self._file_action_pending
        self.open_button.setEnabled(idle)
        self.previous.setEnabled(idle and self._index > 0)
        self.next.setEnabled(idle and self._index + 1 < total)
        self.skipped.setEnabled(idle)
        can_delete = (
            idle and self._preview_ready
            and self._folder_identity is not None and self._deletion_block is None
        )
        self.delete_button.setEnabled(can_delete)
        self._delete_shortcut.setEnabled(can_delete)
        can_undo = idle and self._last_deleted is not None
        self.undo_button.setEnabled(can_undo)
        self._undo_shortcut.setEnabled(can_undo)

    def _set_status(self, message: str) -> None:
        self.status.setText(message)
        self.status.setVisible(bool(message))

    def _request_preview(self, path: Path) -> None:
        self._preview_ready = False
        self._update_controls()
        self._preview_request += 1
        self._preview_pool.clear()
        bounds = self.preview.pixel_size().expandedTo(QSize(1, 1))
        self._requested_size = bounds
        work = BackgroundWork(self._preview_request, lambda: load_preview(path, bounds))
        work.signals.finished.connect(self._preview_finished, Qt.ConnectionType.QueuedConnection)
        self._preview_pool.start(work)

    @Slot()
    def _refresh_preview_size(self) -> None:
        pair = self._current_pair()
        if not self._file_action_pending and pair is not None and self.preview.pixel_size() != self._requested_size:
            self._request_preview(pair.jpeg.path)

    @Slot(int, object)
    def _preview_finished(self, request: int, result: QImage | OSError) -> None:
        if request != self._preview_request:
            return
        if isinstance(result, OSError):
            self.preview.show_message(f"Could not preview this JPEG.\n{result}")
        else:
            self.preview.show_image(result)
            self._preview_ready = True
        self._update_controls()

    @Slot()
    def _delete_current_pair(self) -> None:
        if (
            not self.delete_button.isEnabled() or self._picker_open
            or QApplication.activeModalWidget() is not None
        ):
            return
        pair, folder, identity = self._current_pair(), self._folder, self._folder_identity
        if pair is None or folder is None or identity is None:
            return
        self._start_file_action(f"Moving pair to {TRASH_NAME}…")
        work = BackgroundWork(self._scan_request, lambda: delete_pair(folder, identity, pair))
        work.signals.finished.connect(self._delete_finished, Qt.ConnectionType.QueuedConnection)
        self._scan_pool.start(work)

    def _start_file_action(self, status: str) -> None:
        self._file_action_pending = True
        self._resize_timer.stop()
        self._update_controls()
        self._set_status(status)

    @Slot(int, object)
    def _delete_finished(self, request: int, result: DeletedPair | OSError) -> None:
        if request != self._scan_request:
            return
        self._file_action_pending = False
        self._update_controls()
        if isinstance(result, StalePairError) and self._folder is not None:
            self.open_folder(self._folder, notice=f"{result} Review the updated folder before retrying.")
        elif isinstance(result, OSError):
            if isinstance(result, RecoveryRequired):
                self._deletion_block = str(result)
                self._update_controls()
            self._set_status(str(result))
        elif self._scan is not None:
            self._last_deleted = result
            pairs = self._scan.pairs[: self._index] + self._scan.pairs[self._index + 1 :]
            self._scan = replace(self._scan, pairs=pairs)
            self._index = min(self._index, max(0, len(pairs) - 1))
            status = f"Moved the JPG and RAW to {TRASH_NAME}."
            if trash_rollback_directory() is not None and all(result.receipts):
                status += " Press U to undo."
            self._set_status(status)
            self._show_pair()
            if not pairs:
                self.preview.show_message("No pairs left in this review.")

    @Slot()
    def _undo_last_delete(self) -> None:
        deleted = self._last_deleted
        if (
            deleted is None or not self.undo_button.isEnabled() or self._picker_open
            or QApplication.activeModalWidget() is not None
        ):
            return
        self._start_file_action("Restoring the last deleted pair…")
        work = BackgroundWork(self._scan_request, lambda: undo_delete(deleted))
        work.signals.finished.connect(self._undo_finished, Qt.ConnectionType.QueuedConnection)
        self._scan_pool.start(work)

    @Slot(int, object)
    def _undo_finished(self, request: int, result: OSError | None) -> None:
        deleted = self._last_deleted
        if request != self._scan_request or deleted is None:
            return
        self._file_action_pending = False
        if isinstance(result, OSError):
            if isinstance(result, RecoveryRequired) and self._folder == deleted.folder:
                self._deletion_block = str(result)
            self._update_controls()
            self._set_status(str(result))
        else:
            self._last_deleted = None
            self.open_folder(deleted.folder, notice="Restored the JPG and RAW.", selection=deleted.pair)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._file_action_pending:
            event.ignore()
        else:
            super().closeEvent(event)

    @Slot()
    def _show_skipped(self) -> None:
        scan = self._scan
        if scan is None:
            return
        lines = []
        for label, groups in (("Incomplete", scan.incomplete), ("Ambiguous", scan.ambiguous)):
            for group in groups:
                lines.append(f"{label} — {group.stem}")
                lines.extend(f"  {record.path.name}" for record in (*group.jpegs, *group.raws))
                lines.append("")

        dialog = QDialog(self)
        dialog.setWindowTitle("Skipped Photos")
        dialog.resize(520, 360)
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setPlainText("\n".join(lines).rstrip())
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(details)
        layout.addWidget(buttons)
        dialog.exec()
        dialog.deleteLater()
