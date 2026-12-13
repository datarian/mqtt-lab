"""Sensor metadata: `sensors.yaml`, validated with pydantic, and its sync into the DB."""

from datetime import datetime
from itertools import pairwise
from pathlib import Path
from typing import Self

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from mqtt_lab.sim.config import Duration


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SensorConfigEntry(_Strict):
    """Thresholds valid from `valid_from` until the next entry (or `retired_at`)."""

    valid_from: AwareDatetime | None = None  # only the first entry may omit it
    unit: str
    valid_min: float | None = None
    valid_max: float | None = None
    expected_interval: Duration | None = None
    max_rate: float | None = Field(default=None, gt=0)  # unit per minute
    flatline_window: Duration | None = None
    flatline_tolerance: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (
            self.valid_min is not None
            and self.valid_max is not None
            and self.valid_min > self.valid_max
        ):
            raise ValueError("valid_min must not exceed valid_max")
        if (self.flatline_window is None) != (self.flatline_tolerance is None):
            raise ValueError("set flatline_window and flatline_tolerance together")
        return self


Period = tuple[datetime | None, datetime | None, SensorConfigEntry]


class SensorEntry(_Strict):
    site: str
    signal: str
    configs: list[SensorConfigEntry] = Field(min_length=1)
    retired_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if any(c.valid_from is None for c in self.configs[1:]):
            raise ValueError("only the first config may omit valid_from")
        bounds = [c.valid_from for c in self.configs] + [self.retired_at]
        if any(a >= b for a, b in pairwise(b for b in bounds if b is not None)):
            raise ValueError(
                "valid_from must increase, and retired_at must come after the last valid_from"
            )
        return self

    def periods(self) -> list[Period]:
        """(lower, upper, config) per config; None = unbounded."""
        uppers = [c.valid_from for c in self.configs[1:]] + [self.retired_at]
        return [
            (c.valid_from, upper, c)
            for c, upper in zip(self.configs, uppers, strict=True)
        ]


class SensorsFile(_Strict):
    sensors: list[SensorEntry] = []

    @model_validator(mode="after")
    def _unique(self) -> Self:
        keys = [(s.site, s.signal) for s in self.sensors]
        if duplicates := sorted({k for k in keys if keys.count(k) > 1}):
            names = ", ".join(f"{site}/{signal}" for site, signal in duplicates)
            raise ValueError(f"duplicate sensor: {names}")
        return self


def load_sensors(path: Path) -> SensorsFile:
    return SensorsFile.model_validate(yaml.safe_load(path.read_text()))
