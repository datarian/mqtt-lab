"""`mqtt-lab-admin`: maintenance commands against the database."""

import argparse
import logging
from pathlib import Path

import psycopg
import yaml
from pydantic import ValidationError

from mqtt_lab.db import create_db_connection
from mqtt_lab.sensors import PeriodConflict, load_sensors, sync_sensors
from mqtt_lab.subscriber import replay_dead_letters

log = logging.getLogger(__name__)


def _sync_sensors(path: Path) -> None:
    sensors = load_sensors(path)
    with create_db_connection() as conn:
        result = sync_sensors(conn, sensors)
    for site, signal in result.not_in_file:
        log.warning(
            "sensor %s/%s is in the database but not in %s; left unchanged",
            site,
            signal,
            path,
        )
    print(result.summary())


def _replay_dead_letters() -> None:
    with create_db_connection() as conn:
        print(replay_dead_letters(conn).summary())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mqtt-lab-admin", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sync_cmd = commands.add_parser(
        "sync-sensors", help="make sensor metadata in the DB match a sensors file"
    )
    sync_cmd.add_argument("--file", type=Path, default=Path("sensors.yaml"))
    commands.add_parser(
        "replay-dead-letters",
        help="re-run rejected uplinks through the ingest; delete the accepted ones",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        if args.command == "sync-sensors":
            _sync_sensors(args.file)
        else:
            _replay_dead_letters()
    except FileNotFoundError as e:
        parser.exit(2, f"error: sensors file not found: {e.filename}\n")
    except PeriodConflict as e:
        parser.exit(2, f"error: {e}\n")
    except (ValidationError, yaml.YAMLError) as e:
        parser.exit(2, f"error: invalid sensors file {args.file}:\n{e}\n")
    except psycopg.OperationalError as e:
        parser.exit(1, f"error: cannot reach the database: {e}\n")
