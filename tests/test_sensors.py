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
                expected_interval="60s",
                flatline_window="2h",
                flatline_tolerance=0.01,
                drift_window="3d",
                max_drift=0.5,
            )
        )
    )
    config = entry.configs[0]
    assert config.expected_interval == timedelta(seconds=60)
    assert config.flatline_window == timedelta(hours=2)
    assert config.drift_window == timedelta(days=3)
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
        (_sensor(_config(drift_window="3d")), "drift_window and max_drift"),
        (_sensor(_config(max_drift=1)), "drift_window and max_drift"),
        (
            _sensor(_config(drift_window="36h", max_drift=1)),
            "whole number of days, at least 2",
        ),
        (
            _sensor(_config(drift_window="1d", max_drift=1)),
            "whole number of days, at least 2",
        ),
        (_sensor(_config(drift_window="3d", max_drift=0)), "greater than 0"),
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
    return PeriodRow(
        lower, upper, "degC", None, 40.0, None, None, None, None, None, None
    )._replace(**thresholds)


def test_period_rows_follow_the_configs():
    entry = SensorEntry.model_validate(
        _sensor(
            _config(valid_max=40),
            _config(
                valid_from=T1,
                valid_max=35,
                max_rate=1,
                drift_window="3d",
                max_drift=0.5,
            ),
        )
    )
    assert period_rows(entry) == [
        _row(None, T1),
        _row(
            T1,
            None,
            valid_max=35.0,
            max_rate=1.0,
            drift_window=timedelta(days=3),
            max_drift=0.5,
        ),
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
    """Records statements; emulates upsert, period listing, sensor listing, rechecks."""

    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn
        self.result: list[tuple] = []
        self.rowcount = 0

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc) -> None:
        pass

    def execute(self, query: str, params: tuple | dict = ()) -> None:
        refresh = query.startswith("CALL refresh_continuous_aggregate")
        # refresh_continuous_aggregate refuses transactions; everything else is inside one
        assert self.conn.in_transaction != refresh, f"wrong transaction state: {query}"
        self.conn.statements.append((query, params))
        if query.startswith("INSERT INTO sensor ("):
            new = params not in self.conn.sensors
            sensor_id = self.conn.sensors.setdefault(params, len(self.conn.sensors) + 1)
            self.result = [(sensor_id, new)]
        elif query.startswith("SELECT lower(period)"):
            self.result = list(self.conn.periods.get(params[0], []))
        elif query.startswith("SELECT site, signal FROM sensor"):
            self.result = sorted(self.conn.sensors)
        elif query.startswith("UPDATE reading"):
            self.rowcount = self.conn.recheck_rowcount
        elif query.startswith("SELECT spike_check"):
            self.result = [(self.conn.spike_count,)]
        elif query.startswith("SELECT flatline_check"):
            self.result = [(self.conn.flatline_count,)]

    def executemany(self, query: str, params_seq: list[tuple]) -> None:
        for params in params_seq:
            self.execute(query, params)

    def fetchone(self) -> tuple:
        return self.result[0]

    def fetchall(self) -> list[tuple]:
        return self.result


class FakeConn:
    def __init__(
        self,
        sensors: tuple | list = (),
        periods: dict[int, list[PeriodRow]] | None = None,
        recheck_rowcount: int = 0,
        spike_count: int = 0,
        flatline_count: int = 0,
    ) -> None:
        self.sensors = {key: i for i, key in enumerate(sensors, start=1)}
        self.periods = periods or {}
        self.recheck_rowcount = recheck_rowcount
        self.spike_count = spike_count
        self.flatline_count = flatline_count
        self.statements: list[tuple[str, tuple | dict]] = []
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


def _kinds(conn: FakeConn) -> list[str]:
    """Statement kinds in order, e.g. ['upsert', 'periods', 'insert', 'recheck', 'spike', 'flatline', 'list']."""
    kinds = {
        "INSERT INTO sensor (": "upsert",
        "SELECT lower(period)": "periods",
        "UPDATE sensor_config": "close",
        "INSERT INTO sensor_config": "insert",
        "UPDATE reading": "recheck",
        "SELECT spike_check": "spike",
        "SELECT flatline_check": "flatline",
        "SELECT site, signal": "list",
        "CALL refresh_continuous_aggregate": "refresh",
    }
    return [
        next(kind for prefix, kind in kinds.items() if q.startswith(prefix))
        for q, _ in conn.statements
    ]


def _refreshes(conn: FakeConn) -> list[tuple[str, tuple | dict]]:
    """(aggregate, params) of each rollup refresh, in order."""
    return [(q.split("'")[1], p) for q, p in conn.statements if q.startswith("CALL")]


def _file(*sensors: dict) -> SensorsFile:
    return SensorsFile.model_validate({"sensors": list(sensors)})


def test_first_sync_appends_periods_and_rechecks_all_readings():
    conn = FakeConn(recheck_rowcount=5, spike_count=2, flatline_count=3)
    sensors = _file(
        _sensor(_config(valid_max=40), _config(valid_from=T1, valid_max=35))
    )

    result = sync_sensors(conn, sensors)  # FakeCursor asserts the transaction

    assert _kinds(conn) == [
        "upsert",
        "periods",
        "insert",
        "insert",
        "recheck",
        "spike",
        "flatline",
        "list",
        "refresh",
        "refresh",
    ]
    assert _refreshes(conn) == [("reading_5m", (None,)), ("reading_1h", (None,))]
    inserts = [
        p for q, p in conn.statements if q.startswith("INSERT INTO sensor_config")
    ]
    assert inserts == [
        (1, None, T1, "degC", None, 40.0, None, None, None, None, None, None),
        (1, T1, None, "degC", None, 35.0, None, None, None, None, None, None),
    ]
    rechecks = [
        p
        for q, p in conn.statements
        if q.startswith(("UPDATE reading", "SELECT spike", "SELECT flatline"))
    ]
    assert rechecks == [{"sensor_id": 1, "since": None}] * 3
    assert result == SyncResult(
        sensors=1, new=1, appended=2, flags_changed=10, not_in_file=[]
    )


def test_unchanged_sync_writes_nothing():
    stored = period_rows(SensorEntry.model_validate(_sensor()))
    conn = FakeConn(sensors=[("s", "temperature")], periods={1: stored})

    result = sync_sensors(conn, _file(_sensor()))

    assert _kinds(conn) == ["upsert", "periods", "list"]
    assert result == SyncResult(
        sensors=1, new=0, appended=0, flags_changed=0, not_in_file=[]
    )


def test_new_period_closes_the_open_one_then_rechecks_from_its_start():
    stored = period_rows(SensorEntry.model_validate(_sensor()))
    conn = FakeConn(
        sensors=[("s", "temperature")],
        periods={1: stored},
        recheck_rowcount=3,
        spike_count=1,
        flatline_count=2,
    )

    result = sync_sensors(
        conn, _file(_sensor(_config(), _config(valid_from=T1, valid_max=35)))
    )

    assert _kinds(conn) == [
        "upsert",
        "periods",
        "close",
        "insert",
        "recheck",
        "spike",
        "flatline",
        "list",
        "refresh",
        "refresh",
    ]
    assert _refreshes(conn) == [("reading_5m", (T1,)), ("reading_1h", (T1,))]
    [close] = [p for q, p in conn.statements if q.startswith("UPDATE sensor_config")]
    assert close == (T1, 1)
    rechecks = [
        p
        for q, p in conn.statements
        if q.startswith(("UPDATE reading", "SELECT spike", "SELECT flatline"))
    ]
    assert rechecks == [{"sensor_id": 1, "since": T1}] * 3
    assert (result.appended, result.flags_changed) == (1, 6)


def test_rollups_are_refreshed_once_from_the_earliest_recheck():
    stored = period_rows(SensorEntry.model_validate(_sensor()))
    conn = FakeConn(
        sensors=[("s", "temperature"), ("s", "ph")], periods={1: stored, 2: stored}
    )
    later = _sensor(_config(), _config(valid_from=T2))
    earlier = _sensor(_config(), _config(valid_from=T1), signal="ph")

    sync_sensors(conn, _file(later, earlier))

    assert _refreshes(conn) == [("reading_5m", (T1,)), ("reading_1h", (T1,))]


def test_a_new_sensor_makes_the_refresh_start_at_the_beginning():
    stored = period_rows(SensorEntry.model_validate(_sensor()))
    conn = FakeConn(sensors=[("s", "temperature")], periods={1: stored})
    changed = _sensor(_config(), _config(valid_from=T1))
    new = _sensor(signal="ph")

    sync_sensors(conn, _file(changed, new))

    assert _refreshes(conn) == [("reading_5m", (None,)), ("reading_1h", (None,))]


def test_conflict_names_the_sensor_and_writes_nothing_more():
    stored = period_rows(SensorEntry.model_validate(_sensor()))
    conn = FakeConn(sensors=[("s", "temperature")], periods={1: stored})

    with pytest.raises(
        PeriodConflict, match="s/temperature: stored period starting -infinity"
    ):
        sync_sensors(conn, _file(_sensor(_config(valid_max=35))))

    assert _kinds(conn) == ["upsert", "periods"]
    assert not conn.in_transaction  # the transaction block was left (rolled back)


def test_sync_leaves_sensors_missing_from_the_file_alone():
    conn = FakeConn(sensors=[("old-site", "ph")])  # id 1

    result = sync_sensors(conn, _file(_sensor()))

    assert result.not_in_file == [("old-site", "ph")]
    assert all(
        p[0] != 1 for q, p in conn.statements if q.startswith("SELECT lower(period)")
    )


def test_sync_result_summary():
    result = SyncResult(7, 2, 1, 41, [("old", "ph")])
    assert result.summary() == (
        "7 sensors (2 new), 1 config periods appended, 41 flags changed by recheck; "
        "not in file: old/ph"
    )
    assert SyncResult(1, 0, 0, 0, []).summary().endswith("not in file: none")


def test_refreshes_start_at_the_full_hour_before_the_flatline_reach():
    # flatline windows after the recheck start reach back up to flatline_reach();
    # refresh_continuous_aggregate skips buckets only partly inside its window
    stored = period_rows(SensorEntry.model_validate(_sensor()))
    conn = FakeConn(sensors=[("s", "temperature")], periods={1: stored})

    sync_sensors(conn, _file(_sensor(_config(), _config(valid_from=T1))))

    refresh_calls = [q for q, _ in conn.statements if q.startswith("CALL")]
    assert len(refresh_calls) == 2
    assert all(
        "time_bucket('1 hour', %s::timestamptz - flatline_reach())" in q
        for q in refresh_calls
    )
