"""GW Instek GOM-802 / GOM-805 SCPI serial driver and response parser."""

from __future__ import annotations

import math
import re
from typing import Any

import serial

from kta_bridge.drivers.base import InstrumentDriver, Reading

OVERLOAD_TOKENS = frozenset(
    {
        "OL",
        "O.L",
        "O.L.",
        "OV",
        "OVER",
        "OVLD",
        "OVERLOAD",
        "OPEN",
        "----",
        "INF",
        "+INF",
        "-INF",
        "NAN",
    }
)

# Order matters: check case-sensitive milli/mega prefixes before generic Ohm.
UNIT_MULTIPLIERS: tuple[tuple[str, float], ...] = (
    ("uohm", 1e-6),
    ("μω", 1e-6),
    ("uω", 1e-6),
    ("mohm", 1e-3),
    ("mω", 1e-3),
    ("kohm", 1e3),
    ("kω", 1e3),
    ("megohm", 1e6),
    ("mohm_upper", 1e6),  # handled explicitly via regex below
    ("ohm", 1.0),
    ("ω", 1.0),
)

_VALUE_UNIT_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-z\u03a9\u03bc\u00b5]*)\s*$"
)


def _unit_scale(unit: str) -> float:
    """Return Ohm multiplier for an optional SCPI unit suffix."""
    if not unit:
        return 1.0
    if unit in {"M", "MOhm", "MOHM", "MΩ", "Mohm"}:
        return 1e6
    if unit in {"m", "mOhm", "mΩ", "mohm"}:
        return 1e-3
    lowered = unit.lower()
    if lowered in {"u", "uohm", "μω", "uω", "µω"}:
        return 1e-6
    if lowered in {"k", "kohm", "kω"}:
        return 1e3
    if lowered in {"meg", "megohm", "megω"}:
        return 1e6
    if lowered in {"ohm", "ω"}:
        return 1.0
    raise ValueError(f"Unsupported resistance unit: {unit!r}")


def parse_scpi_resistance(
    raw: str,
    overload_threshold_ohm: float = 1_000_000_000.0,
) -> tuple[float | None, bool]:
    """Parse a GOM-802/GOM-805 SCPI resistance response into (ohm, is_overload).

    Supports scientific notation (e.g. ``+1.2245E+02``), optional unit suffixes
    (``mOhm``, ``kOhm``, ``MOhm``), overload tokens (``OL``, ``OV``, ``----``),
    and SCPI numeric overflow sentinels (e.g. ``9.9E+37``).
    """
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Empty response from instrument.")

    # Some instruments may return comma-separated fields (e.g. reading,status); take first token.
    primary = cleaned.split(",")[0].strip()
    upper_token = primary.upper()

    if upper_token in OVERLOAD_TOKENS:
        return None, True

    match = _VALUE_UNIT_RE.match(primary)
    if not match:
        raise ValueError(f"Unrecognized SCPI resistance response: {raw!r}")

    numeric_str, unit_str = match.groups()
    try:
        value = float(numeric_str)
    except ValueError as exc:
        raise ValueError(f"Invalid numeric value in response: {raw!r}") from exc

    if not math.isfinite(value):
        return None, True

    ohm = value * _unit_scale(unit_str)
    if abs(ohm) >= overload_threshold_ohm:
        return None, True

    return ohm, False


class Gom80xDriver(InstrumentDriver):
    """SCPI serial driver for GW Instek GOM-802 (RS-232) and GOM-805 (USB-VCP/RS-232)."""

    def __init__(
        self,
        port: str,
        baudrate: int = 9600,
        timeout_sec: float = 1.0,
        eol: str = "\n",
        query_cmd: str = ":READ?",
        overload_threshold_ohm: float = 1_000_000_000.0,
        serial_factory: Any = serial.Serial,
    ) -> None:
        self.port = port
        self.baudrate = baudrate
        self.timeout_sec = timeout_sec
        self.eol = eol
        self.query_cmd = query_cmd
        self.overload_threshold_ohm = overload_threshold_ohm
        self._serial_factory = serial_factory
        self._serial: Any | None = None

    def connect(self) -> None:
        if self._serial is not None and getattr(self._serial, "is_open", True):
            return
        self._serial = self._serial_factory(
            port=self.port,
            baudrate=self.baudrate,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=self.timeout_sec,
            write_timeout=self.timeout_sec,
            rtscts=False,
            dsrdtr=False,
        )

    def _query(self, command: str) -> str:
        if self._serial is None:
            raise RuntimeError("Driver is not connected.")
        reset_in = getattr(self._serial, "reset_input_buffer", None)
        if callable(reset_in):
            reset_in()
        payload = f"{command.strip()}{self.eol}".encode("ascii")
        self._serial.write(payload)
        raw_bytes = self._serial.readline()
        if not raw_bytes:
            raise TimeoutError(f"No response from {self.port} for command {command!r}")
        return raw_bytes.decode("ascii", errors="replace").strip()

    def identify(self) -> str:
        return self._query("*IDN?")

    def read_resistance(self) -> Reading:
        raw = self._query(self.query_cmd)
        ohm, is_overload = parse_scpi_resistance(
            raw,
            overload_threshold_ohm=self.overload_threshold_ohm,
        )
        return Reading(ohm=ohm, raw=raw, is_overload=is_overload)

    def close(self) -> None:
        if self._serial is not None:
            try:
                self._serial.close()
            finally:
                self._serial = None
