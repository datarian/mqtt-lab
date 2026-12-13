from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from mqtt_lab.sensors import SensorEntry, SensorsFile, load_sensors
from mqtt_lab.sim.config import load_config

ROOT = Path(__file__).parent.parent
T1 = datetime(2026, 12, 20, tzinfo=UTC)
T2 = datetime(2027, 1, 1, tzinfo=UTC)


def _config(**overrides) -> dict:
    return {"unit": "degC"} | overrides


def _sensor(*configs: dict, **overrides) -> dict:
    return {
        "site": "s",
        "signal": "temperature",
        "configs": list(configs) or [_config()],
    } | overrides


def test_repo_sensors_file_covers_every_simulated_signal():
    sensors = load_sensors(ROOT / "sensors.yaml")
    sim = load_config(ROOT / "sim.yaml")
    simulated = {(d.site, signal) for d in sim.devices for signal in d.signals}
    assert {(s.site, s.signal) for s in sensors.sensors} == simulated


def test_load_sensors_parses_yaml_timestamps_as_aware(tmp_path):
    path = tmp_path / "sensors.yaml"
    path.write_text(
        "sensors:\n"
        "  - site: s\n"
        "    signal: ph\n"
        "    configs:\n"
        "      - unit: pH\n"
        "      - valid_from: 2026-12-20T00:00:00Z\n"
        "        unit: pH\n"
    )
    assert load_sensors(path).sensors[0].configs[1].valid_from == T1


def test_durations_parse_and_thresholds_are_optional():
    entry = SensorEntry.model_validate(
        _sensor(
            _config(
                expected_interval="60s", flatline_window="2h", flatline_tolerance=0.01
            )
        )
    )
    config = entry.configs[0]
    assert config.expected_interval == timedelta(seconds=60)
    assert config.flatline_window == timedelta(hours=2)
    assert config.valid_min is None and config.max_rate is None


def test_single_config_is_one_unbounded_period():
    entry = SensorEntry.model_validate(_sensor())
    assert entry.periods() == [(None, None, entry.configs[0])]


def test_configs_chain_and_retired_at_closes_the_last_period():
    entry = SensorEntry.model_validate(
        _sensor(_config(), _config(valid_from=T1, valid_max=35), retired_at=T2)
    )
    first, second = entry.configs
    assert entry.periods() == [(None, T1, first), (T1, T2, second)]


@pytest.mark.parametrize(
    "sensor, message",
    [
        (_sensor(_config(), _config()), "only the first config may omit valid_from"),
        (_sensor(_config(valid_from=T2), _config(valid_from=T1)), "must increase"),
        (_sensor(_config(valid_from=T1), _config(valid_from=T1)), "must increase"),
        (_sensor(_config(valid_from=T2), retired_at=T1), "must increase"),
        (_sensor(_config(valid_min=10, valid_max=5)), "valid_min must not exceed"),
        (
            _sensor(_config(flatline_window="2h")),
            "flatline_window and flatline_tolerance",
        ),
        (_sensor(_config(max_rate=0)), "greater than 0"),
        (_sensor(_config(valid_from="2026-12-20T00:00:00")), "timezone"),
        (_sensor(_config(unti="degC")), "unti"),
        (_sensor(configs=[]), "at least 1"),
    ],
)
def test_invalid_sensor_is_rejected(sensor, message):
    with pytest.raises(ValidationError, match=message):
        SensorEntry.model_validate(sensor)


def test_duplicate_sensor_is_rejected():
    with pytest.raises(ValidationError, match="duplicate sensor: s/temperature"):
        SensorsFile.model_validate({"sensors": [_sensor(), _sensor()]})
