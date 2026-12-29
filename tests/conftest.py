"""Replace both BLE entry points for every test, including the Qt and CLI tests."""

import os
import sys
from binascii import crc_hqx
from contextlib import asynccontextmanager
from time import monotonic
from types import SimpleNamespace

import bleak
import pytest
from bleak.exc import BleakDeviceNotFoundError

from crane3s import discovery
from crane3s.discovery import Candidate
from crane3s.protocol import DEVICE_NAME, NOTIFY, SERVICE, WRITE, Register

os.environ["QT_QPA_PLATFORM"] = "offscreen"
pytest_plugins = ["tests.qt_panel"]


def incoming(body):
    return b"$>" + len(body).to_bytes(2, "little") + body + crc_hqx(body, 0).to_bytes(2, "little")


class FakeBle:
    def __init__(self):
        self.name = self.advertised = "CRANE 3-S_TEST"
        self.address = "synthetic-a"
        self.nearby = [self]
        self.hints = [SERVICE]
        self.has_service = True
        self.clients = []
        self.direct_attempts = []
        self.reachable_while_hidden = False
        self.disconnections = 0
        self.is_connected = False
        self.services = self
        self.properties = {WRITE: ["write-without-response"], NOTIFY: ["notify"]}
        self.scans = 0
        self.scanning = False
        self.writes = []
        self.values = {
            Register.PAN: 0x0700,
            Register.TILT: 0xFFED,
            Register.ROLL: 0,
            Register.MODE: 1,
            Register.FIRMWARE: 183,
        }
        self.on_joystick = None
        self.silent = False

    @property
    def joystick(self):
        return [frame for frame in self.writes if frame[9] == 0x10]

    @property
    def deflected(self):
        return [frame for frame in self.joystick if frame[10:12] != b"\x00\x08"]

    @property
    def choice(self):
        return Candidate(self, self.address, self.advertised, True, monotonic())

    async def discover(self, *, timeout, return_adv):  # noqa: ASYNC109 - Bleak API
        self.scans += 1
        assert 0 < timeout <= 10 and return_adv
        return {
            d.address: (d, SimpleNamespace(local_name=d.advertised, service_uuids=d.hints))
            for d in self.nearby
        }

    async def windows_connections(self):
        return []

    @asynccontextmanager
    async def __call__(self, *, detection_callback):
        assert not self.scanning
        self.scanning = True
        self.detect = detection_callback
        try:
            found = await self.discover(timeout=2, return_adv=True)
            for device, adv in found.values():
                detection_callback(device, adv)
            yield
        finally:
            self.scanning = False

    def client(self, device, *, timeout, winrt):
        assert timeout > 0 and not self.scanning
        if device not in self.nearby:
            assert device in self.clients  # Only the previously verified device.
            self.direct_attempts.append(device)
            if not device.reachable_while_hidden:
                raise BleakDeviceNotFoundError(device.address)
        assert winrt["use_cached_services"] is False
        self.clients.append(device)
        return device

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False
        self.disconnections += 1

    def get_service(self, uuid):
        assert uuid == SERVICE
        return self if self.has_service else None

    @property
    def characteristics(self):
        return [
            SimpleNamespace(uuid=key, properties=props, max_write_without_response_size=20)
            for key, props in self.properties.items()
        ]

    async def read_gatt_char(self, uuid, *, use_cached):
        assert uuid == DEVICE_NAME and not use_cached
        return self.name.encode()

    def heartbeat(self):
        mode = self.values[Register.MODE]
        return incoming(bytes((0x18, 0x15, 8, 0, mode, 0x80, 0, 0x10, 0, 0, 0, 0)))

    async def start_notify(self, char, callback):
        assert char.uuid == NOTIFY
        self.callback = callback
        callback(None, self.heartbeat())

    async def write_gatt_char(self, char, frame, *, response):
        assert self.is_connected
        assert char.uuid == WRITE and response is False
        assert frame[:6] == bytes.fromhex("24 3c 08 00 18 12")
        assert len(frame) == 14 and frame[7] == 1
        assert crc_hqx(frame[4:12], 0) == int.from_bytes(frame[12:], "little")
        self.writes.append(frame)
        if frame[9] == 0x10:
            if self.on_joystick:
                await self.on_joystick(frame)
            return
        assert frame[9:12] == bytes(3)
        key = Register(frame[8])
        header = bytes((0x18, 0x12, frame[6], 0x10, key, 0))
        reply = incoming(header + self.values[key].to_bytes(2, "little"))
        if not self.silent:
            self.callback(None, self.heartbeat() + reply[:8])
            self.callback(None, reply[8:])


@pytest.fixture(autouse=True)
def ble(monkeypatch):
    device = FakeBle()
    monkeypatch.setattr(discovery, "_windows_connections", device.windows_connections)
    monkeypatch.setattr(bleak, "BleakScanner", device)
    monkeypatch.setattr(bleak, "BleakClient", device.client)
    return device


@pytest.fixture
def answers(monkeypatch):
    def supply(*choices):
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
        replies = iter(choices)
        monkeypatch.setattr("builtins.input", lambda _: next(replies))

    return supply
