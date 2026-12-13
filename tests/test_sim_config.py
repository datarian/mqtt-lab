from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from mqtt_lab.sim.config import SimConfig, load_config, parse_duration

REPO_ROOT = Path(__file__).parent.parent


def _minimal() -> dict:
    return {
        "application": {"id": "b4e0f3a2-6c1d-4f2e-9a7b-3d5c8e1f0a42", "name": "app"},
        "devices": [
            {
                "dev_eui": "0004a30b001a2b3c",
                "name": "probe",
                "site": "site-a",
                "interval": "60s",
                "signals": {"temperature": {"base": 12.0}},
            }
        ],
    }


def test_checked_in_sim_yaml_is_valid():
    config = load_config(REPO_ROOT / "sim.yaml")
    assert len(config.devices) == 3


def test_defaults():
    config = SimConfig.model_validate(_minimal())
    signal = config.devices[0].signals["temperature"]
    assert (signal.daily_amplitude, signal.noise, signal.decimals) == (0.0, 0.0, 2)
    assert (config.broker.host, config.broker.port) == ("localhost", 1883)
    assert config.seed is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("45s", timedelta(seconds=45)),
        ("5m", timedelta(minutes=5)),
        ("2h", timedelta(hours=2)),
        ("1d", timedelta(days=1)),
    ],
)
def test_parse_duration(text, expected):
    assert parse_duration(text) == expected


@pytest.mark.parametrize("text", ["60", "1w", "0s", "-5m", "1.5h", 60])
def test_parse_duration_rejects(text):
    with pytest.raises(ValueError):
        parse_duration(text)


def test_unknown_key_is_rejected():
    raw = _minimal()
    raw["devices"][0]["signals"]["temperature"]["noize"] = 0.1
    with pytest.raises(ValidationError, match="noize"):
        SimConfig.model_validate(raw)


def test_dev_eui_must_be_16_hex_and_is_lowercased():
    raw = _minimal()
    raw["devices"][0]["dev_eui"] = "0004A30B001A2B3C"
    assert SimConfig.model_validate(raw).devices[0].dev_eui == "0004a30b001a2b3c"

    raw["devices"][0]["dev_eui"] = "0004a30b001a2b3"  # 15 characters
    with pytest.raises(ValidationError, match="dev_eui"):
        SimConfig.model_validate(raw)


def test_duplicate_dev_eui_is_rejected():
    raw = _minimal()
    raw["devices"].append(dict(raw["devices"][0], name="copy"))
    with pytest.raises(ValidationError, match="duplicate dev_eui: 0004a30b001a2b3c"):
        SimConfig.model_validate(raw)


def test_device_needs_a_signal():
    raw = _minimal()
    raw["devices"][0]["signals"] = {}
    with pytest.raises(ValidationError, match="signals"):
        SimConfig.model_validate(raw)


def test_negative_noise_is_rejected():
    raw = _minimal()
    raw["devices"][0]["signals"]["temperature"]["noise"] = -1
    with pytest.raises(ValidationError, match="noise"):
        SimConfig.model_validate(raw)


def test_no_devices_is_valid():
    raw = _minimal()
    raw["devices"] = []
    assert SimConfig.model_validate(raw).devices == []


def test_load_config_reads_yaml(tmp_path):
    path = tmp_path / "sim.yaml"
    path.write_text(yaml.safe_dump(_minimal()))
    assert load_config(path).devices[0].name == "probe"
