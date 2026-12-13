from datetime import timedelta

import pytest
from pydantic import ValidationError

from mqtt_lab.sim.config import DeviceConfig, SignalConfig
from mqtt_lab.sim.faults import duplicate_count, fault_rng, late_delay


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
