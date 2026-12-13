"""Sensor metadata: `sensors.yaml`, validated with pydantic, and its sync into the DB."""

from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from typing import Self

import psycopg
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


@dataclass
class SyncResult:
    sensors: int
    new: int
    periods: int
    not_in_file: list[tuple[str, str]]

    def summary(self) -> str:
        missing = ", ".join(f"{s}/{g}" for s, g in self.not_in_file) or "none"
        return (
            f"{self.sensors} sensors ({self.new} new), "
            f"{self.periods} config periods written; not in file: {missing}"
        )


_UPSERT_SENSOR = (
    "INSERT INTO sensor (site, signal) VALUES (%s, %s) "
    "ON CONFLICT (site, signal) DO UPDATE SET site = EXCLUDED.site "  # no-op, so RETURNING has the id
    "RETURNING id, xmax = 0"  # xmax = 0: the row was inserted, not updated
)
_INSERT_CONFIG = (
    "INSERT INTO sensor_config (sensor_id, period, unit, valid_min, valid_max, "
    "expected_interval, max_rate, flatline_window, flatline_tolerance) "
    "VALUES (%s, tstzrange(%s, %s), %s, %s, %s, %s, %s, %s, %s)"  # NULL bound = unbounded
)


def sync_sensors(conn: psycopg.Connection, sensors: SensorsFile) -> SyncResult:
    """Make the listed sensors' periods match the file, in one transaction.

    Sensors in the DB but not in the file are left unchanged and reported.
    """
    new = periods = 0
    with conn.transaction(), conn.cursor() as cur:
        for sensor in sensors.sensors:
            cur.execute(_UPSERT_SENSOR, (sensor.site, sensor.signal))
            row = cur.fetchone()
            assert row is not None  # RETURNING always yields the row
            sensor_id, inserted = row
            new += inserted
            cur.execute("DELETE FROM sensor_config WHERE sensor_id = %s", (sensor_id,))
            rows = [
                (
                    sensor_id,
                    lower,
                    upper,
                    c.unit,
                    c.valid_min,
                    c.valid_max,
                    c.expected_interval,
                    c.max_rate,
                    c.flatline_window,
                    c.flatline_tolerance,
                )
                for lower, upper, c in sensor.periods()
            ]
            cur.executemany(_INSERT_CONFIG, rows)
            periods += len(rows)
        cur.execute("SELECT site, signal FROM sensor ORDER BY site, signal")
        listed = {(s.site, s.signal) for s in sensors.sensors}
        not_in_file = [row for row in cur.fetchall() if row not in listed]
    return SyncResult(len(sensors.sensors), new, periods, not_in_file)
