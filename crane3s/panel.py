"""Disarmed-by-default desktop control panel."""

import signal
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QTimer, Slot
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import __version__, diagnostics
from .controls import Picker, Response, Stick, button, label
from .motion import Hold, Nudge
from .worker import Worker

KEYS = {
    Qt.Key.Key_Up: "up",
    Qt.Key.Key_Left: "left",
    Qt.Key.Key_Right: "right",
    Qt.Key.Key_Down: "down",
}


def card(title, caption, settings=None):
    frame = QFrame()
    frame.setObjectName("card")
    frame.setAccessibleName(title)
    columns = QHBoxLayout(frame)
    columns.setContentsMargins(18, 15, 18, 15)
    columns.setSpacing(18)
    layout = QVBoxLayout()
    layout.setSpacing(8)
    layout.addWidget(label(title, "heading"))
    layout.addWidget(label(caption, "caption"))
    columns.addLayout(layout, 1)
    if settings is not None:
        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFixedWidth(1)
        columns.addWidget(divider)
        columns.addWidget(settings, 1)
    return frame, layout


def combo(title, values, suffix, initial):
    field = QComboBox()
    field.setAccessibleName(title)
    for value in values:
        field.addItem(f"{value}{suffix}", value)
    field.setCurrentIndex(field.findData(initial))
    return field


class Panel(QWidget):
    def __init__(self, output=None):
        super().__init__()
        self.setObjectName("panel")
        self.setWindowTitle(f"Zhiyun Crane 3S Control {__version__}")
        self.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.ico"))))
        self.setStyleSheet(Path(__file__).with_name("style.qss").read_text(encoding="utf-8"))
        self.resize(1010, 672)
        self.worker = self.picker = self.request = self.log = None
        self.reading = self.zero_reference = None
        self.output = output if output is not None else diagnostics.log_directory()
        self.closing = self.connected = self.ready = False
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        header = QHBoxLayout()
        header.addWidget(label("CRANE 3S", "title"))
        header.addSpacing(6)
        header.addWidget(label("Pan & tilt control", "heading"))
        header.addStretch()
        self.badge = label("DISCONNECTED", "badge")
        header.addWidget(self.badge)
        header.addSpacing(8)
        self.link = button("Scan for devices", "primary")
        self.link.clicked.connect(self.toggle_link)
        header.addWidget(self.link)
        root.addLayout(header)
        self.note = label(
            "Scan, verify the device ID and select your gimbal. Motion starts disabled.", "note"
        )
        root.addWidget(self.note)
        root.addWidget(self._readings())

        self.stop = button("Stop   ·   Esc", "stop")
        self.stop.pressed.connect(self.disarm)
        self.enable = button("Enable motion", "primary")
        self.enable.setCheckable(True)
        self.enable.toggled.connect(self.arm)
        self.response = Response()
        controls = QHBoxLayout()
        controls.setSpacing(12)
        controls.addWidget(self._joystick(), 73)
        controls.addWidget(self._nudges(), 27)
        root.addLayout(controls, 1)

        self.last = label(
            "Keep the movement area clear. A software stop needs a working connection.", "note"
        )
        root.addWidget(self.last)
        footer = QHBoxLayout()
        self.record = QCheckBox("Save local motion CSVs")
        footer.addWidget(self.record)
        footer.addStretch()
        self.licenses = button("Licenses")
        self.licenses.clicked.connect(self._show_licenses)
        footer.addWidget(self.licenses)
        for action in (self.enable, self.stop):
            action.setMinimumSize(152, 42)
            footer.addWidget(action)
        root.addLayout(footer)
        self._controls()

    def _show_licenses(self):
        self.disarm()
        root = Path(__file__).resolve().parent.parent
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle(f"Crane 3S Control {__version__} · Licenses")
        dialog.resize(740, 500)
        layout = QVBoxLayout(dialog)
        files = QComboBox()
        files.setAccessibleName("License document")
        files.addItem("Attribution and dependencies", root / "NOTICE.md")
        files.addItem("Application · MIT", root / "LICENSE")
        for name in ("LGPL-3.0", "GPL-3.0", "Runtime"):
            path = root / "licenses" / f"{name}.txt"
            if path.is_file():
                files.addItem(name, path)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        layout.addWidget(files)
        layout.addWidget(text)
        close = button("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)

        def display():
            text.setPlainText(files.currentData().read_text(encoding="utf-8"))

        files.currentIndexChanged.connect(display)
        display()
        dialog.open()

    def _readings(self):
        frame = QFrame()
        frame.setObjectName("readings")
        grid = QGridLayout(frame)
        grid.setContentsMargins(20, 10, 20, 10)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(3)
        self.angle_label = label("Angle", "settings")
        self.angle_label.setMinimumWidth(76)
        grid.addWidget(self.angle_label, 1, 0)
        total = label("Total", "caption")
        total.setToolTip("Signed rotation from zero, including full turns. Opposite turns cancel.")
        grid.addWidget(total, 2, 0)
        self.headings, self.values, self.totals = [], [], []
        for col, title in enumerate(("PAN", "TILT", "ROLL · READ ONLY", "MODE", "FIRMWARE"), 1):
            self.headings.append(label(title, "caption"))
            self.values.append(label("—", "value"))
            grid.addWidget(self.headings[-1], 0, col)
            grid.addWidget(self.values[-1], 1, col)
            grid.setColumnStretch(col, 4 if col <= 3 else 3)
            if col <= 3:
                field = label("—", "total")
                field.setToolTip(total.toolTip())
                self.totals.append(field)
                grid.addWidget(field, 2, col)
        self.firmware = self.values[-1]
        self.zero = button("Zero angles", "reference")
        self.zero.setToolTip("Set all three angles and rotation totals to zero here.")
        self.zero.clicked.connect(lambda: self._set_zero(self.reading))
        self.clear_zero = button("Clear zero", "reference")
        self.clear_zero.setToolTip("Restore the gimbal reference and turns since connection.")
        self.clear_zero.clicked.connect(lambda: self._set_zero(None))
        actions = QVBoxLayout()
        actions.setSpacing(4)
        actions.addWidget(self.zero)
        actions.addWidget(self.clear_zero)
        grid.addLayout(actions, 0, 6, 3, 1)
        return frame

    def _set_zero(self, reference):
        if not self.connected or self.request is not None:
            return
        self.zero_reference = reference
        self._show_angles(self.reading)
        self._controls()

    def _show_angles(self, status):
        self.reading = status
        self.angle_label.setText("From zero" if self.zero_reference else "Angle")
        for field, value, absolute in zip(
            self.values[:3], status.angles(self.zero_reference), status.angles(), strict=True
        ):
            field.setText(f"{value:+.2f}°")
            field.setToolTip(f"Unadjusted angle {absolute:+.2f}°" if self.zero_reference else "")
        for field, value in zip(self.totals, status.totals(self.zero_reference), strict=True):
            field.setText(f"{value:+.2f}°")

    def _joystick(self):
        frame, layout = card("Joystick", "Drag and hold · Release to stop", self.response)
        self.stick = Stick(self.stop)
        self.stick.pressed.connect(self.start_hold)
        self.stick.sample.connect(self._renew)
        self.stick.released.connect(self.release_hold)
        self.stick.lost.connect(self.disarm)
        layout.addWidget(self.stick, 1)
        grid = QGridLayout()
        self.commands = []
        for col, axis in enumerate(("PAN INPUT", "TILT INPUT")):
            self.commands.append(label("0.00%", "command"))
            grid.addWidget(label(axis, "caption"), 0, col, Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(self.commands[col], 1, col, Qt.AlignmentFlag.AlignCenter)
        layout.addLayout(grid)
        return frame

    def _nudges(self):
        frame, layout = card("Nudge", "Click once or tap an arrow key")
        layout.addStretch()
        arrows = QGridLayout()
        arrows.setSpacing(5)
        self.arrows = {}
        for direction, symbol, row, col in (
            ("up", "↑", 0, 1),
            ("left", "←", 1, 0),
            ("right", "→", 1, 2),
            ("down", "↓", 2, 1),
        ):
            key = button(symbol, "arrow")
            key.setAccessibleName(f"Nudge {direction}")
            key.setFixedSize(52, 52)
            key.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            key.clicked.connect(lambda _checked, d=direction: self.nudge(d))
            arrows.addWidget(key, row, col)
            self.arrows[direction] = key
        layout.addLayout(arrows)
        layout.setAlignment(arrows, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()
        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)
        layout.addWidget(label("Nudge settings", "settings"))
        fields = QGridLayout()
        self.input = combo("Nudge input", range(5, 26, 5), "%", 15)
        self.duration = combo("Nudge duration", (80, 160, 500), " ms", 160)
        for row, (title, field) in enumerate((("Input", self.input), ("Duration", self.duration))):
            fields.addWidget(label(title), row, 0)
            fields.addWidget(field, row, 1)
        layout.addLayout(fields)
        return frame

    def toggle_link(self):
        if self.worker:
            self.shutdown()
            return
        self.link.setText("Cancel")
        self.badge.setText("SCANNING")
        self.note.setText("Scanning for nearby Bluetooth LE devices for 5 seconds…")
        worker = self.worker = Worker()
        worker.choices.connect(self._show_picker)
        worker.connecting.connect(self._connecting)
        worker.telemetry.connect(self._status)
        worker.unsafe.connect(self.disarm)
        worker.command.connect(self.command)
        worker.completed.connect(self._complete)
        worker.finished.connect(self._disconnected)
        worker.start()

    @Slot(object)
    def _show_picker(self, labels):
        if self.worker.stopping.is_set():
            return
        self.badge.setText("SELECT DEVICE")
        self.picker = Picker(self, labels)
        self.picker.finished.connect(self._selected)
        self.picker.open()

    @Slot(int)
    def _selected(self, accepted):
        picker, self.picker = self.picker, None
        picker.deleteLater()
        if not self.worker or self.worker.stopping.is_set():
            return
        self.activateWindow()
        if not accepted:
            self.shutdown()
        else:
            self.badge.setText("SCANNING" if picker.index < 0 else "CONNECTING")
            self.worker.choose(picker.index)

    @Slot()
    def _connecting(self):
        self.note.setText("Checking the selected device, BLE service and status replies…")

    @Slot(object, str, bool)
    def _status(self, status, firmware, ready):
        if not self.worker or self.worker.stopping.is_set():
            return
        self.worker.status_pending.clear()
        self.connected = True
        if self.request is None:
            self._show_angles(status)
        self.values[3].setText(status.mode_name)
        self.firmware.setText(firmware)
        self.link.setText("Disconnect")
        self.ready = ready
        if not self.ready:
            self.disarm()
        self._controls()

    def _controls(self):
        armed = self.enable.isChecked()
        idle = self.request is None
        self.zero.setEnabled(self.connected and idle and self.reading is not None)
        self.clear_zero.setEnabled(self.connected and idle and self.zero_reference is not None)
        self.enable.setEnabled(self.ready and (armed or idle))
        self.enable.setText("Disable motion" if armed else "Enable motion")
        for widget in (self.response, self.input, self.duration, self.record, self.licenses):
            widget.setEnabled(not armed and idle)
        for arrow in self.arrows.values():
            arrow.setEnabled(armed and idle)
        self.stick.setEnabled(armed and (idle or isinstance(self.request, Hold)))
        self.stop.setEnabled(armed or not idle)
        if self.connected:
            self.badge.setText("ARMED" if armed else "DISARMED")
            if not self.ready:
                self.note.setText(
                    "Use MODE on the gimbal to select L (Lock) before enabling motion."
                )
            elif armed:
                self.note.setText("Motion enabled. Use one control at a time. Stop or Esc disarms.")
            else:
                self.note.setText(
                    "L mode · Angles are estimates. Check clearance before enabling motion."
                )

    @Slot(bool)
    def arm(self, enabled):
        if (
            enabled
            and self.isActiveWindow()
            and self.ready
            and self.worker
            and not self.worker.stopping.is_set()
        ):
            self.worker.armed.set()
            self.setFocus()
            self._controls()
        else:
            self.disarm()

    @Slot()
    def disarm(self):
        if self.worker:
            self.worker.armed.clear()
        if self.request:
            self.request.cancel()
        self.stick.reset()
        with QSignalBlocker(self.enable):
            self.enable.setChecked(False)
        self._controls()

    def _submit(self, request):
        if (
            not self.worker
            or not self.worker.armed.is_set()
            or self.request
            or not self.isActiveWindow()
            or not self.ready
        ):
            request.cancel()
            return False
        self.request = request
        self.worker.requests.put_nowait((request, self.record.isChecked()))
        for axis, text in zip(self.headings[:3], ("PAN", "TILT", "ROLL"), strict=True):
            axis.setText("LAST " + text)
        self._controls()
        return True

    def nudge(self, direction):
        self._submit(Nudge(direction, self.input.currentData(), self.duration.currentData()))

    def start_hold(self):
        request = Hold(self.response.settings())
        point = self.stick.position
        request.update(point.x(), -point.y())
        if not self._submit(request):
            self.stick.reset()

    def _renew(self, x, y):
        if isinstance(self.request, Hold) and not self.request.update(x, y):
            self.disarm()

    def release_hold(self):
        if isinstance(self.request, Hold):
            self.request.cancel()
            self._zero_commands()

    @Slot(object, float, float, object)
    def command(self, request, pan, tilt, status):
        if request is self.request and not request.cancelled.is_set():
            self.commands[0].setText(f"{pan:+.2f}%")
            self.commands[1].setText(f"{tilt:+.2f}%")
            if status != self.reading:
                self._show_angles(status)

    def _zero_commands(self):
        for widget in self.commands:
            widget.setText("0.00%")

    def _clear_request(self):
        self.request = None
        self._zero_commands()
        self.stick.reset()
        for axis, text in zip(self.headings[:3], ("PAN", "TILT", "ROLL · READ ONLY"), strict=True):
            axis.setText(text)
        self._controls()

    @Slot(object, object, object, object, bool)
    def _complete(self, request, before, after, trace, interrupted):
        if request is not self.request or self.worker.stopping.is_set():
            return
        self._show_angles(after)
        self._clear_request()
        title = "Joystick" if isinstance(request, Hold) else request.direction.title()
        pan, tilt = after.change(before)
        suffix = " · interrupted" if interrupted else ""
        self.last.setText(f"{title}  ·  Δ pan {pan:+.2f}°  ·  Δ tilt {tilt:+.2f}°{suffix}")
        if self.record.isChecked():
            try:
                self.log = diagnostics.save(
                    self.output, self.firmware.text(), request, before, after, trace, interrupted
                )
                self.stick.setToolTip(str(self.log))
            except OSError:
                self.last.setText("Could not save the local trace. Check folder permissions.")

    def shutdown(self):
        self.ready = self.connected = False
        self.disarm()
        if self.worker:
            self.link.setEnabled(False)
            self.worker.shutdown()
            if self.picker:
                self.picker.reject()
            self.note.setText("Disconnecting…")

    @Slot()
    def _disconnected(self):
        worker, self.worker = self.worker, None
        worker.wait()
        worker.deleteLater()
        self.ready = self.connected = False
        self.disarm()
        self._clear_request()
        self.response.high.setChecked(False)
        self.link.setEnabled(True)
        self.link.setText("Scan for devices")
        self.badge.setText("DISCONNECTED")
        self.note.setText(worker.error or "Disconnected. Scan to choose a device again.")
        self.reading = self.zero_reference = None
        self.angle_label.setText("Angle")
        for field in self.values + self.totals:
            field.setText("—")
        for field in self.values[:3]:
            field.setToolTip("")
        if self.closing:
            self.close()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.disarm()
        elif event.key() in KEYS and self.enable.isChecked():
            if not event.isAutoRepeat() and event.modifiers() == Qt.KeyboardModifier.NoModifier:
                self.nudge(KEYS[event.key()])
        else:
            super().keyPressEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            self.disarm()
        super().changeEvent(event)

    def hideEvent(self, event):
        self.disarm()
        super().hideEvent(event)

    def closeEvent(self, event):
        if self.worker:
            self.closing = True
            self.shutdown()
            event.ignore()
        else:
            event.accept()


def run():
    app = QApplication([sys.argv[0]])
    app.setStyle("Fusion")
    panel = Panel()
    app.aboutToQuit.connect(panel.shutdown)
    panel.show()
    # Allow Python to dispatch Ctrl+C even while Qt is idle.
    timer = QTimer(interval=100)
    timer.timeout.connect(lambda: None)
    timer.start()
    previous = signal.signal(signal.SIGINT, lambda *_: panel.close())
    try:
        return app.exec()
    finally:
        signal.signal(signal.SIGINT, previous)
        panel.shutdown()
        if panel.worker:
            panel.worker.wait()
