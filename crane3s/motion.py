"""Bounded joystick response and expiring, latest-only input shared with the BLE thread."""

from dataclasses import dataclass, field
from math import hypot
from threading import Event, Lock
from time import monotonic

from .protocol import number

PERIOD = 1 / 25
INPUT_TIMEOUT = 0.20
MAX_HOLD = 30.0


class InputExpired(TimeoutError):
    """Local motion input is too old to use, independent of BLE health."""


@dataclass(frozen=True)
class AxisSettings:
    maximum: float = 15
    sensitivity: float = 1
    acceleration: float = 125
    deceleration: float = 175

    def __post_init__(self):
        number(self.maximum, 1, 100)
        number(self.sensitivity, 0.25, 2)
        number(self.acceleration, 10, 500)
        number(self.deceleration, 10, 500)

    def target(self, fraction):
        return self.maximum * max(-1, min(1, self.sensitivity * fraction))

    def step(self, current, target, seconds):
        if current * target < 0:
            target = 0  # Always pass through neutral before reversing an axis.
        limit = seconds * (self.acceleration if abs(target) > abs(current) else self.deceleration)
        return current + max(-limit, min(limit, target - current))


@dataclass(frozen=True)
class Settings:
    pan: AxisSettings = AxisSettings()
    tilt: AxisSettings = AxisSettings()
    exponent: float = 2
    dead_zone: float = 0.06

    def __post_init__(self):
        if not isinstance(self.pan, AxisSettings) or not isinstance(self.tilt, AxisSettings):
            raise ValueError("Invalid axis settings")
        number(self.exponent, 1, 6)
        number(self.dead_zone, 0, 0.4)

    def targets(self, x, y):
        radius = hypot(number(x, -1, 1), number(y, -1, 1))
        if radius <= self.dead_zone:
            return 0, 0
        scale = ((min(1, radius) - self.dead_zone) / (1 - self.dead_zone)) ** self.exponent
        return self.pan.target(scale * x / radius), self.tilt.target(scale * y / radius)

    def step(self, current, position, seconds):
        number(seconds, 0, PERIOD)
        x, y = self.targets(*position)
        return self.pan.step(current[0], x, seconds), self.tilt.step(current[1], y, seconds)


@dataclass
class Nudge:
    direction: str
    percent: int
    milliseconds: int
    requested: float = field(default_factory=monotonic)
    cancelled: Event = field(default_factory=Event)
    expired: bool = field(default=False, init=False)

    def cancel(self):
        self.cancelled.set()


class Hold:
    """A gesture cannot be revived by a late GUI event, even after a brief freeze."""

    def __init__(self, settings: Settings):
        if not isinstance(settings, Settings):
            raise ValueError("Invalid joystick settings")
        self.settings = settings
        self.cancelled = Event()
        self.expired = False
        self.requested = self._updated = monotonic()
        self._position = None
        self._lock = Lock()

    def _expired(self, now):
        self.expired = now - self._updated >= INPUT_TIMEOUT or now - self.requested >= MAX_HOLD
        return self.expired

    def update(self, x, y):
        with self._lock:
            now = monotonic()
            if self.cancelled.is_set() or self._expired(now):
                return False
            try:
                self._position = number(x, -1, 1), number(y, -1, 1)
            except ValueError:
                self.cancel()
                raise
            self._updated = now
            return True

    def sample(self):
        with self._lock:
            if self.cancelled.is_set():
                return None
            if self._expired(monotonic()):
                raise InputExpired("Joystick input expired")
            if self._position is None:
                raise ValueError("No joystick input")
            return self._position

    def cancel(self):
        self.cancelled.set()
