"""Ingest: ChirpStack uplink events from MQTT -> `reading`; rejects -> `dead_letter`."""

import functools
from dataclasses import asdict, dataclass
import logging
from typing import NamedTuple

import paho.mqtt.client as mqtt
import psycopg
from paho.mqtt.enums import CallbackAPIVersion
from pydantic import ValidationError

from mqtt_lab.mapping import MappingError, to_readings
from mqtt_lab.models import STATS_PREFIX, ClientStats, UplinkEvent

log = logging.getLogger(__name__)

UPLINK_TOPIC = "application/+/device/+/event/up"  # all applications, all devices

_INSERT = (
    "INSERT INTO reading (time, sensor_id, value, flag) "
    "VALUES (%(time)s, %(sensor_id)s, %(value)s, "
    "config_flags(%(sensor_id)s, %(time)s, %(value)s)) "  # quality bits, see migration
    "ON CONFLICT DO NOTHING"  # idempotent: duplicates hit the primary key
)
_INSERT_DEAD_LETTER = (
    "INSERT INTO dead_letter (topic, payload, reason, detail) VALUES (%s, %s, %s, %s)"
)


class UnknownSensorError(Exception):
    """The uplink has readings for (site, signal) pairs missing from `sensor`."""


# Errors caused by the message itself. Anything else (e.g. DB errors) propagates.
REJECTIONS = (ValidationError, MappingError, UnknownSensorError)


def rejection_reason(e: Exception) -> str:
    if isinstance(e, ValidationError):
        return "invalid_payload"
    return "unknown_sensor" if isinstance(e, UnknownSensorError) else "unmappable"


class SensorIds:
    """(site, signal) -> sensor.id. Known sensors are cached; unknown ones are looked
    up again each time, so a later `just sync-sensors` works without a restart."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn
        self._ids: dict[tuple[str, str], int] = {}

    def resolve(self, site: str, signal: str) -> int | None:
        key = (site, signal)
        if key not in self._ids:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM sensor WHERE site = %s AND signal = %s", key
                )
                row = cur.fetchone()
            if row is None:
                return None
            self._ids[key] = row[0]
        return self._ids[key]


class StoreResult(NamedTuple):
    rows: int  # reading rows of known sensors
    inserted: int  # rows actually inserted; the rest were duplicates


def store_uplink(
    conn: psycopg.Connection, payload: bytes | bytearray, sensors: SensorIds
) -> StoreResult:
    """Insert one row per known signal; returns rows attempted and inserted.

    Readings of unknown sensors are not stored; after the known ones are, the uplink
    is rejected with UnknownSensorError so it ends up in `dead_letter` for replay.
    """
    rows, unknown = [], []
    for r in to_readings(UplinkEvent.model_validate_json(payload)):
        sensor_id = sensors.resolve(r.site, r.signal)
        if sensor_id is None:
            unknown.append(f"{r.site}/{r.signal}")
        else:
            rows.append({"time": r.time, "sensor_id": sensor_id, "value": r.value})
    inserted = 0
    if rows:
        with conn.cursor() as cur:
            cur.executemany(_INSERT, rows)
            inserted = cur.rowcount
    if unknown:
        raise UnknownSensorError(f"unknown sensor(s): {', '.join(unknown)}")
    return StoreResult(len(rows), inserted)


def store_dead_letter(
    conn: psycopg.Connection, topic: str, payload: bytes | bytearray, e: Exception
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            _INSERT_DEAD_LETTER, (topic, bytes(payload), rejection_reason(e), str(e))
        )


@dataclass
class ReplayResult:
    replayed: int = 0
    accepted: int = 0
    inserted: int = 0

    def summary(self) -> str:
        return (
            f"replayed {self.replayed}: {self.accepted} accepted "
            f"({self.inserted} rows inserted), "
            f"{self.replayed - self.accepted} still rejected"
        )


def replay_dead_letters(conn: psycopg.Connection) -> ReplayResult:
    """Re-run every dead letter through `store_uplink`.

    Accepted ones are deleted; the rest get their current reason and detail.
    Safe to repeat or run next to the ingest: inserts are idempotent.
    """
    result = ReplayResult()
    sensors = SensorIds(conn)
    with conn.cursor() as cur:
        cur.execute("SELECT id, payload FROM dead_letter ORDER BY id")
        dead_letters = cur.fetchall()
    for dead_letter_id, payload in dead_letters:
        result.replayed += 1
        with conn.cursor() as cur:
            try:
                result.inserted += store_uplink(conn, payload, sensors).inserted
            except REJECTIONS as e:
                cur.execute(
                    "UPDATE dead_letter SET reason = %s, detail = %s WHERE id = %s",
                    (rejection_reason(e), str(e), dead_letter_id),
                )
                continue
            result.accepted += 1
            cur.execute("DELETE FROM dead_letter WHERE id = %s", (dead_letter_id,))
    return result


@dataclass
class IngestStats:
    """Cumulative since start; published on lab/stats/ingest for the metrics bridge."""

    uplinks: int = 0  # received
    rejected: int = 0  # dead-lettered (rows a partial uplink stored are not counted)
    inserted: int = 0  # reading rows inserted
    duplicate: int = 0  # reading rows dropped by the primary key


def publish_stats(client: mqtt.Client, stats: IngestStats) -> None:
    payload = ClientStats(asdict(stats)).model_dump_json()
    client.publish(f"{STATS_PREFIX}ingest", payload, qos=0)  # best-effort


def on_connect(client: mqtt.Client, userdata, flags, reason_code, properties) -> None:
    # Subscribing here (not once after connect) restores the subscription on reconnect.
    if reason_code.is_failure:
        log.error("broker refused connection: %s", reason_code)
        return
    client.subscribe(UPLINK_TOPIC, qos=1)  # at-least-once delivery
    log.info("subscribed to %s", UPLINK_TOPIC)


def on_message(
    client: mqtt.Client,
    userdata,
    msg: mqtt.MQTTMessage,
    *,
    conn: psycopg.Connection,
    sensors: SensorIds,
    stats: IngestStats,
) -> None:
    stats.uplinks += 1
    try:
        stored = store_uplink(conn, msg.payload, sensors)
    except REJECTIONS as e:
        stats.rejected += 1
        log.error("dead-lettering uplink on %s: %s", msg.topic, e)
        store_dead_letter(conn, msg.topic, msg.payload, e)
        return
    stats.inserted += stored.inserted
    stats.duplicate += stored.rows - stored.inserted
    log.info("%s: %d rows inserted", msg.topic, stored.inserted)


def create_mqtt_subscriber(conn: psycopg.Connection, stats: IngestStats) -> mqtt.Client:
    client = mqtt.Client(CallbackAPIVersion.VERSION2)
    client.on_connect = on_connect
    client.on_message = functools.partial(
        on_message, conn=conn, sensors=SensorIds(conn), stats=stats
    )
    client.connect("localhost", 1883)
    return client
