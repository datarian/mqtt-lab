import logging
from contextlib import nullcontext

import psycopg
import pytest
import yaml

from mqtt_lab import admin
from mqtt_lab.sensors import PeriodConflict, SyncResult
from mqtt_lab.subscriber import ReplayResult

VALID = [{"site": "s", "signal": "ph", "configs": [{"unit": "pH"}]}]


def _sensors_file(tmp_path, sensors) -> str:
    path = tmp_path / "sensors.yaml"
    path.write_text(yaml.safe_dump({"sensors": sensors}))
    return str(path)


def test_sync_prints_summary_and_warns_about_missing(
    tmp_path, monkeypatch, capsys, caplog
):
    monkeypatch.setattr(admin, "create_db_connection", lambda: nullcontext())
    monkeypatch.setattr(
        admin,
        "sync_sensors",
        lambda conn, sensors: SyncResult(1, 1, 1, 0, [("old", "ph")]),
    )
    with caplog.at_level(logging.WARNING):
        admin.main(["sync-sensors", "--file", _sensors_file(tmp_path, VALID)])
    assert capsys.readouterr().out == (
        "1 sensors (1 new), 1 config periods appended, 0 flags changed by recheck; "
        "not in file: old/ph\n"
    )
    assert "old/ph is in the database but not in" in caplog.text


def test_invalid_file_exits_with_message(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        admin.main(["sync-sensors", "--file", _sensors_file(tmp_path, [{"site": "s"}])])
    assert exc.value.code == 2
    assert "invalid sensors file" in capsys.readouterr().err


def test_missing_file_exits_with_message(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        admin.main(["sync-sensors", "--file", str(tmp_path / "nope.yaml")])
    assert exc.value.code == 2
    assert "nope.yaml" in capsys.readouterr().err


def test_unreachable_database_exits_with_message(tmp_path, monkeypatch, capsys):
    def refuse():
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(admin, "create_db_connection", refuse)
    with pytest.raises(SystemExit) as exc:
        admin.main(["sync-sensors", "--file", _sensors_file(tmp_path, VALID)])
    assert exc.value.code == 1
    assert "cannot reach the database" in capsys.readouterr().err


def test_command_is_required():
    with pytest.raises(SystemExit) as exc:
        admin.main([])
    assert exc.value.code == 2


def test_replay_prints_summary(monkeypatch, capsys):
    monkeypatch.setattr(admin, "create_db_connection", lambda: nullcontext())
    monkeypatch.setattr(
        admin, "replay_dead_letters", lambda conn: ReplayResult(2, 1, 3)
    )
    admin.main(["replay-dead-letters"])
    assert capsys.readouterr().out == (
        "replayed 2: 1 accepted (3 rows inserted), 1 still rejected\n"
    )


def test_replay_unreachable_database_exits_with_message(monkeypatch, capsys):
    def refuse():
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(admin, "create_db_connection", refuse)
    with pytest.raises(SystemExit) as exc:
        admin.main(["replay-dead-letters"])
    assert exc.value.code == 1
    assert "cannot reach the database" in capsys.readouterr().err


def test_period_conflict_exits_with_message(tmp_path, monkeypatch, capsys):
    def conflict(conn, sensors):
        raise PeriodConflict(
            "s/ph: stored period starting -infinity differs from the file"
        )

    monkeypatch.setattr(admin, "create_db_connection", lambda: nullcontext())
    monkeypatch.setattr(admin, "sync_sensors", conflict)
    with pytest.raises(SystemExit) as exc:
        admin.main(["sync-sensors", "--file", _sensors_file(tmp_path, VALID)])
    assert exc.value.code == 2
    assert "s/ph: stored period starting -infinity" in capsys.readouterr().err
