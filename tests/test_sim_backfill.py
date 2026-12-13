from collections import Counter
from datetime import UTC, datetime, timedelta

from mqtt_lab.sim.backfill import backfill_events
from mqtt_lab.sim.config import SimConfig

START = datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
A, B = "000000000000000a", "000000000000000b"


def _config(seed: int | None = 1, faults: dict | None = None) -> SimConfig:
    config = SimConfig.model_validate(
        {
            "seed": seed,
            "application": {
                "id": "b4e0f3a2-6c1d-4f2e-9a7b-3d5c8e1f0a42",
                "name": "app",
            },
            "devices": [
                {
                    "dev_eui": A,
                    "name": "a",
                    "site": "s",
                    "interval": "60s",
                    "signals": {"temperature": {"base": 12.0, "noise": 0.5}},
                },
                {
                    "dev_eui": B,
                    "name": "b",
                    "site": "s",
                    "interval": "30s",
                    "signals": {"temperature": {"base": 10.0, "noise": 0.5}},
                },
            ],
        }
    )
    if faults:
        for device in config.devices:
            device.faults = device.faults.model_validate(faults)
    return config


def _events(seed: int | None = 1, minutes: int = 10, faults: dict | None = None):
    return list(
        backfill_events(
            _config(seed, faults), START, START + timedelta(minutes=minutes)
        )
    )


def test_one_event_per_interval_per_device():
    counts = Counter(event.device_info.dev_eui for _, event, _ in _events())
    assert counts == {A: 10, B: 20}


def test_merged_in_time_order_with_receive_time_equal_to_measured_at():
    events = [event for _, event, _ in _events()]
    measured = [e.object.measured_at for e in events if e.object]
    assert measured == sorted(measured)
    assert all(e.object and e.time == e.object.measured_at for e in events)
    assert measured[0] == START
    assert measured[-1] < START + timedelta(minutes=10)


def test_frame_counters_count_up_per_device():
    f_cnts = [
        event.f_cnt for _, event, _ in _events() if event.device_info.dev_eui == A
    ]
    assert f_cnts == list(range(10))


def test_topics_match_devices():
    assert all(
        topic.endswith(f"/device/{event.device_info.dev_eui}/event/up")
        for topic, event, _ in _events()
    )


def test_seeded_backfill_is_reproducible():
    def values(events):
        return [e.object.values for _, e, _ in events if e.object]

    assert values(_events(seed=7)) == values(_events(seed=7))


def test_no_copies_without_faults():
    assert {copies for _, _, copies in _events()} == {0}


def test_duplicate_fault_sets_copies():
    events = _events(faults={"duplicate": {"p": 1.0, "copies": 2}})
    assert {copies for _, _, copies in events} == {2}


def test_backfill_values_unchanged_by_faults():
    def values(events):
        return [e.object.values for _, e, _ in events if e.object]

    faulty = _events(seed=7, faults={"duplicate": {"p": 0.5, "copies": 1}})
    assert values(faulty) == values(_events(seed=7))
