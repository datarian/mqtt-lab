from datetime import UTC, datetime, timedelta, timezone

import pytest

from mqtt_lab.sim.config import DeviceConfig, SignalConfig
from mqtt_lab.sim.values import device_rng, device_values, signal_value

DAY = datetime(2026, 12, 13, tzinfo=UTC)


@pytest.mark.parametrize(
    ("hour", "expected"), [(15, 13.0), (3, 11.0), (9, 12.0), (21, 12.0)]
)
def test_daily_cycle_peaks_at_15_utc(hour, expected):
    signal = SignalConfig(base=12.0, daily_amplitude=1.0)
    t = DAY + timedelta(hours=hour)
    assert signal_value(signal, t, device_rng(1, "a")) == pytest.approx(expected)


def test_non_utc_input_is_converted():
    signal = SignalConfig(base=12.0, daily_amplitude=1.0)
    t = datetime(2026, 12, 13, 16, tzinfo=timezone(timedelta(hours=1)))  # = 15:00 UTC
    assert signal_value(signal, t, device_rng(1, "a")) == pytest.approx(13.0)


def test_rounds_to_decimals():
    signal = SignalConfig(base=12.3456, decimals=1)
    assert signal_value(signal, DAY, device_rng(1, "a")) == 12.3


def test_same_seed_same_sequence():
    signal = SignalConfig(base=0.0, noise=1.0)
    a, b = device_rng(42, "dev"), device_rng(42, "dev")
    assert [signal_value(signal, DAY, a) for _ in range(5)] == [
        signal_value(signal, DAY, b) for _ in range(5)
    ]


def test_devices_get_independent_sequences():
    signal = SignalConfig(base=0.0, noise=1.0)
    a, b = device_rng(42, "dev-a"), device_rng(42, "dev-b")
    assert signal_value(signal, DAY, a) != signal_value(signal, DAY, b)


def test_device_values_has_every_signal():
    device = DeviceConfig(
        dev_eui="0004a30b001a2b3c",
        name="probe",
        site="site-a",
        interval=timedelta(seconds=60),
        signals={"temperature": SignalConfig(base=12.0), "ph": SignalConfig(base=8.1)},
    )
    assert device_values(device, DAY, device_rng(1, device.dev_eui)) == {
        "temperature": 12.0,
        "ph": 8.1,
    }
