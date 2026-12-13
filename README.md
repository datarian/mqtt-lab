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
    sys["Broker metrics<br/>($SYS)"]:::planned

    sim -- "application/…/event/up<br/>QoS 1" --> broker
    cs -. "same topic + format,<br/>replaces the simulator later" .-> broker
    broker -- "application/+/device/+/event/up<br/>QoS 1" --> ingest
    ingest -- "to_readings() →<br/>INSERT … ON CONFLICT DO NOTHING" --> db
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
        mig["db/migrations/"]
    end
    subgraph compose["Docker Compose: mqtt_lab"]
        broker["mosquitto<br/>:1883"]
        db["db (TimescaleDB)<br/>:5432"]
        grafana["grafana<br/>:3000"]
        migrate["migrate (dbmate)<br/>one-shot"]
    end
    v1[("mosquitto_data")]
    v2[("db_data")]
    v3[("grafana_data")]

    ingest -- "localhost:1883" --> broker
    ingest -- "localhost:5432" --> db
    grafana -- "db:5432" --> db
    conf -. "bind mount" .-> broker
    prov -. "bind mount" .-> grafana
    mig -. "bind mount" .-> migrate
    migrate -- "db:5432: apply pending,<br/>then exit" --> db
    broker --- v1
    db --- v2
    grafana --- v3
```

### Ingest

The ingest subscribes (in `on_connect`, so it resubscribes after a reconnect) to every
uplink, validates it against the message contract, and inserts one row per signal.
Invalid uplinks (bad JSON, missing `site` tag or decoded `object`) are logged and
skipped. Duplicates (QoS 1 redelivery, retransmissions) hit the primary key
`(site, signal, time)` and are logged as `0 rows inserted`.

```mermaid
sequenceDiagram
    participant P as Simulator
    participant B as Mosquitto
    participant I as Ingest (subscriber.py)
    participant D as TimescaleDB

    P->>B: PUBLISH application/…/device/…/event/up (QoS 1)
    B-->>P: PUBACK
    B->>I: PUBLISH (QoS 1)
    I->>I: UplinkEvent.model_validate_json → to_readings()
    alt valid
        I->>D: INSERT reading (one row per signal) ON CONFLICT DO NOTHING
    else invalid
        I->>I: log error, skip
    end
    I-->>B: PUBACK
    Note over I,D: Duplicates with the same (site, signal, time)<br/>are dropped by the primary key
```

The broker queues up to 100,000 messages per subscriber (`max_queued_messages` in
`mosquitto.conf`). With Mosquitto's default of 1000, a backfill outpaced the ingest and
the broker silently dropped messages (`$SYS/broker/publish/messages/dropped`).

## Message contract

Sensors publish ChirpStack v4 uplink events (JSON) on
`application/<application_id>/device/<dev_eui>/event/up`, exactly as ChirpStack's MQTT
integration would. The decoded payload (`object`) carries `measured_at` and a map of
signal values. The ingest stores `measured_at`, not the receive `time`, so late
deliveries land at the right point in time. The models live in
`src/mqtt_lab/models.py` and are shared by simulator and ingest; `to_readings()` in
`src/mqtt_lab/mapping.py` turns one uplink into one row per signal.

```mermaid
classDiagram
    class UplinkEvent {
        UUID deduplication_id
        datetime time  "receive time"
        str dev_addr
        int f_cnt
        int f_port
        bytes data
    }
    class DeviceInfo {
        str dev_eui
        str device_name
        str application_id
        dict tags  "site=..."
    }
    class DecodedPayload {
        datetime measured_at
        dict values  "signal -> value"
    }
    class Reading {
        str site
        str signal
        datetime time
        float value
    }
    UplinkEvent *-- DeviceInfo : device_info
    UplinkEvent *-- "0..1" DecodedPayload : object
    UplinkEvent ..> Reading : to_readings() 1..n
```

Example:

```json
{
  "deduplicationId": "5f3c2a1e-8b7d-4c6a-9e1f-2d3b4c5a6e7f",
  "time": "2026-12-13T10:00:01Z",
  "deviceInfo": {
    "tenantId": "…", "tenantName": "mqtt-lab",
    "applicationId": "b4e0f3a2-6c1d-4f2e-9a7b-3d5c8e1f0a42", "applicationName": "water-quality",
    "deviceProfileId": "…", "deviceProfileName": "sim-probe",
    "deviceName": "river-probe-1", "devEui": "0004a30b001a2b3c",
    "tags": {"site": "limmat-zurich"}
  },
  "devAddr": "001a2b3c", "fCnt": 1234, "fPort": 1, "data": "eyJtZWFz…",
  "object": {
    "measured_at": "2026-12-13T10:00:00Z",
    "values": {"temperature": 12.31, "conductivity": 352.0}
  }
}
```

## Simulator

`just sim` starts simulated probes that publish the uplinks described above, configured
in [`sim.yaml`](sim.yaml). **Edit the file while the simulator runs and the changes
apply within a second**: devices can be added or removed, intervals and signal
parameters changed. An invalid edit is logged and ignored (the previous config keeps
running); a changed `broker` needs a restart.

| Key | Default | Meaning |
|---|---|---|
| `seed` | none | makes values reproducible; omit for different values each run |
| `broker.host`, `broker.port` | `localhost`, `1883` | MQTT broker |
| `application.id`, `application.name` | required | ChirpStack application (the id is part of the topic) |
| `devices[].dev_eui` | required | 16 hex characters, unique |
| `devices[].name`, `devices[].site` | required | device name; `site` becomes the `site` tag |
| `devices[].interval` | required | reporting interval: `<int><s\|m\|h\|d>`, e.g. `60s` |
| `devices[].signals.<name>.base` | required | mean value |
| `devices[].signals.<name>.daily_amplitude` | `0` | amplitude of the daily cycle |
| `devices[].signals.<name>.noise` | `0` | standard deviation of gaussian noise |
| `devices[].signals.<name>.decimals` | `2` | rounding |
| `devices[].faults.duplicate.p` / `.copies` | off / `1` | fault injection, see [Faults](#faults) |
| `devices[].faults.late.p` / `.delay` | off | fault injection, see [Faults](#faults) |
| `devices[].faults.outage.p` / `.duration` / `.mode` | off / required / `offline` | fault injection, see [Faults](#faults) |

Each value is `base + daily_amplitude · sin(daily cycle peaking at 15:00 UTC) + N(0, noise²)`,
rounded to `decimals`. Readings are stamped with the device's scheduled time, so they
fall on a regular grid (e.g. every 60 s). Unknown keys are rejected, so typos don't pass
silently.

```mermaid
flowchart TD
    start(["just sim"]) --> load["load + validate sim.yaml"]
    load --> loop{"every ≤ 1 s"}
    loop --> changed{"file changed?"}
    changed -- "no" --> due
    changed -- "yes" --> valid{"valid?"}
    valid -- "no: log error,<br/>keep current config" --> due
    valid -- "yes" --> apply["apply_config<br/>(keep counters, add/remove devices)"]
    apply --> due["publish uplink for each due device<br/>(measured_at = scheduled time)"]
    due --> loop
```

The simulator logs published vs. acknowledged (PUBACK) counts every minute and on exit.

### Backfill

`just backfill [days] [config]` publishes N days (default 14) of history through MQTT as
fast as the broker accepts, so rollup, retention and late-data demos have data to work
with. Messages carry historic timestamps (`time` = `measured_at`) and go through the
same topic and format as live traffic. Every 1000 messages it waits for a PUBACK, which
keeps memory bounded. It uses its own MQTT client ID, so it can run while `just sim` is
running. With the example `sim.yaml`, one day is 5760 messages.

```mermaid
sequenceDiagram
    participant S as mqtt-lab-sim backfill
    participant B as Mosquitto
    loop each device, interval steps from now−N days to now (merged by time)
        S->>B: PUBLISH uplink (measured_at = time = historic), QoS 1
    end
    Note over S,B: every 1000 messages: wait for PUBACK
    B-->>S: PUBACK
    S->>S: log "published N, acked N", exit
```

### Faults

Faults are configured per device under `faults:` and, like everything else in
`sim.yaml`, can be switched on and off while `just sim` runs. They apply to `backfill`
too. Fault decisions use their own seeded random generator, so turning a fault on
doesn't change the generated values.

| Fault | Config | What it simulates |
|---|---|---|
| `duplicate` | `{p: 0.05, copies: 2}` | with probability `p` per uplink, `copies` extra byte-identical messages (same `deduplicationId`, same `fCnt`), as with QoS 1 redelivery |
| `late` | `{p: 0.05, delay: 2h}` | with probability `p`, the reading is held back and sent `delay` later: `measured_at` keeps the measurement time, `time` is when it was sent, and `fCnt` is the next frame counter at sending (like a device forwarding buffered readings) |
| `outage` | `{p: 0.002, duration: 30m, mode: offline}` | with probability `p` per reading, an outage starts: every reading scheduled within `duration` is lost. `offline`: the device doesn't transmit, `fCnt` has no gap. `lost`: uplinks are sent but lost on the way, so `fCnt` jumps by the number lost |

`sim.yaml` has commented-out examples: `duplicate` on `river-probe-1`, `late` on
`river-probe-2`, `outage` on `lake-probe-1`; uncomment one to try. Every outage start is
logged with device, mode and end time.
The simulator's log line then reads `published N (incl. D duplicates), acked N`, and the
ingest logs `0 rows inserted` for each duplicate: the primary key absorbs them.

Check that duplicates didn't add rows (one day of backfill with the fault on):

```sh
just psql -c "delete from reading"     # start empty
just ingest                            # terminal 1
just backfill 1                        # terminal 2: "published 5922 (incl. 162 duplicates)"
just psql -c "select count(*) from reading"   # still 12960: one row per signal per uplink
```

Late uplinks land in `reading` at their `measured_at`, so rows appear in the past: the
late-data case that rollups have to handle. In `just sim`, held-back readings wait in
memory and are discarded (with a log line) on Ctrl-C; a device removed by hot reload
still sends the readings it holds. In `just backfill`, readings due after the end of the
backfill are sent at the end with a shorter delay.

Outages show up as gaps longer than the device's interval. Readings already held back by
`late` are still sent during an outage (a simplification). Find the gaps with:

```sh
just psql -c "select prev as gap_start, time as gap_end, time - prev as length
  from (select time, lag(time) over (order by time) as prev from reading
        where site = 'greifensee' and signal = 'temperature') g
  where time - prev > interval '30 seconds'"
```

## Quick start

Requirements: Docker (Docker Desktop or Colima), [uv](https://docs.astral.sh/uv/),
[just](https://just.systems).

```sh
just up          # Mosquitto :1883, TimescaleDB :5432, Grafana :3000, applies DB migrations
uv sync
just ingest      # terminal 1: MQTT -> TimescaleDB
just sim         # terminal 2: live simulated sensors
just backfill 1  # optional: one day of history (12,960 rows with the example sim.yaml)
```

Run `just` to list all recipes:

| Recipe | What it does |
|---|---|
| `just up` / `just down` | start the stack and apply DB migrations / stop it (data stays in the volumes) |
| `just migrate [up\|status\|rollback]` | run dbmate (default `up`) |
| `just new-migration <name>` | create an empty migration file in `db/migrations/` |
| `just logs [service…]` | follow container logs |
| `just sim [config]` | run the sensor simulator (default `sim.yaml`; edits apply live) |
| `just backfill [days] [config]` | publish N days (default 14) of simulated history |
| `just ingest` | run the ingest service (MQTT → TimescaleDB) |
| `just watch [topic]` | print broker messages matching a topic filter (default `#`) |
| `just psql` | psql shell on the database |
| `just check` | run the pre-commit hooks on all files |
| `just test [args]` | run the test suite (pytest; no broker or DB needed) |

Check what arrived:

```sh
just watch 'application/#'    # raw uplinks on the broker
just psql -c "select site, signal, count(*), max(time) from reading group by 1, 2"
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

### Schema changes

The database schema is managed with [dbmate](https://github.com/amacneil/dbmate):
plain SQL files in `db/migrations/`, applied in timestamp order and recorded in the
`schema_migrations` table. `just up` applies pending migrations automatically.

```sh
just new-migration add_sensor_table   # creates db/migrations/<timestamp>_add_sensor_table.sql
# write the SQL under "-- migrate:up" (and the undo under "-- migrate:down")
just migrate                          # apply
just migrate status                   # what's applied / pending
just migrate rollback                 # undo the latest
```

Never edit a migration that has been applied or committed; add a new one. Some
TimescaleDB statements refuse to run inside a transaction; mark such a file with
`-- migrate:up transaction:false`.

## Repository layout

```
docker-compose.yaml         Mosquitto, TimescaleDB, Grafana (pinned images, named volumes)
mosquitto.conf              broker config (anonymous, lab only, persistence)
grafana/provisioning/       Grafana datasources, loaded at startup
src/main.py                 ingest entry point
src/mqtt_lab/db.py          DB connection
db/migrations/              database schema (dbmate SQL migrations)
src/mqtt_lab/subscriber.py  MQTT → reading table
src/mqtt_lab/models.py      ChirpStack uplink models (message contract)
src/mqtt_lab/mapping.py     uplink → reading rows
src/mqtt_lab/sim/           sensor simulator (config, values, publisher, run loop, CLI)
sim.yaml                    simulator config
tests/                      pytest suite
AGENTS.md                   conventions, design notes, task list
.pre-commit-config.yaml     ruff format + pyright on every commit
justfile                    shortcuts: `just` lists them
```
