"""Base classes and models for shopfloor instrument drivers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Reading:
    """Normalized single resistance sample returned by an instrument driver."""

    ohm: float | None
    raw: str
    is_overload: bool
    channel: int | None = None
    measured_at: datetime = field(default_factory=utc_now)


class InstrumentDriver(ABC):
    """Abstract interface for resistance measurement instruments."""

    def __enter__(self) -> InstrumentDriver:
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    @abstractmethod
    def connect(self) -> None:
        """Open transport connection to the instrument."""

    @abstractmethod
    def identify(self) -> str:
        """Return *IDN? string or driver identification."""

    @abstractmethod
    def read_resistance(self) -> Reading:
        """Poll a single resistance reading from the instrument."""

    @abstractmethod
    def close(self) -> None:
        """Close transport connection cleanly."""
