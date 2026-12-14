"""Sensor metadata: `sensors.yaml`, validated with pydantic, and its sync into the DB."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple, Self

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
    drift_window: Duration | None = None  # whole days, at least 2
    max_drift: float | None = Field(default=None, gt=0)  # unit per day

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
        if (self.drift_window is None) != (self.max_drift is None):
            raise ValueError("set drift_window and max_drift together")
        if self.drift_window is not None and (
            self.drift_window < timedelta(days=2)
            or self.drift_window % timedelta(days=1)
        ):
            raise ValueError("drift_window must be a whole number of days, at least 2")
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


class PeriodRow(NamedTuple):
    """One validity period as stored in sensor_config (NULL bound = unbounded)."""

    lower: datetime | None
    upper: datetime | None
    unit: str
    valid_min: float | None
    valid_max: float | None
    expected_interval: timedelta | None
    max_rate: float | None
    flatline_window: timedelta | None
    flatline_tolerance: float | None
    drift_window: timedelta | None
    max_drift: float | None


def period_rows(sensor: SensorEntry) -> list[PeriodRow]:
    return [
        PeriodRow(
            lower,
            upper,
            c.unit,
            c.valid_min,
            c.valid_max,
            c.expected_interval,
            c.max_rate,
            c.flatline_window,
            c.flatline_tolerance,
            c.drift_window,
            c.max_drift,
        )
        for lower, upper, c in sensor.periods()
    ]


class PeriodConflict(ValueError):
    """The file would change a stored period; stored periods are append-only."""


@dataclass
class PeriodPlan:
    close_at: datetime | None = None  # new upper bound for the stored open period
    append: list[PeriodRow] = field(default_factory=list)
    changed: bool = False
    recheck_from: datetime | None = None  # with changed: None = all readings


def plan_periods(stored: list[PeriodRow], wanted: list[PeriodRow]) -> PeriodPlan:
    """What to write so the DB matches the file, without changing stored periods.

    Allowed: appending periods, and closing the stored open period (its upper bound
    goes from unbounded to the next period's start or retired_at).
    """
    if len(wanted) < len(stored):
        raise PeriodConflict(
            f"{len(stored)} periods stored, the file has only {len(wanted)}"
        )
    close_at = None
    for i, (have, want) in enumerate(zip(stored, wanted)):
        closing = (
            i == len(stored) - 1
            and have.upper is None
            and want.upper is not None
            and have._replace(upper=want.upper) == want
        )
        if closing:
            close_at = want.upper
        elif have != want:
            start = have.lower.isoformat() if have.lower else "-infinity"
            raise PeriodConflict(
                f"stored period starting {start} differs from the file; "
                "stored periods are append-only"
            )
    append = wanted[len(stored) :]
    if close_at is not None:
        return PeriodPlan(close_at, append, changed=True, recheck_from=close_at)
    if append:
        return PeriodPlan(append=append, changed=True, recheck_from=append[0].lower)
    return PeriodPlan()


@dataclass
class SyncResult:
    sensors: int
    new: int
    appended: int
    flags_changed: int
    not_in_file: list[tuple[str, str]]

    def summary(self) -> str:
        missing = ", ".join(f"{s}/{g}" for s, g in self.not_in_file) or "none"
        return (
            f"{self.sensors} sensors ({self.new} new), "
            f"{self.appended} config periods appended, "
            f"{self.flags_changed} flags changed by recheck; not in file: {missing}"
        )


_UPSERT_SENSOR = (
    "INSERT INTO sensor (site, signal) VALUES (%s, %s) "
    "ON CONFLICT (site, signal) DO UPDATE SET site = EXCLUDED.site "  # no-op, so RETURNING has the id
    "RETURNING id, xmax = 0"  # xmax = 0: the row was inserted, not updated
)
_INSERT_CONFIG = (
    "INSERT INTO sensor_config (sensor_id, period, unit, valid_min, valid_max, "
    "expected_interval, max_rate, flatline_window, flatline_tolerance, "
    "drift_window, max_drift) "
    "VALUES (%s, tstzrange(%s, %s), %s, %s, %s, %s, %s, %s, %s, %s, %s)"  # NULL bound = unbounded
)
_SELECT_PERIODS = (
    "SELECT lower(period), upper(period), unit, valid_min, valid_max, "
    "expected_interval, max_rate, flatline_window, flatline_tolerance, "
    "drift_window, max_drift "
    "FROM sensor_config WHERE sensor_id = %s ORDER BY lower(period) NULLS FIRST"
)
_CLOSE_PERIOD = (
    "UPDATE sensor_config SET period = tstzrange(lower(period), %s) "
    "WHERE sensor_id = %s AND upper_inf(period)"
)
# Recompute the config-based bits (1 out_of_range, 2 no_config) from `since` onwards;
# other bits stay. rowcount = flags that actually changed.
_RECHECK = (
    "UPDATE reading SET flag = (flag & ~3) | config_flags(sensor_id, time, value) "
    "WHERE sensor_id = %(sensor_id)s "
    "AND time >= coalesce(%(since)s, '-infinity'::timestamptz) "
    "AND flag <> ((flag & ~3) | config_flags(sensor_id, time, value))"
)
# Spike bits (4) depend on max_rate, so a new period re-evaluates them too.
# Returns the number of flags changed.
_SPIKE_RECHECK = (
    "SELECT spike_check(coalesce(%(since)s, '-infinity'::timestamptz), "
    "'infinity', %(sensor_id)s)"
)
# Flatline bits (8) depend on the window thresholds too. flatline_check() also
# rechecks readings up to flatline_reach() before `since`: windows after it reach back.
# Returns the number of flags changed.
_FLATLINE_RECHECK = (
    "SELECT flatline_check(coalesce(%(since)s, '-infinity'::timestamptz), "
    "'infinity', %(sensor_id)s)"
)
# Rollups refresh automatically only inside their 1-day policy window, so after a
# recheck they are refreshed from its start (NULL = from the beginning), moved back by
# flatline_reach() (the flatline recheck reaches back that far) and rounded down to the
# full hour: a refresh recomputes only buckets entirely inside its window. Must run
# outside a transaction. Once raw retention exists, the start must be capped at the
# retention cutoff: refreshing over dropped raw data deletes those rollup buckets.
_REFRESH_ROLLUPS = (
    "CALL refresh_continuous_aggregate('reading_5m', "
    "time_bucket('1 hour', %s::timestamptz - flatline_reach()), NULL)",
    "CALL refresh_continuous_aggregate('reading_1h', "
    "time_bucket('1 hour', %s::timestamptz - flatline_reach()), NULL)",
)


def _earliest(times: list[datetime | None]) -> datetime | None:
    """Earliest time; None (= from the beginning) wins."""
    return None if None in times else min(t for t in times if t is not None)


def sync_sensors(conn: psycopg.Connection, sensors: SensorsFile) -> SyncResult:
    """Append the file's new periods and recheck affected flags, then refresh the rollups.

    Stored periods are never changed (only the open one may be closed); any other
    difference raises PeriodConflict and rolls everything back. Sensors in the DB
    but not in the file are left unchanged and reported. Rollups are refreshed after
    the commit, from the earliest recheck.
    """
    new = appended = flags_changed = 0
    recheck_starts: list[datetime | None] = []
    with conn.transaction(), conn.cursor() as cur:
        for sensor in sensors.sensors:
            cur.execute(_UPSERT_SENSOR, (sensor.site, sensor.signal))
            row = cur.fetchone()
            assert row is not None  # RETURNING always yields the row
            sensor_id, inserted = row
            new += inserted
            cur.execute(_SELECT_PERIODS, (sensor_id,))
            stored = [PeriodRow(*r) for r in cur.fetchall()]
            try:
                plan = plan_periods(stored, period_rows(sensor))
            except PeriodConflict as e:
                raise PeriodConflict(f"{sensor.site}/{sensor.signal}: {e}") from e
            if plan.close_at is not None:
                cur.execute(_CLOSE_PERIOD, (plan.close_at, sensor_id))
            cur.executemany(_INSERT_CONFIG, [(sensor_id, *p) for p in plan.append])
            appended += len(plan.append)
            if plan.changed:  # after close/append, so the checks see the new periods
                params = {"sensor_id": sensor_id, "since": plan.recheck_from}
                cur.execute(_RECHECK, params)
                flags_changed += cur.rowcount
                for check in (_SPIKE_RECHECK, _FLATLINE_RECHECK):
                    cur.execute(check, params)
                    row = cur.fetchone()
                    assert row is not None  # SELECT always yields one row
                    flags_changed += row[0]
                recheck_starts.append(plan.recheck_from)
        cur.execute("SELECT site, signal FROM sensor ORDER BY site, signal")
        listed = {(s.site, s.signal) for s in sensors.sensors}
        not_in_file = [row for row in cur.fetchall() if row not in listed]
    # After the commit: refresh_continuous_aggregate refuses transactions.
    if recheck_starts:
        with conn.cursor() as cur:
            for statement in _REFRESH_ROLLUPS:
                cur.execute(statement, (_earliest(recheck_starts),))
    return SyncResult(len(sensors.sensors), new, appended, flags_changed, not_in_file)
