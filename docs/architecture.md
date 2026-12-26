---
title: Architecture
description: Containers and volumes, the ingest path, dead letters and replay, the MQTT message contract, and the repository layout.
created: 2026-12-26
last_updated: 2026-12-26
---

# Architecture

The data flow through the whole system is drawn in the [README](../README.md#architecture).

## Containers and state

All services run in Docker Compose (project `mqtt_lab`, network `mqtt_lab_default`).
State lives in named volumes, so it survives `docker compose down` / `up`
(but not `docker compose down -v`).

```mermaid
flowchart TB
    subgraph host["Host (macOS)"]
        ingest["Ingest service<br/>just ingest"]
        metrics["Metrics bridge<br/>just metrics"]
        conf["mosquitto.conf"]
        prov["grafana/provisioning/<br/>datasource, dashboards"]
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
    metrics -- "localhost:1883" --> broker
    metrics -- "localhost:5432" --> db
    grafana -- "db:5432" --> db
    conf -. "bind mount" .-> broker
    prov -. "bind mount" .-> grafana
    mig -. "bind mount" .-> migrate
    migrate -- "db:5432: apply pending,<br/>then exit" --> db
    broker --- v1
    db --- v2
    grafana --- v3
```

## Ingest

The ingest subscribes (in `on_connect`, so it resubscribes after a reconnect) to every
uplink, validates it against the [message contract](#message-contract), and inserts one
row per signal.

- **Rejected uplinks** (bad JSON, missing `site` tag or decoded `object`, unknown
  sensor) are logged and stored in the `dead_letter` table (see
  [Dead letters](#dead-letters)).
- **Duplicates** (QoS 1 redelivery, retransmissions) hit the primary key
  `(sensor_id, time)` and are logged as `0 rows inserted`.
- **Counters** are published on `lab/stats/ingest` every 60 s (see
  [Broker metrics](monitoring.md#broker-metrics)).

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
    else rejected
        I->>D: INSERT dead_letter (topic, raw payload, reason, detail)
    end
    I-->>B: PUBACK
    Note over I,D: Duplicates with the same (sensor_id, time)<br/>are dropped by the primary key
```

The broker queues up to 100,000 messages per subscriber (`max_queued_messages` in
`mosquitto.conf`). With Mosquitto's default of 1000, a backfill outpaced the ingest and
the broker silently dropped messages (`$SYS/broker/publish/messages/dropped`).

## Dead letters

Every uplink the ingest rejects is kept, not just logged: the `dead_letter` table stores
the topic, the raw payload (bytes, so even invalid JSON fits), a reason and the error
message. Once the cause is fixed, a replay runs the stored uplinks through the normal
ingest path again.

| reason | cause |
|---|---|
| `invalid_payload` | not JSON, or doesn't match the [message contract](#message-contract) |
| `unmappable` | valid uplink without a decoded `object` or without a `site` tag |
| `unknown_sensor` | the uplink has a (site, signal) that isn't in the `sensor` table; its known readings are stored anyway |

Database errors are not dead-lettered (the database is what failed); they still stop
the ingest.

To fix an `unknown_sensor`:

1. Add the sensor to `sensors.yaml`.
2. Run `just sync-sensors`.
3. Run `just replay-dead-letters`. The readings that were already stored are absorbed by
   the primary key.

```sh
just dead-letters          # latest 20: id, received_at, reason, topic, detail
just replay-dead-letters   # "replayed 12: 9 accepted (27 rows inserted), 3 still rejected"
```

```mermaid
sequenceDiagram
    participant A as mqtt-lab-admin replay-dead-letters
    participant D as TimescaleDB
    A->>D: SELECT id, payload FROM dead_letter ORDER BY id
    loop each dead letter
        A->>A: store_uplink() (same path as live uplinks)
        alt accepted
            A->>D: INSERT reading … ON CONFLICT DO NOTHING
            A->>D: DELETE dead_letter
        else still rejected
            A->>D: UPDATE dead_letter SET reason, detail
        end
    end
```

Replay is safe to repeat and to run while the ingest is running: readings that already
arrived are absorbed by the primary key. The
[Sensor readings](monitoring.md#dashboards) dashboard shows the dead-letter count of the
last 24 h and the latest 10; an alert is still missing.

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

## Repository layout

```
docker-compose.yaml         Mosquitto, TimescaleDB, Grafana (pinned images, named volumes)
mosquitto.conf              broker config (anonymous, lab only, persistence)
grafana/provisioning/       Grafana datasource and dashboards (JSON in dashboards/json/), loaded at startup
db/migrations/              database schema (dbmate SQL migrations)
src/main.py                 ingest entry point
src/mqtt_lab/db.py          DB connection
src/mqtt_lab/subscriber.py  MQTT → reading table; rejects → dead_letter, replay
src/mqtt_lab/models.py      message contracts: ChirpStack uplink, client stats
src/mqtt_lab/mapping.py     uplink → reading rows
src/mqtt_lab/sensors.py     sensors.yaml models + sync into sensor / sensor_config
src/mqtt_lab/metrics.py     $SYS + client counters → metric table (mqtt-lab-metrics)
src/mqtt_lab/admin.py       mqtt-lab-admin CLI (sync-sensors, replay-dead-letters)
src/mqtt_lab/sim/           sensor simulator (config, values, publisher, run loop, CLI)
sim.yaml                    simulator config
sensors.yaml                sensor metadata (units, thresholds, validity periods)
tests/                      pytest suite
docs/                       topic documentation (index in the README); schema.md is the schema reference
AGENTS.md                   conventions, design notes, task list
.pre-commit-config.yaml     ruff format + pyright on every commit
justfile                    shortcuts: `just` lists them
```
