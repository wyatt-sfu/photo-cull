import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def qt_app():
    yield QApplication(["photo-cull-tests", "-platform", "offscreen"])
