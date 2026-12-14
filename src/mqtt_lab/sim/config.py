"""Simulator configuration, loaded from YAML and validated with pydantic."""

import re
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

_DURATION = re.compile(r"([1-9]\d*)([smhd])")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(value: object) -> timedelta:
    """'60s', '30m', '2h', '1d' -> timedelta. Must be positive."""
    if isinstance(value, timedelta):
        return value
    if isinstance(value, str) and (match := _DURATION.fullmatch(value)):
        return timedelta(seconds=int(match[1]) * _UNIT_SECONDS[match[2]])
    raise ValueError(f"invalid duration {value!r}, expected e.g. 60s, 30m, 2h, 1d")


Duration = Annotated[timedelta, BeforeValidator(parse_duration)]
DevEui = Annotated[str, StringConstraints(pattern=r"^[0-9a-fA-F]{16}$", to_lower=True)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OutOfRangeFault(_Strict):
    """With probability `p`, report `value` instead of the simulated reading."""

    p: float = Field(ge=0, le=1)
    value: float  # e.g. -999, a typical sensor error code


class SpikeFault(_Strict):
    """With probability `p`, the reading jumps by ± `magnitude` (random sign)."""

    p: float = Field(ge=0, le=1)
    magnitude: float = Field(gt=0)  # in the signal's unit


class FlatlineFault(_Strict):
    """With probability `p`, the signal freezes at its current value for `duration`."""

    p: float = Field(ge=0, le=1)
    duration: Duration


class DriftFault(_Strict):
    """With probability `p`, the signal drifts by `rate` per day for `duration`, then resets."""

    p: float = Field(ge=0, le=1)
    rate: float  # unit per day; the sign gives the direction
    duration: Duration

    @model_validator(mode="after")
    def _nonzero(self) -> Self:
        if self.rate == 0:
            raise ValueError("rate must not be 0")
        return self


class ValueFaults(_Strict):
    spike: SpikeFault | None = None
    out_of_range: OutOfRangeFault | None = None
    flatline: FlatlineFault | None = None
    drift: DriftFault | None = None


class SignalConfig(_Strict):
    base: float
    daily_amplitude: float = 0.0
    noise: float = Field(default=0.0, ge=0)
    decimals: int = Field(default=2, ge=0)
    faults: ValueFaults = Field(default_factory=ValueFaults)


class DuplicateFault(_Strict):
    """Publish `copies` extra identical messages with probability `p` per uplink."""

    p: float = Field(ge=0, le=1)
    copies: int = Field(default=1, ge=1)


class LateFault(_Strict):
    """Hold back an uplink with probability `p`; it is sent `delay` after measurement."""

    p: float = Field(ge=0, le=1)
    delay: Duration


class OutageFault(_Strict):
    """With probability `p` per reading, the device loses readings for `duration`.

    offline: nothing is transmitted (no fCnt gap). lost: uplinks are transmitted but
    lost on the way, so each one still uses a frame counter (fCnt gap).
    """

    p: float = Field(ge=0, le=1)
    duration: Duration
    mode: Literal["offline", "lost"] = "offline"


class TransportFaults(_Strict):
    duplicate: DuplicateFault | None = None
    late: LateFault | None = None
    outage: OutageFault | None = None


class DeviceConfig(_Strict):
    dev_eui: DevEui
    name: str
    site: str
    interval: Duration
    signals: dict[str, SignalConfig] = Field(min_length=1)
    faults: TransportFaults = Field(default_factory=TransportFaults)


class BrokerConfig(_Strict):
    host: str = "localhost"
    port: int = 1883


class ApplicationConfig(_Strict):
    id: UUID
    name: str


class SimConfig(_Strict):
    seed: int | None = None
    broker: BrokerConfig = Field(default_factory=BrokerConfig)
    application: ApplicationConfig
    devices: list[DeviceConfig] = []

    @model_validator(mode="after")
    def _unique_dev_euis(self) -> Self:
        euis = [device.dev_eui for device in self.devices]
        if duplicates := sorted({eui for eui in euis if euis.count(eui) > 1}):
            raise ValueError(f"duplicate dev_eui: {', '.join(duplicates)}")
        return self


def load_config(path: Path) -> SimConfig:
    return SimConfig.model_validate(yaml.safe_load(path.read_text()))
