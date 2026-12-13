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


def test_late_uplinks_arrive_delay_later_in_transmission_order():
    events = _events(faults={"late": {"p": 1.0, "delay": "2m"}})
    end = START + timedelta(minutes=10)

    times = [e.time for _, e, _ in events]
    assert times == sorted(times)  # stream is ordered by transmission time
    for _, e, _ in events:
        assert e.object is not None
        assert e.time == min(e.object.measured_at + timedelta(minutes=2), end)


def test_late_frame_counters_follow_transmission_order():
    events = _events(seed=5, faults={"late": {"p": 0.5, "delay": "3m"}})
    a = [e for _, e, _ in events if e.device_info.dev_eui == A]
    assert [e.f_cnt for e in a] == list(range(10))
    assert len(a) == 10  # nothing lost: late readings near the end are flushed


def test_backfill_values_unchanged_by_late_fault():
    def by_measured(events):
        return {
            (e.device_info.dev_eui, e.object.measured_at): e.object.values
            for _, e, _ in events
            if e.object
        }

    late = by_measured(_events(seed=7, faults={"late": {"p": 0.5, "delay": "3m"}}))
    assert late == by_measured(_events(seed=7))


OUTAGE = {"p": 0.3, "duration": "2m"}


def _a_events(mode: str):
    events = _events(seed=11, faults={"outage": OUTAGE | {"mode": mode}})
    return [e for _, e, _ in events if e.device_info.dev_eui == A]


def test_offline_outage_leaves_time_gaps_but_no_fcnt_gaps():
    a = _a_events("offline")
    assert 0 < len(a) < 10
    assert [e.f_cnt for e in a] == list(range(len(a)))


def test_lost_outage_leaves_fcnt_gaps_matching_time_gaps():
    a = _a_events("lost")
    assert 0 < len(a) < 10
    for e in a:  # every scheduled slot used a frame counter, sent or lost
        assert e.object is not None
        assert e.f_cnt == (e.object.measured_at - START) // timedelta(seconds=60)
