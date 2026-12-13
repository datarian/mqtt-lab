import functools

import orjson

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion
import psycopg


def _on_message(client: mqtt.Client, userdata, msg, *, conn: psycopg.Connection):
    _, site, signal = msg.topic.split("/")  # lab/<site>/<signal>
    data = orjson.loads(msg.payload)
    print(
        f"Received message on topic {msg.topic}, site: {site}, signal: {signal}, data: {data}"
    )
    conn.execute(
        "INSERT INTO reading (time, site, signal, value) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT DO NOTHING",
        (data["t"], site, signal, data["v"]),
    )


def create_mqtt_subscriber(conn: psycopg.Connection) -> mqtt.Client:

    message_callback = functools.partial(_on_message, conn=conn)

    client = mqtt.Client(CallbackAPIVersion.VERSION2)
    client.on_message = message_callback
    client.connect("localhost", 1883)
    client.subscribe(
        "lab/+/+", qos=1
    )  # +/+ means all sites, all signals, at-least-once delivery
    return client
