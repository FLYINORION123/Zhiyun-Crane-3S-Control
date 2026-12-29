"""Recover established sessions with simulated dropouts and bounded retries."""

import asyncio
import os
from pathlib import Path
from threading import Event
from time import monotonic

import pytest
from bleak.exc import BleakError
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from crane3s import discovery, worker
from crane3s.diagnostics import BluetoothSession, InputExpiries
from crane3s.motion import INPUT_TIMEOUT, MAX_HOLD, Nudge
from crane3s.protocol import Register
from tests.qt_panel import choose_device, until


def test_session_metrics_include_active_outage_and_all_connected_time():
    session = BluetoothSession(10.0)
    assert session.metrics(10.0) == (0, 100)
    assert session.metrics(12.0) == (0, 100)
    first = session.lost(12.0)
    assert first.disconnects == 1 and first.metrics(12.5) == (500, 80)
    restored = first.restored(13.0)
    assert restored.metrics(15.0) == (1000, 80)
    second = restored.lost(18.0)
    assert second.disconnects == 2 and second.metrics(20.0) == (1500, 70)
    final = second.restored(21.0)
    assert final.metrics(30.0) == (2000, 80)
    assert final.metrics(50.0) == (2000, 90)
    assert session.disconnects == 0  # Earlier published snapshots stay unchanged.


def test_input_expiry_average_omits_valid_motion_and_time_between_inputs():
    stats = InputExpiries()
    assert stats.events == 0 and stats.average_ms == 0
    stats.record(requested=10, last_sample=None, cleared=10 + INPUT_TIMEOUT + 0.1)
    assert stats.events == 1 and stats.average_ms == pytest.approx(100)
    stats.record(requested=30, last_sample=35, cleared=35 + INPUT_TIMEOUT + 0.3)
    assert stats.events == 2 and stats.average_ms == pytest.approx(200)
    limit = 100 + MAX_HOLD
    stats.record(requested=100, last_sample=limit - 0.01, cleared=limit + 0.05)
    assert stats.events == 3 and stats.average_ms == pytest.approx(150)


def test_input_expiries_persist_through_recovery_and_reset_with_manual_session(panel, ble):
    assert panel.expiry_count.text() == panel.expiry_average.text() == "—"
    choose_device(panel)
    until(panel.enable.isEnabled)
    assert panel.expiry_count.text() == "0" and panel.expiry_average.text() == "0 ms"
    panel.enable.click()
    elapsed = 0
    for count, overdue in enumerate((0.1, 0.3), 1):
        start = monotonic()
        stale = Nudge("up", 5, 80, requested=start - INPUT_TIMEOUT - overdue)
        assert panel._submit(stale)
        until(lambda: panel.request is None)
        elapsed += monotonic() - start
        assert stale.expired and panel.expiry_count.text() == str(count)
    average = panel.expiry_average.text()
    assert 200 <= int(average.removesuffix(" ms")) <= 201 + elapsed * 500
    assert panel.disconnects.text() == "0" and panel.uptime.text() == "100.00%"
    panel.zero.click()
    ble.is_connected = False
    until(panel.warning.isVisible)
    assert panel.disconnects.text() == "1" and not ble.joystick
    assert panel.expiry_count.text() == "2" and panel.expiry_average.text() == average
    panel.link.click()
    until(lambda: panel.worker is None)
    assert panel.expiry_count.text() == panel.expiry_average.text() == "—"
    choose_device(panel)
    until(panel.enable.isEnabled)
    assert panel.expiry_count.text() == "0" and panel.expiry_average.text() == "0 ms"


@pytest.mark.parametrize("duration,keep", [(1.999, True), (2, False), (2.001, False)])
def test_worker_measures_recovery_at_validation_without_waiting_for_qt(duration, keep):
    assert worker.ARM_GRACE_SECONDS == 2
    controller = worker.Worker()
    controller._verified(10)
    controller.session = controller.session.lost(20)
    controller.motion.retain_arm = True
    controller._verified(20 + duration)
    assert controller.motion.retain_arm is keep
    assert not controller.motion.armed.is_set()
    assert controller.session.downtime == pytest.approx(duration)


def test_bluetooth_row_tracks_multiple_dropouts_without_double_counting_retries(
    panel, ble, monkeypatch
):
    assert not panel.status_timer.isActive()
    assert all(field.text() == "—" for field in (panel.disconnects, panel.average, panel.uptime))
    choose_device(panel)
    until(panel.enable.isEnabled)
    assert panel.disconnects.text() == "0" and panel.average.text() == "0 ms"
    assert panel.uptime.text() == "100.00%"
    assert panel.expiry_count.parentWidget() is panel.disconnects.parentWidget()
    assert panel.disconnects.parentWidget() is not panel.firmware.parentWidget()
    panel.enable.click()
    discover = ble.discover
    durations = []

    async def scan(**kwargs):
        durations.append(kwargs["timeout"])
        await asyncio.sleep(kwargs["timeout"])
        return await discover(**kwargs)

    monkeypatch.setattr(ble, "discover", scan)
    for count in (1, 2):
        prev_channel = panel.motion
        ble.is_connected = False
        until(lambda: panel.retry_deadline is not None)
        assert panel.disconnects.text() == str(count)
        assert panel.enable.isChecked() and not panel.stick.isEnabled()
        avg = panel.average.text()
        until(lambda start=avg: panel.average.text() != start)
        until(lambda: panel.connected)
        assert panel.motion is not prev_channel and panel.motion.armed.is_set()
        assert panel.enable.isChecked() and panel.recovery is None and not ble.joystick
        assert panel.worker.session.disconnects == count
        average, _ = panel.worker.session.metrics(monotonic())
        assert panel.average.text() == f"{average:.0f} ms"
        assert 0 < float(panel.uptime.text().rstrip("%")) < 100
        previous = panel.uptime.text()
        until(lambda start=previous: panel.uptime.text() != start)
        assert float(panel.uptime.text().rstrip("%")) > float(previous.rstrip("%"))
    assert durations == [discovery.QUICK_SCAN_SECONDS] * 2
    assert panel.expiry_count.text() == "0" and panel.expiry_average.text() == "0 ms"
    panel.zero.click()
    assert panel.disconnects.text() == "2"
    panel.link.click()
    until(lambda: panel.worker is None)
    assert panel.average.text() == panel.uptime.text() == panel.disconnects.text() == "—"


@pytest.mark.parametrize("override", ["stop", "escape", "focus", "mode", "transient_mode"])
def test_quick_reconnect_cannot_override_disarm_or_mode_change(panel, ble, monkeypatch, override):
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.enable.click()
    can_connect = Event()
    discover = ble.discover

    async def wait_for_user(**kwargs):
        assert await asyncio.to_thread(can_connect.wait, 1)
        return await discover(**kwargs)

    monkeypatch.setattr(ble, "discover", wait_for_user)
    ble.is_connected = False
    until(lambda: panel.retry_deadline is not None)
    assert panel.enable.isChecked() and not panel.worker.motion.armed.is_set()
    QTest.keyClick(panel, Qt.Key.Key_Left)
    panel.nudge("right")
    assert not panel.request
    if override == "stop":
        panel.stop.click()
    elif override == "escape":
        QTest.keyClick(panel, Qt.Key.Key_Escape)
    elif override == "focus":
        other = QWidget()
        other.show()
        other.activateWindow()
        until(lambda: not panel.isActiveWindow())
        other.close()
        panel.activateWindow()
        until(panel.isActiveWindow)
    elif override == "mode":
        ble.values[Register.MODE] = 0
    else:
        notify = ble.start_notify

        async def transient_pf(char, callback):
            ble.values[Register.MODE] = 0
            await notify(char, callback)
            ble.values[Register.MODE] = 1
            callback(None, ble.heartbeat())

        monkeypatch.setattr(ble, "start_notify", transient_pf)

    can_connect.set()
    until(panel.warning.isVisible)
    assert not panel.enable.isChecked() and not panel.motion.armed.is_set()
    assert not panel.stick.isEnabled() and not ble.joystick
    assert panel.recovery is None and panel.disconnects.text() == "1"
    assert panel.enable.isEnabled() == (override != "mode")


@pytest.mark.parametrize("stall", ["joystick", "angle_poll"])
def test_in_motion_write_timeout_rechecks_live_connection(panel, ble, monkeypatch, stall):
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.zero.click()
    zero = panel.zero_reference
    panel.duration.setCurrentIndex(2)
    panel.enable.click()
    send = ble.write_gatt_char
    stalled = Event()

    async def write(char, frame, **kwargs):
        await send(char, frame, **kwargs)
        is_target = frame[9] == 0x10 if stall == "joystick" else frame[8] == Register.PAN
        if is_target and ble.deflected and not stalled.is_set():
            stalled.set()
            ble.nearby.clear()  # Still connected but no longer advertising.
            await asyncio.sleep(2)

    monkeypatch.setattr(ble, "write_gatt_char", write)
    panel.arrows["right"].click()
    until(stalled.is_set)
    until(lambda: panel.warning.isVisible() or panel.worker is None)
    assert panel.connected, panel.note.text()
    assert panel.zero_reference is zero and panel.request is None
    assert panel.enable.isChecked() and panel.badge.text() == "ARMED"
    assert panel.motion.armed.is_set() and panel.recovery is None
    assert panel.disconnects.text() == "1"
    operation = "Joystick write" if stall == "joystick" else "Angle query"
    assert panel.warning.isVisible() and f"{operation} timed out" in panel.last.text()
    assert ble.disconnections == 0 and ble.clients == [ble] and ble.scans == 1
    assert all(f[10:12] == bytes((0, 8)) for f in ble.joystick[-6:])
    assert [f[8] for f in ble.writes[-5:]] == [
        Register.FIRMWARE,
        Register.PAN,
        Register.TILT,
        Register.ROLL,
        Register.MODE,
    ]


def test_manual_disconnect_does_not_reconnect(panel, ble):
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.zero.click()
    assert panel.clear_zero.isEnabled()
    panel.enable.click()
    panel.link.click()
    until(lambda: panel.worker is None)
    assert "Disconnected" in panel.note.text()
    assert not panel.enable.isChecked() and not panel.enable.isEnabled()
    assert panel.zero_reference is None and not panel.zero.isEnabled()
    assert all(field.text() == "—" for field in panel.values + panel.totals)
    assert all(field.text() == "—" for field in (panel.disconnects, panel.average, panel.uptime))
    assert not panel.status_timer.isActive() and panel.recovery is None
    assert ble.scans == 1 and not ble.joystick


def test_timeout_then_silent_link_reconnects_directly_without_advertising(panel, ble, monkeypatch):
    monkeypatch.setattr(worker, "RECHECK_SECONDS", 0.15)
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.zero.click()
    reference = panel.zero_reference
    panel.enable.click()
    original = ble.write_gatt_char
    stalled = Event()

    async def fail_then_go_silent(char, frame, **kwargs):
        await original(char, frame, **kwargs)
        if not stalled.is_set() and ble.deflected:
            stalled.set()
            ble.nearby.clear()
            ble.reachable_while_hidden = True
            raise TimeoutError("private driver message")
        if frame[8] == Register.FIRMWARE and not ble.disconnections:
            await asyncio.sleep(10)

    monkeypatch.setattr(ble, "write_gatt_char", fail_then_go_silent)
    panel.arrows["up"].click()
    until(lambda: panel.retry_deadline is not None)
    assert "write timed out" in panel.note.text() and panel.enable.isChecked()
    assert not panel.stick.isEnabled() and not panel.arrows["up"].isEnabled()
    assert not panel.worker.motion.armed.is_set()
    until(panel.warning.isVisible)
    assert ble.disconnections == 1 and ble.clients == [ble, ble]
    assert ble.direct_attempts == [ble] and not ble.nearby
    assert panel.zero_reference is reference and panel.connected
    assert panel.enable.isChecked() and len(ble.deflected) == 1
    assert panel.disconnects.text() == "1" and panel.recovery is None
    assert "private" not in panel.last.text()


def test_direct_retry_rejects_different_connected_name_before_writing(panel, ble, monkeypatch):
    monkeypatch.setattr(worker, "RETRY_PAUSE", 0.05)
    choose_device(panel)
    until(panel.enable.isEnabled)
    previous = ble.name
    ble.nearby.clear()
    ble.reachable_while_hidden = True
    ble.name = "CRANE 3-S_UNKNOWN"
    before = len(ble.writes)
    ble.is_connected = False
    until(lambda: len(ble.direct_attempts) >= 2)
    assert not panel.connected and len(ble.writes) == before
    ble.name = previous
    until(panel.warning.isVisible)
    assert not panel.enable.isChecked() and not ble.joystick


def test_stale_preflight_does_not_teardown_the_session(panel, ble, monkeypatch):
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.zero.click()
    panel.enable.click()
    send = ble.write_gatt_char
    waiting = Event()

    async def slow_mode(char, frame, **kwargs):
        if frame[8] == Register.MODE and not waiting.is_set():
            waiting.set()
            await asyncio.sleep(0.25)
        await send(char, frame, **kwargs)

    monkeypatch.setattr(ble, "write_gatt_char", slow_mode)
    panel.arrows["right"].click()
    until(waiting.is_set)
    until(lambda: panel.request is None)
    assert panel.connected and panel.enable.isChecked() and not ble.joystick
    assert panel.zero_reference and not panel.warning.isVisible()
    assert not ble.disconnections and "Input expired" in panel.note.text()
    assert panel.disconnects.text() == "0" and panel.uptime.text() == "100.00%"
    assert panel.expiry_count.text() == "1"
    assert int(panel.expiry_average.text().removesuffix(" ms")) >= 40
    assert "expired" not in panel.last.text() and panel.motion.armed.is_set()
    panel.arrows["right"].click()
    until(lambda: panel.request is None)
    assert ble.deflected and "expired" not in panel.note.text()


@pytest.mark.parametrize("reason", ["stop", "mode"])
def test_local_expiry_cannot_override_stop_or_mode_loss(panel, ble, monkeypatch, reason):
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.enable.click()
    # Expire before the first deflected frame, then hold the status reply.
    monkeypatch.setattr("crane3s.link.INPUT_TIMEOUT", 0)
    pending, release = Event(), Event()
    send = ble.write_gatt_char

    async def delay_status(char, frame, **kwargs):
        if frame[8] == Register.PAN and not pending.is_set():
            pending.set()
            assert await asyncio.to_thread(release.wait, 1)
        await send(char, frame, **kwargs)

    monkeypatch.setattr(ble, "write_gatt_char", delay_status)
    panel.arrows["up"].click()
    until(pending.is_set)
    assert panel.request.expired
    if reason == "stop":
        panel.stop.click()
    else:
        ble.values[Register.MODE] = 0
    release.set()
    until(lambda: panel.request is None and not panel.enable.isChecked())
    assert not panel.motion.armed.is_set() and not panel.stick.isEnabled()
    assert panel.disconnects.text() == "0" and not ble.joystick


def test_reconnect_keeps_zero_and_turns_and_warns_until_rezero(panel, ble, monkeypatch):
    monkeypatch.setattr(worker, "RETRY_PAUSE", 0.05)
    ble.values[Register.PAN] = 1000
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.zero.click()
    reference = panel.zero_reference
    for position in (13_000, -11_000, 1000):
        ble.values[Register.PAN] = position & 0xFFFF
        until(lambda expected=position / 100: panel.reading.pan == expected)
    assert panel.totals[0].text() == "+360.00°"
    panel.response.high.click()
    panel.enable.click()
    old_motion = panel.motion
    ble.nearby = []
    ble.is_connected = False
    until(lambda: panel.badge.text() == "RECONNECTING")
    assert panel.link.text() == "Cancel reconnect" and panel.status_timer.isActive()
    assert not panel.ready and not panel.connected and not panel.enable.isEnabled()
    assert panel.enable.isChecked() and not old_motion.armed.is_set()
    assert not panel.worker.motion.armed.is_set() and panel.stop.isEnabled()
    assert not panel.stick.isEnabled() and not any(a.isEnabled() for a in panel.arrows.values())
    assert panel.recovery is None
    assert not panel.response.high.isChecked()
    assert not panel.zero.isEnabled() and not panel.clear_zero.isEnabled()
    assert panel.headings[0].text() == "LAST PAN" and panel.totals[0].text() == "+360.00°"
    assert panel.zero_reference is reference and panel.firmware.text() == "—"
    assert not panel.warning.isVisible() and not panel.picker
    until(lambda: panel.recovery is not None)
    assert ble.scans >= 3 and panel.recovery.isVisible()
    assert not panel.enable.isChecked() and not panel.worker.motion.retain_arm
    assert panel.recovery.progress.maximum() == 30_000
    left = panel.recovery.progress.value()
    assert 0 < left <= 28_000
    until(lambda: panel.recovery.progress.value() < left)
    assert panel.disconnects.text() == "1"
    if os.environ.get("CRANE3S_PREVIEWS"):
        Path("tmp").mkdir(exist_ok=True)
        assert panel.grab().save("tmp/reconnecting.png")

    ble.nearby = [ble]
    until(lambda: panel.connected and panel.warning.isVisible())
    assert panel.motion is not old_motion and panel.retry_deadline is None
    assert panel.recovery is None and panel.status_timer.isActive()
    until(panel.isActiveWindow)
    assert panel.badge.text() == "DISARMED" and not panel.enable.isChecked()
    assert "home" in panel.warning.text() and "Zero angles" in panel.warning.text()
    assert panel.link.text() == "Disconnect" and panel.firmware.text() == "1.83"
    assert panel.zero_reference is reference and panel.clear_zero.isEnabled()
    assert panel.values[0].text() == "+0.00°" and panel.totals[0].text() == "+360.00°"
    assert not ble.joystick and ble.clients == [ble, ble]
    if os.environ.get("CRANE3S_PREVIEWS"):
        assert panel.grab().save("tmp/reconnected.png")
    ble.values[Register.PAN] = 1100
    until(lambda: panel.totals[0].text() == "+361.00°")
    assert panel.warning.isVisible()
    panel.zero.click()
    assert not panel.warning.isVisible() and panel.totals[0].text() == "+0.00°"
    panel.clear_zero.click()
    assert panel.totals[0].text() == "+371.00°"
    panel.enable.click()
    panel.arrows["up"].click()
    until(lambda: panel.request is None)
    assert ble.deflected


def test_reconnect_uses_verified_name_after_address_change_then_prefers_new_address(panel, ble):
    replacement = type(ble)()
    replacement.address = "synthetic-b"
    replacement.name = replacement.advertised = ble.name.lower()
    replacement.values[Register.MODE] = 0
    choose_device(panel)
    until(panel.enable.isEnabled)
    ble.nearby = [replacement]
    ble.is_connected = False
    until(panel.warning.isVisible)
    assert ble.clients == [ble, replacement] and not replacement.joystick
    assert not panel.enable.isEnabled() and panel.values[3].text() == "PF"
    assert "MODE" in panel.note.text()
    panel.zero.click()
    ble.nearby = [ble, replacement]
    replacement.values[Register.MODE] = 1
    replacement.is_connected = False
    until(panel.warning.isVisible)
    assert ble.clients == [ble, replacement, replacement] and panel.enable.isEnabled()
    assert not panel.enable.isChecked() and not replacement.joystick


def test_ambiguous_name_never_substitutes_the_other_gimbal(panel, ble, monkeypatch):
    monkeypatch.setattr(worker, "RETRY_PAUSE", 0.05)
    other = type(ble)()
    other.address = "synthetic-b"
    ble.nearby.append(other)
    choose_device(panel, 1)
    until(panel.enable.isEnabled)
    ble.nearby = [ble]
    other.is_connected = False
    until(lambda: ble.scans >= 3)
    assert ble.clients == [other] and not ble.writes
    ble.nearby.append(other)
    until(panel.warning.isVisible)
    assert ble.clients == [other, other] and not ble.writes and not other.joystick


def test_recovery_revalidates_and_discards_partial_reads(panel, ble, monkeypatch):
    monkeypatch.setattr(worker, "RETRY_PAUSE", 0.04)
    ble.values[Register.PAN] = 0
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.zero.click()
    original = ble.discover
    attempts = []
    wrong_model = type(ble)()
    wrong_model.name = "CRANE 3-S_OTHER"  # Selected name advertised, GATT name differs.
    wrong_service = type(ble)()
    wrong_service.has_service = False
    partial = type(ble)()
    partial.values[Register.PAN] = 12_000
    send = partial.write_gatt_char

    async def lose_after_pan(char, frame, **kwargs):
        if frame[8] == Register.TILT:
            raise BleakError("private marker")
        await send(char, frame, **kwargs)

    async def discover(**kwargs):
        attempts.append(monotonic())
        if len(attempts) == 1:
            raise OSError("adapter unavailable")
        ble.nearby = [[wrong_model], [wrong_service], [partial], [ble]][len(attempts) - 2]
        return await original(**kwargs)

    partial.write_gatt_char = lose_after_pan
    monkeypatch.setattr(ble, "discover", discover)
    ble.values[Register.PAN] = (-12_000) & 0xFFFF
    ble.is_connected = False
    until(panel.warning.isVisible)
    assert len(attempts) == 5 and ble.clients == [ble, wrong_model, wrong_service, partial, ble]
    assert not wrong_model.writes and not wrong_service.writes
    assert [f[8] for f in partial.writes] == [Register.FIRMWARE, Register.PAN]
    assert all(d.disconnections == 1 for d in (ble, wrong_model, wrong_service, partial))
    assert not ble.joystick and not panel.enable.isChecked()
    # Counting the failed attempt's +120° sample would give +240° instead.
    assert panel.values[0].text() == panel.totals[0].text() == "-120.00°"


def test_link_loss_discards_queued_nudge_before_ui_processes_events(panel, ble, monkeypatch):
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.enable.click()
    reading, proceed = Event(), Event()
    send = ble.write_gatt_char

    async def lose_while_reading(char, frame, **kwargs):
        if frame[8] == Register.PAN and not reading.is_set():
            reading.set()
            assert await asyncio.to_thread(proceed.wait, 1)
            raise BleakError("link lost")
        await send(char, frame, **kwargs)

    monkeypatch.setattr(ble, "write_gatt_char", lose_while_reading)
    until(reading.is_set)
    panel.arrows["right"].click()
    request = panel.request
    proceed.set()
    assert request.cancelled.wait(1)
    # The worker must discard the queue even if Qt hasn't seen the disconnect yet.
    assert panel.enable.isChecked() and not panel.motion.armed.is_set()
    until(panel.warning.isVisible)
    assert panel.enable.isChecked() and panel.request is None
    assert not ble.joystick and panel.motion.armed.is_set()


@pytest.mark.parametrize("lost", ["heartbeat", "status"])
def test_silent_established_link_reconnects(panel, ble, monkeypatch, lost):
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.enable.click()
    if lost == "heartbeat":
        monkeypatch.setattr("crane3s.link.HEARTBEAT_TIMEOUT", 0.08)
    else:
        monkeypatch.setattr("crane3s.link.READ_TIMEOUT", 0.06)
        ble.silent = True
    original = ble.discover

    async def recover(**kwargs):
        monkeypatch.setattr("crane3s.link.HEARTBEAT_TIMEOUT", 2)
        ble.silent = False
        return await original(**kwargs)

    monkeypatch.setattr(ble, "discover", recover)
    until(panel.warning.isVisible)
    assert panel.enable.isChecked() and panel.connected
    assert ble.clients == [ble, ble] and not ble.joystick


def test_failed_initial_status_does_not_start_recovery(panel, ble, monkeypatch):
    send = ble.write_gatt_char

    async def fail(char, frame, **kwargs):
        if frame[8] == Register.PAN:
            raise OSError("private marker")
        await send(char, frame, **kwargs)

    monkeypatch.setattr(ble, "write_gatt_char", fail)
    choose_device(panel)
    until(lambda: panel.worker is None)
    assert ble.scans == 1 and ble.clients == [ble] and not ble.joystick
    assert not panel.warning.isVisible() and not panel.status_timer.isActive()
    assert "private marker" not in panel.note.text()


@pytest.mark.parametrize("action", ["cancel", "close"])
def test_cancel_recovery_interrupts_scan(panel, ble, monkeypatch, action):
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.zero.click()
    scanning, cancelled = Event(), Event()

    async def blocked(**kwargs):
        scanning.set()
        try:
            await asyncio.sleep(60)
        finally:
            cancelled.set()

    monkeypatch.setattr(ble, "discover", blocked)
    ble.is_connected = False
    until(lambda: scanning.is_set() and panel.retry_deadline is not None)
    if action == "close":
        panel.close()
    else:
        panel.link.click()
    until(lambda: panel.worker is None)
    assert cancelled.is_set() and ble.clients == [ble] and not ble.joystick
    assert not panel.status_timer.isActive() and not panel.warning.isVisible()
    assert not panel.zero_reference and not panel.reading
    assert "timed out" not in panel.note.text()
    assert panel.isVisible() == (action == "cancel")


@pytest.mark.parametrize("end", ["cancel", "close", "timeout"])
def test_slow_recovery_dialog_closes_with_session(panel, ble, monkeypatch, end):
    monkeypatch.setattr(worker, "RECONNECT_SECONDS", 2.65)
    monkeypatch.setattr(worker, "RETRY_PAUSE", 0.05)
    choose_device(panel)
    until(panel.enable.isEnabled)
    if end != "timeout":
        panel.enable.click()
    ble.nearby.clear()
    ble.is_connected = False
    until(lambda: panel.retry_deadline is not None)
    assert panel.recovery is None
    until(lambda: panel.recovery is not None)
    assert not panel.enable.isChecked()
    assert panel.recovery.isModal() and panel.recovery.isVisible()
    assert panel.recovery.progress.value() > 0
    assert panel.recovery.remaining.text() == "1 s remaining"
    if end == "cancel":
        panel.recovery.cancel.click()
    elif end == "close":
        panel.recovery.close()
    until(lambda: panel.worker is None)
    assert panel.recovery is None and not panel.status_timer.isActive()
    assert ("timed out" in panel.note.text()) == (end == "timeout")
    assert panel.link.isEnabled() and panel.link.text() == "Scan for devices"
    assert not panel.enable.isChecked() and not panel.picker and not ble.joystick
    assert panel.disconnects.text() == panel.average.text() == panel.uptime.text() == "—"


@pytest.mark.parametrize("stage", ["scan", "scan_error", "connect"])
def test_late_result_cannot_restart_a_timed_out_connection(panel, ble, monkeypatch, stage):
    monkeypatch.setattr(worker, "RECONNECT_SECONDS", 0.25)
    choose_device(panel)
    until(panel.enable.isEnabled)
    started = Event()
    writes = len(ble.writes)
    operation = "connect" if stage == "connect" else "discover"
    original = getattr(ble, operation)

    async def late(**kwargs):
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            if stage == "scan_error":
                raise OSError("late adapter failure") from None
            return await original(**kwargs)

    monkeypatch.setattr(ble, operation, late)
    ble.is_connected = False
    until(lambda: panel.worker is None, timeout=2)
    assert started.is_set() and "timed out" in panel.note.text()
    assert len(ble.clients) == (2 if stage == "connect" else 1)
    assert not ble.is_connected and len(ble.writes) == writes
    assert not panel.connected and not panel.warning.isVisible()


def test_already_lost_client_can_recover_if_disposal_reports_closed_handles(
    panel, ble, monkeypatch
):
    choose_device(panel)
    until(panel.enable.isEnabled)
    original = ble.disconnect

    async def closed():
        if not ble.is_connected:
            raise OSError("handle already closed")
        await original()

    monkeypatch.setattr(ble, "disconnect", closed)
    ble.is_connected = False
    until(panel.warning.isVisible)
    assert ble.clients == [ble, ble] and not ble.joystick and not panel.enable.isChecked()


@pytest.mark.parametrize("blocked", ["absent", "scan", "connect", "status"])
def test_timeout_ends_recovery_and_requires_a_new_manual_scan(panel, ble, monkeypatch, blocked):
    assert worker.RECONNECT_SECONDS == 30
    monkeypatch.setattr(worker, "RECONNECT_SECONDS", 0.4)
    monkeypatch.setattr(worker, "RETRY_PAUSE", 0.04)
    defaults = panel.response.settings()
    panel.input.setCurrentIndex(0)
    panel.duration.setCurrentIndex(2)
    panel.response.preset.setCurrentIndex(5)
    panel.response.fields["pan"]["acceleration"].setValue(200)
    panel.record.setChecked(True)
    choose_device(panel)
    until(panel.enable.isEnabled)
    panel.zero.click()
    panel.enable.click()
    with monkeypatch.context() as blocked_link:

        async def stall(*args, **kwargs):
            await asyncio.sleep(60)

        if blocked == "absent":
            ble.nearby = []
        elif blocked == "scan":
            blocked_link.setattr(ble, "discover", stall)
        elif blocked == "connect":
            blocked_link.setattr(ble, "connect", stall)
        else:
            send = ble.write_gatt_char

            async def partial(char, frame, **kwargs):
                if frame[8] == Register.TILT:
                    await stall()
                await send(char, frame, **kwargs)

            blocked_link.setattr(ble, "write_gatt_char", partial)

        ble.is_connected = False
        until(lambda: panel.retry_deadline is not None)
        deadline = panel.retry_deadline
        until(lambda: panel.worker is None, timeout=2)
        assert deadline - 0.05 <= monotonic() < deadline + 1
    assert "timed out" in panel.note.text() and "Scan for devices" in panel.note.text()
    assert panel.link.text() == "Scan for devices" and panel.link.isEnabled()
    assert panel.badge.text() == "DISCONNECTED" and not panel.status_timer.isActive()
    assert all(field.text() == "—" for field in (panel.disconnects, panel.average, panel.uptime))
    assert panel.expiry_count.text() == panel.expiry_average.text() == "—"
    assert not panel.enable.isChecked() and not panel.enable.isEnabled()
    assert panel.reading is panel.zero_reference is panel.motion is None
    assert all(field.text() == "—" for field in panel.values + panel.totals)
    assert not panel.warning.isVisible() and not panel.record.isChecked()
    assert panel.response.settings() == defaults
    assert (panel.input.currentData(), panel.duration.currentData()) == (15, 160)
    assert not ble.joystick and not ble.is_connected and not panel.picker
    assert ble.disconnections == len(ble.clients)
    scans = ble.scans
    ble.nearby = [ble]
    QTest.qWait(120)
    assert not ble.is_connected and ble.scans == scans
    choose_device(panel)
    until(panel.enable.isEnabled)
    assert not panel.warning.isVisible() and not panel.zero_reference
    assert panel.disconnects.text() == "0" and panel.average.text() == "0 ms"
    assert panel.uptime.text() == "100.00%"
    assert panel.values[0].text() == panel.totals[0].text() == "+17.92°"
