"""CRANE 3S framing derived from boopdotpng/crane3s-reversed (see NOTICE.md)."""

from binascii import crc_hqx
from enum import IntEnum
from math import isfinite

SERVICE = "0000fee9-0000-1000-8000-00805f9b34fb"
WRITE = "d44bc439-abfd-45a2-b575-925416129600"
NOTIFY = "d44bc439-abfd-45a2-b575-925416129601"
DEVICE_NAME = "00002a00-0000-1000-8000-00805f9b34fb"
CENTER = 0x0800
DIRECTIONS = {"left": (-1, 0), "right": (1, 0), "up": (0, 1), "down": (0, -1)}


class Register(IntEnum):
    FIRMWARE = 0x04
    TILT = 0x22
    ROLL = 0x23
    PAN = 0x24
    MODE = 0x27


def number(value, low, high):
    # Check the range first so an oversized Python int can't overflow isfinite.
    if type(value) not in (int, float) or not low <= value <= high or not isfinite(value):
        raise ValueError(f"Expected a finite number in [{low}, {high}]")
    return value


def nudge_vector(direction, percent):
    if not isinstance(direction, str) or direction not in DIRECTIONS:
        raise ValueError("Choose left, right, up or down")
    number(percent, 1, 25)
    x, y = DIRECTIONS[direction]
    return x * percent, y * percent


def wrap_counts(counts):
    """Wrap a reading or difference of up to one turn, keeping the sign at ±180°."""
    if counts > 18_000:
        counts -= 36_000
    elif counts < -18_000:
        counts += 36_000
    return counts


def angle_counts(raw):
    """Interpret the pan, tilt and roll registers as signed hundredths of a degree."""
    return wrap_counts(raw if raw < 0x8000 else raw - 0x10000)


def angle(raw):
    return angle_counts(raw) / 100


def angle_change(current, previous):
    """Shortest signed change, rounded to register precision before wrapping."""
    return wrap_counts(round((current - previous) * 100)) / 100


def commanded(frame):
    """Recover the actual quantized joystick percentage, not a measured speed."""
    return (int.from_bytes(frame[10:12], "little") - CENTER) * 100 / 2047


class Encoder:
    def __init__(self):
        self.sequence = 0

    def _packet(self, key, operation, value):
        self.sequence = (self.sequence + 1) & 0xFF
        body = bytes((0x18, 0x12, self.sequence, 1, key, operation)) + value.to_bytes(2, "little")
        return b"$<\x08\x00" + body + crc_hqx(body, 0).to_bytes(2, "little")

    def read(self, register: Register):
        if not isinstance(register, Register):
            raise ValueError("Unknown status register")
        return self._packet(register, 0, 0)

    def frames(self, pan, tilt):
        number(pan, -100, 100)
        number(tilt, -100, 100)
        # Upstream transmits tilt, neutral roll, pan on every tick. Truncate toward zero.
        for axis, value in enumerate((tilt, 0, pan), start=1):
            yield self._packet(axis, 0x10, CENTER + int((value / 100) * 2047))

    def vector(self, pan, tilt):
        return tuple(self.frames(pan, tilt))

    def joystick(self, direction=None, percent=0):
        if direction is None:
            number(percent, 0, 0)
            return self.vector(0, 0)
        return self.vector(*nudge_vector(direction, percent))


class Decoder:
    """Reassemble replies and heartbeats. Retain at most one incomplete frame."""

    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data):
        if len(data) > 512:  # Maximum GATT attribute value length.
            self.buffer.clear()
            return
        buf = self.buffer
        buf.extend(data)
        while buf:
            start = buf.find(b"$>")
            if start < 0:
                buf[:] = b"$" if buf.endswith(b"$") else b""
                return
            del buf[:start]
            if len(buf) < 4:
                return
            length = int.from_bytes(buf[2:4], "little")
            if length not in (8, 12):
                del buf[:2]
                continue
            end = 4 + length
            if len(buf) < end + 2:
                return
            body = bytes(buf[4:end])
            if crc_hqx(body, 0) != int.from_bytes(buf[end : end + 2], "little"):
                del buf[:2]
                continue
            del buf[: end + 2]
            yield body
