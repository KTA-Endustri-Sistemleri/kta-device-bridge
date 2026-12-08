"""Unit tests for GOM-802 / GOM-805 SCPI resistance parser."""

from __future__ import annotations

import pytest

from kta_bridge.drivers.gom80x import parse_scpi_resistance


@pytest.mark.parametrize(
    ("raw", "expected_ohm"),
    [
        ("+1.2245E+02", 122.45),
        ("122.45", 122.45),
        ("  +5.000E-03\r\n", 0.005),
        ("125.0 mOhm", 0.125),
        ("125.0 mΩ", 0.125),
        ("1.5 kOhm", 1500.0),
        ("2.0 MOhm", 2_000_000.0),
        ("500 uOhm", 0.0005),
        ("120.5,PASS", 120.5),
    ],
)
def test_parse_valid_readings(raw: str, expected_ohm: float) -> None:
    ohm, is_overload = parse_scpi_resistance(raw)
    assert is_overload is False
    assert ohm == pytest.approx(expected_ohm)


@pytest.mark.parametrize(
    "raw",
    [
        "OL",
        "ol",
        "O.L.",
        "OV",
        "OVER",
        "OVERLOAD",
        "----",
        "+9.9000E+37",
        "9.9e37",
        "INF",
        "NAN",
        "OL,FAIL",
    ],
)
def test_parse_overload_readings(raw: str) -> None:
    ohm, is_overload = parse_scpi_resistance(raw)
    assert is_overload is True
    assert ohm is None


@pytest.mark.parametrize("raw", ["", "   ", "ERR_SYNTAX", "12.3 foo"])
def test_parse_invalid_readings_raises(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_scpi_resistance(raw)
