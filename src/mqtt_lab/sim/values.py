"""Synthetic sensor values: base + daily cycle + gaussian noise."""

import math
import random
from datetime import UTC, datetime

from mqtt_lab.sim.config import DeviceConfig, SignalConfig

_PEAK_HOUR_UTC = 15
_DAY_SECONDS = 86400


def device_rng(seed: int | None, dev_eui: str) -> random.Random:
    """Per-device generator: adding or removing devices doesn't change the others' values."""
    return random.Random(f"{seed}:{dev_eui}") if seed is not None else random.Random()


def signal_value(signal: SignalConfig, t: datetime, rng: random.Random) -> float:
    t = t.astimezone(UTC)
    seconds_of_day = t.hour * 3600 + t.minute * 60 + t.second + t.microsecond / 1e6
    # sin peaks a quarter period (6 h) after its zero crossing
    phase = 2 * math.pi * (seconds_of_day - (_PEAK_HOUR_UTC - 6) * 3600) / _DAY_SECONDS
    noise = rng.gauss(0.0, signal.noise) if signal.noise > 0 else 0.0
    return round(
        signal.base + signal.daily_amplitude * math.sin(phase) + noise, signal.decimals
    )


def device_values(
    device: DeviceConfig, t: datetime, rng: random.Random
) -> dict[str, float]:
    return {
        name: signal_value(signal, t, rng) for name, signal in device.signals.items()
    }
