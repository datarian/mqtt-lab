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

# Store broker ($SYS) metrics and client counters in the `metric` table
metrics:
    uv run mqtt-lab-metrics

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

# Re-evaluate the windowed flags (spike, flatline) from a time on, then refresh the
# rollups, e.g. `just recheck 2026-12-01`, `just recheck 14d` (14 days before now) or
# `just recheck 2026-12-01 limmat-zurich/temperature` (unknown sensor: all sensors).
# The flatline check and the refresh start flatline_reach() (the longest flatline
# window) earlier: windows after `since` reach back.
recheck since sensor='':
    #!/usr/bin/env sh
    set -eu
    start=$(just _since '{{since}}')
    echo "since $start"
    docker compose exec db psql -U postgres -c "select spike_check('$start', 'infinity', (select id from sensor where site || '/' || signal = nullif('{{sensor}}', ''))) as spikes_changed" -c "select flatline_check('$start', 'infinity', (select id from sensor where site || '/' || signal = nullif('{{sensor}}', ''))) as flatlines_changed"
    docker compose exec db psql -U postgres -c "call refresh_continuous_aggregate('reading_5m', time_bucket('1 hour', '$start'::timestamptz - flatline_reach()), null)" -c "call refresh_continuous_aggregate('reading_1h', time_bucket('1 hour', '$start'::timestamptz - flatline_reach()), null)"

# Refresh both rollups from a time on (changes older than their 1-day policy window),
# e.g. `just refresh-rollups 2026-12-01` or `just refresh-rollups 14d`; `-infinity`
# refreshes everything. The start is rounded down to the full hour: a refresh skips
# buckets only partly inside it.
refresh-rollups since:
    #!/usr/bin/env sh
    set -eu
    start=$(just _since '{{since}}')
    echo "since $start"
    docker compose exec db psql -U postgres -c "call refresh_continuous_aggregate('reading_5m', time_bucket('1 hour', '$start'::timestamptz), null)" -c "call refresh_continuous_aggregate('reading_1h', time_bucket('1 hour', '$start'::timestamptz), null)"

# `since` as an absolute time: an interval Postgres understands (14d, 2h, '3 days')
# counts back from now, anything else is a timestamp (2026-12-01, -infinity).
[private]
_since since:
    @docker compose exec -T db psql -U postgres -tAc "select case when pg_input_is_valid('{{since}}', 'interval') then now() - '{{since}}'::text::interval else '{{since}}'::text::timestamptz end"

# Show TimescaleDB background jobs (e.g. the spike check) and their last runs
jobs:
    docker compose exec db psql -U postgres -c "select j.job_id, j.proc_name, j.schedule_interval, s.last_run_status, s.last_successful_finish, s.total_failures from timescaledb_information.jobs j join timescaledb_information.job_stats s using (job_id) order by 1"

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
