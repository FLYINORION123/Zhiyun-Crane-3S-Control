"""One BLE connection, one outstanding query and no automatic movement."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from itertools import cycle
from time import monotonic

import bleak
from bleak.exc import BleakError

from .discovery import Candidate, LinkError, ReconnectTarget, check_cancelled, validate
from .motion import INPUT_TIMEOUT, PERIOD, Hold, InputExpired
from .protocol import (
    Decoder,
    Encoder,
    Register,
    angle_change,
    angle_counts,
    commanded,
    nudge_vector,
    number,
    wrap_counts,
)

CONNECT_TIMEOUT = 12
DIRECT_TIMEOUT = 4
READ_TIMEOUT = 0.8
WRITE_TIMEOUT = 0.12
HEARTBEAT_TIMEOUT = 2.0
AXES = (Register.PAN, Register.TILT, Register.ROLL)
POLL_MIN_SLACK = 0.005
POLL_REPLY_TIMEOUT = 4 * PERIOD


class LinkLost(LinkError):
    """An established connection stopped carrying status or control traffic."""


class MotionWriteTimeout(TimeoutError):
    """Identify the stalled operation without exposing Bluetooth backend details."""

    def __init__(self, operation):
        self.operation = operation
        super().__init__(f"{operation} stalled")


@dataclass(frozen=True)
class _Query:
    header: bytes
    reply: asyncio.Future
    expires: float | None

    @property
    def active(self):
        return not self.reply.done() and (self.expires is None or monotonic() < self.expires)


@dataclass(frozen=True)
class Status:
    pan: float
    tilt: float
    roll: float
    mode: int
    total_counts: tuple[int, int, int] | None = None

    @property
    def mode_name(self):
        return {0: "PF", 1: "L"}.get(self.mode, "Other")

    def angles(self, zero=None):
        """Return pan, tilt and roll in degrees, optionally relative to another reading."""
        if zero is None:
            return self.pan, self.tilt, self.roll
        return (
            angle_change(self.pan, zero.pan),
            angle_change(self.tilt, zero.tilt),
            angle_change(self.roll, zero.roll),
        )

    def totals(self, zero=None):
        """Net degrees including observed revolutions, using the same zero as angles."""
        if self.total_counts is None or (zero is not None and zero.total_counts is None):
            return self.angles(zero)
        origin = zero.total_counts if zero is not None else (0, 0, 0)
        return tuple((a - b) / 100 for a, b in zip(self.total_counts, origin, strict=True))

    def change(self, previous):
        return self.totals(previous)[:2]


class AngleTracker:
    """Unwrap each axis on the BLE thread, including samples the UI never renders."""

    def __init__(self):
        self._positions = {}
        self._counts = {}

    def copy(self):
        """Continue from the last samples without counting partial, failed handshakes."""
        result = AngleTracker()
        result._positions = self._positions.copy()
        result._counts = self._counts.copy()
        return result

    @property
    def ready(self):
        return len(self._positions) == len(AXES)

    def record(self, axis, raw):
        value = angle_counts(raw)
        if axis in self._positions:
            self._counts[axis] += wrap_counts(value - self._positions[axis])
        else:
            # At connection only the current signed angle is known.
            self._counts[axis] = value
        self._positions[axis] = value

    def snapshot(self, mode):
        return Status(
            *(self._positions[axis] / 100 for axis in AXES),
            mode,
            tuple(self._counts[axis] for axis in AXES),
        )


async def _finish(cleanup):
    """Keep cleanup inside the connection and lock, even across repeated cancellation."""
    task = asyncio.create_task(cleanup)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    task.result()
    if cancelled:
        raise asyncio.CancelledError


async def _disconnect(client):
    # Bleak removes notification subscriptions as part of disconnect.
    try:
        async with asyncio.timeout(3):
            await client.disconnect()
    except Exception as exc:
        # A remote disconnect can invalidate GATT handles before Bleak releases them.
        if isinstance(exc, (BleakError, OSError)) and not client.is_connected:
            return
        raise LinkError("Disconnect failed. Check the device before reconnecting.") from None


@asynccontextmanager
async def connect(choice: Candidate | ReconnectTarget, *, disarm=None):
    check_cancelled()
    choice.check_for_connection()
    # Leave time to discover a changed address if the previous one is unreachable.
    seconds = DIRECT_TIMEOUT if isinstance(choice, ReconnectTarget) else CONNECT_TIMEOUT
    client = bleak.BleakClient(choice.device, timeout=seconds, winrt={"use_cached_services": False})
    try:
        try:
            async with asyncio.timeout(seconds):
                await client.connect()
                check_cancelled()
                write, notify, name = await validate(client, choice)
                crane = Crane(client, write, disarm, name)
                await client.start_notify(notify, crane.notification)
                check_cancelled()
                await crane.confirm_link()
        except TimeoutError:
            raise LinkError("Connection or heartbeat timed out. Check power and rescan.") from None
        yield crane
    finally:
        await _finish(_disconnect(client))


def _never():
    return False


class Crane:
    def __init__(self, client, write, disarm, name):
        self.client, self.write = client, write
        self.name = name
        self.disarm = disarm
        self.encoder, self.decoder = Encoder(), Decoder()
        self.angles = AngleTracker()
        self._poll_axes = cycle(AXES)
        self.pending = None
        self.busy = asyncio.Lock()
        self.ready = asyncio.Event()
        self.heartbeat = 0.0
        self.mode = None
        self.losses = 0

    def notification(self, _sender, data):
        for body in self.decoder.feed(data):
            if len(body) == 12 and body[:4] == b"\x18\x15\x08\x00":
                self.heartbeat, self.mode = monotonic(), body[4]
                self.ready.set()
                if self.mode != 1:
                    self.losses += 1
                    if self.disarm:
                        self.disarm()
            elif len(body) == 8 and self.pending:
                query = self.pending
                if body[:6] == query.header and query.active:
                    register = Register(body[4])
                    raw = int.from_bytes(body[6:], "little")
                    if register in AXES:
                        self.angles.record(register, raw)
                    query.reply.set_result(raw)

    def check_link(self):
        if not self.client.is_connected:
            raise LinkLost("Gimbal disconnected. Check it before reconnecting.")
        if monotonic() - self.heartbeat > HEARTBEAT_TIMEOUT:
            raise LinkLost("Lost the gimbal heartbeat. Check the device and reconnect.")

    async def confirm_link(self):
        firmware = await self._read(Register.FIRMWARE)
        self.firmware = f"{firmware // 100}.{firmware % 100:02d}"
        async with asyncio.timeout(HEARTBEAT_TIMEOUT):
            await self.ready.wait()
        self.check_link()

    async def recheck(self, target):
        """Verify a possibly live link after an in-motion write stalled."""
        self.write, _, _ = await validate(self.client, target)
        check_cancelled()
        self.ready.clear()
        await self.confirm_link()
        return await self.status()

    async def _write(self, frame):
        await self.client.write_gatt_char(self.write, frame, response=False)

    def _begin_read(self, register, *, expires=None):
        check_cancelled()
        if not self.client.is_connected:
            raise LinkLost("Gimbal disconnected. Please rescan.")
        frame = self.encoder.read(register)
        reply = asyncio.get_running_loop().create_future()
        header = bytes((0x18, 0x12, frame[6], 0x10, register, 0))
        self.pending = _Query(header, reply, expires)
        return frame, reply

    async def _read(self, register):
        frame, reply = self._begin_read(register)
        try:
            async with asyncio.timeout(READ_TIMEOUT):
                await self._write(frame)
                return await reply
        except TimeoutError:
            raise LinkLost(f"Missing {register.name.lower()} reply. Check the gimbal.") from None
        finally:
            self.pending = None

    async def _poll_angle(self, wake):
        """Use slack after a complete joystick tick. Never wait for the angle reply."""
        now = monotonic()
        if wake - now < POLL_MIN_SLACK:
            return
        if self.pending is not None:
            if self.pending.active:
                return
            self.pending.reply.cancel()
        self.check_link()
        frame, _ = self._begin_read(next(self._poll_axes), expires=now + POLL_REPLY_TIMEOUT)
        # Use the remaining budget, not a second full period, before attempting neutral.
        try:
            async with asyncio.timeout(wake - monotonic()):
                await self._write(frame)
        except TimeoutError:
            raise MotionWriteTimeout("Angle query") from None

    @asynccontextmanager
    async def _exclusive(self):
        if self.busy.locked():
            raise RuntimeError("Controller is busy")
        async with self.busy:
            yield

    async def status(self, interrupted=_never):
        async with self._exclusive():
            self.check_link()
            for register in AXES:
                await self._read(register)
                if interrupted():
                    return None
            mode = await self._read(Register.MODE)
            if interrupted():
                return None
            self.check_link()
            return self.angles.snapshot(mode)

    async def jog(self, direction, percent, milliseconds, *, requested=None, stopped=_never):
        vector = nudge_vector(direction, percent)
        if type(milliseconds) is not int or not 40 <= milliseconds <= 500:
            raise ValueError("Nudge duration must be 40–500 whole milliseconds")
        now = monotonic()
        requested = now if requested is None else number(requested, 0, now)
        return await self._drive(stopped, requested, vector, milliseconds / 1000)

    async def stream(self, hold: Hold, *, stopped=_never, report=None):
        try:
            return await self._drive(stopped, hold.requested, hold=hold, report=report)
        finally:
            hold.cancel()

    async def _drive(
        self, stopped, requested, vector=None, duration=None, *, hold=None, report=None
    ):
        def released():
            return stopped() or (hold is not None and hold.sample() is None)

        async with self._exclusive():
            if released():
                return False
            self.check_link()
            if monotonic() - requested >= INPUT_TIMEOUT:
                raise InputExpired("Motion request expired")
            losses = self.losses
            mode = await self._read(Register.MODE)
            if released():
                return False
            if mode != 1 or self.mode != 1 or self.losses != losses:
                raise ValueError("Select L mode on the gimbal before moving")
            if monotonic() - requested >= INPUT_TIMEOUT:
                raise InputExpired("Motion request expired")

            started = monotonic()
            deadline = started + duration if duration is not None else None
            attempted = False
            tick = 0
            if hold is not None:
                vector = (0, 0)
            try:
                while True:
                    start = monotonic()
                    if released():
                        return False
                    if deadline is not None and start >= deadline:
                        return True
                    if hold is not None:
                        position = hold.sample()
                        if position is None:
                            return False
                        vector = hold.settings.step(vector, position, PERIOD)
                    pending = self.encoder.frames(*vector)
                    frames = []
                    for _ in range(3):
                        self.check_link()
                        if self.losses != losses or self.mode != 1:
                            raise LinkError("Gimbal left L mode. Check it before reconnecting.")
                        if released():
                            return False
                        if deadline is not None and monotonic() >= deadline:
                            return True
                        # Allocate a sequence number only when attempting this axis.
                        frame = next(pending)
                        frames.append(frame)
                        attempted = True
                        try:
                            async with asyncio.timeout(WRITE_TIMEOUT):
                                await self._write(frame)
                        except TimeoutError:
                            if released():
                                return False
                            raise MotionWriteTimeout("Joystick write") from None
                    if hold is not None and report:
                        report(tick, position, commanded(frames[2]), commanded(frames[0]))
                    tick += 1
                    if released():
                        return False
                    # Count transmission time in each period. Never catch up with a burst.
                    wake = start + PERIOD
                    if deadline is not None:
                        wake = min(wake, deadline)
                    # Only sample after a baseline status. Rotate axes every other tick.
                    due = tick % 2 == 0 and (deadline is None or wake < deadline)
                    if due and self.angles.ready:
                        await self._poll_angle(wake)
                        if released():
                            return False
                    await asyncio.sleep(max(0, wake - monotonic()))
            finally:
                if self.pending is not None:
                    self.pending.reply.cancel()
                    self.pending = None
                if attempted:
                    await _finish(self._neutral())

    async def _neutral(self):
        failed = False
        for _ in range(2):
            for frame in self.encoder.joystick():
                if not self.client.is_connected:
                    raise LinkLost("Gimbal disconnected. Neutral could not be delivered.")
                try:
                    async with asyncio.timeout(WRITE_TIMEOUT):
                        await self._write(frame)
                except Exception:
                    # Still try every other axis. Never retry deflected frames.
                    failed = True
        if failed:
            raise LinkLost("Neutral command failed. Check the gimbal immediately.")
