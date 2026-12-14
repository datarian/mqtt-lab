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


@dataclass
class FaultState:
    """Fault state of one device that lasts across readings."""

    outage_until: datetime | None = None
    # frozen signals (flatline fault): name -> (until, value)
    frozen: dict[str, tuple[datetime, float]] = field(default_factory=dict)
    # drifting signals (drift fault): name -> (start, until, rate per day)
    drifting: dict[str, tuple[datetime, datetime, float]] = field(default_factory=dict)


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
    device: DeviceConfig,
    t: datetime,
    values: dict[str, float],
    rng: random.Random,
    state: FaultState,
) -> None:
    """Apply per-signal value faults: flatline, else drift, spike, then out_of_range.

    A frozen signal reports its frozen value until the freeze ends, with no other value
    faults; the reading that starts a freeze keeps its normal value. A drifting signal
    gets an offset growing by `rate` per day since the episode started (0 at its first
    reading) until it ends; a freeze during drift holds the drifted value. Draws only
    for configured faults of signals that are not frozen, drift only when not drifting.
    """
    frozen, drifting = state.frozen, state.drifting
    for name, signal in device.signals.items():
        if name in frozen:
            until, value = frozen[name]
            if t < until:
                values[name] = value
                continue
            del frozen[name]
        if name in drifting:
            start, until, rate = drifting[name]
            if t < until:
                offset = rate * ((t - start) / timedelta(days=1))
                values[name] = round(values[name] + offset, signal.decimals)
            else:
                del drifting[name]
        drift = signal.faults.drift
        if name not in drifting and drift is not None and rng.random() < drift.p:
            until = t + drift.duration
            drifting[name] = (t, until, drift.rate)
            log.info(
                "%s/%s: drift %+g/day from %s until %s",
                device.name,
                name,
                drift.rate,
                t,
                until,
            )
        flatline = signal.faults.flatline
        if flatline is not None and rng.random() < flatline.p:
            until = t + flatline.duration
            frozen[name] = (until, values[name])
            log.info(
                "%s/%s: flatline at %s from %s until %s",
                device.name,
                name,
                values[name],
                t,
                until,
            )
            continue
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
    state: FaultState,
) -> Pending | None:
    """Values and fault decisions for the reading scheduled at `t`; updates `state`.

    Returns None if the reading is lost in an outage. Values are drawn even for lost
    readings, so faults never shift other values.
    """
    values = device_values(device, t, rng)
    if state.outage_until is not None and t < state.outage_until:
        return None
    state.outage_until = None
    outage = device.faults.outage
    if outage is not None and faults.random() < outage.p:
        state.outage_until = t + outage.duration
        log.info(
            "%s: outage (%s) from %s until %s",
            device.name,
            outage.mode,
            t,
            state.outage_until,
        )
        return None
    apply_value_faults(device, t, values, faults, state)
    copies = duplicate_count(device, faults)
    delay = late_delay(device, faults)
    return Pending(t + delay if delay else t, t, values, copies)
