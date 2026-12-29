"""Shared helpers for exercising the offscreen Qt panel."""

import os
from pathlib import Path
from time import monotonic, sleep

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from crane3s.panel import Panel


def until(condition, timeout=4):
    end = monotonic() + timeout
    while not condition():
        QApplication.processEvents()
        assert monotonic() < end, "Crane window did not reach the expected state"
        sleep(0.005)


@pytest.fixture
def panel(ble, tmp_path):
    app = QApplication.instance() or QApplication([])
    if os.name == "nt" and "Segoe UI Symbol" not in QFontDatabase.families():
        for face in ("segoeui", "seguisb", "segoeuib", "consola", "consolab", "seguisym"):
            QFontDatabase.addApplicationFont(
                str(Path(os.environ["WINDIR"]) / "Fonts" / (face + ".ttf"))
            )
    app.setStyle("Fusion")
    window = Panel(output=tmp_path)
    window.show()
    app.processEvents()
    try:
        yield window
    finally:
        window.close()
        if QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            QTest.mouseRelease(window.stick, Qt.MouseButton.LeftButton)
        until(lambda: window.worker is None)
        app.processEvents()
        assert not ble.is_connected


def choose_device(panel, index=0):
    panel.link.click()
    assert panel.picker is not None and panel.picker.isVisible()
    until(lambda: panel.picker.list.count() > index)
    assert not panel.picker.choose.isEnabled()
    panel.picker.list.setCurrentRow(index)
    panel.picker.choose.click()
