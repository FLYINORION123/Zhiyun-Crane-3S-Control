"""Exercise the real Qt worker against the in-memory gimbal."""

import asyncio
import csv
import os
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import bleak
import pytest
from bleak.exc import BleakError
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QPlainTextEdit, QWidget

from crane3s import __version__
from crane3s.motion import INPUT_TIMEOUT
from crane3s.protocol import Register, commanded
from tests.qt_panel import choose_device, until


def test_version_and_licenses_without_bluetooth(panel, ble):
    assert __version__ in panel.windowTitle()
    assert not panel.windowIcon().pixmap(32, 32).isNull()
    panel.licenses.click()
    dialog = panel.findChild(QDialog)
    files = dialog.findChild(QComboBox)
    text = dialog.findChild(QPlainTextEdit)
    assert text.isReadOnly() and "Anuraag Warudkar" in text.toPlainText()
    for index, expected in enumerate(
        ("MIT License", "GNU LESSER GENERAL PUBLIC LICENSE", "GNU GENERAL PUBLIC LICENSE"), 1
    ):
        files.setCurrentIndex(index)
        assert expected in text.toPlainText()
    dialog.close()
    assert not ble.scans and not panel.enable.isEnabled()


def test_empty_picker_rescan_and_cancel(panel, ble, monkeypatch):
    monkeypatch.setattr("crane3s.discovery.LIVE_SCAN_SECONDS", 0.1)
    ble.nearby.clear()
    panel.link.click()
    picker = panel.picker
    assert picker.isVisible() and picker.empty.isVisible()
    until(lambda: ble.scans >= 2)
    assert not panel.picker.list.count() and not panel.picker.choose.isEnabled()
    ble.nearby.append(ble)
    until(lambda: panel.picker.list.count() == 1)
    assert panel.picker is picker and not picker.empty.isVisible()
    assert not panel.picker.choose.isEnabled() and not ble.clients
    panel.picker.list.setCurrentRow(0)
    panel.picker.cancel.click()
    until(lambda: panel.worker is None)
    assert ble.scans >= 3 and not ble.scanning and not ble.clients and not ble.writes
    assert not panel.enable.isEnabled()


def test_picker_streams_compatible_rows_before_first_scan_ends(panel, ble):
    other = type(ble)()
    other.name = other.advertised = "Headphones"
    other.address = "other"
    ble.nearby = [other]
    panel.link.click()
    picker = panel.picker
    until(lambda: ble.scanning and ble.scans == 1)
    assert not picker.list.count()
    ble.nearby.append(ble)
    ble.detect(ble, SimpleNamespace(local_name=ble.name, service_uuids=[]))
    until(lambda: picker.list.count() == 1)
    assert ble.name in picker.list.item(0).text() and not picker.choose.isEnabled()
    picker.list.setCurrentRow(0)
    ble.detect(ble, SimpleNamespace(local_name=ble.name, service_uuids=ble.hints))
    until(lambda: "BLE service" in picker.list.item(0).text())
    assert picker.list.count() == 1 and picker.choose.isEnabled()
    assert ble.scans == 1 and not ble.clients
    picker.choose.click()
    until(panel.enable.isEnabled)
    assert panel.picker is None and not ble.scanning and ble.clients == [ble]


def test_picker_keeps_identity_when_rows_expire_and_never_substitutes(panel, ble, monkeypatch):
    monkeypatch.setattr("crane3s.discovery.LIVE_SCAN_SECONDS", 0.1)
    second = type(ble)()
    second.address = "synthetic-b"
    ble.nearby.append(second)
    panel.link.click()
    picker = panel.picker
    until(lambda: picker.list.count() == 2)
    picker.list.setCurrentRow(1)
    ble.nearby = [second]
    until(lambda: picker.list.count() == 1)
    assert picker.choose.isEnabled() and picker.list.currentRow() == 0
    assert second.address in picker.list.currentItem().text()
    ble.nearby = [ble]
    until(lambda: picker.list.count() == 1 and ble.address in picker.list.item(0).text())
    assert not picker.choose.isEnabled() and not picker.list.selectedItems()
    picker.choose.click()
    assert panel.picker is picker and not ble.clients


@pytest.mark.skipif(os.name != "nt", reason="Windows BLE endpoint enumeration")
def test_picker_can_select_a_connected_windows_gimbal_without_an_advertisement(
    panel, ble, monkeypatch
):
    from winrt.system import box_boolean, box_string

    def endpoint(name, address, connected=True):
        return SimpleNamespace(
            name=name,
            properties={
                "System.Devices.Aep.DeviceAddress": box_string(address),
                "System.Devices.Aep.IsConnected": box_boolean(connected),
            },
        )

    async def connected():
        return [
            endpoint(ble.name, "aa-bb-cc-00-00-01"),
            endpoint("Headphones", "aa-bb-cc-00-00-02"),
            endpoint(ble.name, "aa-bb-cc-00-00-03", False),
            endpoint(ble.name, "bad address"),
            SimpleNamespace(name=ble.name, properties={}),
        ]

    ble.address = "AA:BB:CC:00:00:01"
    ble.nearby.clear()

    def client(device, **kwargs):
        assert isinstance(device, bleak.BLEDevice)
        assert device.address == ble.address and device.name == ble.name
        assert not ble.scanning and not ble.nearby
        ble.clients.append(device)
        return ble

    monkeypatch.setattr("crane3s.discovery._windows_connections", connected)
    monkeypatch.setattr(bleak, "BleakClient", client)
    panel.link.click()
    picker = panel.picker
    until(lambda: picker.list.count() == 1)
    assert "Windows connected" in picker.list.item(0).text()
    assert not ble.clients and not picker.choose.isEnabled()
    picker.list.setCurrentRow(0)
    picker.choose.click()
    until(panel.enable.isEnabled)
    assert len(ble.clients) == 1 and not panel.enable.isChecked() and not ble.joystick


def test_pending_windows_lookup_cannot_delay_selection(panel, ble, monkeypatch):
    started, cancelled = Event(), Event()

    async def pending():
        started.set()
        try:
            await asyncio.sleep(20)
        finally:
            cancelled.set()

    monkeypatch.setattr("crane3s.discovery._windows_connections", pending)
    panel.link.click()
    until(lambda: started.is_set() and panel.picker.list.count() == 1)
    panel.picker.list.setCurrentRow(0)
    panel.picker.choose.click()
    until(panel.enable.isEnabled)
    assert cancelled.is_set() and not ble.scanning and ble.scans == 1


def test_picker_retries_scanner_error_in_place(panel, ble, monkeypatch):
    monkeypatch.setattr("crane3s.discovery.LIVE_SCAN_SECONDS", 0.1)
    original = ble.discover

    async def fail(**kwargs):
        raise BleakError("private marker")

    monkeypatch.setattr(ble, "discover", fail)
    panel.link.click()
    picker = panel.picker
    until(lambda: "Bluetooth operation failed" in picker.empty.text())
    assert "private marker" not in picker.empty.text()
    assert picker.isVisible() and not picker.choose.isEnabled() and not ble.clients
    monkeypatch.setattr(ble, "discover", original)
    until(lambda: picker.list.count() == 1)
    assert panel.picker is picker and not picker.empty.isVisible()
    picker.cancel.click()
    until(lambda: panel.worker is None)
    assert not ble.scanning


def test_duplicate_picker_and_logging_default(panel, ble):
    other = type(ble)()
    other.address = "synthetic-b"
    ble.nearby.append(other)
    choose_device(panel, 1)
    until(panel.enable.isEnabled)
    assert ble.clients == [other] and not other.joystick
    assert not panel.record.isChecked()
    panel.enable.click()
    assert not other.joystick
    panel.arrows["up"].click()
    until(lambda: panel.request is None)
    assert other.deflected and not ble.writes
    assert not list(panel.output.iterdir())
    panel.link.click()
    until(lambda: panel.worker is None)
    assert other.disconnections == 1


def test_picker_expires_without_automatic_retry(panel, ble, monkeypatch):
    monkeypatch.setattr("crane3s.discovery.SELECTION_TTL", 0)
    choose_device(panel)
    until(lambda: panel.worker is None)
    assert "rescan" in panel.note.text()
    assert not ble.clients and ble.scans == 1


def test_cancel_during_connection_disposes_client(panel, ble, monkeypatch):
    async def slow_connect():
        ble.is_connected = True
        await asyncio.sleep(30)

    monkeypatch.setattr(ble, "connect", slow_connect)
    choose_device(panel)
    until(lambda: ble.is_connected)
    panel.link.click()
    until(lambda: panel.worker is None)
    assert not ble.writes and ble.disconnections == 1


def test_disarmed_start_hardware_mode_change_and_reconnect(panel, ble):
    assert not ble.scans and not panel.enable.isEnabled()
    ble.values[Register.MODE] = 0
    choose_device(panel)
    until(lambda: panel.values[3].text() == "PF")
    assert "MODE" in panel.note.text()
    panel.enable.click()
    QTest.keyClick(panel, Qt.Key.Key_Right)
    assert not panel.request and not panel.enable.isChecked()
    ble.values[Register.MODE] = 1
    until(panel.enable.isEnabled)
    assert "1.83" in panel.firmware.text()
    panel.enable.click()
    assert panel.enable.isChecked()
    assert not panel.licenses.isEnabled()
    ble.values[Register.MODE] = 0
    until(lambda: not panel.enable.isChecked())
    panel.link.click()
    until(lambda: panel.worker is None)
    assert not ble.is_connected
    ble.values[Register.MODE] = 1
    choose_device(panel)
    until(panel.enable.isEnabled)
    assert not panel.enable.isChecked() and not ble.joystick
    assert not list(panel.output.iterdir())


def test_zero_angles_is_local_reversible_and_scoped_to_one_connection(panel, ble):
    def displayed():
        return [field.text() for field in panel.values[:3]]

    def totals():
        return [field.text() for field in panel.totals]

    assert not panel.zero.isEnabled() and not panel.clear_zero.isEnabled()
    assert displayed() == totals() == ["—"] * 3
    ble.values[Register.MODE] = 0  # Zeroing should work without entering Lock mode.
    ble.values[Register.PAN] = 17_900
    ble.values[Register.ROLL] = (-17_900) & 0xFFFF
    choose_device(panel)
    until(panel.zero.isEnabled)
    assert not panel.clear_zero.isEnabled() and not panel.enable.isEnabled()
    assert displayed() == ["+179.00°", "-0.19°", "-179.00°"]
    assert totals() == displayed()
    panel.zero.click()
    assert panel.angle_label.text() == "From zero" and panel.clear_zero.isEnabled()
    assert displayed() == ["+0.00°"] * 3
    assert totals() == displayed()

    ble.values[Register.PAN] = (-17_900) & 0xFFFF
    ble.values[Register.TILT] = 8_981
    ble.values[Register.ROLL] = 17_900
    until(lambda: displayed() == ["+2.00°", "+90.00°", "-2.00°"])
    assert "+89.81°" in panel.values[1].toolTip()
    assert totals() == displayed()
    panel.zero.click()
    assert totals() == displayed() == ["+0.00°"] * 3
    panel.clear_zero.click()
    assert displayed() == ["-179.00°", "+89.81°", "+179.00°"]
    assert totals() == ["+181.00°", "+89.81°", "-181.00°"]
    assert not panel.clear_zero.isEnabled()
    panel.zero.click()
    panel.link.click()
    assert not panel.zero.isEnabled() and not panel.clear_zero.isEnabled()
    until(lambda: panel.worker is None)
    assert displayed() == totals() == ["—"] * 3
    assert not panel.values[1].toolTip()
    choose_device(panel)
    until(panel.zero.isEnabled)
    assert displayed() == ["-179.00°", "+89.81°", "+179.00°"]
    assert totals() == displayed()
    assert panel.angle_label.text() == "Angle" and not panel.clear_zero.isEnabled()
    assert not ble.joystick and not list(panel.output.iterdir())


def test_zeroed_nudge_freezes_both_rows_and_logs_unoffset_degrees(panel, ble):
    async def tilt_up(_frame):
        ble.values[Register.TILT] = 8_981  # +90° from the initial -0.19°.

    ble.on_joystick = tilt_up
    panel.record.setChecked(True)
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.zero.click()
    panel.enable.click()
    panel.arrows["up"].click()
    assert not panel.zero.isEnabled() and not panel.clear_zero.isEnabled()
    assert panel.headings[1].text() == "LAST TILT"
    assert panel.values[1].text() == "+0.00°"
    assert panel.totals[1].text() == "+0.00°"
    until(lambda: panel.request is None)
    assert panel.values[1].text() == "+90.00°"
    assert panel.totals[1].text() == "+90.00°"
    assert "Δ tilt +90.00°" in panel.last.text()
    assert panel.zero.isEnabled() and panel.clear_zero.isEnabled()
    with panel.log.open(newline="", encoding="utf-8") as stream:
        (row,) = csv.DictReader(stream)
    assert float(row["tilt_before_deg"]) == -0.19
    assert float(row["tilt_after_deg"]) == 89.81
    assert float(row["tilt_change_deg"]) == 90
    assert row["app_version"] == __version__


def test_interrupted_idle_read_sets_the_latest_motion_baseline(panel, ble, monkeypatch):
    ble.values[Register.PAN] = 0
    panel.record.setChecked(True)
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.enable.click()
    reading, proceed = Event(), Event()
    send = ble.write_gatt_char

    async def delay_idle_pan(char, frame, **kwargs):
        if frame[8] == Register.PAN and not reading.is_set():
            reading.set()
            assert await asyncio.to_thread(proceed.wait, 1)
            ble.values[Register.PAN] = 12_000
        await send(char, frame, **kwargs)

    async def rotate(_frame):
        ble.values[Register.PAN] = (-12_000) & 0xFFFF

    monkeypatch.setattr(ble, "write_gatt_char", delay_idle_pan)
    ble.on_joystick = rotate
    until(reading.is_set)
    panel.arrows["right"].click()
    proceed.set()
    until(lambda: panel.request is None)
    # +120° before the action, then another +120° during it.
    assert panel.totals[0].text() == "+240.00°"
    assert "Δ pan +120.00°" in panel.last.text()
    with panel.log.open(newline="", encoding="utf-8") as stream:
        (row,) = csv.DictReader(stream)
    assert float(row["pan_before_deg"]) == 120
    assert float(row["pan_after_deg"]) == -120
    assert float(row["pan_change_deg"]) == 120


def test_connection_section_stays_above_angles_at_minimum_width(panel):
    connection = panel.disconnects.parentWidget()
    angles = panel.firmware.parentWidget()
    assert connection.accessibleName() == "Connection"
    fields = (
        panel.disconnects,
        panel.average,
        panel.uptime,
        panel.expiry_count,
        panel.expiry_average,
    )
    assert all(field.parentWidget() is connection for field in fields)
    panel.warning.show()
    panel.resize(panel.minimumSizeHint())
    QApplication.processEvents()
    assert panel.warning.geometry().bottom() < connection.geometry().top()
    assert connection.geometry().bottom() < angles.geometry().top()
    assert panel.disconnects.x() == panel.expiry_count.x()
    assert panel.average.x() == panel.expiry_average.x()
    assert panel.disconnects.y() < panel.expiry_count.y()
    positions = [field.x() for field in fields]
    for field, text in zip(fields, ("123", "29999 ms", "100.00%", "1234", "12634 ms"), strict=True):
        field.setText(text)
    QApplication.processEvents()
    assert [field.x() for field in fields] == positions
    for field in fields:
        assert connection.rect().contains(field.geometry())
        assert field.width() >= field.sizeHint().width()


def test_settings_are_grouped_with_the_control_they_affect(panel):
    joystick = panel.stick.parentWidget()
    nudge = panel.arrows["up"].parentWidget()
    assert joystick.isAncestorOf(panel.response.preset)
    assert nudge.isAncestorOf(panel.input) and nudge.isAncestorOf(panel.duration)
    assert not nudge.isAncestorOf(panel.response)
    assert not joystick.isAncestorOf(panel.input)

    panel.resize(panel.minimumSizeHint())
    QApplication.processEvents()
    assert panel.stick.geometry().right() < panel.response.geometry().left()
    assert joystick.geometry().right() < nudge.geometry().left()


def test_joystick_center_remains_on_a_pixel_as_status_layout_changes(panel):
    stick = panel.stick
    for width, height in [(1010, 688), (1011, 689), (987, 725)]:
        panel.resize(width, height)
        for visible in (True, False):
            panel.warning.setVisible(visible)
            QApplication.processEvents()
            center = QPointF(stick.width() // 2, stick.height() // 2)
            stick._place(center)
            assert stick.position.isNull()
            stick._place(center + QPointF(250, 0))
            assert (stick.position.x(), stick.position.y()) == (1, 0)
            stick._place(center + QPointF(0, -250))
            assert (stick.position.x(), stick.position.y()) == (0, -1)


def test_nudge_uses_its_own_input_and_duration(panel, ble):
    panel.input.setCurrentIndex(panel.input.findData(5))
    panel.duration.setCurrentIndex(panel.duration.findData(80))
    preset = panel.response.preset
    preset.setCurrentIndex(preset.findData(50))
    assert panel.response.settings().pan.maximum == 50
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.enable.click()
    panel.arrows["right"].click()
    assert (panel.request.percent, panel.request.milliseconds) == (5, 80)
    until(lambda: panel.request is None)
    assert ble.deflected
    assert all(commanded(frame) == pytest.approx(5, abs=0.05) for frame in ble.deflected)


def test_one_nudge_at_a_time_then_escape(panel, ble):
    panel.record.setChecked(True)
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.enable.click()
    assert not panel.input.isEnabled()
    repeat = QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier, "", True
    )
    QApplication.sendEvent(panel, repeat)
    assert not panel.request
    QTest.keyClick(panel, Qt.Key.Key_Left)
    request = panel.request
    assert (request.direction, request.percent, request.milliseconds) == ("left", 15, 160)
    QTest.keyClick(panel, Qt.Key.Key_Up)
    assert panel.request is request
    until(lambda: panel.request is None)
    assert "Left" in panel.last.text() and "Δ pan" in panel.last.text()
    with panel.log.open(newline="", encoding="utf-8") as stream:
        (row,) = csv.DictReader(stream)
    assert ble.name not in str(row) and ble.address not in str(row)
    assert row["direction"] == "left" and row["firmware"] == "1.83"
    assert row["requested_ms"] == "160" and row["joystick_percent"] == "15"
    assert row["pan_change_deg"] == "0.0" and row["interrupted"] == "False"
    assert ble.deflected and all(f[8] == 3 for f in ble.deflected)
    assert all(f[10:12] == b"\x00\x08" for f in ble.joystick[-6:])
    panel.arrows["up"].click()
    request = panel.request
    QTest.keyClick(panel, Qt.Key.Key_Escape)
    assert request.cancelled.is_set() and not panel.enable.isChecked()
    until(lambda: panel.request is None)
    assert not panel.arrows["down"].isEnabled()


@pytest.mark.parametrize("action", ["stop", "focus", "disconnect", "close"])
def test_interrupt_active_press(panel, ble, action):
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.duration.setCurrentIndex(2)
    panel.enable.click()
    panel.arrows["down"].click()
    request = panel.request
    assert request.milliseconds == 500
    until(lambda: bool(ble.deflected))
    if action == "stop":
        panel.stop.click()
    elif action == "focus":
        other = QWidget()
        other.show()
        other.activateWindow()
        until(lambda: not panel.isActiveWindow())
        other.close()
    elif action == "disconnect":
        panel.link.click()
    else:
        panel.close()
    assert request.cancelled.is_set() and not panel.enable.isChecked()
    until(lambda: panel.request is None)
    assert [f[8] for f in ble.joystick[-6:]] == [1, 2, 3] * 2
    assert all(f[10:12] == b"\x00\x08" for f in ble.joystick[-6:])
    if action in ("close", "disconnect"):
        assert panel.worker is None and not ble.is_connected


def test_read_only_log_folder_cannot_prevent_release(panel, ble):
    panel.record.setChecked(True)
    panel.output = panel.output / "not-a-directory"
    panel.output.write_text("intact")
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.enable.click()
    panel.arrows["right"].click()
    until(lambda: panel.request is None)
    assert "Could not save" in panel.last.text()
    assert panel.output.read_text() == "intact"
    assert ble.deflected and all(f[10:12] == b"\x00\x08" for f in ble.joystick[-6:])


def test_window_can_close_during_scan(panel, ble, monkeypatch):
    async def slow_scan(*args, **kwargs):
        ble.scans += 1
        await asyncio.sleep(30)

    monkeypatch.setattr(ble, "discover", slow_scan)
    panel.link.click()
    until(lambda: ble.scans)
    panel.close()
    until(lambda: panel.worker is None)
    assert not panel.isVisible() and not ble.writes


def grab_stick(panel):
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.enable.click()
    stick = panel.stick
    center = QPoint(stick.width() // 2, stick.height() // 2)
    QTest.mousePress(stick, Qt.MouseButton.LeftButton, pos=center)
    assert stick.dragging and panel.request
    return center


def assert_stopped(panel, ble, *, lost_at=None):
    until(lambda: panel.request is None)
    assert not panel.stick.dragging and panel.stick.position.isNull()
    assert not panel.stick.renew.isActive() and panel.stick.mouseGrabber() is None
    assert [command.text() for command in panel.commands] == ["0.00%"] * 2
    if lost_at is None:
        assert [frame[8] for frame in ble.joystick[-6:]] == [1, 2, 3] * 2
        assert all(commanded(frame) == 0 for frame in ble.joystick[-6:])
    else:
        assert len(ble.joystick) == lost_at


def test_drag_hold_reverse_release_and_refresh(panel, ble):
    panel.record.setChecked(True)
    center = grab_stick(panel)
    hold = panel.request
    stick = panel.stick
    assert not panel.response.isEnabled()
    assert not panel.arrows["up"].isEnabled()
    QTest.keyClick(panel, Qt.Key.Key_Right)
    assert panel.request is hold
    QTest.mouseMove(stick, center + QPoint(76, -54))
    until(lambda: len(ble.deflected) >= 16)
    assert panel.headings[0].text() == "LAST PAN"
    assert not panel.zero.isEnabled()
    assert panel.values[0].text() == "+17.92°"
    assert panel.totals[0].text() == "+17.92°"
    assert all(field.text().startswith("+") for field in panel.commands)
    assert [commanded(frame) for frame in ble.deflected[-2:]] == pytest.approx(
        [float(field.text()[:-1]) for field in reversed(panel.commands)], abs=0.01
    )
    if os.environ.get("CRANE3S_PREVIEWS"):
        Path("tmp").mkdir(exist_ok=True)
        assert panel.grab().save("tmp/crane-panel.png")
    # A direction reversal past the edge still uses one hold, bounded to the disk.
    QTest.mouseMove(stick, center + QPoint(-700, 400))
    until(lambda: all(field.text().startswith("-") for field in panel.commands))
    assert panel.request is hold
    assert stick.position.manhattanLength() > 1
    assert (stick.position.x() ** 2 + stick.position.y() ** 2) == pytest.approx(1)
    assert all(frame[8] != 2 for frame in ble.deflected)
    start = ble.writes.index(ble.joystick[0])
    assert [f for f in ble.writes[start:] if f[9] == 0x10] == ble.joystick
    assert all(f[9] == 0x10 or f[8] in (0x24, 0x22, 0x23) for f in ble.writes[start:])

    ble.values[Register.PAN] = 0
    QTest.mouseRelease(stick, Qt.MouseButton.LeftButton, pos=QPoint(-40, -50))
    assert hold.cancelled.is_set() and stick.position.isNull()
    panel.command(hold, 12, -8, panel.reading)  # A queued Qt signal from before release.
    assert_stopped(panel, ble)
    assert panel.enable.isChecked() and stick.isEnabled()
    until(lambda: panel.values[0].text() == "+0.00°")
    assert panel.totals[0].text() == "+0.00°" and panel.zero.isEnabled()
    assert panel.headings[0].text() == "PAN"
    until(lambda: bool(stick.toolTip()))
    with Path(stick.toolTip()).open(newline="", encoding="utf-8") as stream:
        trace = list(csv.DictReader(stream))
    assert ble.name not in str(trace) and ble.address not in str(trace)
    assert trace[0]["app_version"] == __version__
    assert float(trace[0]["pan_before_deg"]) == 17.92
    assert float(trace[-1]["pan_after_deg"]) == 0
    assert float(trace[-1]["pan_percent"]) < 0


def test_three_pan_turns_in_one_hold_are_visible_before_release(panel, ble, monkeypatch):
    ble.values[Register.PAN] = 0
    panel.record.setChecked(True)
    center = grab_stick(panel)
    send = ble.write_gatt_char
    readings = iter([9_000, 18_000, -9_000, 0] * 3)

    async def rotating(char, frame, **kwargs):
        if frame[8] == Register.PAN and ble.deflected:
            ble.values[Register.PAN] = next(readings, 0) & 0xFFFF
        await send(char, frame, **kwargs)

    monkeypatch.setattr(ble, "write_gatt_char", rotating)
    QTest.mouseMove(panel.stick, center + QPoint(80, 0))
    until(lambda: panel.totals[0].text() == "+1080.00°", timeout=6)
    assert panel.stick.dragging and panel.values[0].text() == "+0.00°"
    assert not panel.zero.isEnabled()
    QTest.mouseRelease(panel.stick, Qt.MouseButton.LeftButton)
    assert_stopped(panel, ble)
    assert panel.totals[0].text() == "+1080.00°"
    assert "Δ pan +1080.00°" in panel.last.text()
    with panel.log.open(newline="", encoding="utf-8") as stream:
        first = next(csv.DictReader(stream))
    assert float(first["pan_before_deg"]) == float(first["pan_after_deg"]) == 0
    assert float(first["pan_change_deg"]) == 1080
    panel.zero.click()
    assert panel.totals[0].text() == panel.values[0].text() == "+0.00°"
    panel.clear_zero.click()
    assert panel.totals[0].text() == "+1080.00°"


def test_stationary_drag_outlasts_missing_angle_replies(panel, ble):
    # Passive heartbeats keep the stream alive even when angle replies are missing.
    async def heartbeat(frame):
        if len(ble.joystick) % 60 == 0:
            ble.callback(None, ble.heartbeat())

    ble.on_joystick = heartbeat
    center = grab_stick(panel)
    QTest.mouseMove(panel.stick, center + QPoint(80, 0))
    until(lambda: bool(ble.deflected))
    ble.silent = True
    start = len(ble.writes)
    deadline = monotonic() + 2.7
    until(lambda: monotonic() > deadline)
    assert panel.stick.dragging and panel.enable.isChecked()
    assert {f[8] for f in ble.writes[start:] if f[9] == 0} == {0x24, 0x22, 0x23}
    assert len(ble.deflected) > 50
    assert panel.totals[0].text() == "+17.92°"
    ble.silent = False
    QTest.mouseRelease(panel.stick, Qt.MouseButton.LeftButton)
    assert_stopped(panel, ble)


def test_axis_settings_and_dead_zone(panel, ble):
    # Disabled before arming, even on a click over a deflected position.
    QTest.mouseClick(panel.stick, Qt.MouseButton.LeftButton, pos=QPoint(80, 90))
    assert not panel.request
    panel.response.zone.setValue(20)
    panel.response.exponent.setValue(1)
    pan = panel.response.fields["pan"]
    pan["maximum"].setValue(10)
    pan["sensitivity"].setValue(0.5)
    pan["acceleration"].setValue(80)
    pan["deceleration"].setValue(90)
    center = grab_stick(panel)
    settings = panel.request.settings
    assert (settings.pan.acceleration, settings.pan.deceleration) == (80, 90)
    assert settings.tilt.maximum == 15
    assert settings.exponent == 1
    QTest.mouseMove(panel.stick, center + QPoint(10, 0))
    until(lambda: len(ble.joystick) >= 9)
    assert not ble.deflected
    QTest.mouseMove(panel.stick, center + QPoint(400, 0))
    until(lambda: any(commanded(f) > 4.9 for f in ble.deflected))
    assert all(0 < commanded(f) <= 5 and f[8] == 3 for f in ble.deflected)
    QTest.mouseRelease(panel.stick, Qt.MouseButton.LeftButton)
    assert_stopped(panel, ble)


@pytest.mark.parametrize(
    "action",
    [
        "escape",
        "stop",
        "drag_over_stop",
        "ungrab",
        "lost",
        "focus",
        "hide",
        "close",
        "disconnect",
        "quit",
    ],
)
def test_interrupt_active_hold(panel, ble, action):
    center = grab_stick(panel)
    hold = panel.request
    QTest.mouseMove(panel.stick, center + QPoint(75, -40))
    until(lambda: bool(ble.deflected))
    if action == "escape":
        QTest.keyClick(panel, Qt.Key.Key_Escape)
    elif action == "stop":
        panel.stop.click()
    elif action == "drag_over_stop":
        point = panel.stop.mapToGlobal(panel.stop.rect().center())
        QTest.mouseMove(panel.stick, panel.stick.mapFromGlobal(point))
    elif action == "ungrab":
        QApplication.sendEvent(panel.stick, QEvent(QEvent.Type.UngrabMouse))
    elif action == "lost":
        panel.stick.releaseMouse()
    elif action == "focus":
        other = QWidget()
        other.show()
        other.activateWindow()
        until(lambda: not panel.isActiveWindow())
        other.close()
    elif action == "hide":
        panel.hide()
    elif action == "close":
        panel.close()
    elif action == "quit":
        panel.shutdown()
    else:
        panel.link.click()
    assert_stopped(panel, ble)
    assert hold.cancelled.is_set() and not panel.enable.isChecked()
    if action in ("close", "disconnect", "quit"):
        assert panel.worker is None and not ble.is_connected


def test_briefly_frozen_ui_expires_input_and_keeps_motion_enabled(panel, ble):
    center = grab_stick(panel)
    QTest.mouseMove(panel.stick, center + QPoint(50, -20))
    until(lambda: bool(ble.deflected))
    # Leave the BLE thread running with no Qt events or hold renewals.
    sleep(INPUT_TIMEOUT + 0.20)
    assert all(commanded(frame) == 0 for frame in ble.joystick[-6:])
    assert_stopped(panel, ble)
    assert "Input expired" in panel.note.text() and "expired" not in panel.last.text()
    assert panel.expiry_count.text() == "1"
    average = panel.expiry_average.text()
    assert int(average.removesuffix(" ms")) >= 180
    assert panel.note.geometry().bottom() < panel.stick.parentWidget().geometry().top()
    assert panel.enable.isChecked() and panel.motion.armed.is_set()
    assert panel.connected and ble.is_connected and not ble.disconnections
    assert ble.scans == 1 and not panel.warning.isVisible()
    count = len(ble.joystick)
    QTest.mouseRelease(panel.stick, Qt.MouseButton.LeftButton)
    QTest.qWait(120)
    assert len(ble.joystick) == count
    panel.arrows["up"].click()
    assert "expired" not in panel.note.text()
    until(lambda: panel.request is None)
    assert len(ble.joystick) > count and panel.disconnects.text() == "0"
    assert panel.expiry_count.text() == "1" and panel.expiry_average.text() == average


def test_hold_limit_requires_new_gesture_without_disarming(panel, ble, monkeypatch):
    monkeypatch.setattr("crane3s.motion.MAX_HOLD", 0.35)
    center = grab_stick(panel)
    hold = panel.request
    QTest.mouseMove(panel.stick, center + QPoint(65, 0))
    until(lambda: bool(ble.deflected))
    assert_stopped(panel, ble)
    assert hold.expired and hold.cancelled.is_set()
    assert monotonic() - hold.requested < 1
    assert "Input expired" in panel.note.text() and panel.enable.isChecked()
    assert panel.expiry_count.text() == "1"
    assert int(panel.expiry_average.text().removesuffix(" ms")) < 300
    assert panel.stick.isEnabled() and panel.motion.armed.is_set()
    count = len(ble.joystick)
    QTest.mouseMove(panel.stick, center + QPoint(-65, 0))
    QTest.qWait(100)
    QTest.mouseRelease(panel.stick, Qt.MouseButton.LeftButton)
    assert len(ble.joystick) == count
    QTest.mousePress(panel.stick, Qt.MouseButton.LeftButton, pos=center + QPoint(65, 0))
    until(lambda: len(ble.joystick) > count)
    QTest.mouseRelease(panel.stick, Qt.MouseButton.LeftButton)
    assert_stopped(panel, ble)
    assert "expired" not in panel.note.text() and panel.disconnects.text() == "0"
    assert panel.expiry_count.text() == "1"


def test_lost_mode_disconnects_and_never_resumes(panel, ble):
    center = grab_stick(panel)
    QTest.mouseMove(panel.stick, center + QPoint(50, -20))
    until(lambda: bool(ble.deflected))
    ble.values[Register.MODE] = 0
    ble.callback(None, ble.heartbeat())
    until(lambda: panel.worker is None)
    assert_stopped(panel, ble)
    assert not panel.enable.isChecked() and not panel.enable.isEnabled()
    assert ble.scans == 1
    count = len(ble.joystick)
    ble.values[Register.MODE] = 1
    choose_device(panel)
    until(panel.enable.isEnabled)
    assert not panel.enable.isChecked() and not panel.stick.isEnabled()
    assert len(ble.joystick) == count


def test_dropped_hold_never_resumes_after_reconnection(panel, ble):
    center = grab_stick(panel)
    request = panel.request
    QTest.mouseMove(panel.stick, center + QPoint(50, -20))
    until(lambda: bool(ble.deflected))
    ble.is_connected = False
    lost_at = len(ble.joystick)
    until(panel.warning.isVisible)
    assert_stopped(panel, ble, lost_at=lost_at)
    assert request.cancelled.is_set() and panel.enable.isChecked()
    assert panel.stick.isEnabled() and panel.enable.isEnabled()
    assert ble.clients == [ble, ble] and panel.motion.armed.is_set()
    QTest.mouseRelease(panel.stick, Qt.MouseButton.LeftButton)
    QTest.qWait(120)
    assert len(ble.joystick) == lost_at


def test_transient_mode_loss_invalidates_arm_before_next_queued_input(panel, ble):
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.enable.click()
    ble.values[Register.MODE] = 0
    pf = ble.heartbeat()
    ble.values[Register.MODE] = 1
    ble.callback(None, pf + ble.heartbeat())
    # Queue the nudge before Qt can process the disarm signal.
    panel.nudge("up")
    until(lambda: panel.request is None and not panel.enable.isChecked())
    until(panel.enable.isEnabled)
    assert not ble.joystick and not panel.motion.armed.is_set()


def test_faster_presets_preserve_midpoint_and_leave_nudges_alone(panel, ble):
    response = panel.response
    assert response.preset.currentData() == 15
    for speed in (20, 25, 30, 35, 40, 45, 50):
        QTest.keyClick(response.preset, Qt.Key.Key_Down)
        settings = response.settings()
        assert settings.pan.maximum == settings.tilt.maximum == speed
        assert settings.targets(0, -1) == (0, -speed)
        assert settings.targets(0.5, 0)[0] == pytest.approx(3.3, abs=0.15)
        assert ("Extended" in response.hint.text()) == (speed > 25)
    assert panel.input.currentData() == 15
    assert panel.input.itemData(panel.input.count() - 1) == 25
    center = grab_stick(panel)
    assert not response.preset.isEnabled()
    QTest.mouseMove(panel.stick, center + QPoint(250, 0))
    until(lambda: any(commanded(frame) > 49.9 for frame in ble.deflected))
    assert all(f[8] == 3 and 0 < commanded(f) <= 50 for f in ble.deflected)
    QTest.mouseRelease(panel.stick, Qt.MouseButton.LeftButton)
    assert_stopped(panel, ble)
    panel.stop.click()
    response.fields["tilt"]["maximum"].setValue(30)
    assert response.preset.currentIndex() == -1
    assert response.settings().pan.maximum == 50


def test_high_speed_requires_opt_in_and_resets_on_disconnect(panel, ble):
    response = panel.response
    assert not response.high.isChecked()
    assert response.preset.findData(55) == -1
    assert response.fields["pan"]["maximum"].maximum() == 50
    response.high.click()
    assert response.settings().pan.maximum == 15  # Unlocking alone changes no command.
    for speed in range(20, 101, 5):
        QTest.keyClick(response.preset, Qt.Key.Key_Down)
        settings = response.settings()
        assert settings.pan.maximum == settings.tilt.maximum == speed
        assert settings.targets(0.5, 0)[0] == pytest.approx(3.3, abs=0.15)
    center = grab_stick(panel)
    assert not response.high.isEnabled()
    QTest.mouseMove(panel.stick, center + QPoint(-250, 0))
    until(lambda: any(commanded(frame) == -100 for frame in ble.deflected))
    assert all(f[8] == 3 and -100 <= commanded(f) < 0 for f in ble.deflected)
    QTest.keyClick(panel, Qt.Key.Key_Escape)
    assert_stopped(panel, ble)
    panel.link.click()
    until(lambda: panel.worker is None)
    assert not response.high.isChecked()
    assert response.settings().pan.maximum <= 50
    assert response.preset.findData(55) == -1
