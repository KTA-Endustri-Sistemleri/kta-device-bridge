"""Momentary push-button stability capture state machine."""

from __future__ import annotations

import statistics
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from kta_bridge.drivers.base import Reading


class CaptureState(StrEnum):
    IDLE_OPEN = "IDLE_OPEN"
    STABILIZING = "STABILIZING"
    WAIT_RELEASE = "WAIT_RELEASE"


@dataclass(frozen=True, slots=True)
class CapturedReading:
    """Stable reading emitted once per button press-hold-release cycle."""

    ohm: float
    raw: str
    channel: int | None
    measured_at: datetime
    idempotency_key: str


class MomentaryButtonCapture:
    """Detect stable resistance readings from momentary push-button presses.

    State transitions:
    - IDLE_OPEN: waits for a finite reading (non-overload) to enter STABILIZING.
    - STABILIZING: collects ``window_size`` finite samples. If spread fits
      within ``max(abs_tol, rel_tol * abs(mean))``, emits median value and
      transitions to WAIT_RELEASE. If OL appears early, resets to IDLE_OPEN.
    - WAIT_RELEASE: ignores further readings until ``release_ol_count``
      consecutive OL readings are observed, then returns to IDLE_OPEN.
    """

    def __init__(
        self,
        device_id: str,
        window_size: int = 4,
        rel_tol: float = 0.005,
        abs_tol: float = 0.005,
        release_ol_count: int = 2,
    ) -> None:
        if window_size < 1:
            raise ValueError("window_size must be >= 1")
        if release_ol_count < 1:
            raise ValueError("release_ol_count must be >= 1")
        self.device_id = device_id
        self.window_size = window_size
        self.rel_tol = rel_tol
        self.abs_tol = abs_tol
        self.release_ol_count = release_ol_count

        self.state: CaptureState = CaptureState.IDLE_OPEN
        self._window: deque[Reading] = deque(maxlen=window_size)
        self._ol_streak: int = 0

    def reset(self) -> None:
        """Reset state machine and clear sample buffers."""
        self.state = CaptureState.IDLE_OPEN
        self._window.clear()
        self._ol_streak = 0

    def _is_window_stable(self) -> bool:
        if len(self._window) < self.window_size:
            return False
        values = [r.ohm for r in self._window if r.ohm is not None]
        if len(values) < self.window_size:
            return False
        mean_val = statistics.fmean(values)
        spread = max(values) - min(values)
        threshold = max(self.abs_tol, self.rel_tol * abs(mean_val))
        return spread <= threshold

    def _make_idempotency_key(self, measured_at: datetime) -> str:
        ts_ms = int(measured_at.timestamp() * 1000)
        suffix = uuid.uuid4().hex[:6]
        return f"{self.device_id}-{ts_ms}-{suffix}"

    def process(self, reading: Reading) -> CapturedReading | None:
        """Process one Reading sample and return a CapturedReading when stabilized."""
        if self.state == CaptureState.WAIT_RELEASE:
            if reading.is_overload or reading.ohm is None:
                self._ol_streak += 1
                if self._ol_streak >= self.release_ol_count:
                    self.reset()
            else:
                self._ol_streak = 0
            return None

        if reading.is_overload or reading.ohm is None:
            self._window.clear()
            self.state = CaptureState.IDLE_OPEN
            return None

        self.state = CaptureState.STABILIZING
        self._window.append(reading)
        if not self._is_window_stable():
            return None

        values = [r.ohm for r in self._window if r.ohm is not None]
        median_ohm = statistics.median(values)
        latest = self._window[-1]
        captured = CapturedReading(
            ohm=median_ohm,
            raw=latest.raw,
            channel=latest.channel,
            measured_at=latest.measured_at,
            idempotency_key=self._make_idempotency_key(latest.measured_at),
        )
        self._window.clear()
        self._ol_streak = 0
        self.state = CaptureState.WAIT_RELEASE
        return captured
