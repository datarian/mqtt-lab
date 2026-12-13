"""Ingest: ChirpStack uplink events from MQTT -> `reading` table."""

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


def store_uplink(conn: psycopg.Connection, payload: bytes | bytearray) -> int:
    """Insert one row per signal; returns rows inserted (duplicates excluded)."""
    readings = to_readings(UplinkEvent.model_validate_json(payload))
    with conn.cursor() as cur:
        cur.executemany(
            _INSERT, [(r.time, r.site, r.signal, r.value) for r in readings]
        )
        return cur.rowcount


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
    except (ValidationError, MappingError) as e:
        log.error("skipping uplink on %s: %s", msg.topic, e)
        return
    log.info("%s: %d rows inserted", msg.topic, inserted)


def create_mqtt_subscriber(conn: psycopg.Connection) -> mqtt.Client:
    client = mqtt.Client(CallbackAPIVersion.VERSION2)
    client.on_connect = on_connect
    client.on_message = functools.partial(on_message, conn=conn)
    client.connect("localhost", 1883)
    return client
