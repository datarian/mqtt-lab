"""Fault injection: decide per uplink which faults to apply."""

import random

from mqtt_lab.sim.config import DeviceConfig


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
