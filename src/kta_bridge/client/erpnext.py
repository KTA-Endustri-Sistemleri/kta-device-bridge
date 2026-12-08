"""ERPNext HTTP transport, local JSONL spool, and dry-run test client."""

from __future__ import annotations

import json
import os
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

from kta_bridge import __version__
from kta_bridge.capture.stability import CapturedReading


@dataclass(frozen=True, slots=True)
class HeartbeatResponse:
    session_state: str
    active_test_doc: str | None = None
    active_stage: int | None = None
    active_channel: int | None = None
    poll_interval_ms: int = 100


@dataclass(frozen=True, slots=True)
class PushReadingResponse:
    accepted: bool
    reason: str | None = None
    test_doc: str | None = None
    stage: int | None = None
    channel: int | None = None
    next_channel: int | None = None
    result: str = "NO_LIMIT"
    min_ohm: float | None = None
    max_ohm: float | None = None
    summary: dict[str, Any] | None = None


class BridgeTransport(ABC):
    """Transport interface for communicating with ERPNext (or dry-run target)."""

    @abstractmethod
    def heartbeat(
        self,
        device_id: str,
        model: str,
        idn: str,
        status: str = "ready",
    ) -> HeartbeatResponse:
        """Send bridge status and retrieve active session state."""

    @abstractmethod
    def push_reading(
        self,
        device_id: str,
        payload: dict[str, Any],
    ) -> PushReadingResponse:
        """Send a captured resistance reading to ERPNext."""


def reading_to_payload(device_id: str, captured: CapturedReading) -> dict[str, Any]:
    """Serialize a CapturedReading into the ERPNext push_reading JSON body."""
    return {
        "device_id": device_id,
        "reading_ohm": captured.ohm,
        "raw_response": captured.raw,
        "channel": captured.channel,
        "measured_at": captured.measured_at.isoformat(),
        "idempotency_key": captured.idempotency_key,
    }


class JsonlSpool:
    """Crash-safe JSONL queue for unsent readings during transient network failures."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def enqueue(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def peek_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        items: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                text = line.strip()
                if not text:
                    continue
                items.append(json.loads(text))
        return items

    def replace_all(self, payloads: list[dict[str, Any]]) -> None:
        if not payloads:
            if self.path.exists():
                self.path.unlink()
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            for item in payloads:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, self.path)

    def size(self) -> int:
        return len(self.peek_all())


class ErpNextClient(BridgeTransport):
    """HTTP JSON client for erpnextkta instrument_bridge endpoints."""

    HEARTBEAT_PATH = "/api/method/erpnextkta.kta_quality.api.instrument_bridge.heartbeat"
    PUSH_PATH = "/api/method/erpnextkta.kta_quality.api.instrument_bridge.push_reading"

    def __init__(
        self,
        base_url: str,
        api_key: str,
        api_secret: str,
        verify_ssl: bool = True,
        timeout_sec: float = 5.0,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.verify_ssl = verify_ssl
        self.timeout_sec = timeout_sec
        self.session = session or requests.Session()
        if api_key and api_secret:
            self.session.headers["Authorization"] = f"token {api_key}:{api_secret}"
        self.session.headers.setdefault("Content-Type", "application/json")
        self.session.headers.setdefault("Accept", "application/json")

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        resp = self.session.post(
            f"{self.base_url}{path}",
            json=body,
            timeout=self.timeout_sec,
            verify=self.verify_ssl,
        )
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and "message" in data and isinstance(data["message"], dict):
            return data["message"]
        if isinstance(data, dict):
            return data
        raise ValueError(f"Unexpected response payload from ERPNext: {data!r}")

    def heartbeat(
        self,
        device_id: str,
        model: str,
        idn: str,
        status: str = "ready",
    ) -> HeartbeatResponse:
        msg = self._post(
            self.HEARTBEAT_PATH,
            {
                "device_id": device_id,
                "model": model,
                "idn": idn,
                "status": status,
                "bridge_version": __version__,
            },
        )
        return HeartbeatResponse(
            session_state=str(msg.get("session_state", "idle")).lower(),
            active_test_doc=msg.get("active_test_doc"),
            active_stage=msg.get("active_stage"),
            active_channel=msg.get("active_channel"),
            poll_interval_ms=int(msg.get("poll_interval_ms") or 100),
        )

    def push_reading(
        self,
        device_id: str,
        payload: dict[str, Any],
    ) -> PushReadingResponse:
        body = dict(payload)
        body.setdefault("device_id", device_id)
        if isinstance(body.get("measured_at"), datetime):
            body["measured_at"] = body["measured_at"].isoformat()
        msg = self._post(self.PUSH_PATH, body)
        return PushReadingResponse(
            accepted=bool(msg.get("accepted", False)),
            reason=msg.get("reason"),
            test_doc=msg.get("test_doc"),
            stage=msg.get("stage"),
            channel=msg.get("channel"),
            next_channel=msg.get("next_channel"),
            result=str(msg.get("result", "NO_LIMIT")),
            min_ohm=msg.get("min_ohm"),
            max_ohm=msg.get("max_ohm"),
            summary=msg.get("summary"),
        )


class DryRunClient(BridgeTransport):
    """In-memory mock ERPNext server for local simulation without ERPNext."""

    def __init__(
        self,
        max_channels: int = 100,
        min_ohm: float | None = None,
        max_ohm: float | None = None,
    ) -> None:
        self.max_channels = max_channels
        self.min_ohm = min_ohm
        self.max_ohm = max_ohm
        self.active_channel = 1
        self.passed = 0
        self.failed = 0
        self.seen_keys: dict[str, PushReadingResponse] = {}
        self.pushed_payloads: list[dict[str, Any]] = []

    def heartbeat(
        self,
        device_id: str,
        model: str,
        idn: str,
        status: str = "ready",
    ) -> HeartbeatResponse:
        state = "listening" if self.active_channel <= self.max_channels else "idle"
        return HeartbeatResponse(
            session_state=state,
            active_test_doc="DRY-RUN-TEST-001",
            active_stage=1,
            active_channel=self.active_channel if state == "listening" else None,
            poll_interval_ms=100,
        )

    def push_reading(
        self,
        device_id: str,
        payload: dict[str, Any],
    ) -> PushReadingResponse:
        key = str(payload.get("idempotency_key", ""))
        if key and key in self.seen_keys:
            return self.seen_keys[key]

        target_channel = payload.get("channel") or self.active_channel
        if target_channel > self.max_channels:
            return PushReadingResponse(
                accepted=False,
                reason="max_channels_reached",
                test_doc="DRY-RUN-TEST-001",
                stage=1,
            )

        ohm = float(payload["reading_ohm"])
        result = "NO_LIMIT"
        if self.min_ohm is not None and self.max_ohm is not None:
            if self.min_ohm <= ohm <= self.max_ohm:
                result = "PASS"
                self.passed += 1
            else:
                result = "FAIL"
                self.failed += 1

        self.pushed_payloads.append(dict(payload))
        next_ch = target_channel + 1 if payload.get("channel") is None else self.active_channel
        if payload.get("channel") is None:
            self.active_channel = next_ch

        resp = PushReadingResponse(
            accepted=True,
            test_doc="DRY-RUN-TEST-001",
            stage=1,
            channel=target_channel,
            next_channel=next_ch if next_ch <= self.max_channels else None,
            result=result,
            min_ohm=self.min_ohm,
            max_ohm=self.max_ohm,
            summary={
                "stage1_measured": self.passed + self.failed or len(self.pushed_payloads),
                "stage1_passed": self.passed,
                "stage1_failed": self.failed,
            },
        )
        if key:
            self.seen_keys[key] = resp
        return resp

    def summary_dict(self) -> dict[str, Any]:
        return asdict(self.heartbeat(device_id="DRY-RUN", model="SIM", idn="SIM"))
