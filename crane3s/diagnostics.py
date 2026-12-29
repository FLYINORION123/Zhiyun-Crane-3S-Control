"""In-memory session timing and optional local motion traces without device identifiers."""

import csv
import os
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from . import __version__, motion
from .motion import Hold


@dataclass(frozen=True)
class BluetoothSession:
    """The worker publishes one immutable snapshot per change in link availability."""

    started: float
    disconnects: int = 0
    downtime: float = 0.0
    lost_at: float | None = None

    def lost(self, now):
        return replace(self, disconnects=self.disconnects + 1, lost_at=now)

    def restored(self, now):
        return replace(self, downtime=self.downtime + (now - self.lost_at), lost_at=None)

    def metrics(self, now):
        """Count the current outage once, including every retry until full validation."""
        offline = self.downtime
        if self.lost_at is not None:
            offline += now - self.lost_at
        elapsed = now - self.started
        average_ms = 1000 * offline / self.disconnects if self.disconnects else 0
        uptime = 100 * (elapsed - offline) / elapsed if elapsed > 0 else 100
        return average_ms, uptime


@dataclass
class InputExpiries:
    """Panel-only statistics for retired inputs. Never used to control motion."""

    events: int = 0
    downtime: float = 0.0

    def record(self, requested, last_sample, cleared):
        # Before the first joystick report, a request can expire in preflight
        # even if the panel has been sending fresh samples.
        deadline = requested + motion.INPUT_TIMEOUT
        if last_sample is not None:
            deadline = min(last_sample + motion.INPUT_TIMEOUT, requested + motion.MAX_HOLD)
        self.events += 1
        self.downtime += max(0, cleared - deadline)

    @property
    def average_ms(self):
        return 1000 * self.downtime / self.events if self.events else 0


def log_directory():
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    if not base.is_absolute():
        base = Path.home() / "AppData" / "Local"
    return base / "Crane3SControl" / "logs"


def save(directory, firmware, request, before, after, trace, interrupted):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"motion-{uuid4().hex}.csv"
    pan, tilt = after.change(before)
    common = {
        "firmware": firmware,
        "pan_before_deg": before.pan,
        "tilt_before_deg": before.tilt,
        "pan_after_deg": after.pan,
        "tilt_after_deg": after.tilt,
        "pan_change_deg": pan,
        "tilt_change_deg": tilt,
        "interrupted": interrupted,
    }
    if isinstance(request, Hold):
        fields = ("tick", "input_x", "input_y", "pan_percent", "tilt_percent")
        rows = trace
    else:
        fields = ("direction", "requested_ms", "joystick_percent")
        rows = [(request.direction, request.milliseconds, request.percent)]
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        # Keep the existing columns in place and distinguish logs using the old angle scale.
        writer.writerow((*common, *fields, "app_version"))
        for row in rows:
            writer.writerow((*common.values(), *row, __version__))
    return path
