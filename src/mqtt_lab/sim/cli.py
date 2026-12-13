"""`mqtt-lab-sim`: simulated ChirpStack devices publishing to MQTT."""

import argparse
import logging
from pathlib import Path

import yaml
from pydantic import ValidationError

from mqtt_lab.sim.runner import run


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mqtt-lab-sim", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run_cmd = commands.add_parser(
        "run", help="publish live readings; reloads the config on change"
    )
    run_cmd.add_argument("--config", type=Path, default=Path("sim.yaml"))
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        run(args.config)
    except ConnectionError as e:
        parser.exit(1, f"error: {e}\n")
    except FileNotFoundError as e:
        parser.exit(2, f"error: config file not found: {e.filename}\n")
    except (ValidationError, yaml.YAMLError) as e:
        parser.exit(2, f"error: invalid config {args.config}:\n{e}\n")
