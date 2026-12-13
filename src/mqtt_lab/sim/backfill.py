"""Publish historic readings quickly, through the same MQTT path as live mode."""

import heapq
import logging
import random
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import paho.mqtt.client as mqtt

from mqtt_lab.models import UplinkEvent
from mqtt_lab.sim.config import ApplicationConfig, DeviceConfig, SimConfig, load_config
from mqtt_lab.sim.faults import duplicate_count, fault_rng
from mqtt_lab.sim.publisher import Publisher, build_uplink, uplink_topic
from mqtt_lab.sim.values import device_rng, device_values

log = logging.getLogger(__name__)

_CLIENT_ID = (
    "mqtt-lab-sim-backfill"  # differs from `run`, so both can be connected at once
)
_BATCH = 1000  # wait for a PUBACK every _BATCH messages to bound paho's queue
_ACK_TIMEOUT_S = 60.0


def _device_events(
    application: ApplicationConfig,
    device: DeviceConfig,
    rng: random.Random,
    faults: random.Random,
    start: datetime,
    end: datetime,
) -> Iterator[tuple[datetime, str, UplinkEvent, int]]:
    topic = uplink_topic(application.id, device.dev_eui)
    t, f_cnt = start, 0
    while t < end:
        values = device_values(device, t, rng)
        event = build_uplink(application, device, f_cnt, t, t, values)
        yield t, topic, event, duplicate_count(device, faults)
        t += device.interval
        f_cnt += 1


def backfill_events(
    config: SimConfig, start: datetime, end: datetime
) -> Iterator[tuple[str, UplinkEvent, int]]:
    """(topic, event, duplicate copies) per uplink from start (inclusive) to end, in time order."""
    streams = [
        _device_events(
            config.application,
            device,
            device_rng(config.seed, device.dev_eui),
            fault_rng(config.seed, device.dev_eui),
            start,
            end,
        )
        for device in config.devices
    ]
    for _, topic, event, copies in heapq.merge(*streams, key=lambda item: item[0]):
        yield topic, event, copies


def _wait_for_ack(info: mqtt.MQTTMessageInfo) -> None:
    info.wait_for_publish(timeout=_ACK_TIMEOUT_S)
    if not info.is_published():
        raise ConnectionError(f"no PUBACK from broker within {_ACK_TIMEOUT_S:.0f}s")


def backfill(config_path: Path, days: int) -> None:
    config = load_config(config_path)
    end = datetime.now(UTC).replace(microsecond=0)
    start = end - timedelta(days=days)
    publisher = Publisher(config.broker, client_id=_CLIENT_ID)
    publisher.connect()
    log.info(
        "backfilling %d days (%s to %s) for %d devices",
        days,
        start,
        end,
        len(config.devices),
    )
    try:
        info = None
        for n, (topic, event, copies) in enumerate(
            backfill_events(config, start, end), start=1
        ):
            info = publisher.publish(topic, event, copies=copies)
            if n % _BATCH == 0:
                _wait_for_ack(info)
                log.info("%d messages, up to %s", n, event.time)
        if info is not None:
            _wait_for_ack(info)
    finally:
        log.info(publisher.summary())
        publisher.close()
