"""End-to-end tests for BridgeRunner orchestration."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import requests

from kta_bridge.client.erpnext import (
    BridgeTransport,
    HeartbeatResponse,
    JsonlSpool,
    PushReadingResponse,
)
from kta_bridge.config import BridgeConfig, ErpNextConfig, StabilityConfig
from kta_bridge.drivers.base import Reading
from kta_bridge.drivers.mock_gom import SequenceMockDriver
from kta_bridge.feedback.buzzer import FeedbackDevice
from kta_bridge.runner import BridgeRunner


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _MemoryFeedback(FeedbackDevice):
    def __init__(self) -> None:
        self.events: list[tuple[str, int | None, float]] = []

    def notify(self, result: str, channel: int | None, ohm: float) -> None:
        self.events.append((result, channel, ohm))


class _ScriptedTransport(BridgeTransport):
    def __init__(self, states: list[str]) -> None:
        self._states = list(states)
        self.fail_next_push = False
        self.pushed: list[dict[str, Any]] = []
        self._channel = 1

    def heartbeat(
        self,
        device_id: str,
        model: str,
        idn: str,
        status: str = "ready",
    ) -> HeartbeatResponse:
        state = self._states.pop(0) if self._states else "idle"
        return HeartbeatResponse(
            session_state=state,
            active_test_doc="MAT-QA-ORT-2026-00001" if state == "listening" else None,
            active_stage=1 if state == "listening" else None,
            active_channel=self._channel if state == "listening" else None,
            poll_interval_ms=100,
        )

    def push_reading(self, device_id: str, payload: dict[str, Any]) -> PushReadingResponse:
        if self.fail_next_push:
            self.fail_next_push = False
            raise requests.ConnectionError("Simulated Wi-Fi drop")
        self.pushed.append(dict(payload))
        ch = self._channel
        self._channel += 1
        return PushReadingResponse(
            accepted=True,
            test_doc="MAT-QA-ORT-2026-00001",
            stage=1,
            channel=ch,
            next_channel=self._channel,
            result="PASS",
        )


def _ol() -> Reading:
    return Reading(ohm=None, raw="OL", is_overload=True)


def _val(ohm: float) -> Reading:
    return Reading(ohm=ohm, raw=f"{ohm}", is_overload=False)


def test_runner_ignores_readings_when_idle_and_captures_when_listening(tmp_path: Path) -> None:
    clock = _FakeClock()
    cfg = BridgeConfig(
        device_id="OVEN-01",
        stability=StabilityConfig(window_size=2, release_ol_count=1),
        erpnext=ErpNextConfig(
            heartbeat_idle_sec=1.0,
            heartbeat_active_sec=1.0,
            spool_path=str(tmp_path / "spool.jsonl"),
        ),
    )
    driver = SequenceMockDriver([_val(50.0), _val(50.0), _ol(), _val(122.0), _val(122.0), _ol()])
    transport = _ScriptedTransport(["idle", "listening", "idle"])
    feedback = _MemoryFeedback()

    runner = BridgeRunner(
        config=cfg,
        driver=driver,
        transport=transport,
        spool=JsonlSpool(tmp_path / "spool.jsonl"),
        feedback=feedback,
        clock=clock,
        sleeper=lambda _: None,
    )
    runner.start()
    try:
        # Step 1: idle -> must NOT poll driver at all
        assert runner.step() is None
        assert len(transport.pushed) == 0

        # Step 2..3: switch to listening, first queued samples (50.0, 50.0) were untouched!
        clock.advance(2.0)
        assert runner.step() is None  # reads 50.0 #1
        assert runner.step() is not None  # reads 50.0 #2 -> stabilized & pushed!
        assert len(transport.pushed) == 1
        assert transport.pushed[0]["reading_ohm"] == 50.0
        assert feedback.events == [("PASS", 1, 50.0)]

        # Transition back to idle resets capture cleanly
        clock.advance(2.0)
        assert runner.step() is None
        assert runner.session_state == "idle"
    finally:
        runner.stop()


def test_runner_spools_on_network_drop_and_flushes_preserving_idempotency(tmp_path: Path) -> None:
    clock = _FakeClock()
    spool_path = tmp_path / "spool.jsonl"
    cfg = BridgeConfig(
        device_id="OVEN-01",
        stability=StabilityConfig(window_size=2, release_ol_count=1),
        erpnext=ErpNextConfig(
            heartbeat_idle_sec=1.0,
            heartbeat_active_sec=10.0,
            spool_path=str(spool_path),
        ),
    )
    driver = SequenceMockDriver([_val(121.5), _val(121.5), _ol()])
    transport = _ScriptedTransport(["listening"])
    transport.fail_next_push = True
    feedback = _MemoryFeedback()

    runner = BridgeRunner(
        config=cfg,
        driver=driver,
        transport=transport,
        spool=JsonlSpool(spool_path),
        feedback=feedback,
        clock=clock,
        sleeper=lambda _: None,
    )
    runner.start()
    try:
        assert runner.step() is None
        captured = runner.step()
        assert captured is not None
        assert len(transport.pushed) == 0
        assert runner.spool.size() == 1

        # Next step flushes the spool and preserves the exact idempotency_key
        assert runner.step() is None
        assert runner.spool.size() == 0
        assert len(transport.pushed) == 1
        assert transport.pushed[0]["idempotency_key"] == captured.idempotency_key
        assert feedback.events == [("PASS", 1, 121.5)]
    finally:
        runner.stop()
