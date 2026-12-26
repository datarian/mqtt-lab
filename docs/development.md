---
title: Development
description: Developer setup, pre-commit hooks, all just recipes, and how to change the database schema with dbmate.
created: 2026-12-26
last_updated: 2026-12-26
---

# Development

```sh
uv sync                        # includes dev tools: ruff, pyright, pre-commit
uv run pre-commit install      # once per clone
```

Every commit runs `ruff format` and `pyright` (see `.pre-commit-config.yaml`). If
`ruff format` changes files, the commit is aborted: re-stage and commit again.
Run the hooks by hand with `just check`.

## Recipes

Run `just` to list all recipes:

| Recipe | What it does |
|---|---|
| `just up` / `just down` | start the stack and apply DB migrations / stop it (data stays in the volumes) |
| `just migrate [up\|status\|rollback]` | run dbmate (default `up`) |
| `just new-migration <name>` | create an empty migration file in `db/migrations/` |
| `just logs [service…]` | follow container logs |
| `just sim [config]` | run the sensor simulator (default `sim.yaml`; edits apply live) |
| `just backfill [days] [config]` | publish N days (default 14) of simulated history |
| `just sync-sensors [file]` | write sensor metadata from `sensors.yaml` (or another file) to the DB |
| `just recheck <since> [site/signal]` | re-evaluate spike and flatline flags from a time on (data later than the jobs' windows, backfills), then refresh the rollups; `<since>` is a timestamp (`2026-12-01`, `-infinity`) or a span back from now (`14d`, `2h`) |
| `just refresh-rollups <since>` | refresh both rollups from a time on (changes older than their 1-day window); `<since>` as for `recheck` |
| `just jobs` | TimescaleDB background jobs (spike and flatline checks, rollup refresh policies) and their last runs |
| `just ingest` | run the ingest service (MQTT → TimescaleDB) |
| `just metrics` | run the metrics bridge (`$SYS` and client counters → `metric` table) |
| `just dead-letters` | list the latest rejected uplinks |
| `just replay-dead-letters` | re-run rejected uplinks through the ingest; deletes the accepted ones |
| `just watch [topic]` | print broker messages matching a topic filter (default `#`) |
| `just psql` | psql shell on the database |
| `just check` | run the pre-commit hooks on all files |
| `just test [args]` | run the test suite (pytest; no broker or DB needed) |

## Schema changes

The database schema is managed with [dbmate](https://github.com/amacneil/dbmate):
plain SQL files in `db/migrations/`, applied in timestamp order and recorded in the
`schema_migrations` table. `just up` applies pending migrations automatically. The
resulting schema (tables, views, jobs) is drawn in [docs/schema.md](schema.md);
update it with every migration.

```sh
just new-migration add_sensor_table   # creates db/migrations/<timestamp>_add_sensor_table.sql
# write the SQL under "-- migrate:up" (and the undo under "-- migrate:down")
just migrate                          # apply
just migrate status                   # what's applied / pending
just migrate rollback                 # undo the latest
```

Never edit a migration that has been applied or committed; add a new one. Some
TimescaleDB statements refuse to run inside a transaction (e.g.
`refresh_continuous_aggregate`). Put such a statement alone in its own file marked
`-- migrate:up transaction:false`: dbmate sends a file as one request, and Postgres
runs a request with several statements as a transaction anyway.
