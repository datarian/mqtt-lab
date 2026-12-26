---
title: Database schema
description: Reference for the TimescaleDB schema built by the migrations, with an ER diagram, tables, views, functions and jobs.
created: 2026-12-15
last_updated: 2026-12-26
---

# Database schema

Reference for the TimescaleDB schema as built by `db/migrations/` (latest:
`20261214202637_add_drift_detection`). The migrations are the source of truth; update
this file when you add one.

## Diagram

Solid lines are foreign keys. Dotted lines are derived relations: continuous aggregates
and views computed from the tables, joined on `sensor_id` without a constraint, and
the TimescaleDB jobs that write them (`*_job`, `*_policy`; list them with
`SELECT * FROM timescaledb_information.jobs`).

```mermaid
erDiagram
    sensor ||--o{ sensor_config : "validity periods"
    sensor ||--o{ reading : "measures"
    reading ||..o{ reading_5m : "aggregated into"
    reading ||..o{ reading_1h : "aggregated into"
    reading ||..o{ reading_gap : "gaps between"
    sensor_config ||..o{ reading_gap : "expected_interval"
    reading_1h ||..o{ sensor_drift : "daily means"
    sensor_config ||..o{ sensor_drift : "drift_window, max_drift"
    spike_job ||..o{ reading : "sets flag bit 4"
    flatline_job ||..o{ reading : "sets flag bit 8"
    reading_5m_policy ||..|| reading_5m : "refreshes"
    reading_1h_policy ||..|| reading_1h : "refreshes"

    spike_job {
        interval schedule "1 minute"
        interval lookback "6 hours"
        text calls "spike_check()"
    }

    flatline_job {
        interval schedule "5 minutes"
        interval lookback "8 hours"
        text calls "flatline_check()"
    }

    reading_5m_policy {
        interval schedule "5 minutes"
        interval start_offset "1 day"
        interval end_offset "5 minutes"
    }

    reading_1h_policy {
        interval schedule "30 minutes"
        interval start_offset "1 day"
        interval end_offset "1 hour"
    }

    sensor {
        serial id PK
        text site UK "unique with signal"
        text signal UK
    }

    sensor_config {
        int sensor_id FK
        tstzrange period "no overlap per sensor"
        text unit
        float8 valid_min "out-of-range"
        float8 valid_max "out-of-range"
        interval expected_interval "gaps, flatline"
        float8 max_rate "spike, unit per minute"
        interval flatline_window
        float8 flatline_tolerance
        interval drift_window "whole days, >= 2"
        float8 max_drift "unit per day"
    }

    reading {
        int sensor_id PK, FK
        timestamptz time PK "hypertable on time"
        float8 value
        smallint flag "1 out_of_range, 2 no_config, 4 spike, 8 flatline"
    }

    reading_5m {
        int sensor_id
        timestamptz bucket "5 minutes"
        bigint n
        bigint n_clean "flag = 0"
        float8 avg "clean only"
        float8 min "clean only"
        float8 max "clean only"
        bigint n_out_of_range
        bigint n_no_config
        bigint n_spike
        bigint n_flatline
    }

    reading_1h {
        int sensor_id
        timestamptz bucket "1 hour"
        bigint n
        bigint n_clean "flag = 0"
        float8 avg "clean only"
        float8 min "clean only"
        float8 max "clean only"
        bigint n_out_of_range
        bigint n_no_config
        bigint n_spike
        bigint n_flatline
    }

    reading_gap {
        int sensor_id
        timestamptz gap_start
        timestamptz gap_end "now() if open"
        bool open
        int missed
    }

    sensor_drift {
        int sensor_id
        timestamptz day "UTC"
        int days
        float8 slope "unit per day"
        bool suspect "NULL = not judged"
    }

    dead_letter {
        bigserial id PK
        timestamptz received_at
        text topic
        bytea payload "raw bytes"
        text reason "invalid_payload, unmappable, unknown_sensor"
        text detail
    }

    metric {
        text source PK "broker, sim, backfill, ingest"
        text name PK
        timestamptz time PK "hypertable on time"
        float8 value
    }
```

## Objects

| Object | Kind | Written by | Notes |
|---|---|---|---|
| `sensor` | table | `just sync-sensors` | identity: `(site, signal)` |
| `sensor_config` | table | `just sync-sensors` | append-only validity periods; `EXCLUDE` keeps periods of one sensor from overlapping |
| `reading` | hypertable | ingest; flag bits also by jobs and rechecks | raw readings, `value` never overwritten |
| `reading_5m`, `reading_1h` | continuous aggregates | refresh policies (1 day window), explicit refreshes | real-time aggregation on |
| `reading_gap` | view | computed on read | closed and open gaps; filter on `gap_end` |
| `sensor_drift` | view | computed on read | built on `reading_1h` |
| `dead_letter` | table | ingest | rejected uplinks; replay deletes rows |
| `metric` | hypertable | `just metrics` | `$SYS` values and `lab/stats/<source>` counters |

## Functions and jobs

| Name | Kind | Sets / returns |
|---|---|---|
| `config_flags(sensor_id, time, value)` | function | bits 1 and 2, used in the ingest insert and the sync's recheck |
| `spike_check(from, to, sensor_id)` | function | re-evaluates bit 4, returns flags changed |
| `spike_job` | TimescaleDB job, every minute | `spike_check` over the last 6 h |
| `flatline_check(from, to, sensor_id)` | function | re-evaluates bit 8 from `from − flatline_reach()`, returns flags changed |
| `flatline_reach()` | function | longest `flatline_window` of any sensor |
| `flatline_job` | TimescaleDB job, every 5 minutes | `flatline_check` over the last 8 h |
| refresh policy on `reading_5m` | TimescaleDB job, every 5 minutes | refreshes from 1 day ago to 5 minutes ago |
| refresh policy on `reading_1h` | TimescaleDB job, every 30 minutes | refreshes from 1 day ago to 1 hour ago |

The jobs' lookback can be changed with `alter_job` without a migration; creating or
removing a job goes through a migration.
