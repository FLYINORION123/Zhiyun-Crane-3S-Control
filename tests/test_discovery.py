"""Selections are local, explicit and valid for one recent scan only."""

import asyncio
import builtins
import sys
from dataclasses import replace

import pytest
from bleak.exc import (
    BleakBluetoothNotAvailableError,
    BleakBluetoothNotAvailableReason,
    BleakCharacteristicNotFoundError,
    BleakDeviceNotFoundError,
    BleakError,
)

from crane3s import discovery, link
from crane3s.__main__ import main
from crane3s.discovery import LinkError, scan
from crane3s.link import connect
from crane3s.protocol import NOTIFY, WRITE


def test_probe_empty_and_cancel(ble, answers, capsys):
    ble.nearby.clear()
    answers("1", "q")
    assert main(["--probe"]) == 0
    assert "No CRANE 3S" in capsys.readouterr().out
    assert not ble.clients and not ble.writes


def test_explicit_choice_between_identical_names(ble, answers, capsys):
    other = type(ble)()
    other.address = "synthetic-b"
    ble.nearby.append(other)
    answers("0", "3", "-1", "1" * 5000, "2")
    assert main(["--probe"]) == 0
    output = capsys.readouterr().out
    assert "synthetic-a" in output and "synthetic-b" in output
    assert output.count(ble.name) == 2
    assert ble.clients == [other] and not ble.writes
    assert other.writes and not other.joystick and other.disconnections == 1


def test_rescan_discards_old_candidates(ble, monkeypatch):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    other = type(ble)()
    other.address = "synthetic-b"

    def answer(_):
        if ble.scans == 1:
            assert not ble.clients
            ble.nearby = [other]
            return "r"
        return "1"

    monkeypatch.setattr(builtins, "input", answer)
    assert main(["--probe"]) == 0
    assert ble.scans == 2 and ble.clients == [other]
    assert not ble.writes and not other.joystick


@pytest.mark.parametrize("cancel", ["", "q", "cancel", EOFError, KeyboardInterrupt])
def test_even_one_candidate_needs_an_explicit_choice(ble, cancel, monkeypatch):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    def answer(_):
        if isinstance(cancel, str):
            return cancel
        raise cancel

    monkeypatch.setattr(builtins, "input", answer)
    assert main(["--probe"]) == (130 if cancel is KeyboardInterrupt else 0)
    assert not ble.clients and not ble.writes


def test_names_are_untrusted_hints(ble):
    other = type(ble)()
    other.address = "synthetic-b"
    other.name = other.advertised = None
    ble.nearby.append(other)
    ble.advertised = "Test\x1b[2J\n\u202eFake"
    ble.hints = []
    assert ble.choice.label.isprintable() and not ble.choice.model_hint
    items = asyncio.run(scan())
    assert len(items) == 1 and "Unnamed" in items[0].label and items[0].service_hint
    assert ble.address not in repr(items) and not ble.clients


@pytest.mark.parametrize(
    "name,service,listed",
    [
        ("CRANE 3-S_TEST", False, True),
        ("crane3s", False, True),
        ("CRANE 3S", True, True),
        (None, True, True),
        (None, False, False),
        ("Headphones", False, False),
        ("CRANE 2S", True, False),
        ("Other CRANE 3S", True, False),
    ],
)
def test_filter_matches_possible_connected_names(ble, name, service, listed):
    ble.name = ble.advertised = name
    ble.hints = [discovery.SERVICE.upper()] if service else []
    assert bool(asyncio.run(scan())) is listed
    assert not ble.clients


@pytest.mark.parametrize("name_changed", [False, True])
def test_reconnect_recognizes_address_without_advertised_name(ble, monkeypatch, name_changed):
    previous_name = ble.name
    target = discovery.ReconnectTarget("AA:BB:CC:00:00:01", previous_name, False, ble)
    ble.address = target.address.lower()
    ble.advertised = ble.name = None
    ble.hints = []

    async def connected_name(*args, **kwargs):
        return b"CRANE 3-S_OTHER" if name_changed else previous_name.encode()

    monkeypatch.setattr(ble, "read_gatt_char", connected_name)

    async def scenario():
        assert not await scan()  # No initial discovery hints.
        choice = await target.find()
        assert choice.device is ble
        async with connect(choice) as crane:
            assert crane.name == previous_name

    if name_changed:
        with pytest.raises(LinkError, match="name changed"):
            asyncio.run(scenario())
        assert not ble.writes
    else:
        asyncio.run(scenario())
        assert ble.writes and not ble.joystick
    assert not ble.is_connected


def test_duplicate_names_during_recovery_require_address_even_on_later_scans(ble):
    target = discovery.ReconnectTarget("previous", ble.name, True, ble)
    second = type(ble)()
    second.address = "synthetic-b"
    ble.nearby.append(second)
    assert asyncio.run(target.find()) is None
    ble.nearby.remove(second)
    assert asyncio.run(target.find()) is None
    ble.address = target.address
    assert asyncio.run(target.find()).device is ble
    assert not ble.clients


def test_quick_recovery_scan_does_not_match_a_name_at_a_different_address(ble):
    target = discovery.ReconnectTarget(ble.address, ble.name, True, ble)
    second = type(ble)()
    second.address = "synthetic-b"
    ble.nearby = [second]
    assert asyncio.run(target.find(quick=True)) is None
    assert asyncio.run(target.find()).device is second
    assert not ble.clients


@pytest.mark.parametrize("kind", ["old", "address"])
def test_stale_choice_never_connects(ble, kind):
    choice = ble.choice
    if kind == "old":
        choice = replace(choice, seen=choice.seen - 31)
    else:
        ble.address = "changed"

    async def scenario():
        with pytest.raises(LinkError, match="rescan"):
            async with connect(choice):
                pytest.fail("Unusable selection")

    asyncio.run(scenario())
    assert not ble.clients and not ble.writes


@pytest.mark.parametrize("missing", ["service", WRITE, NOTIFY, "properties", "model"])
def test_gatt_and_model_required_before_any_protocol_write(ble, missing, answers):
    if missing == "service":
        ble.has_service = False
    elif missing == "properties":
        ble.properties[NOTIFY] = ["read", "indicate"]
    elif missing == "model":
        ble.name = "Other device"
    else:
        del ble.properties[missing]
    answers("1")
    assert main(["--probe"]) == 1
    assert not ble.writes and ble.disconnections == 1 and not ble.is_connected


@pytest.mark.parametrize(
    "problem,expected",
    [
        (BleakBluetoothNotAvailableReason.POWERED_OFF, "Bluetooth is off"),
        (BleakBluetoothNotAvailableReason.NO_BLUETOOTH, "adapter"),
        (BleakBluetoothNotAvailableReason.NO_BLE_CENTRAL_ROLE, "adapter"),
        (BleakBluetoothNotAvailableReason.DENIED_BY_SYSTEM, "permission"),
        (PermissionError, "permission"),
        (BleakError, "failed"),
        (TimeoutError, "timed out"),
    ],
)
def test_scanner_errors_are_useful_and_redacted(ble, capsys, monkeypatch, problem, expected):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    async def fail(**kwargs):
        if isinstance(problem, BleakBluetoothNotAvailableReason):
            raise BleakBluetoothNotAvailableError("private-marker", problem)
        raise problem("private-marker")

    monkeypatch.setattr(ble, "discover", fail)
    assert main(["--probe"]) == 1
    error = capsys.readouterr().err
    assert expected in error and "private-marker" not in error
    assert not ble.clients


@pytest.mark.parametrize("when", ["connect", "stale", "validate", "notify", "firmware", "timeout"])
def test_connection_errors_cleanup_with_no_motion(ble, monkeypatch, when, capsys, answers):
    async def fail(*args, **kwargs):
        ble.is_connected = True
        if when == "stale":
            raise BleakDeviceNotFoundError(ble.address, "private-marker")
        if when == "timeout":
            await asyncio.sleep(10)
        raise OSError("private-marker")

    if when == "firmware":
        ble.silent = True
        monkeypatch.setattr(link, "READ_TIMEOUT", 0.02)
    else:
        monkeypatch.setattr(link, "CONNECT_TIMEOUT", 0.03)
        attr = {"validate": "read_gatt_char", "notify": "start_notify"}.get(when, "connect")
        monkeypatch.setattr(ble, attr, fail)
    answers("1")
    assert main(["--probe"]) == 1
    error = capsys.readouterr().err
    assert "private-marker" not in error and ble.address not in error
    assert not ble.is_connected and ble.disconnections == 1
    assert not ble.joystick and len(ble.writes) == int(when == "firmware")


def test_scan_has_a_hard_timeout(ble, monkeypatch):
    async def blocked(**kwargs):
        await asyncio.sleep(20)

    monkeypatch.setattr(ble, "discover", blocked)
    monkeypatch.setattr(discovery, "SCAN_SECONDS", 0.01)
    monkeypatch.setattr(discovery, "SCAN_GRACE", 0.01)
    with pytest.raises(LinkError, match="scan timed out"):
        asyncio.run(scan())
    assert not ble.clients


def test_missing_name_characteristic_fails_before_writes(ble, monkeypatch, answers, capsys):
    async def missing(*_args, **_kwargs):
        raise BleakCharacteristicNotFoundError("synthetic-characteristic")

    monkeypatch.setattr(ble, "read_gatt_char", missing)
    answers("1")
    assert main(["--probe"]) == 1
    error = capsys.readouterr().err
    assert "characteristic" in error and "synthetic-characteristic" not in error
    assert not ble.writes and ble.disconnections == 1


def test_missing_heartbeat_fails_after_firmware_query(ble, monkeypatch, answers, capsys):
    monkeypatch.setattr(link, "HEARTBEAT_TIMEOUT", 0.03)
    monkeypatch.setattr(ble, "heartbeat", lambda: b"")
    answers("1")
    assert main(["--probe"]) == 1
    assert "heartbeat" in capsys.readouterr().err
    assert len(ble.writes) == 1 and not ble.joystick and ble.disconnections == 1


def test_no_identifiers_in_redirected_probe_output(ble, answers, capsys, monkeypatch):
    answers("1")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    assert main(["--probe"]) == 0
    captured = capsys.readouterr()
    assert ble.address in captured.err and ble.name in captured.err
    assert ble.address not in captured.out and ble.name not in captured.out
    assert "pan" in captured.out


def test_no_blind_selection_or_echo_of_legacy_args(ble, capsys, monkeypatch):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
    assert main(["--probe"]) == 1
    assert main(["--probe", "--name", ble.name]) == 1
    assert main(["--probe=" + ble.address]) == 1
    result = capsys.readouterr()
    assert not ble.scans
    assert ble.name not in result.err and ble.address not in result.err
