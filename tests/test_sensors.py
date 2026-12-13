from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from mqtt_lab.sensors import (
    PeriodConflict,
    PeriodPlan,
    PeriodRow,
    SensorEntry,
    SensorsFile,
    SyncResult,
    load_sensors,
    period_rows,
    plan_periods,
    sync_sensors,
)
from mqtt_lab.sim.config import load_config

ROOT = Path(__file__).parent.parent
T1 = datetime(2026, 12, 20, tzinfo=UTC)
T2 = datetime(2027, 1, 1, tzinfo=UTC)


def _config(**overrides) -> dict:
    return {"unit": "degC"} | overrides


def _sensor(*configs: dict, **overrides) -> dict:
    return {
        "site": "s",
        "signal": "temperature",
        "configs": list(configs) or [_config()],
    } | overrides


def test_repo_sensors_file_covers_every_simulated_signal():
    sensors = load_sensors(ROOT / "sensors.yaml")
    sim = load_config(ROOT / "sim.yaml")
    simulated = {(d.site, signal) for d in sim.devices for signal in d.signals}
    assert {(s.site, s.signal) for s in sensors.sensors} == simulated


def test_load_sensors_parses_yaml_timestamps_as_aware(tmp_path):
    path = tmp_path / "sensors.yaml"
    path.write_text(
        "sensors:\n"
        "  - site: s\n"
        "    signal: ph\n"
        "    configs:\n"
        "      - unit: pH\n"
        "      - valid_from: 2026-12-20T00:00:00Z\n"
        "        unit: pH\n"
    )
    assert load_sensors(path).sensors[0].configs[1].valid_from == T1


def test_durations_parse_and_thresholds_are_optional():
    entry = SensorEntry.model_validate(
        _sensor(
            _config(
                expected_interval="60s", flatline_window="2h", flatline_tolerance=0.01
            )
        )
    )
    config = entry.configs[0]
    assert config.expected_interval == timedelta(seconds=60)
    assert config.flatline_window == timedelta(hours=2)
    assert config.valid_min is None and config.max_rate is None


def test_single_config_is_one_unbounded_period():
    entry = SensorEntry.model_validate(_sensor())
    assert entry.periods() == [(None, None, entry.configs[0])]


def test_configs_chain_and_retired_at_closes_the_last_period():
    entry = SensorEntry.model_validate(
        _sensor(_config(), _config(valid_from=T1, valid_max=35), retired_at=T2)
    )
    first, second = entry.configs
    assert entry.periods() == [(None, T1, first), (T1, T2, second)]


@pytest.mark.parametrize(
    "sensor, message",
    [
        (_sensor(_config(), _config()), "only the first config may omit valid_from"),
        (_sensor(_config(valid_from=T2), _config(valid_from=T1)), "must increase"),
        (_sensor(_config(valid_from=T1), _config(valid_from=T1)), "must increase"),
        (_sensor(_config(valid_from=T2), retired_at=T1), "must increase"),
        (_sensor(_config(valid_min=10, valid_max=5)), "valid_min must not exceed"),
        (
            _sensor(_config(flatline_window="2h")),
            "flatline_window and flatline_tolerance",
        ),
        (_sensor(_config(max_rate=0)), "greater than 0"),
        (_sensor(_config(valid_from="2026-12-20T00:00:00")), "timezone"),
        (_sensor(_config(unti="degC")), "unti"),
        (_sensor(configs=[]), "at least 1"),
    ],
)
def test_invalid_sensor_is_rejected(sensor, message):
    with pytest.raises(ValidationError, match=message):
        SensorEntry.model_validate(sensor)


def test_duplicate_sensor_is_rejected():
    with pytest.raises(ValidationError, match="duplicate sensor: s/temperature"):
        SensorsFile.model_validate({"sensors": [_sensor(), _sensor()]})


def _row(lower=None, upper=None, **thresholds) -> PeriodRow:
    return PeriodRow(lower, upper, "degC", None, 40.0, None, None, None, None)._replace(
        **thresholds
    )


def test_period_rows_follow_the_configs():
    entry = SensorEntry.model_validate(
        _sensor(_config(valid_max=40), _config(valid_from=T1, valid_max=35, max_rate=1))
    )
    assert period_rows(entry) == [
        _row(None, T1),
        _row(T1, None, valid_max=35.0, max_rate=1.0),
    ]


def test_identical_periods_change_nothing():
    stored = [_row(None, T1), _row(T1, None, valid_max=35.0)]
    assert plan_periods(stored, list(stored)) == PeriodPlan()


def test_first_sync_appends_everything_and_rechecks_all_readings():
    wanted = [_row(None, T1), _row(T1, None)]
    assert plan_periods([], wanted) == PeriodPlan(
        append=wanted, changed=True, recheck_from=None
    )


def test_new_period_closes_the_open_one_and_rechecks_from_its_start():
    new = _row(T1, None, valid_max=35.0)
    assert plan_periods([_row(None, None)], [_row(None, T1), new]) == PeriodPlan(
        close_at=T1, append=[new], changed=True, recheck_from=T1
    )


def test_retiring_closes_the_open_period():
    assert plan_periods([_row(None, None)], [_row(None, T2)]) == PeriodPlan(
        close_at=T2, changed=True, recheck_from=T2
    )


@pytest.mark.parametrize(
    "stored, wanted",
    [
        # threshold changed in a closed period
        (
            [_row(None, T1), _row(T1, None)],
            [_row(None, T1, valid_max=35.0), _row(T1, None)],
        ),
        # threshold changed in the open period
        ([_row(None, None)], [_row(None, None, valid_max=35.0)]),
        # start moved
        ([_row(None, T1), _row(T1, None)], [_row(None, T2), _row(T2, None)]),
        # period removed
        ([_row(None, T1), _row(T1, None)], [_row(None, None)]),
        # un-retired
        ([_row(None, T2)], [_row(None, None)]),
        # closed period extended
        ([_row(None, T1)], [_row(None, T2)]),
        # closing the open period while also editing it
        ([_row(None, None)], [_row(None, T1, valid_max=35.0), _row(T1, None)]),
    ],
)
def test_changes_to_stored_periods_are_refused(stored, wanted):
    with pytest.raises(PeriodConflict):
        plan_periods(stored, wanted)


class FakeCursor:
    """Records statements; emulates the sensor upsert and the sensor listing."""

    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn
        self.result: list[tuple] = []

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc) -> None:
        pass

    def execute(self, query: str, params: tuple = ()) -> None:
        assert self.conn.in_transaction, "statement outside the transaction"
        self.conn.statements.append((query, params))
        if query.startswith("INSERT INTO sensor ("):
            new = params not in self.conn.sensors
            sensor_id = self.conn.sensors.setdefault(params, len(self.conn.sensors) + 1)
            self.result = [(sensor_id, new)]
        elif query.startswith("SELECT site, signal FROM sensor"):
            self.result = sorted(self.conn.sensors)

    def executemany(self, query: str, params_seq: list[tuple]) -> None:
        for params in params_seq:
            self.execute(query, params)

    def fetchone(self) -> tuple:
        return self.result[0]

    def fetchall(self) -> list[tuple]:
        return self.result


class FakeConn:
    def __init__(self, sensors: tuple | list = ()) -> None:
        self.sensors = {key: i for i, key in enumerate(sensors, start=1)}
        self.statements: list[tuple[str, tuple]] = []
        self.in_transaction = False

    @contextmanager
    def transaction(self):
        self.in_transaction = True
        try:
            yield
        finally:
            self.in_transaction = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)


DELETE_CONFIGS = "DELETE FROM sensor_config WHERE sensor_id = %s"


def _config_rows(conn: FakeConn) -> list[tuple]:
    return [p for q, p in conn.statements if q.startswith("INSERT INTO sensor_config")]


def test_sync_writes_one_row_per_period_inside_a_transaction():
    conn = FakeConn()
    sensors = SensorsFile.model_validate(
        {
            "sensors": [
                _sensor(
                    _config(),
                    _config(valid_from=T1, valid_max=35, expected_interval="60s"),
                )
            ]
        }
    )

    result = sync_sensors(conn, sensors)  # FakeCursor asserts the transaction

    assert _config_rows(conn) == [
        (1, None, T1, "degC", None, None, None, None, None, None),
        (1, T1, None, "degC", None, 35.0, timedelta(seconds=60), None, None, None),
    ]
    assert result == SyncResult(sensors=1, new=1, periods=2, not_in_file=[])


def test_sync_replaces_the_periods_of_an_existing_sensor():
    conn = FakeConn(sensors=[("s", "temperature")])

    result = sync_sensors(conn, SensorsFile.model_validate({"sensors": [_sensor()]}))

    delete = conn.statements.index((DELETE_CONFIGS, (1,)))
    first_insert = next(
        i
        for i, (q, _) in enumerate(conn.statements)
        if q.startswith("INSERT INTO sensor_config")
    )
    assert delete < first_insert
    assert result.new == 0


def test_sync_leaves_sensors_missing_from_the_file_alone():
    conn = FakeConn(sensors=[("old-site", "ph")])  # id 1

    result = sync_sensors(conn, SensorsFile.model_validate({"sensors": [_sensor()]}))

    assert result.not_in_file == [("old-site", "ph")]
    assert (DELETE_CONFIGS, (1,)) not in conn.statements
    assert (DELETE_CONFIGS, (2,)) in conn.statements


def test_sync_result_summary():
    result = SyncResult(sensors=7, new=2, periods=9, not_in_file=[("old", "ph")])
    assert result.summary() == (
        "7 sensors (2 new), 9 config periods written; not in file: old/ph"
    )
    assert SyncResult(1, 0, 1, []).summary().endswith("not in file: none")
