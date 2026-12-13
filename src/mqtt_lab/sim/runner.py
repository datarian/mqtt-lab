"""Live simulation: per-device schedule, hot reload of the config, run loop."""

import logging
import random
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import ValidationError

from mqtt_lab.sim.config import DeviceConfig, SimConfig, load_config
from mqtt_lab.sim.faults import duplicate_count, fault_rng
from mqtt_lab.sim.publisher import Publisher, build_uplink, uplink_topic
from mqtt_lab.sim.values import device_rng, device_values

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


def apply_config(
    state: dict[str, DeviceState], config: SimConfig, now: datetime
) -> dict[str, DeviceState]:
    """New devices are due now; kept devices keep counter, generator and schedule."""
    new: dict[str, DeviceState] = {}
    for device in config.devices:
        old = state.get(device.dev_eui)
        new[device.dev_eui] = (
            replace(old, config=device)
            if old
            else DeviceState(
                config=device,
                rng=device_rng(config.seed, device.dev_eui),
                fault_rng=fault_rng(config.seed, device.dev_eui),
                next_due=now,
            )
        )
    return new


def due_devices(state: dict[str, DeviceState], now: datetime) -> list[DeviceState]:
    return [s for s in state.values() if s.next_due <= now]


def publish_due(
    publisher: Publisher,
    config: SimConfig,
    state: dict[str, DeviceState],
    now: datetime,
) -> int:
    """Publish one uplink per due device, measured at its scheduled time."""
    due = due_devices(state, now)
    for s in due:
        values = device_values(s.config, s.next_due, s.rng)
        event = build_uplink(
            config.application, s.config, s.f_cnt, s.next_due, now, values
        )
        publisher.publish(
            uplink_topic(config.application.id, s.config.dev_eui),
            event,
            copies=duplicate_count(s.config, s.fault_rng),
        )
        s.f_cnt += 1
        while s.next_due <= now:  # skip slots missed while we were behind
            s.next_due += s.config.interval
    return len(due)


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
                last_stats = time.monotonic()
            now = datetime.now(UTC)
            waits = [(s.next_due - now).total_seconds() for s in state.values()]
            time.sleep(max(0.0, min([*waits, _MAX_SLEEP_S])))
    except KeyboardInterrupt:
        log.info("stopping")
    finally:
        log.info(publisher.summary())
        publisher.close()
