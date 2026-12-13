"""Metrics bridge: Mosquitto $SYS values and client counters -> `metric` table."""

import functools
import logging

import paho.mqtt.client as mqtt
import psycopg
from paho.mqtt.enums import CallbackAPIVersion
from pydantic import ValidationError

from mqtt_lab.db import create_db_connection
from mqtt_lab.models import ClientStats

log = logging.getLogger(__name__)

SYS_TOPIC = "$SYS/broker/#"  # Mosquitto publishes these every sys_interval (10 s)
STATS_TOPIC = "lab/stats/+"  # client counters, one subtopic per source
SYS_PREFIX = "$SYS/broker/"
STATS_PREFIX = "lab/stats/"

_INSERT = (
    "INSERT INTO metric (time, source, name, value) VALUES (now(), %s, %s, %s) "
    "ON CONFLICT DO NOTHING"
)


def parse_sys_value(payload: bytes | bytearray) -> float | None:
    """'45701' -> 45701.0, '0.06' -> 0.06, '19010 seconds' -> 19010.0; else None."""
    tokens = payload.decode(errors="replace").split(maxsplit=1)
    try:
        return float(tokens[0]) if tokens else None
    except ValueError:  # e.g. "mosquitto version 2.1.4"
        return None


def metric_rows(topic: str, payload: bytes | bytearray) -> list[tuple[str, str, float]]:
    """(source, name, value) rows for one message. Invalid stats raise ValidationError."""
    if topic.startswith(SYS_PREFIX):
        value = parse_sys_value(payload)
        name = topic.removeprefix(SYS_PREFIX)
        return [] if value is None else [("broker", name, value)]
    source = topic.removeprefix(STATS_PREFIX)
    stats = ClientStats.model_validate_json(payload)
    return [(source, name, float(count)) for name, count in stats.root.items()]


def on_connect(client: mqtt.Client, userdata, flags, reason_code, properties) -> None:
    # Subscribing here (not once after connect) restores the subscriptions on reconnect.
    if reason_code.is_failure:
        log.error("broker refused connection: %s", reason_code)
        return
    client.subscribe(SYS_TOPIC, qos=0)
    client.subscribe(STATS_TOPIC, qos=0)
    log.info("subscribed to %s and %s", SYS_TOPIC, STATS_TOPIC)


def on_message(
    client: mqtt.Client, userdata, msg: mqtt.MQTTMessage, *, conn: psycopg.Connection
) -> None:
    try:
        rows = metric_rows(msg.topic, msg.payload)
    except ValidationError as e:  # metrics are best-effort: no dead letter
        log.warning("skipping invalid stats on %s: %s", msg.topic, e)
        return
    if rows:
        with conn.cursor() as cur:
            cur.executemany(_INSERT, rows)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    conn = create_db_connection()
    client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id="mqtt-lab-metrics")
    client.on_connect = on_connect
    client.on_message = functools.partial(on_message, conn=conn)
    client.connect("localhost", 1883)
    client.loop_forever()  # DB errors propagate and end the process
