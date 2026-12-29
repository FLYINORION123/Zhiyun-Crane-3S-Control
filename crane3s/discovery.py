"""Local BLE discovery, selection and validation of a specific CRANE 3S."""

import asyncio
import re
import sys
from dataclasses import dataclass, replace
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
LIVE_SCAN_SECONDS = 2.0
QUICK_SCAN_SECONDS = 0.25
SCAN_GRACE = 3.0
SELECTION_TTL = 30.0
MODEL = re.compile(r"CRANE[ -]?3[ -]?S(?:[ _-][A-Z0-9]{1,16})?", re.ASCII | re.IGNORECASE)


class LinkError(ConnectionError):
    """Only fixed, user-facing messages belong here. Never include backend text."""


def check_cancelled():
    """A backend may return a result or an OS error after cancellation was requested."""
    if asyncio.current_task().cancelling():
        raise asyncio.CancelledError


def explain(exc):
    """Avoid disclosing device IDs, driver exception text, or local paths."""
    if isinstance(exc, LinkError):
        return str(exc)
    if isinstance(exc, BleakBluetoothNotAvailableError):
        reason = exc.reason.name
        if reason == "POWERED_OFF":
            return "Bluetooth is off. Switch it on in Windows Settings."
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
    windows_connected: bool = False

    @classmethod
    def from_advertisement(cls, device, adv):
        return cls(
            device,
            device.address,
            adv.local_name or device.name or "",
            SERVICE in (uuid.lower() for uuid in adv.service_uuids),
            monotonic(),
        )

    @property
    def model_hint(self):
        return bool(MODEL.fullmatch(self.name))

    @property
    def compatible(self):
        # A conflicting advertised name can never pass the connected-name check.
        return self.model_hint or (not self.name and self.service_hint)

    @property
    def key(self):
        return self.address.casefold(), self.name.casefold()

    @property
    def label(self):
        hints = []
        if self.model_hint:
            hints.append("model name")
        if self.service_hint:
            hints.append("BLE service")
        if self.windows_connected:
            hints.append("Windows connected")
        hint = " + ".join(hints) or "unverified"
        return f"{_printable(self.name) or 'Unnamed'}  |  {_printable(self.address)}  |  {hint}"

    def check_for_connection(self):
        if self.address != self.device.address or not 0 <= monotonic() - self.seen < SELECTION_TTL:
            raise LinkError("Selection expired or changed. Please rescan.")


async def _nearby(seconds):
    try:
        async with asyncio.timeout(seconds + SCAN_GRACE):
            found = await bleak.BleakScanner.discover(timeout=seconds, return_adv=True)
    except TimeoutError:
        raise LinkError("Bluetooth scan timed out. Check the adapter and rescan.") from None
    return [
        Candidate.from_advertisement(device, adv)
        for device, adv in found.values()
        if device.address
    ]


async def scan():
    """One snapshot for the interactive status probe."""
    candidates = [item for item in await _nearby(SCAN_SECONDS) if item.compatible]
    return sorted(
        candidates, key=lambda c: (not c.model_hint, not c.service_hint, c.name, c.address)
    )


async def _windows_connections():
    """Read current Windows BLE endpoints without opening a connection or using a saved list."""
    if sys.platform != "win32":
        return []
    from winrt.windows.devices.bluetooth import BluetoothConnectionStatus, BluetoothLEDevice
    from winrt.windows.devices.enumeration import DeviceInformation, DeviceInformationKind

    selector = BluetoothLEDevice.get_device_selector_from_connection_status(
        BluetoothConnectionStatus.CONNECTED
    )
    return await DeviceInformation.find_all_async(
        selector,
        ["System.Devices.Aep.DeviceAddress", "System.Devices.Aep.IsConnected"],
        DeviceInformationKind.ASSOCIATION_ENDPOINT,
    )


def _connected_candidate(info):
    from winrt.system import unbox_boolean, unbox_string

    # The Windows selector can also include cached entries. Require a positive
    # connection flag and a matching model before constructing a Bleak device.
    name = info.name
    if not name or not MODEL.fullmatch(name):
        return None
    props = info.properties
    connected = props["System.Devices.Aep.IsConnected"]
    if not isinstance(connected, bool):
        connected = unbox_boolean(connected)
    if not connected:
        return None
    raw = props["System.Devices.Aep.DeviceAddress"]
    if not isinstance(raw, str):
        raw = unbox_string(raw)
    digits = raw.replace(":", "").replace("-", "")
    if not re.fullmatch("[0-9a-fA-F]{12}", digits):
        return None
    address = ":".join(digits[i : i + 2] for i in range(0, 12, 2)).upper()
    # Bleak's Windows backend uses the address from the BLEDevice. Passing a
    # string instead would implicitly demand a new advertisement.
    device = bleak.BLEDevice(address, name, details=None)
    return Candidate(device, address, name, False, monotonic(), windows_connected=True)


async def pick(selection, publish):
    """Stream changes to one picker. Stop the scanner before returning a selection."""
    devices = {}
    issue = ""

    def refresh():
        publish([(item.key, item.label) for item in devices.values()], issue)

    def detected(device, adv):
        if not device.address or selection.done():
            return
        item = Candidate.from_advertisement(device, adv)
        if item.name:
            advertised.add(item.address.casefold())
        record(item)

    def record(item):
        address = item.address.casefold()
        old = devices.get(address)
        # The name may arrive in a later scan response. Don't replace a named row
        # with an incomplete advertisement each time the scanner starts.
        if old and old.name and not item.name:
            return
        if item.compatible:
            devices[address] = item
            if not old or item.label != old.label:
                refresh()
        elif old and item.name:
            del devices[address]
            refresh()

    async def include_connected():
        # A powered-on gimbal may still be connected to Windows and silent on air.
        # Keep live advertisements authoritative when both sources see an address.
        try:
            async with asyncio.timeout(1):
                endpoints = await _windows_connections()
            for info in endpoints:
                if selection.done():
                    return
                try:
                    item = _connected_candidate(info)
                except (KeyError, TypeError, ValueError, OSError):
                    continue
                if item and item.address.casefold() not in advertised:
                    record(item)
        except (ImportError, OSError, RuntimeError):
            # Windows enumeration is optional. Keep ordinary BLE discovery running.
            return

    advertised = set()
    while not selection.done():
        advertised.clear()
        try:
            async with asyncio.timeout(LIVE_SCAN_SECONDS + SCAN_GRACE):
                async with bleak.BleakScanner(detection_callback=detected):
                    if issue:
                        issue = ""
                        refresh()
                    async with asyncio.TaskGroup() as tasks:
                        lookup = tasks.create_task(include_connected())
                        await asyncio.wait([selection], timeout=LIVE_SCAN_SECONDS)
                        lookup.cancel()
        except (BleakError, OSError) as exc:
            check_cancelled()
            if selection.done():
                raise
            # Keep the picker open when the adapter is temporarily unavailable.
            devices.clear()
            issue = (
                "Bluetooth scan timed out. Check the adapter."
                if isinstance(exc, TimeoutError)
                else explain(exc)
            )
            refresh()
            await asyncio.sleep(LIVE_SCAN_SECONDS)
            continue
        # Tolerate a missed scan without keeping a vanished device selectable indefinitely.
        cutoff = monotonic() - 2 * LIVE_SCAN_SECONDS
        stale = [key for key, item in devices.items() if item.seen < cutoff]
        if stale:
            for key in stale:
                del devices[key]
            refresh()

    key = selection.result()
    choice = devices.get(key[0])
    if choice is None or choice.key != key:
        raise LinkError("Selection changed. Please rescan.")
    other_names = {item.name.casefold() for item in devices.values() if item is not choice}
    return choice, other_names


@dataclass(repr=False)
class ReconnectTarget:
    """The last fully verified BLE device, scoped to one manual session."""

    address: str
    name: str
    unique_name: bool
    device: bleak.BLEDevice

    def check_for_connection(self):
        # This is the previous connected device, never an expired picker selection.
        if self.device.address != self.address:
            raise LinkError("The previous Bluetooth address changed. Please rescan.")

    async def find(self, *, quick=False):
        # Leave time for a full handshake on brief dropouts. A short scan can
        # confirm the old address, but never establish that a name is unique.
        nearby = await _nearby(QUICK_SCAN_SECONDS if quick else LIVE_SCAN_SECONDS)
        by_address = next(
            (item for item in nearby if item.address.casefold() == self.address.casefold()), None
        )
        by_name = [item for item in nearby if item.name.casefold() == self.name.casefold()]
        if by_address:
            if any(item is not by_address for item in by_name):
                self.unique_name = False
            if by_address.name and by_address.name.casefold() != self.name.casefold():
                return None
            # Even an unnamed advertisement must re-confirm the previous GATT name.
            return replace(by_address, name=self.name)
        if len(by_name) > 1:
            self.unique_name = False
        if quick and by_name:
            return None
        if self.unique_name and len(by_name) == 1:
            return by_name[0]
        # On Windows an existing connection may still be reachable without a
        # fresh advertisement. Bleak would start another scan for a bare string.
        return self if self.device.address == self.address else None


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
    return write, notify, name
