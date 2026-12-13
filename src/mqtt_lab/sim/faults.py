"""Fault injection: decide per uplink which faults to apply."""

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from mqtt_lab.sim.config import DeviceConfig


@dataclass(order=True)
class Pending:
    """A late uplink waiting to be sent; ordered by release time (for heapq)."""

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
