"""Fault injection: decide per uplink which faults to apply."""

import logging
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from mqtt_lab.sim.config import DeviceConfig
from mqtt_lab.sim.values import device_values

log = logging.getLogger(__name__)


@dataclass(order=True)
class Pending:
    """A reading to send at `release_at` (later than measured_at if late); heap-ordered."""

    release_at: datetime
    measured_at: datetime = field(compare=False)
    values: dict[str, float] = field(compare=False)
    copies: int = field(compare=False)


def fault_rng(seed: int | None, dev_eui: str) -> random.Random:
    """Separate from the value generator, so toggling faults doesn't change values."""
    return (
        random.Random(f"{seed}:{dev_eui}:faults")
        if seed is not None
        else random.Random()
    )


def duplicate_count(device: DeviceConfig, rng: random.Random) -> int:
    """Extra identical copies to publish for this uplink (QoS 1 redelivery)."""
    duplicate = device.faults.duplicate
    if duplicate is None or rng.random() >= duplicate.p:
        return 0
    return duplicate.copies


def late_delay(device: DeviceConfig, rng: random.Random) -> timedelta | None:
    """How long to hold this uplink back, or None to send it on time."""
    late = device.faults.late
    if late is None or rng.random() >= late.p:
        return None
    return late.delay


def lost_uses_fcnt(device: DeviceConfig) -> bool:
    """Whether readings lost in an outage still use up a frame counter."""
    outage = device.faults.outage
    return outage is not None and outage.mode == "lost"


def apply_value_faults(
    device: DeviceConfig, values: dict[str, float], rng: random.Random
) -> None:
    """Apply per-signal value faults: spike, then out_of_range (which wins).

    Draws only for configured faults, so signals without value faults draw nothing.
    """
    for name, signal in device.signals.items():
        spike, out_of_range = signal.faults.spike, signal.faults.out_of_range
        if spike is not None and rng.random() < spike.p:
            sign = -1 if rng.random() < 0.5 else 1
            values[name] = round(values[name] + sign * spike.magnitude, signal.decimals)
        if out_of_range is not None and rng.random() < out_of_range.p:
            values[name] = out_of_range.value


def plan_reading(
    device: DeviceConfig,
    t: datetime,
    rng: random.Random,
    faults: random.Random,
    outage_until: datetime | None,
) -> tuple[Pending | None, datetime | None]:
    """Values and fault decisions for the reading scheduled at `t`.

    Returns the reading (None if lost in an outage) and the updated outage end.
    Values are drawn even for lost readings, so faults never shift other values.
    """
    values = device_values(device, t, rng)
    if outage_until is not None and t < outage_until:
        return None, outage_until
    outage = device.faults.outage
    if outage is not None and faults.random() < outage.p:
        until = t + outage.duration
        log.info("%s: outage (%s) from %s until %s", device.name, outage.mode, t, until)
        return None, until
    apply_value_faults(device, values, faults)
    copies = duplicate_count(device, faults)
    delay = late_delay(device, faults)
    return Pending(t + delay if delay else t, t, values, copies), None
