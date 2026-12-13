import json
import logging
from datetime import UTC, datetime
from types import SimpleNamespace

from mqtt_lab.subscriber import UPLINK_TOPIC, on_connect, on_message, store_uplink


class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn
        self.rowcount = 0

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc) -> None:
        pass

    def executemany(self, query: str, params: list[tuple]) -> None:
        self.conn.calls.append((query, params))
        self.rowcount = len(params)


class FakeConn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[tuple]]] = []

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)


def _message(payload: bytes, topic: str = "application/x/device/y/event/up"):
    return SimpleNamespace(topic=topic, payload=payload)


def test_store_uplink_inserts_one_row_per_signal(uplink_json):
    conn = FakeConn()

    inserted = store_uplink(conn, json.dumps(uplink_json).encode())  # type: ignore[arg-type]

    measured_at = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
    query, params = conn.calls[0]
    assert "ON CONFLICT DO NOTHING" in query
    assert params == [
        (measured_at, "limmat-zurich", "temperature", 12.31),
        (measured_at, "limmat-zurich", "conductivity", 352.0),
    ]
    assert inserted == 2


def test_on_message_skips_invalid_json(caplog):
    conn = FakeConn()
    with caplog.at_level(logging.ERROR):
        on_message(None, None, _message(b"not json"), conn=conn)  # type: ignore[arg-type]
    assert conn.calls == []
    assert "skipping uplink" in caplog.text


def test_on_message_skips_uplink_without_site_tag(uplink_json, caplog):
    uplink_json["deviceInfo"]["tags"] = {}
    conn = FakeConn()
    with caplog.at_level(logging.ERROR):
        on_message(None, None, _message(json.dumps(uplink_json).encode()), conn=conn)  # type: ignore[arg-type]
    assert conn.calls == []
    assert "site" in caplog.text


def test_on_message_stores_valid_uplink(uplink_json):
    conn = FakeConn()
    on_message(None, None, _message(json.dumps(uplink_json).encode()), conn=conn)  # type: ignore[arg-type]
    assert len(conn.calls) == 1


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
