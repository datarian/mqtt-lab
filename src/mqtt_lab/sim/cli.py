"""`mqtt-lab-sim`: simulated ChirpStack devices publishing to MQTT."""

import argparse
import logging
from pathlib import Path

import yaml
from pydantic import ValidationError

from mqtt_lab.sim.backfill import backfill
from mqtt_lab.sim.runner import run


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mqtt-lab-sim", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run_cmd = commands.add_parser(
        "run", help="publish live readings; reloads the config on change"
    )
    run_cmd.add_argument("--config", type=Path, default=Path("sim.yaml"))
    backfill_cmd = commands.add_parser(
        "backfill", help="publish N days of history as fast as possible"
    )
    backfill_cmd.add_argument("--config", type=Path, default=Path("sim.yaml"))
    backfill_cmd.add_argument("--days", type=_positive_int, default=14)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        if args.command == "run":
            run(args.config)
        else:
            backfill(args.config, args.days)
    except ConnectionError as e:
        parser.exit(1, f"error: {e}\n")
    except FileNotFoundError as e:
        parser.exit(2, f"error: config file not found: {e.filename}\n")
    except (ValidationError, yaml.YAMLError) as e:
        parser.exit(2, f"error: invalid config {args.config}:\n{e}\n")
