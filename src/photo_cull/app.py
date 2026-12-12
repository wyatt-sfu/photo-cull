"""Launch the Photo Cull viewer."""

import sys

from PySide6.QtWidgets import QApplication

from .viewer import ViewerWindow


def main() -> int:
    app = QApplication(sys.argv)
    window = ViewerWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
