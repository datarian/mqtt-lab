---
title: Monitoring
description: The broker metrics bridge and metric table, and the provisioned Grafana dashboards for sensor readings and broker status.
created: 2026-12-26
last_updated: 2026-12-26
---

# Monitoring

Two parts: the [metrics bridge](#broker-metrics) that stores broker and client counters,
and the Grafana [dashboards](#dashboards) for sensor readings and broker status.

## Broker metrics

`just metrics` runs a small bridge (`src/mqtt_lab/metrics.py`) that stores broker and
client counters in the `metric` hypertable, one row per value received:

| column | meaning |
|---|---|
| `time` | when the bridge received the value |
| `source` | `broker`, or the client that published the counter (`sim`, `backfill`, `ingest`) |
| `name` | e.g. `publish/messages/dropped`, `clients/connected`, `acked` |
| `value` | the number |

The bridge is independent of the ingest, so broker metrics keep coming while the ingest
is down. It writes up to roughly half a million rows a day; retention comes with the
retention task.

### Broker values

Mosquitto checks about 70 `$SYS/broker/...` topics every 10 s (`sys_interval` in
`mosquitto.conf`) and publishes those whose value changed; a new subscriber gets all of
them (retained). So `uptime` and the load averages arrive every 10 s,
`publish/messages/dropped` only when it changes.

- The bridge stores every numeric value under its topic minus the `$SYS/broker/` prefix
  (`19010 seconds` becomes 19010; the version string is skipped).
- Counters such as `publish/messages/dropped` are cumulative since the broker started.
- The `load/.../1min` values are Mosquitto's own moving averages per minute.

```sh
# latest value of a few broker metrics
just psql -c "select distinct on (name) name, value, time from metric
  where source = 'broker' and name in ('clients/connected', 'publish/messages/dropped', 'store/messages/count')
  order by name, time desc"
```

### Client counters

Clients publish their counters as a flat JSON object on `lab/stats/<source>` (model
`ClientStats` in `models.py`), cumulative since the client started, QoS 0. Invalid
payloads are logged and skipped.

| source | when | counters |
|---|---|---|
| `sim` | every minute | `published` (incl. duplicates), `duplicates`, `acked` (PUBACKs) |
| `backfill` | once at the end | same as `sim` |
| `ingest` | every 60 s | `uplinks` (received), `rejected` (dead-lettered), `inserted` / `duplicate` (reading rows) |

`acked` counts PUBACKs of uplinks only; the stats messages themselves (QoS 0) are not
counted. Rows that a partially known uplink stored before it was dead-lettered are not in
`inserted`.

## Dashboards

Grafana loads its dashboards from `grafana/provisioning/dashboards/json/` (provider
`grafana/provisioning/dashboards/mqtt_lab.yaml`, folder **mqtt_lab**) and rereads the
files every 30 s. Saving in the UI is refused (`allowUiUpdates: false`): change a panel in
the UI, then *Export → Export as JSON* (leave "Export for sharing externally" off, so the
datasource stays referenced by its uid `timescaledb`), replace the file and commit. A new
provider file needs `docker compose restart grafana`.

### Sensor readings

http://localhost:3000/d/sensor-readings, default range 24 h, refresh 30 s, filters
`site` and `signal`.

| Panel | Shows |
|---|---|
| one per signal | clean readings, one line per site; red points: spike-flagged readings |
| Flagged readings | readings per bucket with `out_of_range`, `spike`, `flatline`, `no_config` set (stacked) |
| Completeness | readings received vs. expected (`expected_interval`) per bucket and sensor, in % |
| Latest reading per sensor | time, value, flag, age; `intervals late` = age / `expected_interval` (orange ≥ 2, red ≥ 5) |
| Dead letters | count of the last 24 h, latest 10 |

- **Raw or rolled up:** the queries pick the source from Grafana's `$__interval` (range
  divided by panel width): raw below 5 min, `reading_5m` below 1 h, else `reading_1h`.
  Raw shows readings with `flag = 0`; rollups show their clean-only `avg`.
- **Gaps:** a line breaks where consecutive points are more than 3 steps apart (step =
  `expected_interval` for raw, the bucket size for rollups). The query inserts a `NULL`
  row there; Grafana doesn't connect across it.
- **Out-of-range values are not drawn** (a −999 would flatten the axis); they show in
  *Flagged readings*. Spikes are drawn from raw readings at every zoom level.
- **Completeness** counts all readings, flagged ones too (it is about arrival), and leaves
  out the current, incomplete bucket. Its bucket is Grafana's interval (at most 100 per
  range, so the status history stays readable), at least 5 min or 1 h. It shows arrival
  per bucket; the individual gaps are in the view `reading_gap` (see
  [Gap detection](data-quality.md#gap-detection)).
- **Spikes** come from a second query (refId B, named `<site> spike`); the *Partition by
  values* transformation that splits readings into one series per site applies to query
  A only, because it keeps just one query's data.

### Broker and clients

http://localhost:3000/d/broker, default range 1 h, refresh 10 s. Needs `just metrics`
running.

| Panel | Shows |
|---|---|
| tiles | clients connected, broker uptime, stored messages, dropped messages (total), age of the last `$SYS` sample (red from 30 s: tiles are stale) |
| Broker message rates | Mosquitto's 1-minute load averages of publish and all messages received / sent |
| Bytes in / out | 1-minute load averages of bytes received / sent |
| Dropped messages | cumulative counter and increase per sample |
| Stored / retained messages | `store/messages/count`, `retained messages/count` |
| Simulator, Ingest (per minute) | rates from the client counters: published vs. acked; uplinks, inserted, duplicate, rejected |
| Client counters (latest run) | latest cumulative counters per source, incl. the last backfill |

- **Sparse broker values:** tiles show the latest value whatever the time range; series
  start with the last value before the range, repeat the latest value at the range end
  (or now) and are drawn as steps.
- **Restarts:** a counter that goes down was reset by a restart; its increase is then
  the new value. Client rates skip samples more than 3 min apart (client was down).
- **Reading it:** `publish/received` above `publish/sent` means messages arrive that no
  subscriber takes (e.g. the ingest is stopped). `acked` below `published` means missing
  PUBACKs. Dropped above 0 means a queue overflowed (see `max_queued_messages`).
