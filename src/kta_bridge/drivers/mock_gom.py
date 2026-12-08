"""Mock and interactive simulator drivers for testing without hardware."""

from __future__ import annotations

import queue
import random
import select
import sys
import threading
from collections.abc import Iterable

from kta_bridge.drivers.base import InstrumentDriver, Reading


class SequenceMockDriver(InstrumentDriver):
    """Deterministic driver yielding a preconfigured sequence of Reading items."""

    def __init__(
        self,
        readings: Iterable[Reading],
        idn: str = "GW.Inc,GOM-802-SIM,FW1.00",
        repeat_last_ol: bool = True,
    ) -> None:
        self._queue: queue.Queue[Reading] = queue.Queue()
        for r in readings:
            self._queue.put(r)
        self._idn = idn
        self._repeat_last_ol = repeat_last_ol
        self.connected = False

    def connect(self) -> None:
        self.connected = True

    def identify(self) -> str:
        return self._idn

    def read_resistance(self) -> Reading:
        if not self.connected:
            raise RuntimeError("Mock driver is not connected.")
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            if self._repeat_last_ol:
                return Reading(ohm=None, raw="OL", is_overload=True)
            raise StopIteration("Mock sequence exhausted.") from None

    def close(self) -> None:
        self.connected = False


class InteractiveMockDriver(InstrumentDriver):
    """Interactive simulator emulating momentary button presses via stdin.

    While idle, returns ``OL``. Pressing Enter simulates a press-hold-release
    around ~122 Ohm; typing a number (e.g. ``129.5``) simulates that resistance.
    """

    def __init__(self, idn: str = "GW.Inc,GOM-802-SIM,FW1.00") -> None:
        self._idn = idn
        self._queue: queue.Queue[Reading] = queue.Queue()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def connect(self) -> None:
        self._stop_event.clear()
        if sys.stdin and not sys.stdin.closed:
            self._thread = threading.Thread(target=self._stdin_loop, daemon=True)
            self._thread.start()

    def _enqueue_press(self, target_ohm: float) -> None:
        # Simulate slight initial contact bounce followed by 5 stable samples and release OL.
        bounce_val = target_ohm * 1.04
        self._queue.put(Reading(ohm=bounce_val, raw=f"{bounce_val:.4E}", is_overload=False))
        for _ in range(5):
            jitter = target_ohm + random.uniform(-0.02, 0.02)
            self._queue.put(Reading(ohm=jitter, raw=f"{jitter:.4E}", is_overload=False))
        for _ in range(3):
            self._queue.put(Reading(ohm=None, raw="OL", is_overload=True))

    def _stdin_loop(self) -> None:
        while not self._stop_event.is_set():
            ready, _, _ = select.select([sys.stdin], [], [], 0.2)
            if not ready:
                continue
            line = sys.stdin.readline()
            if line == "":
                break
            text = line.strip().lower()
            if text in {"q", "quit", "exit"}:
                self._stop_event.set()
                break
            if text == "fail":
                self._enqueue_press(135.2)
            elif text == "":
                self._enqueue_press(round(random.uniform(119.0, 125.0), 3))
            else:
                try:
                    self._enqueue_press(float(text))
                except ValueError:
                    print(f"[sim] Geçersiz giriş: {text!r}. Sayı girin veya Enter'a basın.")

    def identify(self) -> str:
        return self._idn

    def read_resistance(self) -> Reading:
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            return Reading(ohm=None, raw="OL", is_overload=True)

    def close(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.5)
