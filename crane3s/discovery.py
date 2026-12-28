"""One-shot discovery, local display, and validation of a specific BLE selection."""

import asyncio
import re
from dataclasses import dataclass
from time import monotonic

import bleak
from bleak.exc import (
    BleakBluetoothNotAvailableError,
    BleakCharacteristicNotFoundError,
    BleakDeviceNotFoundError,
    BleakError,
)

from .protocol import DEVICE_NAME, NOTIFY, SERVICE, WRITE

SCAN_SECONDS = 5.0
SCAN_GRACE = 3.0
SELECTION_TTL = 30.0
MODEL = re.compile(r"CRANE[ -]?3[ -]?S(?:[ _-][A-Z0-9]{1,16})?", re.ASCII | re.IGNORECASE)


class LinkError(ConnectionError):
    """Only fixed, user-facing messages belong here. Never include backend text."""


def explain(exc):
    """Avoid disclosing device IDs, driver exception text, or local paths."""
    if isinstance(exc, LinkError):
        return str(exc)
    if isinstance(exc, BleakBluetoothNotAvailableError):
        reason = exc.reason.name
        if reason == "POWERED_OFF":
            return "Bluetooth is off. Switch it on in Windows Settings and scan again."
        if reason in {"NO_BLUETOOTH", "NO_BLE_CENTRAL_ROLE"}:
            return "No compatible Bluetooth LE adapter. Check the adapter and its driver."
        if reason.startswith("DENIED_"):
            return "Bluetooth permission denied. Check Windows privacy settings and policy."
        return "Bluetooth unavailable. Check the adapter and try again."
    if isinstance(exc, PermissionError) or (
        isinstance(exc, BleakError) and "access denied" in str(exc).lower()
    ):
        return "Bluetooth permission denied. Check Windows access settings."
    if isinstance(exc, BleakDeviceNotFoundError):
        return "Device no longer available. Check power and range, then rescan."
    if isinstance(exc, BleakCharacteristicNotFoundError):
        return "Required GATT characteristic unavailable. Verify the model and rescan."
    if isinstance(exc, TimeoutError):
        return "Operation timed out. Check the gimbal, then rescan."
    if isinstance(exc, (BleakError, OSError)):
        return "Bluetooth operation failed. Check range and close other controller apps."
    return "Control stopped. Check the device and reconnect."


def _printable(text):
    # Advertisements are untrusted, even when printed to a local terminal.
    return "".join(c if c.isprintable() else "?" for c in text[:64])


@dataclass(frozen=True, repr=False)
class Candidate:
    device: bleak.BLEDevice
    address: str
    name: str
    service_hint: bool
    seen: float

    @property
    def model_hint(self):
        return bool(MODEL.fullmatch(self.name))

    @property
    def label(self):
        hints = []
        if self.model_hint:
            hints.append("model name")
        if self.service_hint:
            hints.append("BLE service")
        hint = " + ".join(hints) or "unverified"
        return f"{_printable(self.name) or 'Unnamed'}  |  {_printable(self.address)}  |  {hint}"

    def check_fresh(self):
        if self.address != self.device.address or not 0 <= monotonic() - self.seen < SELECTION_TTL:
            raise LinkError("Selection expired or changed. Please rescan.")


async def scan():
    """A fresh snapshot for each picker. Never create a client from an address string."""
    try:
        async with asyncio.timeout(SCAN_SECONDS + SCAN_GRACE):
            found = await bleak.BleakScanner.discover(timeout=SCAN_SECONDS, return_adv=True)
    except TimeoutError:
        raise LinkError("Bluetooth scan timed out. Check the adapter and rescan.") from None
    now = monotonic()
    candidates = [
        Candidate(
            device,
            device.address,
            adv.local_name or device.name or "",
            SERVICE in (uuid.lower() for uuid in adv.service_uuids),
            now,
        )
        for device, adv in found.values()
        if device.address
    ]
    return sorted(
        candidates, key=lambda c: (not c.model_hint, not c.service_hint, c.name, c.address)
    )


def _endpoint(service, uuid, capability):
    matches = [c for c in service.characteristics if c.uuid.lower() == uuid]
    if len(matches) != 1 or capability not in matches[0].properties:
        raise LinkError("Missing, ambiguous or incompatible control characteristic.")
    return matches[0]


async def validate(client, choice):
    """No proprietary writes until service, properties and connected model all match."""
    if not client.is_connected or client.address != choice.address:
        raise LinkError("Selected device disconnected or changed. Please rescan.")
    service = client.services.get_service(SERVICE)
    if service is None:
        raise LinkError("Unsupported device. Required BLE service is missing.")
    write = _endpoint(service, WRITE, "write-without-response")
    notify = _endpoint(service, NOTIFY, "notify")
    if write.max_write_without_response_size < 14:
        raise LinkError("Control characteristic cannot accept a full frame.")
    raw = await client.read_gatt_char(DEVICE_NAME, use_cached=False)
    name = raw.rstrip(b"\x00").decode("utf-8", errors="replace")
    if not MODEL.fullmatch(name):
        raise LinkError("Unsupported device. Could not confirm a CRANE 3S name.")
    if choice.name and name.casefold() != choice.name.casefold():
        raise LinkError("Device name changed since the scan. Please rescan.")
    return write, notify
