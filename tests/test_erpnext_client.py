"""Unit tests for ErpNextClient, DryRunClient, and JsonlSpool."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from kta_bridge.capture.stability import CapturedReading
from kta_bridge.client.erpnext import (
    DryRunClient,
    ErpNextClient,
    JsonlSpool,
    reading_to_payload,
)


class _FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeSession:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.headers: dict[str, str] = {}
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses)

    def post(self, url: str, json: dict[str, Any], timeout: float, verify: bool) -> _FakeResponse:
        self.calls.append({"url": url, "json": json, "timeout": timeout, "verify": verify})
        return _FakeResponse(self._responses.pop(0))


def test_erpnext_client_parses_frappe_envelope_and_auth_header() -> None:
    session = _FakeSession(
        [
            {
                "message": {
                    "session_state": "listening",
                    "active_test_doc": "MAT-QA-ORT-2026-00001",
                    "active_stage": 1,
                    "active_channel": 7,
                    "poll_interval_ms": 100,
                }
            },
            {
                "message": {
                    "accepted": True,
                    "test_doc": "MAT-QA-ORT-2026-00001",
                    "stage": 1,
                    "channel": 7,
                    "next_channel": 8,
                    "result": "PASS",
                    "min_ohm": 118.0,
                    "max_ohm": 126.0,
                }
            },
        ]
    )
    client = ErpNextClient(
        base_url="https://erp.example.com/",
        api_key="mykey",
        api_secret="mysecret",
        session=session,  # type: ignore[arg-type]
    )
    assert session.headers["Authorization"] == "token mykey:mysecret"

    hb = client.heartbeat("OVEN-01", "GW-INSTEK-GOM-802", "GW.Inc,GOM-802,FW1.00")
    assert hb.session_state == "listening"
    assert hb.active_channel == 7

    captured = CapturedReading(
        ohm=122.4,
        raw="+1.2240E+02",
        channel=None,
        measured_at=datetime(2026, 12, 8, 14, 30, 0, tzinfo=UTC),
        idempotency_key="OVEN-01-123-abc",
    )
    resp = client.push_reading("OVEN-01", reading_to_payload("OVEN-01", captured))
    assert resp.accepted is True
    assert resp.channel == 7
    assert resp.next_channel == 8
    assert resp.result == "PASS"
    assert session.calls[1]["url"].endswith(
        "/api/method/erpnextkta.kta_quality.api.instrument_bridge.push_reading"
    )


def test_jsonl_spool_persists_and_clears(tmp_path: Path) -> None:
    spool = JsonlSpool(tmp_path / "spool.jsonl")
    assert spool.size() == 0

    spool.enqueue({"idempotency_key": "k1", "reading_ohm": 120.0})
    spool.enqueue({"idempotency_key": "k2", "reading_ohm": 121.0})
    assert spool.size() == 2

    items = spool.peek_all()
    assert [i["idempotency_key"] for i in items] == ["k1", "k2"]

    spool.replace_all(items[1:])
    assert spool.size() == 1
    assert spool.peek_all()[0]["idempotency_key"] == "k2"

    spool.replace_all([])
    assert spool.size() == 0
    assert not spool.path.exists()


def test_dry_run_client_idempotency_and_limits() -> None:
    dry = DryRunClient(max_channels=5, min_ohm=118.0, max_ohm=126.0)
    payload = {
        "device_id": "OVEN-01",
        "reading_ohm": 122.0,
        "raw_response": "122.0",
        "channel": None,
        "measured_at": "2026-12-08T14:00:00+00:00",
        "idempotency_key": "dup-key-1",
    }
    first = dry.push_reading("OVEN-01", payload)
    second = dry.push_reading("OVEN-01", payload)
    assert first.accepted is True
    assert first.channel == 1
    assert first.result == "PASS"
    assert second == first
    assert dry.active_channel == 2
    assert pytest.approx(first.min_ohm) == 118.0
