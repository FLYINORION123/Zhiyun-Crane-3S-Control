"""The Qt thread owns widgets. This worker owns one asyncio loop and BLE session."""

import asyncio
from queue import Queue
from threading import Event

from PySide6.QtCore import QThread, Signal

from .discovery import LinkError, explain, scan
from .link import connect
from .motion import Hold


class Worker(QThread):
    choices = Signal(object)
    connecting = Signal()
    telemetry = Signal(object, str, bool)
    unsafe = Signal()
    command = Signal(object, float, float, object)
    completed = Signal(object, object, object, object, bool)

    def __init__(self):
        super().__init__()
        self.selection = None
        self.requests = Queue(maxsize=1)
        self.armed = Event()
        self.status_pending = Event()
        self.stopping = Event()
        self.task = None
        self.error = ""

    def shutdown(self):
        self.armed.clear()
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
            self.armed.clear()

    def _lost_mode(self):
        if self.armed.is_set():
            self.armed.clear()
            self.unsafe.emit()

    def choose(self, index):
        future = self.selection
        if future is not None and not self.stopping.is_set():
            future.get_loop().call_soon_threadsafe(self._resolve_choice, future, index)

    @staticmethod
    def _resolve_choice(future, index):
        if not future.done():
            future.set_result(index)

    async def _select(self):
        while True:
            devices = await scan()
            self.selection = asyncio.get_running_loop().create_future()
            self.choices.emit([item.label for item in devices])
            index = await self.selection
            self.selection = None
            if index == -1:
                continue
            if not 0 <= index < len(devices):
                raise LinkError("Selection changed. Please rescan.")
            return devices[index]

    async def _session(self):
        self.task = asyncio.current_task()
        if self.stopping.is_set():
            return
        device = await self._select()
        self.connecting.emit()
        async with connect(device, disarm=self._lost_mode) as crane:
            loop = asyncio.get_running_loop()
            status = await crane.status()
            while not self.stopping.is_set():
                ready = status.mode == crane.mode == 1
                if not ready:
                    self._lost_mode()
                # A stalled UI must not accumulate an unbounded queue of old readings.
                if not self.status_pending.is_set():
                    self.status_pending.set()
                    self.telemetry.emit(status, crane.firmware, ready)
                refresh = loop.time() + 0.20
                while self.requests.empty() and loop.time() < refresh:
                    crane.check_link()
                    await asyncio.sleep(0.01)
                if self.requests.empty():
                    updated = await crane.status(interrupted=lambda: not self.requests.empty())
                    if updated:
                        status = updated
                if not self.requests.empty():
                    request, record = self.requests.get_nowait()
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
            return not self.armed.is_set() or request.cancelled.is_set()

        interrupted = True
        if not stopped():
            if isinstance(request, Hold):
                await crane.stream(request, stopped=stopped, report=report)
                interrupted = not self.armed.is_set()
            else:
                interrupted = not await crane.jog(
                    request.direction,
                    request.percent,
                    request.milliseconds,
                    requested=request.requested,
                    stopped=stopped,
                )
        if crane.losses != losses:
            raise LinkError("Gimbal left L mode. Check it before reconnecting.")
        after = await crane.status()
        self.completed.emit(request, before, after, trace, interrupted)
        return after
