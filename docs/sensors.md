---
title: Sensor metadata
description: Sensors, their thresholds and validity periods in sensors.yaml, and how just sync-sensors writes and rechecks them.
created: 2026-12-26
last_updated: 2026-12-26
---

# Sensor metadata

Every measured series is a **sensor**: one `(site, signal)` pair, for example
`limmat-zurich / temperature`. Its thresholds live in [`sensors.yaml`](../sensors.yaml),
and `just sync-sensors` writes them to the `sensor` and `sensor_config` tables. The
data-quality checks read them from there (see
[Data quality](data-quality.md#data-quality)). `reading` points at its sensor
(`sensor_id`); the ingest looks the id up from `(site, signal)`. The tables are drawn in
the [schema reference](schema.md).

## Validity periods

Thresholds change over time (a probe is recalibrated, a range is tightened), so each
sensor has a list of **validity periods**. A period starts at its `valid_from` and
ends where the next one starts, or at `retired_at`. Checks use the period that covers
a reading's measurement time, so re-checking old data gives the same result as when
it arrived.

```yaml
- site: limmat-zurich
  signal: temperature
  configs:
    - unit: degC              # first period: no valid_from = since forever
      valid_min: -5
      valid_max: 40
      expected_interval: 60s
      max_rate: 1.0           # degC per minute
      flatline_window: 2h
      flatline_tolerance: 0.01
      drift_window: 3d
      max_drift: 0.5          # degC per day
    - valid_from: 2026-12-20T00:00:00Z   # recalibrated: complete new entry
      unit: degC
      valid_max: 35
      # ...
  retired_at: 2027-06-01T00:00:00Z       # optional: ends the last period
```

## Thresholds

| Key | Check | Meaning |
|---|---|---|
| `unit` | — | required |
| `valid_min`, `valid_max` | out-of-range | plausible range |
| `expected_interval` | gap | how often readings should arrive |
| `max_rate` | spike | max \|change\| between consecutive readings, in unit per minute |
| `flatline_window`, `flatline_tolerance` | flatline | flag when max − min over the window is at most the tolerance |
| `drift_window`, `max_drift` | drift | suspect when the trend of the daily means over the window (whole days, at least 2) exceeds `max_drift`, in unit per day |

Omit a threshold to skip that check for the sensor. `max_rate` is per minute so it
holds when the interval changes and after gaps; at short intervals it amplifies noise
(two readings 30 s apart that differ by 0.2 are a rate of 0.4/min), so pick it with
the reporting interval in mind.

## Syncing

**Stored periods are append-only.** `just sync-sensors` compares the file with the
database, in one transaction, and only ever:

- creates sensors that are new,
- appends periods the database doesn't have yet,
- closes the stored open period (when a new entry follows it, or `retired_at` is added).

Any other difference (an edited threshold, a moved `valid_from`, a removed entry,
an un-retired sensor) is refused with an error naming the sensor and period, and
nothing is written. History in the database can't be rewritten from the file: to fix
a stored period, correct it by SQL, [recheck the flags by hand](#recheck-by-hand), then make the file
match.

```
$ just sync-sensors
7 sensors (0 new), 1 config periods appended, 41 flags changed by recheck; not in file: none
```

Running it twice changes nothing. A sensor that is in the database but no longer in
the file is left unchanged and reported as a warning.

## Rechecks

New periods may start in the past (a recalibration recorded a day late). The readings
such a period takes over are **rechecked** in the same transaction:

- their `out_of_range`/`no_config` bits with `config_flags()`,
- their `spike` bit with `spike_check()` (a new `max_rate` changes what counts as a
  spike),
- their `flatline` bit with `flatline_check()`.

Retiring a sensor in the past turns its later readings into `no_config`.

### Recheck by hand

After fixing a stored period by SQL:

```sh
just psql -c "update reading set flag = (flag & ~3) | config_flags(sensor_id, time, value)
  where flag <> ((flag & ~3) | config_flags(sensor_id, time, value))"
just recheck -infinity
```
