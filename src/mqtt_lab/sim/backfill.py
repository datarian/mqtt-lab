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
from mqtt_lab.sim.faults import (
    FaultState,
    Pending,
    fault_rng,
    lost_uses_fcnt,
    plan_reading,
)
from mqtt_lab.sim.publisher import Publisher, build_uplink, uplink_topic
from mqtt_lab.sim.values import device_rng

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
    """(sent_at, topic, event, copies), ordered by transmission time. Late uplinks are
    sent `delay` after measurement; those due after `end` are sent at `end`."""
    topic = uplink_topic(application.id, device.dev_eui)
    pending: list[Pending] = []
    f_cnt = 0

    def transmit(late: Pending, sent_at: datetime):
        nonlocal f_cnt
        event = build_uplink(
            application, device, f_cnt, late.measured_at, sent_at, late.values
        )
        f_cnt += 1
        return sent_at, topic, event, late.copies

    t, state = start, FaultState()
    while t < end:
        while pending and pending[0].release_at <= t:
            late = heapq.heappop(pending)
            yield transmit(late, late.release_at)
        reading = plan_reading(device, t, rng, faults, state)
        if reading is None:  # lost in an outage
            if lost_uses_fcnt(device):
                f_cnt += 1
        elif reading.release_at > t:  # late
            heapq.heappush(pending, reading)
        else:
            yield transmit(reading, t)
        t += device.interval
    while pending:
        late = heapq.heappop(pending)
        yield transmit(late, min(late.release_at, end))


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
        # One stats message at the end: backfills take seconds to minutes.
        publisher.publish_stats("backfill").wait_for_publish(timeout=_ACK_TIMEOUT_S)
    finally:
        log.info(publisher.summary())
        publisher.close()
