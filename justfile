# List recipes
default:
    @just --list

# Start broker, database and Grafana; apply pending DB migrations
up:
    docker compose up -d
    docker compose wait migrate

# dbmate: `just migrate` applies pending migrations; also `status`, `rollback`
migrate *args='up':
    docker compose run --rm migrate {{args}}

# Create an empty migration file, e.g. `just new-migration add_sensor_table`
new-migration name:
    printf -- '-- migrate:up\n\n\n-- migrate:down\n\n' > db/migrations/$(date -u +%Y%m%d%H%M%S)_{{name}}.sql
    @ls -1 db/migrations | tail -1

# Stop the stack (data stays in the volumes)
down:
    docker compose down

# Follow container logs, e.g. `just logs mosquitto`
logs *services:
    docker compose logs -f {{services}}

# Run the ingest service (MQTT -> TimescaleDB)
ingest:
    uv run python src/main.py

# List the latest 20 rejected uplinks (dead letters); payloads via `just psql`
dead-letters:
    docker compose exec db psql -U postgres -c "select id, received_at, reason, topic, left(replace(detail, E'\n', ' '), 100) as detail from dead_letter order by id desc limit 20"

# Re-run dead letters through the ingest; deletes the ones now accepted
replay-dead-letters:
    uv run mqtt-lab-admin replay-dead-letters

# Run the sensor simulator (edit the config while it runs: changes apply live)
sim config='sim.yaml':
    uv run mqtt-lab-sim run --config {{config}}

# Publish N days of simulated history as fast as the broker accepts
backfill days='14' config='sim.yaml':
    uv run mqtt-lab-sim backfill --days {{days}} --config {{config}}

# Make sensor metadata in the DB match a sensors file (default sensors.yaml)
sync-sensors file='sensors.yaml':
    uv run mqtt-lab-admin sync-sensors --file {{file}}

# Run the test suite
test *args:
    uv run pytest {{args}}

# Print every message on the broker matching a topic filter
watch topic='#':
    docker compose exec mosquitto mosquitto_sub -v -t '{{topic}}'

# Open psql on the TimescaleDB container; extra args go to psql, e.g. `just psql -c "select 1"`
[positional-arguments]
psql *args:
    docker compose exec db psql -U postgres "$@"

# Run the pre-commit hooks (ruff format, pyright) on all files
check:
    uv run pre-commit run --all-files
