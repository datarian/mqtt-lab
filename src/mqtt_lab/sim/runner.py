"""Live simulation: per-device schedule, hot reload of the config, run loop."""

import heapq
import logging
import random
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import ValidationError

from mqtt_lab.sim.config import DeviceConfig, SimConfig, load_config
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

_CLIENT_ID = "mqtt-lab-sim"
_MAX_SLEEP_S = 1.0  # also the hot-reload check interval
_STATS_EVERY_S = 60.0


@dataclass
class DeviceState:
    config: DeviceConfig
    rng: random.Random
    fault_rng: random.Random
    next_due: datetime
    f_cnt: int = 0
    pending: list[Pending] = field(default_factory=list)  # heap of late uplinks
    fault_state: FaultState = field(default_factory=FaultState)
    active: bool = True  # False: removed from config, only sends its pending uplinks


def apply_config(
    state: dict[str, DeviceState], config: SimConfig, now: datetime
) -> dict[str, DeviceState]:
    """New devices are due now; kept devices keep counter, generators, schedule and
    pending uplinks. Removed devices stay, inactive, until their pending uplinks are sent.
    """
    new: dict[str, DeviceState] = {}
    for device in config.devices:
        old = state.get(device.dev_eui)
        new[device.dev_eui] = (
            replace(old, config=device, active=True)
            if old
            else DeviceState(
                config=device,
                rng=device_rng(config.seed, device.dev_eui),
                fault_rng=fault_rng(config.seed, device.dev_eui),
                next_due=now,
            )
        )
    for dev_eui, old in state.items():
        if dev_eui not in new and old.pending:
            new[dev_eui] = replace(old, active=False)
    return new


def due_devices(state: dict[str, DeviceState], now: datetime) -> list[DeviceState]:
    return [s for s in state.values() if s.active and s.next_due <= now]


def next_wakeup(state: dict[str, DeviceState]) -> datetime | None:
    """Earliest next measurement or late-uplink release."""
    times = [s.next_due for s in state.values() if s.active]
    times += [s.pending[0].release_at for s in state.values() if s.pending]
    return min(times, default=None)


def _transmit(
    publisher: Publisher,
    config: SimConfig,
    s: DeviceState,
    measured_at: datetime,
    now: datetime,
    values: dict[str, float],
    copies: int,
) -> None:
    """Send one uplink; the frame counter follows transmission order."""
    event = build_uplink(
        config.application, s.config, s.f_cnt, measured_at, now, values
    )
    topic = uplink_topic(config.application.id, s.config.dev_eui)
    publisher.publish(topic, event, copies=copies)
    s.f_cnt += 1


def publish_due(
    publisher: Publisher,
    config: SimConfig,
    state: dict[str, DeviceState],
    now: datetime,
) -> int:
    """Send late uplinks that are due, then measure due devices (measured at their
    scheduled time). Returns the number of uplinks sent."""
    sent = 0
    for s in state.values():
        while s.pending and s.pending[0].release_at <= now:
            late = heapq.heappop(s.pending)
            _transmit(
                publisher, config, s, late.measured_at, now, late.values, late.copies
            )
            sent += 1
    for s in due_devices(state, now):
        reading = plan_reading(s.config, s.next_due, s.rng, s.fault_rng, s.fault_state)
        if reading is None:  # lost in an outage
            if lost_uses_fcnt(s.config):
                s.f_cnt += 1
        elif reading.release_at > s.next_due:  # late
            heapq.heappush(s.pending, reading)
        else:
            _transmit(
                publisher, config, s, s.next_due, now, reading.values, reading.copies
            )
            sent += 1
        while s.next_due <= now:  # skip slots missed while we were behind
            s.next_due += s.config.interval
    return sent


def maybe_reload(
    path: Path,
    config: SimConfig,
    state: dict[str, DeviceState],
    mtime: float,
    now: datetime,
) -> tuple[SimConfig, dict[str, DeviceState], float]:
    try:
        current = path.stat().st_mtime
    except FileNotFoundError:
        log.warning("config %s not found, keeping the current config", path)
        return config, state, mtime
    if current == mtime:
        return config, state, mtime
    try:
        new = load_config(path)
    except (ValidationError, yaml.YAMLError) as e:
        log.error("config %s is invalid, keeping the current config:\n%s", path, e)
        return config, state, current
    if new.broker != config.broker:
        log.warning(
            "broker settings changed: restart required; keeping %s", config.broker
        )
        new = new.model_copy(update={"broker": config.broker})
    log.info("config reloaded: %d devices", len(new.devices))
    return new, apply_config(state, new, now), current


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def run(config_path: Path) -> None:
    config = load_config(config_path)
    mtime = config_path.stat().st_mtime
    publisher = Publisher(config.broker, client_id=_CLIENT_ID)
    publisher.connect()
    state = apply_config({}, config, _now())
    log.info(
        "simulating %d devices from %s (edit the file to change)",
        len(state),
        config_path,
    )
    last_stats = time.monotonic()
    try:
        while True:
            config, state, mtime = maybe_reload(
                config_path, config, state, mtime, _now()
            )
            publish_due(publisher, config, state, _now())
            if time.monotonic() - last_stats >= _STATS_EVERY_S:
                log.info(publisher.summary())
                publisher.publish_stats("sim")
                last_stats = time.monotonic()
            wake = next_wakeup(state)
            wait = (wake - datetime.now(UTC)).total_seconds() if wake else _MAX_SLEEP_S
            time.sleep(max(0.0, min(wait, _MAX_SLEEP_S)))
    except KeyboardInterrupt:
        log.info("stopping")
        if pending := sum(len(s.pending) for s in state.values()):
            log.warning("discarding %d late uplinks not yet sent", pending)
    finally:
        log.info(publisher.summary())
        publisher.close()
