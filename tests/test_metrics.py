from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from mqtt_lab.metrics import metric_rows, on_connect, on_message, parse_sys_value


class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc) -> None:
        pass

    def executemany(self, query: str, params_seq: list[tuple]) -> None:
        self.conn.queries.append(query)
        self.conn.rows.extend(params_seq)


class FakeConn:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.rows: list[tuple] = []

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)


def _msg(topic: str, payload: bytes) -> SimpleNamespace:
    return SimpleNamespace(topic=topic, payload=payload)


@pytest.mark.parametrize(
    ("payload", "value"),
    [
        (b"45701", 45701.0),
        (b"0.06", 0.06),
        (b"19010 seconds", 19010.0),
        (b"mosquitto version 2.1.4", None),
        (b"", None),
    ],
)
def test_parse_sys_value(payload, value):
    assert parse_sys_value(payload) == value


def test_sys_message_becomes_one_broker_row():
    assert metric_rows("$SYS/broker/publish/messages/dropped", b"3") == [
        ("broker", "publish/messages/dropped", 3.0)
    ]


def test_sys_names_keep_their_spaces():
    assert metric_rows("$SYS/broker/retained messages/count", b"56") == [
        ("broker", "retained messages/count", 56.0)
    ]


def test_non_numeric_sys_value_gives_no_rows():
    assert metric_rows("$SYS/broker/version", b"mosquitto version 2.1.4") == []


def test_stats_message_gives_one_row_per_counter():
    assert metric_rows("lab/stats/sim", b'{"published": 10, "acked": 9}') == [
        ("sim", "published", 10.0),
        ("sim", "acked", 9.0),
    ]


@pytest.mark.parametrize(
    "payload",
    [b"not json", b"[1, 2]", b'{"published": -1}', b'{"published": "many"}'],
)
def test_invalid_stats_are_rejected(payload):
    with pytest.raises(ValidationError):
        metric_rows("lab/stats/sim", payload)


def test_on_message_inserts_the_rows():
    conn = FakeConn()
    on_message(None, None, _msg("lab/stats/ingest", b'{"inserted": 5}'), conn=conn)
    assert conn.rows == [("ingest", "inserted", 5.0)]
    assert conn.queries[0].startswith("INSERT INTO metric")


def test_on_message_writes_nothing_for_non_numeric_sys_values():
    conn = FakeConn()
    on_message(None, None, _msg("$SYS/broker/version", b"mosquitto 2"), conn=conn)
    assert conn.queries == []


def test_on_message_skips_invalid_stats(caplog):
    conn = FakeConn()
    on_message(None, None, _msg("lab/stats/sim", b"oops"), conn=conn)
    assert conn.queries == []
    assert "skipping invalid stats on lab/stats/sim" in caplog.text


def test_on_connect_subscribes_to_sys_and_stats():
    calls = []
    client = SimpleNamespace(subscribe=lambda topic, qos: calls.append((topic, qos)))
    on_connect(client, None, None, SimpleNamespace(is_failure=False), None)
    assert calls == [("$SYS/broker/#", 0), ("lab/stats/+", 0)]


def test_on_connect_does_not_subscribe_on_failure():
    calls = []
    client = SimpleNamespace(subscribe=lambda topic, qos: calls.append((topic, qos)))
    on_connect(client, None, None, SimpleNamespace(is_failure=True), None)
    assert calls == []
