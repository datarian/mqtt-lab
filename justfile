# List recipes
default:
    @just --list

# Start broker, database and Grafana
up:
    docker compose up -d

# Stop the stack (data stays in the volumes)
down:
    docker compose down

# Follow container logs, e.g. `just logs mosquitto`
logs *services:
    docker compose logs -f {{services}}

# Run the ingest service (MQTT -> TimescaleDB)
ingest:
    uv run python src/main.py

# Run the sensor simulator (edit the config while it runs: changes apply live)
sim config='sim.yaml':
    uv run mqtt-lab-sim run --config {{config}}

# Publish N days of simulated history as fast as the broker accepts
backfill days='14' config='sim.yaml':
    uv run mqtt-lab-sim backfill --days {{days}} --config {{config}}

# Run the test suite
test *args:
    uv run pytest {{args}}

# Print every message on the broker matching a topic filter
watch topic='#':
    docker compose exec mosquitto mosquitto_sub -v -t '{{topic}}'

# Open psql on the TimescaleDB container
psql:
    docker compose exec db psql -U postgres

# Run the pre-commit hooks (ruff format, pyright) on all files
check:
    uv run pre-commit run --all-files
