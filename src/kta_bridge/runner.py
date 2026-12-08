"""Main runtime loop coordinating instrument polling, capture, spooling, and ERPNext sync."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import requests

from kta_bridge.capture.stability import CapturedReading, MomentaryButtonCapture
from kta_bridge.client.erpnext import (
    BridgeTransport,
    HeartbeatResponse,
    JsonlSpool,
    reading_to_payload,
)
from kta_bridge.config import BridgeConfig
from kta_bridge.drivers.base import InstrumentDriver
from kta_bridge.feedback.buzzer import ConsoleFeedback, FeedbackDevice

logger = logging.getLogger(__name__)


class BridgeRunner:
    """Coordinates instrument driver, stability capture, spooling, and ERPNext API."""

    def __init__(
        self,
        config: BridgeConfig,
        driver: InstrumentDriver,
        transport: BridgeTransport,
        spool: JsonlSpool | None = None,
        feedback: FeedbackDevice | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.driver = driver
        self.transport = transport
        self.spool = spool or JsonlSpool(config.erpnext.spool_path)
        self.feedback = feedback or ConsoleFeedback()
        self._clock = clock
        self._sleep = sleeper

        self.capture = MomentaryButtonCapture(
            device_id=config.device_id,
            window_size=config.stability.window_size,
            rel_tol=config.stability.rel_tol,
            abs_tol=config.stability.abs_tol,
            release_ol_count=config.stability.release_ol_count,
        )

        self.idn: str = "UNKNOWN"
        self.session_state: str = "idle"
        self.poll_interval_sec: float = config.stability.poll_interval_sec
        self._last_heartbeat_at: float = float("-inf")
        self._running: bool = False

    def start(self) -> None:
        """Open driver connection and query instrument identification."""
        self.driver.connect()
        try:
            self.idn = self.driver.identify()
            logger.info("Connected to instrument: %s", self.idn)
        except Exception as exc:
            logger.warning("Instrument *IDN? query failed (%s); continuing.", exc)
            self.idn = self.config.instrument.model
        self._running = True

    def stop(self) -> None:
        """Stop the loop and close resources."""
        self._running = False
        self.capture.reset()
        self.driver.close()
        self.feedback.close()

    def _heartbeat_interval(self) -> float:
        if self.session_state == "listening":
            return self.config.erpnext.heartbeat_active_sec
        return self.config.erpnext.heartbeat_idle_sec

    def _maybe_heartbeat(self, force: bool = False) -> None:
        now = self._clock()
        if not force and (now - self._last_heartbeat_at) < self._heartbeat_interval():
            return
        self._last_heartbeat_at = now
        try:
            hb: HeartbeatResponse = self.transport.heartbeat(
                device_id=self.config.device_id,
                model=self.config.instrument.model,
                idn=self.idn,
                status="ready",
            )
        except requests.RequestException as exc:
            logger.warning("Heartbeat failed: %s", exc)
            return

        previous = self.session_state
        self.session_state = hb.session_state
        if hb.poll_interval_ms > 0:
            self.poll_interval_sec = max(0.02, hb.poll_interval_ms / 1000.0)

        if previous == "listening" and self.session_state != "listening":
            logger.info(
                "Session left listening (%s -> %s); resetting capture.",
                previous,
                self.session_state,
            )
            self.capture.reset()
        elif previous != "listening" and self.session_state == "listening":
            logger.info(
                "Session active on %s (stage=%s, next_channel=%s)",
                hb.active_test_doc,
                hb.active_stage,
                hb.active_channel,
            )

    def flush_spool(self) -> int:
        """Try to deliver any previously spooled readings. Returns count delivered/dropped."""
        pending = self.spool.peek_all()
        if not pending:
            return 0

        remaining: list[dict[str, Any]] = []
        processed = 0
        for idx, payload in enumerate(pending):
            try:
                resp = self.transport.push_reading(self.config.device_id, payload)
                processed += 1
                if resp.accepted:
                    self.feedback.notify(resp.result, resp.channel, float(payload["reading_ohm"]))
                else:
                    logger.warning("Spooled reading rejected (%s): %s", resp.reason, payload)
            except requests.RequestException as exc:
                logger.warning(
                    "Spool flush interrupted (%s); keeping %d items.",
                    exc,
                    len(pending) - idx,
                )
                remaining.extend(pending[idx:])
                break
        self.spool.replace_all(remaining)
        return processed

    def _deliver_captured(self, captured: CapturedReading) -> None:
        payload = reading_to_payload(self.config.device_id, captured)
        try:
            resp = self.transport.push_reading(self.config.device_id, payload)
        except requests.RequestException as exc:
            logger.warning(
                "ERPNext unreachable (%s); spooling reading %.4f Ohm.",
                exc,
                captured.ohm,
            )
            self.spool.enqueue(payload)
            return

        if resp.accepted:
            self.feedback.notify(resp.result, resp.channel, captured.ohm)
            if resp.next_channel is None:
                # End of target channels reached; force an immediate heartbeat refresh.
                self._maybe_heartbeat(force=True)
        else:
            logger.warning("Reading rejected by ERPNext (%s)", resp.reason)
            if resp.reason == "session_not_listening":
                self.session_state = "idle"
                self.capture.reset()

    def step(self) -> CapturedReading | None:
        """Execute a single heartbeat + flush + poll/capture cycle."""
        self._maybe_heartbeat()
        if self.spool.size() > 0:
            self.flush_spool()

        if self.session_state != "listening":
            return None

        try:
            reading = self.driver.read_resistance()
        except Exception as exc:
            logger.error("Instrument read error: %s", exc)
            return None

        captured = self.capture.process(reading)
        if captured is not None:
            self._deliver_captured(captured)
        return captured

    def run_forever(self, max_steps: int | None = None) -> None:
        """Run the bridge loop until stop() is called or max_steps is reached."""
        self.start()
        steps = 0
        try:
            while self._running:
                self.step()
                steps += 1
                if max_steps is not None and steps >= max_steps:
                    break
                sleep_for = (
                    self.poll_interval_sec
                    if self.session_state == "listening"
                    else min(0.5, self.config.erpnext.heartbeat_idle_sec)
                )
                self._sleep(sleep_for)
        finally:
            self.stop()
