# mqtt_lab

A local demo of a distributed sensor network. Simulated sensors publish readings over
MQTT, an ingest service stores them in TimescaleDB, and Grafana shows both the readings
and the health of the broker.

The demo focuses on the problems that real sensor pipelines have:

- **Idempotency**: messages that arrive more than once
- **Data quality**: gaps, out-of-range values, spikes, flatlines, drift
- **Time-series lifecycle**: rollups, retention, late-arriving data
- **Observability**: sensor readings and MQTT broker status side by side

> Status: early. See the task list in [AGENTS.md](AGENTS.md#task-list) for what exists
> and what is planned.

## Architecture

Solid boxes exist today; dashed boxes are planned.

```mermaid
flowchart LR
    sim["Sensor simulator<br/>just sim"]
    cs["ChirpStack v4"]:::planned
    broker[("Mosquitto<br/>MQTT broker")]
    ingest["Ingest service<br/>src/main.py"]
    db[("TimescaleDB")]
    grafana["Grafana"]
    meta["sensors.yaml<br/>just sync-sensors"]
    metrics["Metrics bridge<br/>just metrics"]

    sim -- "application/…/event/up QoS 1<br/>lab/stats/sim" --> broker
    cs -. "same topic + format,<br/>replaces the simulator later" .-> broker
    broker -- "application/+/device/+/event/up<br/>QoS 1" --> ingest
    ingest -- "lab/stats/ingest" --> broker
    ingest -- "to_readings() + sensor_id lookup →<br/>INSERT … ON CONFLICT DO NOTHING" --> db
    db --> grafana
    meta -- "sensor, sensor_config" --> db
    broker -- "$SYS/broker/#, lab/stats/+" --> metrics
    metrics -- "INSERT metric" --> db

    classDef planned stroke-dasharray: 5 5,color:#888
```

Simulated probes publish ChirpStack v4 uplink events to Mosquitto. The ingest validates
each uplink and writes one row per signal to the `reading` hypertable; uplinks it can't
accept go to a `dead_letter` table. Quality checks in the database flag readings,
continuous aggregates roll them up, and a metrics bridge stores broker and client
counters. Grafana reads everything from TimescaleDB. The broker, the database and Grafana
run in Docker Compose; the Python services run on the host. More in
[docs/architecture.md](docs/architecture.md).

## Quick start

Requirements: Docker (Docker Desktop or Colima), [uv](https://docs.astral.sh/uv/),
[just](https://just.systems).

```sh
just up          # Mosquitto :1883, TimescaleDB :5432, Grafana :3000, applies DB migrations
uv sync
just sync-sensors  # sensor metadata from sensors.yaml -> DB (required: unknown sensors are dead-lettered)
just ingest      # terminal 1: MQTT -> TimescaleDB
just sim         # terminal 2: live simulated sensors
just metrics     # optional, terminal 3: broker metrics -> TimescaleDB
just backfill 1  # optional: one day of history (12,960 rows with the example sim.yaml)
```

Check what arrived:

```sh
just watch 'application/#'    # raw uplinks on the broker
just psql -c "select s.site, s.signal, count(*), max(r.time) from reading r join sensor s on s.id = r.sensor_id group by 1, 2"
```

- Grafana: http://localhost:3000 (admin / admin). The TimescaleDB datasource and the
  dashboards (folder mqtt_lab, see [Dashboards](docs/monitoring.md#dashboards)) are provisioned automatically.
- Postgres: `postgres` / `lab`, database `postgres`

## Running a simulation

`just sim` starts the probes configured in [`sim.yaml`](sim.yaml). Edit the file while
the simulator runs and the changes apply within a second: add or remove devices, change
intervals and signal parameters.

`sim.yaml` has commented-out fault examples (`duplicate`, `late`, `outage`,
`out_of_range`, `spike`, `flatline`, `drift`). Uncomment one, then watch the flags, gaps
and counters on the dashboards.

For history, `just backfill 14` publishes 14 days through MQTT as fast as the broker
accepts. Backfilled readings are older than the windows of the spike and flatline jobs,
so run `just recheck 15d` once the ingest has caught up: it rechecks those flags and
refreshes the rollups.

All keys and faults: [docs/simulator.md](docs/simulator.md).

## Everyday commands

| Recipe | What it does |
|---|---|
| `just up` / `just down` | start the stack and apply DB migrations / stop it (data stays in the volumes) |
| `just sync-sensors` | write sensor metadata from `sensors.yaml` to the DB |
| `just ingest` | run the ingest service (MQTT → TimescaleDB) |
| `just sim` | run the sensor simulator (edits to `sim.yaml` apply live) |
| `just backfill [days]` | publish N days (default 14) of simulated history |
| `just recheck <since>` | re-evaluate spike and flatline flags from a time on (`2026-12-01`, `14d`), then refresh the rollups |
| `just metrics` | run the metrics bridge (`$SYS` and client counters → `metric` table) |
| `just dead-letters` / `just replay-dead-letters` | list rejected uplinks / run them through the ingest again |
| `just watch [topic]` | print broker messages matching a topic filter (default `#`) |
| `just psql` | psql shell on the database |

`just` lists all recipes; they are described in
[docs/development.md](docs/development.md#recipes).

## Troubleshooting

- **"mount a directory onto a file"** on Colima: the project folder isn't shared with
  the VM. Add it under `mounts:` in `~/.colima/default/colima.yaml` and run `colima restart`.
- **`create_hypertable … does not exist`** or **`role "postgres" does not exist`**: a
  local Postgres (e.g. Homebrew) is holding `localhost:5432`. Check with
  `lsof -nP -iTCP:5432 -sTCP:LISTEN` and stop it (`brew services stop postgresql@NN`).
- Host code connects to `localhost`; containers (Grafana) connect to `db` / `mosquitto`.
- Start from scratch (wipes all data): `docker compose down -v && docker compose up -d`.

## Documentation

| Page | Covers |
|---|---|
| [Architecture](docs/architecture.md) | containers and volumes, ingest path, dead letters and replay, message contract, repository layout |
| [Simulator](docs/simulator.md) | `sim.yaml` keys, hot reload, backfill, fault injection |
| [Sensor metadata](docs/sensors.md) | `sensors.yaml`, thresholds, validity periods, `just sync-sensors` |
| [Data quality](docs/data-quality.md) | flag bitmask; out-of-range, spike, flatline, gap and drift checks |
| [Rollups](docs/rollups.md) | continuous aggregates, refresh policies, explicit refreshes |
| [Monitoring](docs/monitoring.md) | broker metrics, Grafana dashboards |
| [Database schema](docs/schema.md) | ER diagram, tables, views, functions, jobs |
| [Development](docs/development.md) | setup, pre-commit hooks, all recipes, schema changes |
| [AGENTS.md](AGENTS.md) | conventions, design notes, open decisions, task list |
