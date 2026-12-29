"""Local device picker, joystick surface and response controls."""

from math import ceil, cos, hypot, log, pi, sin

from PySide6.QtCore import QEvent, QPointF, QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .motion import AxisSettings, Settings


def label(text, style=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(style)
    return widget


def button(text, style=""):
    widget = QPushButton(text)
    widget.setAutoDefault(False)
    widget.setObjectName(style)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    return widget


class Picker(QDialog):
    SEARCHING = (
        "Looking for a CRANE 3S…\nCheck Bluetooth, power and range. Close other controller apps."
    )

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Select a CRANE 3S")
        self.resize(650, 360)
        self.choice = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        layout.addWidget(label("Choose your CRANE 3S", "title"))
        layout.addWidget(
            label("Verify the device ID before connecting. Names and services are hints.")
        )
        self.empty = label(self.SEARCHING, "note")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty, 1)
        self.list = QListWidget()
        self.list.setAccessibleName("Nearby CRANE 3S devices")
        self.list.setAlternatingRowColors(True)
        self.list.hide()
        layout.addWidget(self.list, 1)
        actions = QHBoxLayout()
        self.cancel = button("Cancel")
        self.choose = button("Connect selected", "primary")
        self.choose.setEnabled(False)
        self.cancel.clicked.connect(self.reject)
        self.choose.clicked.connect(self.select)
        self.list.itemSelectionChanged.connect(
            lambda: self.choose.setEnabled(bool(self.list.selectedItems()))
        )
        self.progress = label("Scanning automatically…", "settings")
        actions.addWidget(self.progress)
        actions.addStretch()
        actions.addWidget(self.cancel)
        actions.addWidget(self.choose)
        layout.addLayout(actions)
        self.cancel.setFocus()

    def refresh(self, devices, issue):
        # Row numbers can change while the dialog is open. Preserve only the
        # exact identity the user selected, never the row that replaces it.
        selected = self.list.selectedItems()
        key = selected[0].data(Qt.ItemDataRole.UserRole) if selected else None
        with QSignalBlocker(self.list):
            self.list.clear()
            for identity, text in devices:
                item = QListWidgetItem(text, self.list)
                item.setData(Qt.ItemDataRole.UserRole, identity)
                if identity == key:
                    self.list.setCurrentItem(item)
        self.empty.setText(issue or self.SEARCHING)
        self.progress.setText("Retrying automatically…" if issue else "Scanning automatically…")
        self.empty.setVisible(not devices)
        self.list.setVisible(bool(devices))
        self.choose.setEnabled(bool(self.list.selectedItems()))

    def select(self):
        selected = self.list.selectedItems()
        if selected:
            self.choice = selected[0].data(Qt.ItemDataRole.UserRole)
            self.accept()


class ReconnectDialog(QDialog):
    """Show longer interruptions without stealing focus during a quick recovery."""

    def __init__(self, parent, duration):
        super().__init__(parent)
        self.setWindowTitle("Bluetooth connection")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        layout.addWidget(label("Reconnecting to CRANE 3S…", "heading"))
        layout.addWidget(label("Motion is disabled. Check that the gimbal has stopped."))
        self.progress = QProgressBar()
        self.progress.setMaximum(round(1000 * duration))
        self.progress.setAccessibleName("Reconnect time remaining")
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        layout.addWidget(self.progress)
        actions = QHBoxLayout()
        self.remaining = label("", "note")
        actions.addWidget(self.remaining)
        actions.addStretch()
        self.cancel = button("Cancel reconnect")
        self.cancel.clicked.connect(self.reject)
        actions.addWidget(self.cancel)
        layout.addLayout(actions)

    def countdown(self, seconds):
        self.remaining.setText(f"{ceil(seconds)} s remaining")
        self.progress.setValue(round(1000 * seconds))


class Stick(QWidget):
    pressed = Signal()
    released = Signal()
    lost = Signal()
    sample = Signal(float, float)

    def __init__(self, stop):
        super().__init__()
        self.stop = stop
        self.dragging = False
        self.position = QPointF()
        self.setMinimumSize(224, 218)
        self.setAccessibleName("Pan and tilt joystick. Drag and hold to move.")
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.renew = QTimer(self, interval=40, timerType=Qt.TimerType.PreciseTimer)
        self.renew.timeout.connect(self.refresh)

    def center(self):
        # Keep the crosshairs reachable by integer mouse positions at odd sizes.
        return QPointF(self.width() // 2, self.height() // 2)

    def radius(self):
        return min(self.width(), self.height()) / 2 - 25

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.center())
        r = self.radius()
        edge = QColor("#436074" if self.isEnabled() else "#304456")
        accent = QColor("#58e3cd" if self.isEnabled() else "#7995a6")
        painter.setPen(QPen(edge, 1.5))
        painter.setBrush(QColor("#0c1823"))
        painter.drawEllipse(QPointF(), r, r)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(edge, 1, Qt.PenStyle.DashLine))
        painter.drawEllipse(QPointF(), r / 2, r / 2)
        painter.drawLine(QPointF(-r, 0), QPointF(r, 0))
        painter.drawLine(QPointF(0, -r), QPointF(0, r))
        for i in range(48):
            a = i * pi / 24
            unit = QPointF(cos(a), sin(a))
            painter.setPen(QPen(accent if i % 12 == 0 else edge, 2 if i % 4 == 0 else 1))
            painter.drawLine(unit * (r - (9 if i % 4 == 0 else 5)), unit * r)
        painter.setPen(accent)
        for x, y, text in [(0, -1, "UP"), (1, 0, "R"), (0, 1, "DN"), (-1, 0, "L")]:
            rect = QRectF((r + 14) * x - 14, (r + 14) * y - 10, 28, 20)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        point = self.position * r
        painter.setPen(QPen(accent, 2))
        painter.drawLine(QPointF(), point)
        painter.setBrush(QColor("#204347" if self.isEnabled() else "#243544"))
        painter.drawEllipse(point, 17, 17)
        painter.setBrush(accent)
        painter.drawEllipse(point, 5, 5)
        painter.end()

    def _place(self, pos):
        delta = pos - self.center()
        self.position = delta / max(self.radius(), hypot(delta.x(), delta.y()))
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.dragging:
            return
        delta = event.position() - self.center()
        if hypot(delta.x(), delta.y()) > self.radius():
            return
        self.dragging = True
        self.grabMouse()
        if self.mouseGrabber() is not self:
            self.lost.emit()
            return
        self._place(event.position())
        self.renew.start()
        self.pressed.emit()

    def mouseMoveEvent(self, event):
        if self.dragging:
            if self.stop.rect().contains(self.stop.mapFromGlobal(event.globalPosition().toPoint())):
                self.lost.emit()
                return
            self._place(event.position())
            self.refresh()

    def refresh(self):
        if not self.dragging:
            return
        if (
            self.mouseGrabber() is not self
            or not QApplication.mouseButtons() & Qt.MouseButton.LeftButton
        ):
            self.lost.emit()
            return
        self.sample.emit(self.position.x(), -self.position.y())

    def mouseReleaseEvent(self, event):
        if self.dragging and event.button() == Qt.MouseButton.LeftButton:
            self.reset()
            self.released.emit()

    def event(self, event):
        if event.type() == QEvent.Type.UngrabMouse and self.dragging:
            self.lost.emit()
        return super().event(event)

    def reset(self):
        self.dragging = False
        self.renew.stop()
        self.position = QPointF()
        if self.mouseGrabber() is self:
            self.releaseMouse()
        self.update()


def numeric(low, high, default, step=1, suffix=""):
    field = QDoubleSpinBox()
    field.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.PlusMinus)
    field.setDecimals(0 if step == 1 else 2)
    field.setRange(low, high)
    field.setSingleStep(step)
    field.setValue(default)
    field.setSuffix(suffix)
    field.setKeyboardTracking(False)
    return field


class Response(QWidget):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("Joystick settings")
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        layout.addWidget(label("Joystick settings", "settings"), 0, 0, 1, 3)
        self.preset = QComboBox()
        self.preset.setPlaceholderText("Custom")
        self.preset.setAccessibleName("Joystick preset")
        for maximum in range(5, 51, 5):
            self.preset.addItem(f"{maximum}% peak", maximum)
        self.preset.setCurrentIndex(self.preset.findData(15))
        layout.addWidget(label("Preset"), 1, 0)
        layout.addWidget(self.preset, 1, 1, 1, 2)
        self.fields = {}
        for col, axis in enumerate(("pan", "tilt"), 1):
            layout.addWidget(label(axis.upper(), "caption"), 2, col)
            self.fields[axis] = {
                "maximum": numeric(1, 50, 15, suffix="%"),
                "sensitivity": numeric(0.25, 2, 1, 0.05),
                "acceleration": numeric(10, 500, 125),
                "deceleration": numeric(10, 500, 175),
            }
            for row, (name, field) in enumerate(self.fields[axis].items(), 3):
                field.setAccessibleName(f"{axis} {name}")
                layout.addWidget(field, row, col)
        for row, title in enumerate(("Peak", "Sensitivity", "Rise (%/s)", "Fall (%/s)"), 3):
            layout.addWidget(label(title), row, 0)
        self.zone = numeric(0, 40, 6, suffix="%")
        self.exponent = numeric(1, 6, 2, 0.05)
        for row, (title, field) in enumerate(
            (("Dead zone", self.zone), ("Curve", self.exponent)), 7
        ):
            field.setAccessibleName(title)
            layout.addWidget(label(title), row, 0)
            layout.addWidget(field, row, 1, 1, 2)
        self.high = QCheckBox("Allow peaks above 50%")
        self.hint = label("Standard range", "caption")
        layout.addWidget(self.high, 9, 0, 1, 3)
        layout.addWidget(self.hint, 10, 0, 1, 3)
        self.high.toggled.connect(self._extend)
        self.preset.currentIndexChanged.connect(self._preset)
        self.defaults = {field: field.value() for field in self.findChildren(QDoubleSpinBox)}
        for field in self.defaults:
            field.valueChanged.connect(self._custom)

    def reset(self):
        self.high.setChecked(False)
        for field, value in self.defaults.items():
            field.setValue(value)
        with QSignalBlocker(self.preset):
            self.preset.setCurrentIndex(self.preset.findData(15))
        self._hint()

    def _custom(self):
        with QSignalBlocker(self.preset):
            self.preset.setCurrentIndex(-1)
        self._hint()

    def _hint(self):
        extended = any(fields["maximum"].value() > 25 for fields in self.fields.values())
        self.hint.setText("Extended range · check clearance" if extended else "Standard range")

    def _preset(self):
        peak = self.preset.currentData()
        if peak is None:
            return
        index = self.preset.currentIndex()
        for fields in self.fields.values():
            fields["maximum"].setValue(peak)
            fields["sensitivity"].setValue(1)
        self.zone.setValue(6)
        # Keep half-stick near 3.3% as the outer edge gets faster.
        self.exponent.setValue(max(1, log(3.3 / peak, 0.44 / 0.94)))
        with QSignalBlocker(self.preset):
            self.preset.setCurrentIndex(index)
        self._hint()

    def _extend(self, checked):
        if checked:
            for peak in range(55, 101, 5):
                self.preset.addItem(f"{peak}% peak", peak)
        else:
            if any(fields["maximum"].value() > 50 for fields in self.fields.values()):
                self.preset.setCurrentIndex(self.preset.findData(15))
            while self.preset.count() > 10:
                self.preset.removeItem(self.preset.count() - 1)
        for fields in self.fields.values():
            fields["maximum"].setMaximum(100 if checked else 50)

    def settings(self):
        return Settings(
            *(
                AxisSettings(**{k: v.value() for k, v in fields.items()})
                for fields in self.fields.values()
            ),
            self.exponent.value(),
            self.zone.value() / 100,
        )
