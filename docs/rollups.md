---
title: Rollups
description: "The continuous aggregates reading_5m and reading_1h: columns, refresh policies, and when an explicit refresh is needed."
created: 2026-12-26
last_updated: 2026-12-26
---

# Rollups

Two continuous aggregates summarise `reading` per sensor: `reading_5m` (5-minute
buckets) and `reading_1h` (hourly). Grafana and ad-hoc queries use them for longer
time ranges instead of the raw table.

| column | meaning |
|---|---|
| `sensor_id`, `bucket` | sensor and bucket start |
| `n` | all readings in the bucket |
| `n_clean` | readings with `flag = 0` |
| `avg`, `min`, `max` | over the clean readings only, so a `-999` or a spike can't distort them |
| `n_out_of_range`, `n_no_config`, `n_spike`, `n_flatline` | readings with that flag bit (a reading can have several) |

Both use real-time aggregation: buckets newer than the last refresh are computed from
`reading` on the fly, so the newest data is always included. A refresh policy
re-materializes the **last day** every 5 minutes (`reading_5m`) or 30 minutes
(`reading_1h`). That window covers late uplinks (the simulator's `late` fault), the
spike job's 6 h and the flatline job's 8 h windows, so their changes reach the rollups
by themselves.

Changes older than a day need an explicit refresh:

```mermaid
flowchart LR
    reading[(reading)] -->|"policy: last day"| r5[(reading_5m)]
    reading -->|"policy: last day"| r1[(reading_1h)]
    sync["just sync-sensors<br/>(recheck)"] -->|"refresh from recheck start − flatline reach"| r5 & r1
    recheck["just recheck"] -->|"refresh from since − flatline reach"| r5 & r1
    manual["just refresh-rollups"] -->|"refresh from since"| r5 & r1
```

- `just sync-sensors` refreshes both rollups from the earliest recheck, moved back by
  `flatline_reach()`, after its transaction (`refresh_continuous_aggregate` refuses to
  run inside one).
- `just recheck <since>` refreshes from `<since>` minus `flatline_reach()` after
  rechecking.
- `just refresh-rollups <since>` for anything else, e.g. a manual flag change or late
  data older than a day. A [backfill](simulator.md#backfill) needs `just recheck <start>`,
  which includes the refresh.

Every explicit refresh starts at the full hour before its start time:
`refresh_continuous_aggregate` recomputes only buckets that lie entirely inside its
window, so a start in the middle of a bucket would leave that bucket stale.

A refresh recomputes buckets from `reading`. There is no retention yet; once old raw
data is dropped, refreshes must not reach back past what is still stored, or they
would delete those rollup rows.

```sh
# hourly clean average and flag counts of one sensor
just psql -c "select bucket, n, n_clean, round(avg::numeric, 2) as avg, n_out_of_range, n_spike,
  n_flatline
  from reading_1h r join sensor s on s.id = r.sensor_id
  where (s.site, s.signal) = ('limmat-zurich', 'temperature') order by bucket desc limit 24"
```
