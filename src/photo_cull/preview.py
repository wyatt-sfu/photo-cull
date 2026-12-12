"""Decode a JPEG at preview size without creating GUI resources."""

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QImageIOHandler, QImageReader


def load_preview(path: Path, bounds: QSize) -> QImage:
    reader = QImageReader(str(path), b"jpeg")
    reader.setAutoTransform(True)
    source = reader.size()
    if source.isValid():
        # The reader scales before applying EXIF orientation.
        if reader.transformation() & QImageIOHandler.Transformation.TransformationRotate90:
            bounds = bounds.transposed()
        if source.width() > bounds.width() or source.height() > bounds.height():
            reader.setScaledSize(source.scaled(bounds, Qt.AspectRatioMode.KeepAspectRatio))

    image = reader.read()
    if image.isNull():
        raise OSError(reader.errorString())
    return image
