"""Optional local traces written only after release, without BLE identifiers or raw packets."""

import csv
import os
from pathlib import Path
from uuid import uuid4

from . import __version__
from .motion import Hold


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
