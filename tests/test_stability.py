"""Unit tests for MomentaryButtonCapture state machine."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from kta_bridge.capture.stability import CaptureState, MomentaryButtonCapture
from kta_bridge.drivers.base import Reading


def _ol(channel: int | None = None) -> Reading:
    return Reading(ohm=None, raw="OL", is_overload=True, channel=channel)


def _val(ohm: float, channel: int | None = None) -> Reading:
    return Reading(
        ohm=ohm,
        raw=f"{ohm:.4E}",
        is_overload=False,
        channel=channel,
        measured_at=datetime(2026, 12, 8, 14, 0, 0, tzinfo=UTC),
    )


def test_press_hold_release_emits_once_and_rearms() -> None:
    cap = MomentaryButtonCapture(
        device_id="OVEN-01",
        window_size=4,
        rel_tol=0.005,
        abs_tol=0.005,
        release_ol_count=2,
    )

    assert cap.process(_ol()) is None
    assert cap.state == CaptureState.IDLE_OPEN

    # Noisy initial contact followed by 4 stable samples
    assert cap.process(_val(130.0)) is None
    assert cap.state == CaptureState.STABILIZING
    assert cap.process(_val(122.10)) is None
    assert cap.process(_val(122.20)) is None
    # Window [130.0, 122.10, 122.20, 122.15] is still unstable
    assert cap.process(_val(122.15)) is None

    # Next sample drops 130.0 out of the 4-sample sliding window -> stable!
    captured = cap.process(_val(122.18))
    assert captured is not None
    assert captured.ohm == pytest.approx(122.165)
    assert captured.idempotency_key.startswith("OVEN-01-")
    assert cap.state == CaptureState.WAIT_RELEASE

    # Holding button longer must NOT emit a duplicate reading
    for _ in range(5):
        assert cap.process(_val(122.17)) is None
    assert cap.state == CaptureState.WAIT_RELEASE

    # Single OL is not enough if release_ol_count == 2 (bounce protection)
    assert cap.process(_ol()) is None
    assert cap.state == CaptureState.WAIT_RELEASE
    # Bounce back to finite value resets OL streak
    assert cap.process(_val(122.15)) is None
    assert cap.state == CaptureState.WAIT_RELEASE

    # Two consecutive OLs re-arm to IDLE_OPEN
    assert cap.process(_ol()) is None
    assert cap.process(_ol()) is None
    assert cap.state == CaptureState.IDLE_OPEN


def test_early_release_before_stabilizing_resets_without_capture() -> None:
    cap = MomentaryButtonCapture(device_id="OVEN-01", window_size=4)
    assert cap.process(_val(120.0)) is None
    assert cap.process(_val(120.1)) is None
    assert cap.state == CaptureState.STABILIZING

    assert cap.process(_ol()) is None
    assert cap.state == CaptureState.IDLE_OPEN

    # Next press must start fresh (require full 4 samples again)
    assert cap.process(_val(120.0)) is None
    assert cap.process(_val(120.0)) is None
    assert cap.process(_val(120.0)) is None
    assert cap.process(_val(120.0)) is not None


def test_preserves_phase2_hardware_channel_and_reset() -> None:
    cap = MomentaryButtonCapture(device_id="OVEN-01", window_size=2, release_ol_count=1)
    assert cap.process(_val(10.0, channel=47)) is None
    captured = cap.process(_val(10.01, channel=47))
    assert captured is not None
    assert captured.channel == 47

    cap.reset()
    assert cap.state == CaptureState.IDLE_OPEN
