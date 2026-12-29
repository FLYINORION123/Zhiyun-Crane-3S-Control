"""The Qt thread owns widgets. This worker owns one asyncio loop and BLE session."""

import asyncio
from contextlib import AsyncExitStack
from queue import Empty, Queue
from threading import Event

from bleak.exc import BleakError
from PySide6.QtCore import QThread, Signal

from .diagnostics import BluetoothSession
from .discovery import LinkError, ReconnectTarget, check_cancelled, explain, pick
from .link import LinkLost, MotionWriteTimeout, connect
from .motion import Hold, InputExpired

RECONNECT_SECONDS = 30.0
RECHECK_SECONDS = 2.5
ARM_GRACE_SECONDS = 2.0
RETRY_PAUSE = 0.5


class MotionChannel:
    """Only the panel can arm a validated connection. Inputs never cross a dropout."""

    def __init__(self, unsafe, *, retain_arm=False):
        self.unsafe = unsafe
        self.requests = Queue(maxsize=1)
        self.armed = Event()
        self.retain_arm = retain_arm
        self.status_pending = Event()

    def clear_arm(self):
        self.retain_arm = False
        self.armed.clear()

    def disarm(self):
        if self.armed.is_set() or self.retain_arm:
            self.clear_arm()
            self.unsafe.emit()

    def discard(self):
        self.clear_arm()
        try:
            request, _ = self.requests.get_nowait()
        except Empty:
            return
        request.cancel()


class Worker(QThread):
    choices = Signal(object, str)
    connecting = Signal()
    reconnecting = Signal(float, str)
    telemetry = Signal(object, object, str, bool)
    unsafe = Signal()
    command = Signal(object, float, float, object)
    completed = Signal(object, object, object, object, bool)

    def __init__(self):
        super().__init__()
        self.selection = None
        self.session = None
        self.motion = MotionChannel(self.unsafe)
        self.stopping = Event()
        self.task = None
        self.error = ""
        self.timed_out = False

    def shutdown(self):
        self.motion.clear_arm()
        self.stopping.set()
        task = self.task
        if task and not task.done():
            try:
                task.get_loop().call_soon_threadsafe(task.cancel)
            except RuntimeError:
                # The worker loop finished between the check and dispatch.
                return

    def run(self):
        try:
            asyncio.run(self._session())
        except asyncio.CancelledError:
            self.error = "" if self.stopping.is_set() else "Bluetooth operation cancelled."
        except Exception as exc:
            self.error = explain(exc)
        finally:
            self.motion.discard()

    def choose(self, key):
        future = self.selection
        if future is not None and not self.stopping.is_set():
            future.get_loop().call_soon_threadsafe(self._resolve_choice, future, key)

    @staticmethod
    def _resolve_choice(future, key):
        if not future.done():
            future.set_result(key)

    async def _session(self):
        self.task = asyncio.current_task()
        if self.stopping.is_set():
            return
        loop = asyncio.get_running_loop()
        self.selection = loop.create_future()
        try:
            device, other_names = await pick(self.selection, self.choices.emit)
        finally:
            self.selection = None
        if self.stopping.is_set():
            return
        self.connecting.emit()
        async with connect(device, disarm=self.motion.disarm) as crane:
            status = await crane.status()
            target = ReconnectTarget(
                device.address, crane.name, crane.name.casefold() not in other_names, device.device
            )
            deadline = await self._operate(crane, status, target)

        while deadline is not None and not self.stopping.is_set():
            # One deadline covers cleanup of the lost link, scans, connection attempts
            # and the first complete status. Normal operation has no such deadline.
            async with AsyncExitStack() as stack:
                try:
                    if loop.time() >= deadline:
                        raise TimeoutError
                    async with asyncio.timeout_at(deadline):
                        crane, status = await self._recover(stack, target, crane.angles)
                    if loop.time() >= deadline:
                        raise TimeoutError
                except TimeoutError:
                    self.timed_out = True
                    self.error = (
                        f"Reconnect timed out after {RECONNECT_SECONDS:g} seconds. "
                        "Scan for devices to try again."
                    )
                    return
                deadline = await self._operate(crane, status, target)

    async def _recover(self, stack, target, previous):
        first = True
        while True:
            try:
                device = await target.find(quick=first)
                if self.stopping.is_set():
                    raise asyncio.CancelledError
                if device is not None:
                    crane = await stack.enter_async_context(
                        connect(device, disarm=self.motion.disarm)
                    )
                    crane.angles = previous.copy()
                    status = await crane.status()
                    target.address, target.device = device.address, device.device
                    return crane, status
            except (BleakError, OSError):
                # Failed validation or incomplete status must release this client first.
                await stack.aclose()
            check_cancelled()
            first = False
            await asyncio.sleep(RETRY_PAUSE)

    def _verified(self, now):
        if self.session is None:
            self.session = BluetoothSession(now)
        else:
            # The actual completion time decides even if the event loop was busy.
            if now - self.session.lost_at >= ARM_GRACE_SECONDS:
                self.motion.disarm()
            self.session = self.session.restored(now)

    async def _operate(self, crane, status, target):
        loop = asyncio.get_running_loop()
        while not self.stopping.is_set():
            self._verified(loop.time())
            try:
                await self._control(crane, status)
                return
            except (BleakError, OSError) as exc:
                if self.stopping.is_set():
                    return
                if isinstance(exc, LinkError) and not isinstance(exc, LinkLost):
                    raise
                stalled = isinstance(exc, TimeoutError)
                operation = (
                    exc.operation if isinstance(exc, MotionWriteTimeout) else "Bluetooth write"
                )

            lost_at = loop.time()
            deadline = lost_at + RECONNECT_SECONDS
            self.session = self.session.lost(lost_at)
            retain_arm = self.motion.armed.is_set() or self.motion.retain_arm
            self.motion.discard()
            self.motion = MotionChannel(self.unsafe, retain_arm=retain_arm)
            reason = f"{operation} timed out." if stalled else "Connection lost."
            self.reconnecting.emit(deadline, reason)
            if not stalled:
                return deadline

            # A short write budget can expire even while the rig is responding.
            # Verify the existing link before releasing it and scanning again.
            previous = crane.angles.copy()
            crane.disarm = self.motion.disarm
            try:
                async with asyncio.timeout_at(min(deadline, loop.time() + RECHECK_SECONDS)):
                    status = await crane.recheck(target)
                if loop.time() >= deadline:
                    return deadline
            except (BleakError, OSError):
                crane.angles = previous
                check_cancelled()
                return deadline

    async def _control(self, crane, status):
        loop = asyncio.get_running_loop()
        motion = self.motion
        while not self.stopping.is_set():
            ready = status.mode == crane.mode == 1
            if not ready:
                motion.disarm()
            # A stalled UI must not accumulate an unbounded queue of old readings.
            if not motion.status_pending.is_set():
                motion.status_pending.set()
                self.telemetry.emit(motion, status, crane.firmware, ready)
            refresh = loop.time() + 0.20
            while motion.requests.empty() and loop.time() < refresh:
                crane.check_link()
                await asyncio.sleep(0.01)
            if motion.requests.empty():
                updated = await crane.status(interrupted=lambda: not motion.requests.empty())
                if updated:
                    status = updated
            if not motion.requests.empty():
                request, record = motion.requests.get_nowait()
                status = await self._perform(crane, request, record)

    async def _perform(self, crane, request, record):
        # An interrupted idle read may have refreshed only some of the axes.
        before = crane.angles.snapshot(crane.mode)
        trace = []
        losses = crane.losses

        def report(tick, position, pan, tilt):
            self.command.emit(request, pan, tilt, crane.angles.snapshot(crane.mode))
            if record:
                trace.append((tick, *position, pan, tilt))

        def stopped():
            return not self.motion.armed.is_set() or request.cancelled.is_set()

        interrupted = True
        try:
            if not stopped():
                if isinstance(request, Hold):
                    await crane.stream(request, stopped=stopped, report=report)
                    interrupted = request.expired or not self.motion.armed.is_set()
                else:
                    interrupted = not await crane.jog(
                        request.direction,
                        request.percent,
                        request.milliseconds,
                        requested=request.requested,
                        stopped=stopped,
                    )
        except InputExpired:
            # Retire this input. The panel cannot submit another one until the
            # post-motion status confirms the link and mode below.
            request.expired = True
            request.cancel()
        if crane.losses != losses:
            raise LinkError("Gimbal left L mode. Check it before reconnecting.")
        after = await crane.status()
        if after.mode != 1 or crane.mode != 1:
            self.motion.disarm()
        self.completed.emit(request, before, after, trace, interrupted)
        return after
