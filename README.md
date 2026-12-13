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
    sim["Sensor simulator"]:::planned
    cs["ChirpStack v4"]:::planned
    broker[("Mosquitto<br/>MQTT broker")]
    ingest["Ingest service<br/>src/main.py"]
    db[("TimescaleDB")]
    grafana["Grafana"]
    sys["Broker metrics<br/>($SYS)"]:::planned

    sim -. "uplinks" .-> cs
    cs -. "application/…/event/up" .-> broker
    sim -. "lab/&lt;site&gt;/&lt;signal&gt;" .-> broker
    broker -- "QoS 1" --> ingest
    ingest -- "INSERT … ON CONFLICT DO NOTHING" --> db
    db --> grafana
    broker -. "$SYS topics" .-> sys
    sys -.-> grafana

    classDef planned stroke-dasharray: 5 5,color:#888
```

### Containers and state

All services run in Docker Compose (project `mqtt_lab`, network `mqtt_lab_default`).
State lives in named volumes, so it survives `docker compose down` / `up`
(but not `docker compose down -v`).

```mermaid
flowchart TB
    subgraph host["Host (macOS)"]
        ingest["Ingest service<br/>just ingest"]
        conf["mosquitto.conf"]
        prov["grafana/provisioning/"]
    end
    subgraph compose["Docker Compose: mqtt_lab"]
        broker["mosquitto<br/>:1883"]
        db["db (TimescaleDB)<br/>:5432"]
        grafana["grafana<br/>:3000"]
    end
    v1[("mosquitto_data")]
    v2[("db_data")]
    v3[("grafana_data")]

    ingest -- "localhost:1883" --> broker
    ingest -- "localhost:5432" --> db
    grafana -- "db:5432" --> db
    conf -. "bind mount" .-> broker
    prov -. "bind mount" .-> grafana
    broker --- v1
    db --- v2
    grafana --- v3
```

### Ingest today

```mermaid
sequenceDiagram
    participant P as Publisher
    participant B as Mosquitto
    participant I as Ingest (subscriber.py)
    participant D as TimescaleDB

    P->>B: PUBLISH lab/site/signal {"t", "v"} (QoS 1)
    B->>I: PUBLISH (QoS 1)
    I->>D: INSERT reading … ON CONFLICT DO NOTHING
    I-->>B: PUBACK
    Note over I,D: Duplicates with the same (site, signal, time)<br/>are dropped by the primary key
```

## Quick start

Requirements: Docker (Docker Desktop or Colima), [uv](https://docs.astral.sh/uv/),
[just](https://just.systems).

```sh
just up          # Mosquitto :1883, TimescaleDB :5432, Grafana :3000
uv sync
just ingest      # start the ingest service
just watch       # in another terminal: print all broker traffic
```

Run `just` to list all recipes:

| Recipe | What it does |
|---|---|
| `just up` / `just down` | start / stop the stack (data stays in the volumes) |
| `just logs [service…]` | follow container logs |
| `just ingest` | run the ingest service (MQTT → TimescaleDB) |
| `just watch [topic]` | print broker messages matching a topic filter (default `#`) |
| `just psql` | psql shell on the database |
| `just check` | run the pre-commit hooks on all files |

Publish a test reading:

```sh
docker compose exec mosquitto mosquitto_pub -q 1 -t lab/site1/temperature \
  -m '{"t": "2026-12-13T10:00:00Z", "v": 21.5}'
```

- Grafana: http://localhost:3000 (admin / admin). The TimescaleDB datasource is
  provisioned automatically.
- Postgres: `postgres` / `lab`, database `postgres`

### Troubleshooting

- **"mount a directory onto a file"** on Colima: the project folder isn't shared with
  the VM. Add it under `mounts:` in `~/.colima/default/colima.yaml` and run `colima restart`.
- **`create_hypertable … does not exist`** or **`role "postgres" does not exist`**: a
  local Postgres (e.g. Homebrew) is holding `localhost:5432`. Check with
  `lsof -nP -iTCP:5432 -sTCP:LISTEN` and stop it (`brew services stop postgresql@NN`).
- Host code connects to `localhost`; containers (Grafana) connect to `db` / `mosquitto`.
- Start from scratch (wipes all data): `docker compose down -v && docker compose up -d`.

## Development

```sh
uv sync                        # includes dev tools: ruff, pyright, pre-commit
uv run pre-commit install      # once per clone
```

Every commit runs `ruff format` and `pyright` (see `.pre-commit-config.yaml`). If
`ruff format` changes files, the commit is aborted: re-stage and commit again.
Run the hooks by hand with `just check`.

## Repository layout

```
docker-compose.yaml         Mosquitto, TimescaleDB, Grafana (pinned images, named volumes)
mosquitto.conf              broker config (anonymous, lab only, persistence)
grafana/provisioning/       Grafana datasources, loaded at startup
src/main.py                 ingest entry point
src/mqtt_lab/db.py          DB connection and schema bootstrap
src/mqtt_lab/subscriber.py  MQTT → reading table
AGENTS.md                   conventions, design notes, task list
.pre-commit-config.yaml     ruff format + pyright on every commit
justfile                    shortcuts: `just` lists them
```
