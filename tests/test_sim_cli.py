from pathlib import Path

import pytest
import yaml

from mqtt_lab.sim.cli import main


def _config_file(tmp_path: Path, **overrides) -> Path:
    raw = {
        "broker": {"host": "127.0.0.1", "port": 1},  # nothing listens on port 1
        "application": {"id": "b4e0f3a2-6c1d-4f2e-9a7b-3d5c8e1f0a42", "name": "app"},
        "devices": [],
    } | overrides
    path = tmp_path / "sim.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def test_unreachable_broker_exits_with_message(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["run", "--config", str(_config_file(tmp_path))])
    assert exc.value.code == 1
    assert "cannot reach MQTT broker at 127.0.0.1:1" in capsys.readouterr().err


def test_invalid_config_exits_with_message(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["run", "--config", str(_config_file(tmp_path, seeed=1))])
    assert exc.value.code == 2
    assert "seeed" in capsys.readouterr().err


def test_missing_config_exits_with_message(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["run", "--config", str(tmp_path / "nope.yaml")])
    assert exc.value.code == 2
    assert "nope.yaml" in capsys.readouterr().err


def test_command_is_required():
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2


def test_backfill_days_must_be_positive(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["backfill", "--config", str(_config_file(tmp_path)), "--days", "0"])
    assert exc.value.code == 2
    assert "--days" in capsys.readouterr().err


def test_backfill_unreachable_broker_exits_with_message(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["backfill", "--config", str(_config_file(tmp_path)), "--days", "1"])
    assert exc.value.code == 1
    assert "cannot reach MQTT broker" in capsys.readouterr().err
