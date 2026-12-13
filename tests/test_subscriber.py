import json
import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from mqtt_lab.subscriber import (
    UPLINK_TOPIC,
    IngestStats,
    ReplayResult,
    SensorIds,
    StoreResult,
    UnknownSensorError,
    on_connect,
    on_message,
    publish_stats,
    replay_dead_letters,
    store_uplink,
)


class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn
        self.rowcount = 0
        self.result: list[tuple] = []

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc) -> None:
        pass

    def execute(self, query: str, params: tuple = ()) -> None:
        self.conn.calls.append((query, params))
        if query.startswith("SELECT id, payload FROM dead_letter"):
            self.result = self.conn.dead_letters
        elif query.startswith("SELECT id FROM sensor"):
            sensor_id = self.conn.sensors.get(params)
            self.result = [] if sensor_id is None else [(sensor_id,)]

    def executemany(self, query: str, params: list[tuple]) -> None:
        self.conn.calls.append((query, params))
        self.rowcount = (
            len(params) if self.conn.inserted is None else self.conn.inserted
        )

    def fetchone(self) -> tuple | None:
        return self.result[0] if self.result else None

    def fetchall(self) -> list[tuple]:
        return self.result


SENSORS = {("limmat-zurich", "temperature"): 1, ("limmat-zurich", "conductivity"): 2}


class FakeConn:
    def __init__(
        self,
        dead_letters: list[tuple[int, bytes]] = [],
        sensors: dict[tuple[str, str], int] = SENSORS,
        inserted: int | None = None,  # rows the insert reports; None = all
    ) -> None:
        self.calls: list[tuple[str, list[tuple] | tuple]] = []
        self.dead_letters = dead_letters
        self.sensors = dict(sensors)
        self.inserted = inserted

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)


def _lookups(conn: FakeConn) -> list:
    return [p for q, p in conn.calls if q.startswith("SELECT id FROM sensor")]


def _readings(conn: FakeConn) -> list:
    return [p for q, p in conn.calls if q.startswith("INSERT INTO reading")]


def _dead_letters(conn: FakeConn) -> list[tuple]:
    return [p for q, p in conn.calls if q.startswith("INSERT INTO dead_letter")]


def _message(payload: bytes, topic: str = "application/x/device/y/event/up"):
    return SimpleNamespace(topic=topic, payload=payload)


def test_store_uplink_inserts_one_row_per_signal(uplink_json):
    conn = FakeConn()

    stored = store_uplink(conn, json.dumps(uplink_json).encode(), SensorIds(conn))  # type: ignore[arg-type]

    measured_at = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
    [(query, params)] = [
        c for c in conn.calls if c[0].startswith("INSERT INTO reading")
    ]
    assert "ON CONFLICT DO NOTHING" in query
    assert "config_flags(%(sensor_id)s, %(time)s, %(value)s)" in query
    assert params == [
        {"time": measured_at, "sensor_id": 1, "value": 12.31},
        {"time": measured_at, "sensor_id": 2, "value": 352.0},
    ]
    assert stored == StoreResult(rows=2, inserted=2)


def test_on_message_dead_letters_invalid_json(caplog):
    conn = FakeConn()
    with caplog.at_level(logging.ERROR):
        on_message(
            None,
            None,
            _message(b"not json"),
            conn=conn,
            sensors=SensorIds(conn),
            stats=IngestStats(),
        )  # type: ignore[arg-type]
    [(topic, payload, reason, detail)] = _dead_letters(conn)
    assert (topic, payload, reason) == (
        "application/x/device/y/event/up",
        b"not json",
        "invalid_payload",
    )
    assert "Invalid JSON" in detail
    assert "dead-lettering uplink" in caplog.text


def test_on_message_dead_letters_uplink_without_site_tag(uplink_json):
    uplink_json["deviceInfo"]["tags"] = {}
    conn = FakeConn()
    on_message(
        None,
        None,
        _message(json.dumps(uplink_json).encode()),
        conn=conn,
        sensors=SensorIds(conn),
        stats=IngestStats(),
    )  # type: ignore[arg-type]
    [(_, _, reason, detail)] = _dead_letters(conn)
    assert reason == "unmappable"
    assert "site" in detail
    assert _readings(conn) == []


def test_on_message_stores_valid_uplink(uplink_json):
    conn = FakeConn()
    on_message(
        None,
        None,
        _message(json.dumps(uplink_json).encode()),
        conn=conn,
        sensors=SensorIds(conn),
        stats=IngestStats(),
    )  # type: ignore[arg-type]
    assert len(_readings(conn)) == 1
    assert _dead_letters(conn) == []


def test_on_connect_subscribes_with_qos_1():
    subscriptions = []
    client = SimpleNamespace(
        subscribe=lambda topic, qos: subscriptions.append((topic, qos))
    )
    reason = SimpleNamespace(is_failure=False)

    on_connect(client, None, None, reason, None)  # type: ignore[arg-type]

    assert subscriptions == [(UPLINK_TOPIC, 1)]
    assert UPLINK_TOPIC == "application/+/device/+/event/up"


def test_on_connect_does_not_subscribe_on_failure():
    subscriptions = []
    client = SimpleNamespace(
        subscribe=lambda topic, qos: subscriptions.append((topic, qos))
    )
    reason = SimpleNamespace(is_failure=True)

    on_connect(client, None, None, reason, None)  # type: ignore[arg-type]

    assert subscriptions == []


def test_replay_deletes_accepted_and_updates_still_rejected(uplink_json):
    conn = FakeConn(dead_letters=[(1, json.dumps(uplink_json).encode()), (2, b"junk")])

    result = replay_dead_letters(conn)  # type: ignore[arg-type]

    assert result == ReplayResult(replayed=2, accepted=1, inserted=2)
    assert ("DELETE FROM dead_letter WHERE id = %s", (1,)) in conn.calls
    [(reason, detail, dead_letter_id)] = [
        p for q, p in conn.calls if q.startswith("UPDATE dead_letter")
    ]
    assert (reason, dead_letter_id) == ("invalid_payload", 2)
    assert "Invalid JSON" in detail


def test_replay_result_summary():
    assert ReplayResult(replayed=12, accepted=9, inserted=27).summary() == (
        "replayed 12: 9 accepted (27 rows inserted), 3 still rejected"
    )


def test_sensor_ids_caches_known_sensors():
    conn = FakeConn()
    sensors = SensorIds(conn)  # type: ignore[arg-type]
    assert sensors.resolve("limmat-zurich", "temperature") == 1
    assert sensors.resolve("limmat-zurich", "temperature") == 1
    assert len(_lookups(conn)) == 1


def test_sensor_ids_does_not_cache_unknown_sensors():
    conn = FakeConn()
    sensors = SensorIds(conn)  # type: ignore[arg-type]
    assert sensors.resolve("limmat-zurich", "turbidity") is None
    conn.sensors[("limmat-zurich", "turbidity")] = 3  # e.g. `just sync-sensors` ran
    assert sensors.resolve("limmat-zurich", "turbidity") == 3


def test_partial_uplink_stores_known_readings_and_dead_letters_the_uplink(uplink_json):
    uplink_json["object"]["values"]["turbidity"] = 3.0
    conn = FakeConn()

    on_message(
        None,
        None,
        _message(json.dumps(uplink_json).encode()),
        conn=conn,
        sensors=SensorIds(conn),
        stats=IngestStats(),
    )  # type: ignore[arg-type]

    [rows] = _readings(conn)
    assert [(row["sensor_id"], row["value"]) for row in rows] == [
        (1, 12.31),
        (2, 352.0),
    ]
    [(_, _, reason, detail)] = _dead_letters(conn)
    assert reason == "unknown_sensor"
    assert "limmat-zurich/turbidity" in detail
    assert "limmat-zurich/temperature" not in detail


def test_all_unknown_uplink_inserts_nothing(uplink_json):
    conn = FakeConn(sensors={})
    with pytest.raises(UnknownSensorError):
        store_uplink(conn, json.dumps(uplink_json).encode(), SensorIds(conn))  # type: ignore[arg-type]
    assert _readings(conn) == []


def test_on_message_counts_uplinks_inserted_and_duplicate_rows(uplink_json):
    payload = json.dumps(uplink_json).encode()
    conn, stats = FakeConn(), IngestStats()

    on_message(
        None, None, _message(payload), conn=conn, sensors=SensorIds(conn), stats=stats
    )  # type: ignore[arg-type]
    conn.inserted = 0  # the same uplink again: both rows hit the primary key
    on_message(
        None, None, _message(payload), conn=conn, sensors=SensorIds(conn), stats=stats
    )  # type: ignore[arg-type]

    assert stats == IngestStats(uplinks=2, rejected=0, inserted=2, duplicate=2)


def test_on_message_counts_rejected_uplinks():
    conn, stats = FakeConn(), IngestStats()
    on_message(
        None,
        None,
        _message(b"not json"),
        conn=conn,
        sensors=SensorIds(conn),
        stats=stats,
    )  # type: ignore[arg-type]
    assert stats == IngestStats(uplinks=1, rejected=1)


def test_publish_stats_sends_the_ingest_counters_with_qos_0():
    sent = []
    client = SimpleNamespace(
        publish=lambda topic, payload, qos: sent.append((topic, payload, qos))
    )

    publish_stats(client, IngestStats(uplinks=3, rejected=1, inserted=4, duplicate=2))  # type: ignore[arg-type]

    [(topic, payload, qos)] = sent
    assert (topic, qos) == ("lab/stats/ingest", 0)
    assert json.loads(payload) == {
        "uplinks": 3,
        "rejected": 1,
        "inserted": 4,
        "duplicate": 2,
    }
