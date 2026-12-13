"""Ingest: ChirpStack uplink events from MQTT -> `reading`; rejects -> `dead_letter`."""

import functools
import logging

import paho.mqtt.client as mqtt
import psycopg
from paho.mqtt.enums import CallbackAPIVersion
from pydantic import ValidationError

from mqtt_lab.mapping import MappingError, to_readings
from mqtt_lab.models import UplinkEvent

log = logging.getLogger(__name__)

UPLINK_TOPIC = "application/+/device/+/event/up"  # all applications, all devices

_INSERT = (
    "INSERT INTO reading (time, site, signal, value) VALUES (%s, %s, %s, %s) "
    "ON CONFLICT DO NOTHING"  # idempotent: duplicates hit the primary key
)
_INSERT_DEAD_LETTER = (
    "INSERT INTO dead_letter (topic, payload, reason, detail) VALUES (%s, %s, %s, %s)"
)

# Errors caused by the message itself. Anything else (e.g. DB errors) propagates.
REJECTIONS = (ValidationError, MappingError)


def rejection_reason(e: Exception) -> str:
    return "invalid_payload" if isinstance(e, ValidationError) else "unmappable"


def store_uplink(conn: psycopg.Connection, payload: bytes | bytearray) -> int:
    """Insert one row per signal; returns rows inserted (duplicates excluded)."""
    readings = to_readings(UplinkEvent.model_validate_json(payload))
    with conn.cursor() as cur:
        cur.executemany(
            _INSERT, [(r.time, r.site, r.signal, r.value) for r in readings]
        )
        return cur.rowcount


def store_dead_letter(
    conn: psycopg.Connection, topic: str, payload: bytes | bytearray, e: Exception
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            _INSERT_DEAD_LETTER, (topic, bytes(payload), rejection_reason(e), str(e))
        )


def on_connect(client: mqtt.Client, userdata, flags, reason_code, properties) -> None:
    # Subscribing here (not once after connect) restores the subscription on reconnect.
    if reason_code.is_failure:
        log.error("broker refused connection: %s", reason_code)
        return
    client.subscribe(UPLINK_TOPIC, qos=1)  # at-least-once delivery
    log.info("subscribed to %s", UPLINK_TOPIC)


def on_message(
    client: mqtt.Client, userdata, msg: mqtt.MQTTMessage, *, conn: psycopg.Connection
) -> None:
    try:
        inserted = store_uplink(conn, msg.payload)
    except REJECTIONS as e:
        log.error("dead-lettering uplink on %s: %s", msg.topic, e)
        store_dead_letter(conn, msg.topic, msg.payload, e)
        return
    log.info("%s: %d rows inserted", msg.topic, inserted)


def create_mqtt_subscriber(conn: psycopg.Connection) -> mqtt.Client:
    client = mqtt.Client(CallbackAPIVersion.VERSION2)
    client.on_connect = on_connect
    client.on_message = functools.partial(on_message, conn=conn)
    client.connect("localhost", 1883)
    return client
