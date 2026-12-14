import logging
from datetime import timedelta

import pytest
from pydantic import ValidationError

from mqtt_lab.sim.config import (
    DeviceConfig,
    DriftFault,
    FlatlineFault,
    OutOfRangeFault,
    SignalConfig,
    SpikeFault,
)
from datetime import UTC, datetime

from mqtt_lab.sim.faults import (
    FaultState,
    apply_value_faults,
    duplicate_count,
    fault_rng,
    late_delay,
    plan_reading,
)
from mqtt_lab.sim.values import device_rng


def _device(faults: dict | None = None) -> DeviceConfig:
    raw = {
        "dev_eui": "0004a30b001a2b3c",
        "name": "probe",
        "site": "site-a",
        "interval": timedelta(seconds=60),
        "signals": {"temperature": SignalConfig(base=12.0)},
    }
    if faults is not None:
        raw["faults"] = faults
    return DeviceConfig.model_validate(raw)


def test_no_faults_by_default():
    assert _device().faults.duplicate is None
    assert _device().faults.late is None


def test_duplicate_copies_default_to_one():
    duplicate = _device({"duplicate": {"p": 0.1}}).faults.duplicate
    assert duplicate is not None
    assert duplicate.copies == 1


@pytest.mark.parametrize(
    "duplicate", [{"p": 1.5}, {"p": -0.1}, {"p": 0.1, "copies": 0}, {"q": 0.1}]
)
def test_invalid_duplicate_fault_is_rejected(duplicate):
    with pytest.raises(ValidationError):
        _device({"duplicate": duplicate})


def test_unknown_fault_is_rejected():
    with pytest.raises(ValidationError, match="spikes"):
        _device({"spikes": {"p": 0.1}})


def test_no_duplicate_fault_means_no_copies():
    rng = fault_rng(1, "dev")
    assert [duplicate_count(_device(), rng) for _ in range(100)] == [0] * 100


def test_p_zero_never_duplicates():
    device = _device({"duplicate": {"p": 0.0, "copies": 3}})
    rng = fault_rng(1, "dev")
    assert {duplicate_count(device, rng) for _ in range(100)} == {0}


def test_p_one_always_sends_all_copies():
    device = _device({"duplicate": {"p": 1.0, "copies": 3}})
    rng = fault_rng(1, "dev")
    assert {duplicate_count(device, rng) for _ in range(100)} == {3}


def test_seeded_faults_are_reproducible_and_roughly_match_p():
    device = _device({"duplicate": {"p": 0.2, "copies": 1}})
    a, b = fault_rng(42, "dev"), fault_rng(42, "dev")
    run_a = [duplicate_count(device, a) for _ in range(1000)]
    run_b = [duplicate_count(device, b) for _ in range(1000)]
    assert run_a == run_b
    assert 150 < sum(run_a) < 250


def test_late_delay_is_parsed():
    late = _device({"late": {"p": 0.1, "delay": "2h"}}).faults.late
    assert late is not None
    assert late.delay == timedelta(hours=2)


@pytest.mark.parametrize(
    "late", [{"p": 0.1}, {"p": 0.1, "delay": "0s"}, {"p": 2, "delay": "1m"}]
)
def test_invalid_late_fault_is_rejected(late):
    with pytest.raises(ValidationError):
        _device({"late": late})


def test_late_delay_follows_p():
    rng = fault_rng(1, "dev")
    assert {late_delay(_device(), rng) for _ in range(50)} == {None}
    never = _device({"late": {"p": 0.0, "delay": "5m"}})
    assert {late_delay(never, rng) for _ in range(50)} == {None}
    always = _device({"late": {"p": 1.0, "delay": "5m"}})
    assert {late_delay(always, rng) for _ in range(50)} == {timedelta(minutes=5)}


T0 = datetime(2026, 12, 13, tzinfo=UTC)


def test_outage_mode_defaults_to_offline():
    outage = _device({"outage": {"p": 0.1, "duration": "30m"}}).faults.outage
    assert outage is not None
    assert (outage.mode, outage.duration) == ("offline", timedelta(minutes=30))


@pytest.mark.parametrize(
    "outage",
    [
        {"p": 0.1},
        {"p": 0.1, "duration": "30m", "mode": "broken"},
        {"p": -1, "duration": "1m"},
    ],
)
def test_invalid_outage_fault_is_rejected(outage):
    with pytest.raises(ValidationError):
        _device({"outage": outage})


def test_plan_reading_without_faults_is_on_time():
    state = FaultState()
    reading = plan_reading(_device(), T0, device_rng(1, "d"), fault_rng(1, "d"), state)
    assert reading is not None
    assert (reading.release_at, reading.measured_at, reading.copies) == (T0, T0, 0)
    assert state.outage_until is None


def test_outage_starts_with_this_reading():
    device = _device({"outage": {"p": 1.0, "duration": "5m"}})
    state = FaultState()
    reading = plan_reading(device, T0, device_rng(1, "d"), fault_rng(1, "d"), state)
    assert reading is None
    assert state.outage_until == T0 + timedelta(minutes=5)


def test_readings_inside_the_window_are_lost_and_after_it_resume():
    device = _device({"outage": {"p": 0.0, "duration": "5m"}})
    until = T0 + timedelta(minutes=5)
    state = FaultState(outage_until=until)
    rng, faults = device_rng(1, "d"), fault_rng(1, "d")

    inside = plan_reading(device, T0 + timedelta(minutes=4), rng, faults, state)
    assert inside is None and state.outage_until == until

    after = plan_reading(device, until, rng, faults, state)
    assert after is not None and state.outage_until is None


def test_late_reading_gets_release_time_after_delay():
    device = _device({"late": {"p": 1.0, "delay": "2m"}})
    reading = plan_reading(
        device, T0, device_rng(1, "d"), fault_rng(1, "d"), FaultState()
    )
    assert reading is not None
    assert reading.release_at == T0 + timedelta(minutes=2)


def _two_signals(temperature_faults: dict | None = None) -> DeviceConfig:
    temperature: dict = {"base": 12.0, "noise": 0.1}
    if temperature_faults is not None:
        temperature["faults"] = temperature_faults
    return DeviceConfig.model_validate(
        {
            "dev_eui": "0004a30b001a2b3c",
            "name": "probe",
            "site": "site-a",
            "interval": "60s",
            "signals": {
                "temperature": temperature,
                "conductivity": {"base": 350, "noise": 5},
            },
        }
    )


def _values(device: DeviceConfig) -> dict[str, float]:
    reading = plan_reading(
        device, T0, device_rng(1, "d"), fault_rng(1, "d"), FaultState()
    )
    assert reading is not None
    return reading.values


def test_signals_have_no_value_faults_by_default():
    faults = SignalConfig(base=1.0).faults
    assert faults.out_of_range is None and faults.spike is None


def test_out_of_range_fault_is_parsed():
    signal = SignalConfig.model_validate(
        {"base": 1.0, "faults": {"out_of_range": {"p": 0.1, "value": -999}}}
    )
    assert signal.faults.out_of_range == OutOfRangeFault(p=0.1, value=-999.0)


@pytest.mark.parametrize(
    "fault",
    [
        {"p": 1.5, "value": -999},
        {"p": -0.1, "value": -999},
        {"p": 0.1},
        {"p": 0.1, "value": -999, "valu": 1},
    ],
)
def test_invalid_out_of_range_fault_is_rejected(fault):
    with pytest.raises(ValidationError):
        SignalConfig.model_validate({"base": 1.0, "faults": {"out_of_range": fault}})


def test_out_of_range_replaces_only_the_configured_signal():
    clean = _values(_two_signals())
    faulty = _values(_two_signals({"out_of_range": {"p": 1.0, "value": -999}}))
    assert faulty == {"temperature": -999.0, "conductivity": clean["conductivity"]}


def test_out_of_range_with_p_zero_changes_nothing():
    clean = _values(_two_signals())
    assert _values(_two_signals({"out_of_range": {"p": 0.0, "value": -999}})) == clean


def test_value_faults_draw_only_when_configured():
    values = {"temperature": 12.0, "conductivity": 350.0}

    untouched = fault_rng(1, "d")
    apply_value_faults(_two_signals(), T0, dict(values), untouched, FaultState())
    assert untouched.random() == fault_rng(1, "d").random()  # nothing drawn

    drawn = fault_rng(1, "d")
    apply_value_faults(
        _two_signals({"out_of_range": {"p": 0.0, "value": -999}}),
        T0,
        dict(values),
        drawn,
        FaultState(),
    )
    assert drawn.random() != fault_rng(1, "d").random()  # one draw for temperature


def test_lost_readings_draw_no_value_faults():
    device = _two_signals({"out_of_range": {"p": 1.0, "value": -999}})
    faults = fault_rng(1, "d")
    until = T0 + timedelta(minutes=5)
    reading = plan_reading(
        device, T0, device_rng(1, "d"), faults, FaultState(outage_until=until)
    )
    assert reading is None
    assert faults.random() == fault_rng(1, "d").random()


SPIKE = {"spike": {"p": 1.0, "magnitude": 8}}


def test_spike_fault_is_parsed():
    signal = SignalConfig.model_validate(
        {"base": 1.0, "faults": {"spike": {"p": 0.1, "magnitude": 8}}}
    )
    assert signal.faults.spike == SpikeFault(p=0.1, magnitude=8.0)


@pytest.mark.parametrize(
    "fault",
    [
        {"p": 1.5, "magnitude": 8},
        {"p": -0.1, "magnitude": 8},
        {"p": 0.1, "magnitude": 0},
        {"p": 0.1, "magnitude": -8},
        {"p": 0.1},
        {"p": 0.1, "magnitude": 8, "magnitud": 1},
    ],
)
def test_invalid_spike_fault_is_rejected(fault):
    with pytest.raises(ValidationError):
        SignalConfig.model_validate({"base": 1.0, "faults": {"spike": fault}})


def test_spike_moves_only_the_configured_signal_by_magnitude():
    clean = _values(_two_signals())
    spiky = _values(_two_signals(SPIKE))
    assert abs(spiky["temperature"] - clean["temperature"]) == pytest.approx(8)
    assert spiky["conductivity"] == clean["conductivity"]


def test_spike_goes_both_ways():
    clean_device, spiky_device = _two_signals(), _two_signals(SPIKE)
    clean_rng, spiky_rng, faults = (
        device_rng(1, "d"),
        device_rng(1, "d"),
        fault_rng(1, "d"),
    )
    upward = set()
    for i in range(20):
        t = T0 + timedelta(minutes=i)
        clean = plan_reading(
            clean_device, t, clean_rng, fault_rng(1, "x"), FaultState()
        )
        spiky = plan_reading(spiky_device, t, spiky_rng, faults, FaultState())
        assert clean is not None and spiky is not None
        upward.add(spiky.values["temperature"] > clean.values["temperature"])
    assert upward == {True, False}


def test_spike_with_p_zero_changes_nothing():
    clean = _values(_two_signals())
    assert _values(_two_signals({"spike": {"p": 0.0, "magnitude": 8}})) == clean


def test_out_of_range_wins_over_a_spike():
    both = {**SPIKE, "out_of_range": {"p": 1.0, "value": -999}}
    assert _values(_two_signals(both))["temperature"] == -999.0


@pytest.mark.parametrize(("p", "draws"), [(0.0, 1), (1.0, 2)])
def test_spike_draws_once_plus_once_for_the_sign_when_hit(p, draws):
    values = {"temperature": 12.0, "conductivity": 350.0}
    rng = fault_rng(1, "d")
    apply_value_faults(
        _two_signals({"spike": {"p": p, "magnitude": 8}}),
        T0,
        dict(values),
        rng,
        FaultState(),
    )
    expected = fault_rng(1, "d")
    for _ in range(draws):
        expected.random()
    assert rng.random() == expected.random()


FLATLINE_5M = {"flatline": {"p": 1.0, "duration": "5m"}}


def test_flatline_fault_is_parsed():
    signal = SignalConfig.model_validate(
        {"base": 1.0, "faults": {"flatline": {"p": 0.1, "duration": "3h"}}}
    )
    assert signal.faults.flatline == FlatlineFault(p=0.1, duration=timedelta(hours=3))


@pytest.mark.parametrize(
    "fault",
    [
        {"p": 1.5, "duration": "3h"},
        {"p": -0.1, "duration": "3h"},
        {"p": 0.1},
        {"p": 0.1, "duration": "0m"},
        {"p": 0.1, "duration": "3h", "duratio": 1},
    ],
)
def test_invalid_flatline_fault_is_rejected(fault):
    with pytest.raises(ValidationError):
        SignalConfig.model_validate({"base": 1.0, "faults": {"flatline": fault}})


def _series(
    device: DeviceConfig, minutes: int, state: FaultState | None = None
) -> list:
    """Values of the readings at T0, T0+1m, … (None: lost), one generator pair."""
    rng, faults = device_rng(1, "d"), fault_rng(1, "d")
    state = FaultState() if state is None else state
    readings = [
        plan_reading(device, T0 + timedelta(minutes=i), rng, faults, state)
        for i in range(minutes)
    ]
    return [r.values if r else None for r in readings]


def test_flatline_holds_the_starting_value_for_its_duration():
    clean = _series(_two_signals(), 7)
    frozen = _series(_two_signals(FLATLINE_5M), 7)
    clean_temps = [v["temperature"] for v in clean]
    temps = [v["temperature"] for v in frozen]
    assert len(set(clean_temps[:5])) > 1  # the signal does vary
    assert temps[:5] == [clean_temps[0]] * 5
    # after 5 min a new freeze starts (p = 1) at that reading's normal value
    assert temps[5:] == [clean_temps[5]] * 2
    assert [v["conductivity"] for v in frozen] == [v["conductivity"] for v in clean]


def test_no_spike_or_out_of_range_while_frozen():
    everything = {**FLATLINE_5M, **SPIKE, "out_of_range": {"p": 1.0, "value": -999}}
    clean = _series(_two_signals(), 5)
    frozen = _series(_two_signals(everything), 5)
    assert [v["temperature"] for v in frozen] == [clean[0]["temperature"]] * 5


def test_frozen_signal_draws_no_faults():
    device = _two_signals({**FLATLINE_5M, **SPIKE})
    state = FaultState(frozen={"temperature": (T0 + timedelta(minutes=5), 7.0)})
    values = {"temperature": 12.0, "conductivity": 350.0}
    rng = fault_rng(1, "d")
    apply_value_faults(device, T0 + timedelta(minutes=1), values, rng, state)
    assert values["temperature"] == 7.0
    assert rng.random() == fault_rng(1, "d").random()  # nothing drawn


def test_freeze_survives_an_outage_and_ends_on_time():
    state = FaultState(
        outage_until=T0 + timedelta(minutes=3),
        frozen={"temperature": (T0 + timedelta(minutes=5), 7.0)},
    )
    device = _two_signals({"flatline": {"p": 0.0, "duration": "5m"}})
    clean = _series(_two_signals(), 7)
    series = _series(device, 7, state)
    assert series[:3] == [None] * 3
    assert [v["temperature"] for v in series[3:5]] == [7.0, 7.0]
    assert series[5:] == clean[5:]
    assert state.frozen == {}


def test_flatline_start_is_logged(caplog):
    with caplog.at_level(logging.INFO):
        _series(_two_signals(FLATLINE_5M), 1)
    assert "probe/temperature: flatline at" in caplog.text


DRIFT_5M = {"drift": {"p": 1.0, "rate": 1440, "duration": "5m"}}  # +1 per minute


def _temps(series: list) -> list[float]:
    return [v["temperature"] for v in series]


def test_drift_fault_is_parsed():
    signal = SignalConfig.model_validate(
        {"base": 1.0, "faults": {"drift": {"p": 0.1, "rate": -10, "duration": "7d"}}}
    )
    assert signal.faults.drift == DriftFault(
        p=0.1, rate=-10.0, duration=timedelta(days=7)
    )


@pytest.mark.parametrize(
    "fault",
    [
        {"p": 1.5, "rate": 1, "duration": "7d"},
        {"p": 0.1, "rate": 0, "duration": "7d"},
        {"p": 0.1, "duration": "7d"},
        {"p": 0.1, "rate": 1, "duration": "0m"},
        {"p": 0.1, "rate": 1, "duration": "7d", "rat": 1},
    ],
)
def test_invalid_drift_fault_is_rejected(fault):
    with pytest.raises(ValidationError):
        SignalConfig.model_validate({"base": 1.0, "faults": {"drift": fault}})


def test_drift_grows_linearly_and_resets_after_its_duration():
    clean = _series(_two_signals(), 7)
    drifted = _series(_two_signals(DRIFT_5M), 7)
    offsets = [d - c for d, c in zip(_temps(drifted), _temps(clean))]
    # +1 per minute for 5 minutes; at 5 min the episode ends and (p = 1) a new one starts
    assert offsets == pytest.approx([0, 1, 2, 3, 4, 0, 1])
    assert [v["conductivity"] for v in drifted] == [v["conductivity"] for v in clean]


def test_drifting_signal_draws_no_drift():
    state = FaultState(
        drifting={"temperature": (T0, T0 + timedelta(minutes=5), 1440.0)}
    )
    values = {"temperature": 12.0, "conductivity": 350.0}
    rng = fault_rng(1, "d")
    apply_value_faults(
        _two_signals(DRIFT_5M), T0 + timedelta(minutes=2), values, rng, state
    )
    assert values["temperature"] == pytest.approx(14.0)
    assert rng.random() == fault_rng(1, "d").random()  # nothing drawn


def test_running_drift_continues_without_its_config():
    start = T0 - timedelta(minutes=10)
    state = FaultState(
        drifting={"temperature": (start, T0 + timedelta(hours=1), 1440.0)}
    )
    clean = _series(_two_signals(), 2)
    series = _series(_two_signals(), 2, state)
    assert [d - c for d, c in zip(_temps(series), _temps(clean))] == pytest.approx(
        [10, 11]
    )


def test_freeze_during_drift_holds_the_drifted_value_and_drift_keeps_its_clock():
    start = T0 - timedelta(minutes=10)
    state = FaultState(
        drifting={"temperature": (start, T0 + timedelta(hours=1), 1440.0)}
    )
    device = _two_signals(
        {"drift": {"p": 0.0, "rate": 1440, "duration": "1h"}, **FLATLINE_5M}
    )
    clean = _temps(_series(_two_signals(), 6))
    temps = _temps(_series(device, 6, state))
    assert temps[:5] == pytest.approx(
        [clean[0] + 10] * 5
    )  # frozen at the drifted value
    assert temps[5] == pytest.approx(clean[5] + 15)  # next freeze: drift went on


def test_spike_adds_to_drift():
    start = T0 - timedelta(minutes=10)
    state = FaultState(
        drifting={"temperature": (start, T0 + timedelta(hours=1), 1440.0)}
    )
    clean = _temps(_series(_two_signals(), 1))
    temps = _temps(_series(_two_signals(SPIKE), 1, state))
    assert abs(temps[0] - clean[0] - 10) == pytest.approx(8)


def test_drift_start_is_logged(caplog):
    with caplog.at_level(logging.INFO):
        _series(_two_signals(DRIFT_5M), 1)
    assert "probe/temperature: drift +1440/day from" in caplog.text
