import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from mqtt_lab.models import UplinkEvent
from mqtt_lab.sim.backfill import backfill_events
from mqtt_lab.sim.config import SimConfig
from mqtt_lab.sim.runner import (
    apply_config,
    due_devices,
    maybe_reload,
    next_wakeup,
    publish_due,
)

NOW = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)


def _raw(*euis: str, interval: str = "60s", faults: dict | None = None) -> dict:
    return {
        "seed": 1,
        "application": {"id": "b4e0f3a2-6c1d-4f2e-9a7b-3d5c8e1f0a42", "name": "app"},
        "devices": [
            {
                "dev_eui": eui,
                "name": f"probe-{eui[-1]}",
                "site": "site-a",
                "interval": interval,
                "signals": {"temperature": {"base": 12.0, "noise": 1.0}},
                "faults": faults or {},
            }
            for eui in euis
        ],
    }


def _config(*euis: str, interval: str = "60s", faults: dict | None = None) -> SimConfig:
    return SimConfig.model_validate(_raw(*euis, interval=interval, faults=faults))


A, B, C = "000000000000000a", "000000000000000b", "000000000000000c"


class FakePublisher:
    def __init__(self) -> None:
        self.sent: list[tuple[str, UplinkEvent]] = []
        self.copies: list[int] = []

    def publish(self, topic: str, event: UplinkEvent, copies: int = 0) -> None:
        self.sent.append((topic, event))
        self.copies.append(copies)


def test_new_devices_are_due_now():
    state = apply_config({}, _config(A, B), NOW)
    assert set(state) == {A, B}
    assert {s.next_due for s in state.values()} == {NOW}
    assert {s.f_cnt for s in state.values()} == {0}


def test_reload_keeps_state_of_kept_devices_and_adds_and_removes():
    state = apply_config({}, _config(A, B), NOW)
    state[A].f_cnt = 41
    rng_a = state[A].rng

    new = apply_config(state, _config(A, C, interval="30s"), NOW + timedelta(minutes=5))

    assert set(new) == {A, C}
    assert new[A].f_cnt == 41
    assert new[A].rng is rng_a
    assert new[A].config.interval == timedelta(seconds=30)
    assert new[A].next_due == NOW  # new interval applies after the next publish
    assert new[C].next_due == NOW + timedelta(minutes=5)


def test_due_devices():
    state = apply_config({}, _config(A, B), NOW)
    state[B].next_due = NOW + timedelta(seconds=10)
    assert [s.config.dev_eui for s in due_devices(state, NOW)] == [A]


def test_publish_due_advances_schedule_and_frame_counter():
    config = _config(A)
    state = apply_config({}, config, NOW)
    publisher = FakePublisher()

    sent = publish_due(publisher, config, state, NOW)  # type: ignore[arg-type]

    assert sent == 1
    topic, event = publisher.sent[0]
    assert topic.endswith(f"/device/{A}/event/up")
    assert event.object is not None
    assert event.object.measured_at == NOW
    assert event.f_cnt == 0
    assert state[A].f_cnt == 1
    assert state[A].next_due == NOW + timedelta(seconds=60)


def test_publish_due_skips_missed_slots():
    config = _config(A)
    state = apply_config({}, config, NOW)
    late = NOW + timedelta(seconds=150)  # missed the 60s and 120s slots

    publish_due(FakePublisher(), config, state, late)  # type: ignore[arg-type]

    assert state[A].next_due == NOW + timedelta(seconds=180)


def _write(path: Path, raw: dict, mtime: float) -> None:
    path.write_text(yaml.safe_dump(raw))
    os.utime(path, (mtime, mtime))


def test_maybe_reload_unchanged_file_is_a_no_op(tmp_path):
    path = tmp_path / "sim.yaml"
    _write(path, _raw(A), 1000.0)
    config = _config(A)
    state = apply_config({}, config, NOW)

    assert maybe_reload(path, config, state, 1000.0, NOW) == (config, state, 1000.0)


def test_maybe_reload_applies_valid_change(tmp_path):
    path = tmp_path / "sim.yaml"
    config = _config(A)
    state = apply_config({}, config, NOW)
    _write(path, _raw(A, B), 2000.0)

    new_config, new_state, mtime = maybe_reload(path, config, state, 1000.0, NOW)

    assert [d.dev_eui for d in new_config.devices] == [A, B]
    assert set(new_state) == {A, B}
    assert mtime == 2000.0


def test_maybe_reload_keeps_old_config_when_invalid(tmp_path, caplog):
    path = tmp_path / "sim.yaml"
    config = _config(A)
    state = apply_config({}, config, NOW)
    broken = _raw(A)
    broken["devices"][0]["noize"] = 1
    _write(path, broken, 2000.0)

    with caplog.at_level(logging.ERROR):
        result = maybe_reload(path, config, state, 1000.0, NOW)

    assert result == (
        config,
        state,
        2000.0,
    )  # mtime advances: don't re-log every second
    assert "noize" in caplog.text


def test_maybe_reload_ignores_broker_change(tmp_path, caplog):
    path = tmp_path / "sim.yaml"
    config = _config(A)
    state = apply_config({}, config, NOW)
    changed = _raw(A, B)
    changed["broker"] = {"host": "elsewhere", "port": 1884}
    _write(path, changed, 2000.0)

    with caplog.at_level(logging.WARNING):
        new_config, new_state, _ = maybe_reload(path, config, state, 1000.0, NOW)

    assert new_config.broker == config.broker
    assert set(new_state) == {A, B}  # the rest of the change still applies
    assert "restart required" in caplog.text


def test_publish_due_sends_duplicates_from_the_fault_config():
    config = _config(A, faults={"duplicate": {"p": 1.0, "copies": 2}})
    state = apply_config({}, config, NOW)
    publisher = FakePublisher()

    publish_due(publisher, config, state, NOW)  # type: ignore[arg-type]

    assert publisher.copies == [2]
    assert state[A].f_cnt == 1  # a duplicate is the same uplink, not a new one


def _values_over(config: SimConfig, steps: int) -> list[dict[str, float]]:
    state = apply_config({}, config, NOW)
    publisher = FakePublisher()
    for i in range(steps):
        publish_due(publisher, config, state, NOW + timedelta(seconds=60 * i))  # type: ignore[arg-type]
    return [e.object.values for _, e in publisher.sent if e.object]


def test_faults_do_not_change_generated_values():
    with_faults = _config(A, faults={"duplicate": {"p": 0.5, "copies": 1}})
    assert _values_over(with_faults, 20) == _values_over(_config(A), 20)


LATE_2M = {"late": {"p": 1.0, "delay": "2m"}}


def _run(publisher, config, state, minutes: int) -> None:
    for i in range(minutes + 1):
        publish_due(publisher, config, state, NOW + timedelta(minutes=i))  # type: ignore[arg-type]


def test_late_uplink_is_held_back_and_released_after_delay():
    config = _config(A, faults=LATE_2M)
    state = apply_config({}, config, NOW)
    publisher = FakePublisher()

    assert publish_due(publisher, config, state, NOW) == 0  # type: ignore[arg-type]
    assert len(state[A].pending) == 1

    _run(publisher, config, state, minutes=2)

    _, event = publisher.sent[0]
    assert event.object is not None
    assert event.object.measured_at == NOW
    assert event.time == NOW + timedelta(minutes=2)


def test_frame_counter_follows_transmission_order():
    config = _config(A, faults={"late": {"p": 0.5, "delay": "3m"}})
    config.seed = 3
    state = apply_config({}, config, NOW)
    publisher = FakePublisher()

    _run(publisher, config, state, minutes=30)

    f_cnts = [e.f_cnt for _, e in publisher.sent]
    assert f_cnts == list(range(len(f_cnts)))
    measured = [e.object.measured_at for _, e in publisher.sent if e.object]
    assert measured != sorted(measured)  # some readings did arrive out of order


def test_values_by_measurement_time_unchanged_by_late_fault():
    def by_measured(config):
        state = apply_config({}, config, NOW)
        publisher = FakePublisher()
        _run(publisher, config, state, minutes=30)
        return {
            e.object.measured_at: e.object.values for _, e in publisher.sent if e.object
        }

    late = by_measured(_config(A, faults={"late": {"p": 0.5, "delay": "3m"}}))
    plain = by_measured(_config(A))
    assert late and all(plain[t] == v for t, v in late.items())


def test_removed_device_still_releases_pending_uplinks():
    config = _config(A, B, faults=LATE_2M)
    state = apply_config({}, config, NOW)
    publisher = FakePublisher()
    publish_due(publisher, config, state, NOW)  # type: ignore[arg-type]

    config = _config(B, faults=LATE_2M)
    state = apply_config(state, config, NOW + timedelta(seconds=30))
    assert not state[A].active

    publish_due(publisher, config, state, NOW + timedelta(minutes=2))  # type: ignore[arg-type]

    sent_by_a = [e for _, e in publisher.sent if e.device_info.dev_eui == A]
    assert len(sent_by_a) == 1  # the pending one; no new measurements
    assert state[A].pending == []
    assert A not in apply_config(state, config, NOW + timedelta(minutes=3))


def test_next_wakeup_considers_pending_releases():
    config = _config(A, faults={"late": {"p": 1.0, "delay": "30s"}})
    state = apply_config({}, config, NOW)
    publish_due(FakePublisher(), config, state, NOW)  # type: ignore[arg-type]
    # next measurement at +60s, pending release at +30s
    assert next_wakeup(state) == NOW + timedelta(seconds=30)


def test_offline_outage_sends_nothing_and_keeps_fcnt():
    config = _config(A, faults={"outage": {"p": 1.0, "duration": "5m"}})
    state = apply_config({}, config, NOW)
    publisher = FakePublisher()

    _run(publisher, config, state, minutes=10)

    assert publisher.sent == []
    assert state[A].f_cnt == 0


def test_lost_outage_advances_fcnt_per_lost_reading():
    config = _config(A, faults={"outage": {"p": 1.0, "duration": "5m", "mode": "lost"}})
    state = apply_config({}, config, NOW)

    _run(FakePublisher(), config, state, minutes=10)

    assert state[A].f_cnt == 11  # readings at 0..10 min, all transmitted and lost


def test_values_by_measurement_time_unchanged_by_outages():
    def by_measured(config):
        state = apply_config({}, config, NOW)
        publisher = FakePublisher()
        _run(publisher, config, state, minutes=30)
        return {
            e.object.measured_at: e.object.values for _, e in publisher.sent if e.object
        }

    with_outages = by_measured(
        _config(A, faults={"outage": {"p": 0.2, "duration": "3m"}})
    )
    plain = by_measured(_config(A))
    assert 0 < len(with_outages) < len(plain)
    assert all(plain[t] == v for t, v in with_outages.items())


def test_live_run_and_backfill_freeze_alike():
    raw = _raw(A)
    raw["devices"][0]["signals"]["temperature"]["faults"] = {
        "flatline": {"p": 0.2, "duration": "5m"}
    }
    config = SimConfig.model_validate(raw)
    state = apply_config({}, config, NOW)
    publisher = FakePublisher()
    _run(publisher, config, state, minutes=59)
    live = {
        e.object.measured_at: e.object.values for _, e in publisher.sent if e.object
    }
    backfill = {
        e.object.measured_at: e.object.values
        for _, e, _ in backfill_events(config, NOW, NOW + timedelta(minutes=60))
        if e.object
    }
    assert live == backfill
    temps = [v["temperature"] for _, v in sorted(live.items())]
    assert any(a == b for a, b in zip(temps, temps[1:]))  # at least one freeze


def test_live_run_and_backfill_drift_alike():
    raw = _raw(A)
    raw["devices"][0]["signals"]["temperature"]["faults"] = {
        "drift": {"p": 0.05, "rate": 100, "duration": "10m"}
    }
    config = SimConfig.model_validate(raw)
    state = apply_config({}, config, NOW)
    publisher = FakePublisher()
    _run(publisher, config, state, minutes=59)
    live = {
        e.object.measured_at: e.object.values for _, e in publisher.sent if e.object
    }
    backfill = {
        e.object.measured_at: e.object.values
        for _, e, _ in backfill_events(config, NOW, NOW + timedelta(minutes=60))
        if e.object
    }
    assert live == backfill
    clean = {
        e.object.measured_at: e.object.values
        for _, e, _ in backfill_events(
            SimConfig.model_validate(_raw(A)), NOW, NOW + timedelta(minutes=60)
        )
        if e.object
    }
    assert live != clean  # at least one episode
