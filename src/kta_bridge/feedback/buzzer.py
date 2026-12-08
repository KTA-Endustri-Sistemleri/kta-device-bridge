"""Console and optional Raspberry Pi GPIO buzzer/LED feedback."""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod

logger = logging.getLogger(__name__)


class FeedbackDevice(ABC):
    """Notifies the operator immediately after an accepted measurement."""

    @abstractmethod
    def notify(self, result: str, channel: int | None, ohm: float) -> None:
        """Emit PASS/FAIL/NO_LIMIT feedback."""

    def close(self) -> None:  # noqa: B027
        """Release any hardware resources."""


class ConsoleFeedback(FeedbackDevice):
    """Prints clear single-line status feedback to stdout/logger."""

    def notify(self, result: str, channel: int | None, ohm: float) -> None:
        ch_label = f"#{channel}" if channel is not None else "#?"
        icon = {"PASS": "[PASS]", "FAIL": "[FAIL]"}.get(result, "[OK]")
        print(f"{icon} Kanal {ch_label}: {ohm:.4f} Ohm ({result})", flush=True)


class GpioBuzzerFeedback(FeedbackDevice):
    """Drives Raspberry Pi GPIO buzzer + LEDs with safe console fallback."""

    def __init__(
        self,
        pass_pin: int = 17,
        fail_pin: int = 27,
        buzzer_pin: int = 22,
    ) -> None:
        self._console = ConsoleFeedback()
        self._pass_led = None
        self._fail_led = None
        self._buzzer = None
        try:
            from gpiozero import LED, Buzzer  # type: ignore[import-not-found]

            self._pass_led = LED(pass_pin)
            self._fail_led = LED(fail_pin)
            self._buzzer = Buzzer(buzzer_pin)
        except Exception as exc:
            logger.warning("GPIO feedback unavailable (%s); using console fallback.", exc)

    def notify(self, result: str, channel: int | None, ohm: float) -> None:
        self._console.notify(result, channel, ohm)
        if self._buzzer is None:
            return
        if result == "FAIL":
            if self._fail_led:
                self._fail_led.on()
            for _ in range(2):
                self._buzzer.on()
                time.sleep(0.18)
                self._buzzer.off()
                time.sleep(0.08)
            if self._fail_led:
                self._fail_led.off()
        else:
            if self._pass_led:
                self._pass_led.on()
            self._buzzer.on()
            time.sleep(0.08)
            self._buzzer.off()
            if self._pass_led:
                self._pass_led.off()

    def close(self) -> None:
        for dev in (self._pass_led, self._fail_led, self._buzzer):
            if dev is not None:
                dev.close()
