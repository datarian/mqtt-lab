import json
import logging
from datetime import UTC, datetime
from types import SimpleNamespace

from mqtt_lab.subscriber import (
    UPLINK_TOPIC,
    ReplayResult,
    on_connect,
    on_message,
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

    def executemany(self, query: str, params: list[tuple]) -> None:
        self.conn.calls.append((query, params))
        self.rowcount = len(params)

    def fetchall(self) -> list[tuple]:
        return self.result


class FakeConn:
    def __init__(self, dead_letters: list[tuple[int, bytes]] = []) -> None:
        self.calls: list[tuple[str, list[tuple] | tuple]] = []
        self.dead_letters = dead_letters

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)


def _dead_letters(conn: FakeConn) -> list[tuple]:
    return [p for q, p in conn.calls if q.startswith("INSERT INTO dead_letter")]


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


def test_on_message_dead_letters_invalid_json(caplog):
    conn = FakeConn()
    with caplog.at_level(logging.ERROR):
        on_message(None, None, _message(b"not json"), conn=conn)  # type: ignore[arg-type]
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
    on_message(None, None, _message(json.dumps(uplink_json).encode()), conn=conn)  # type: ignore[arg-type]
    [(_, _, reason, detail)] = _dead_letters(conn)
    assert reason == "unmappable"
    assert "site" in detail
    assert not any(q.startswith("INSERT INTO reading") for q, _ in conn.calls)


def test_on_message_stores_valid_uplink(uplink_json):
    conn = FakeConn()
    on_message(None, None, _message(json.dumps(uplink_json).encode()), conn=conn)  # type: ignore[arg-type]
    assert len(conn.calls) == 1
    assert conn.calls[0][0].startswith("INSERT INTO reading")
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
