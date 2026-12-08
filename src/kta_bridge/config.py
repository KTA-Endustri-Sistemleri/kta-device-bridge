"""Configuration dataclasses and YAML/env loader for kta-device-bridge."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(slots=True)
class InstrumentConfig:
    model: str = "GW-INSTEK-GOM-802"
    port: str = "/dev/ttyUSB0"
    baudrate: int = 9600
    timeout_sec: float = 1.0
    eol: str = "\n"
    query_cmd: str = ":READ?"
    overload_threshold_ohm: float = 1_000_000_000.0


@dataclass(slots=True)
class StabilityConfig:
    poll_interval_sec: float = 0.1
    window_size: int = 4
    rel_tol: float = 0.005
    abs_tol: float = 0.005
    release_ol_count: int = 2


@dataclass(slots=True)
class ErpNextConfig:
    url: str = "http://localhost:8000"
    api_key: str = ""
    api_secret: str = ""
    verify_ssl: bool = True
    request_timeout_sec: float = 5.0
    heartbeat_idle_sec: float = 2.0
    heartbeat_active_sec: float = 3.0
    spool_path: str = "./spool/pending_readings.jsonl"


@dataclass(slots=True)
class FeedbackConfig:
    mode: str = "console"
    pass_pin: int = 17
    fail_pin: int = 27
    buzzer_pin: int = 22


@dataclass(slots=True)
class BridgeConfig:
    device_id: str = "OVEN-01-GOM802"
    instrument: InstrumentConfig = field(default_factory=InstrumentConfig)
    stability: StabilityConfig = field(default_factory=StabilityConfig)
    erpnext: ErpNextConfig = field(default_factory=ErpNextConfig)
    feedback: FeedbackConfig = field(default_factory=FeedbackConfig)


def _merge_section(cls: type[Any], raw: dict[str, Any] | None) -> Any:
    data = raw or {}
    valid_keys = set(cls.__dataclass_fields__.keys())
    filtered = {k: v for k, v in data.items() if k in valid_keys}
    return cls(**filtered)


def load_config(path: str | Path | None = None) -> BridgeConfig:
    """Load BridgeConfig from YAML file (optional) and apply env overrides."""
    raw: dict[str, Any] = {}
    if path is not None:
        cfg_path = Path(path)
        if not cfg_path.exists():
            raise FileNotFoundError(f"Config file not found: {cfg_path}")
        with cfg_path.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh)
            if loaded is not None:
                if not isinstance(loaded, dict):
                    raise ValueError("Configuration root must be a mapping.")
                raw = loaded

    cfg = BridgeConfig(
        device_id=str(raw.get("device_id", BridgeConfig.device_id)),
        instrument=_merge_section(InstrumentConfig, raw.get("instrument")),
        stability=_merge_section(StabilityConfig, raw.get("stability")),
        erpnext=_merge_section(ErpNextConfig, raw.get("erpnext")),
        feedback=_merge_section(FeedbackConfig, raw.get("feedback")),
    )

    if env_device := os.getenv("KTA_BRIDGE_DEVICE_ID"):
        cfg.device_id = env_device
    if env_port := os.getenv("KTA_BRIDGE_PORT"):
        cfg.instrument.port = env_port
    if env_url := os.getenv("KTA_BRIDGE_ERPNEXT_URL"):
        cfg.erpnext.url = env_url
    if env_key := os.getenv("KTA_BRIDGE_API_KEY"):
        cfg.erpnext.api_key = env_key
    if env_secret := os.getenv("KTA_BRIDGE_API_SECRET"):
        cfg.erpnext.api_secret = env_secret

    return cfg
