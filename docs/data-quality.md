---
title: Data quality
description: The reading flag bitmask and the out-of-range, spike, flatline, gap and drift checks, with their limits and example queries.
created: 2026-12-26
last_updated: 2026-12-26
---

# Data quality

Each reading has a `flag` bitmask; `value` is never changed. A reading with
`flag = 0` passed every check that applies to it.

| Check | Result | Runs | Thresholds in `sensors.yaml` |
|---|---|---|---|
| Out-of-range | flag bit `out_of_range` | at insert (`config_flags()`) | `valid_min`, `valid_max` |
| No config | flag bit `no_config` | at insert (`config_flags()`) | — |
| [Spike](#spike-check) | flag bit `spike` | job every minute, last 6 h | `max_rate` |
| [Flatline](#flatline-check) | flag bit `flatline` | job every 5 minutes, last 8 h | `flatline_window`, `flatline_tolerance` |
| [Gap](#gap-detection) | view `reading_gap` | on every query | `expected_interval` |
| [Drift](#drift-detection) | view `sensor_drift` | on every query | `drift_window`, `max_drift` |

## Flags

| bit | value | name | set when |
|---|---|---|---|
| 0 | 1 | `out_of_range` | `value` is below `valid_min` or above `valid_max` of the config period covering the reading's time |
| 1 | 2 | `no_config` | no config period of the sensor covers the reading's time (e.g. a retired sensor still sending) |
| 2 | 4 | `spike` | the reading jumps away from the previous reading and back to the next one, both faster than `max_rate` (see [Spike check](#spike-check)) |
| 3 | 8 | `flatline` | the reading lies in a stretch whose values stayed within `flatline_tolerance` for at least `flatline_window` (see [Flatline check](#flatline-check)) |

A period that leaves `valid_min`/`valid_max` empty switches the range check off for
that sensor: no bit. The next windowed check takes the next bit; gaps and drift get
none (they belong to no single reading, see [Gap detection](#gap-detection) and
[Drift detection](#drift-detection)).

The bits are computed in the database by one function, `config_flags(sensor_id, time,
value)`, which the ingest's insert calls for every reading (so replays get flags too).
A duplicate keeps the flag of its first arrival.

When sensor metadata gains a period that starts in the past, `just sync-sensors`
rechecks the affected readings (see [Sensor metadata](sensors.md#sensor-metadata)). The
spike and flatline checks also change flags after insert. The
[rollups](rollups.md#rollups) pick up such changes within a day automatically; the sync and `just recheck` refresh older ranges
themselves.

```sh
# share of flagged readings per sensor
just psql -c "select s.site, s.signal, count(*) filter (where r.flag & 1 <> 0) as out_of_range,
  count(*) filter (where r.flag & 2 <> 0) as no_config,
  count(*) filter (where r.flag & 4 <> 0) as spike,
  count(*) filter (where r.flag & 8 <> 0) as flatline, count(*) as total
  from reading r join sensor s on s.id = r.sensor_id group by 1, 2 order by 1, 2"

# what would a value get? (handy when tuning sensors.yaml)
just psql -c "select config_flags(1, now(), 85)"
```

## Spike check

A spike is a single reading that jumps out and back: the rate from the previous
reading and the rate to the next one (|Δvalue| / Δt in unit per minute, by measured
time) both exceed the sensor's `max_rate`, in opposite directions. Only the outlier
is flagged; a level shift (jump without return) is not, and neither is a jump after a
gap, because the long Δt keeps the rate small. Readings without `max_rate` or without
a neighbour on both sides are never spikes.

The check needs the *next* reading, so it can't run at insert. It runs in the
database: the function `spike_check(from, to, sensor_id)` re-evaluates the `spike` bit
for a time range, and a TimescaleDB job (`spike_job`) calls it every minute for the
last 6 hours. A late reading inside those 6 hours updates its neighbours' bits on the
next run. Later readings need a [manual recheck](#rechecking-late-data).

Known limitations: the check sees only one neighbour on each side, so it misjudges
spikes that come close together.

- A normal reading between two spikes in the same direction looks like a spike
  itself and is flagged too. For example, in `16.5, 8.5, 16.5, 8.4, 16.5` the middle
  `16.5` gets the bit along with both `8.x` readings (seen in a live run with the
  [spike fault](simulator.md#faults) at `p: 0.3`).
- Two consecutive spikes in the same direction look like a short level shift: neither
  is flagged.
- The newest reading has no successor yet; it is judged on the first job run after
  the next reading arrives.

At realistic fault rates the first two cases are rare, since spikes must arrive back
to back or one reading apart. A check against the median of a wider window (a Hampel
filter) would resolve them, at the cost of waiting for more later readings.

## Flatline check

A stuck sensor keeps reporting (nearly) the same value. For each reading, the check
looks at the window of length `flatline_window` ending at it, with the thresholds of
the period covering that reading. The window is flat when

- it holds at least two readings,
- its first reading is no later than one `expected_interval` after the window start
  (a short stretch after a gap doesn't count), and
- max − min of its values is at most `flatline_tolerance`.

Every reading inside a flat window gets the `flatline` bit, so once a stretch has
lasted the window, the whole stretch is flagged from its first reading on. Shorter
stretches are not flagged. Readings count whatever their other flags. Sensors
without `flatline_window` are never flagged.

Known limitation: an outage inside a window with equal values on both sides looks
flat, because the check only sees the readings around the gap.

Like the spike check it runs in the database: `flatline_check(from, to, sensor_id)`
re-evaluates the bit for a time range, and the job `flatline_job` calls it every
5 minutes for the last 8 hours (the spike job's 6 h of lateness plus the 2 h
window). A window that ends after `from` reaches back up to the longest
`flatline_window` (`flatline_reach()`), so the function also rechecks readings that
far before `from`, and the refreshes after a recheck start that much earlier too.
Older late data needs a [manual recheck](#rechecking-late-data).

```sh
# stuck stretches per sensor
just psql -c "select s.site, s.signal, min(r.time), max(r.time), count(*)
  from reading r join sensor s on s.id = r.sensor_id where r.flag & 8 <> 0
  group by 1, 2 order by 1, 2"
```

## Rechecking late data

The spike and flatline jobs only look back 6 h and 8 h. For readings that arrive later
than that, including everything a [backfill](simulator.md#backfill) writes, rerun both
checks by hand once the ingest has caught up:

```sh
just jobs                                           # job status, last run, failures
just recheck 2026-12-01                             # spike and flatline, all sensors from a time on
just recheck 14d                                    # ... from 14 days before now (also 2h, 30m, '3 days')
just recheck 2026-12-01 limmat-zurich/temperature   # one sensor (an unknown name rechecks all)
just psql -c "select alter_job(job_id, config => '{\"lookback\": \"1 day\"}')
  from timescaledb_information.jobs where proc_name = 'spike_job'"   # widen the window
```

## Gap detection

A gap is a stretch in which a sensor sent fewer readings than `expected_interval` asks
for. The view `reading_gap` lists them, computed on every query (no job, no flag bit),
so late data closes or splits gaps as soon as it arrives.

| column | meaning |
|---|---|
| `sensor_id` | the sensor |
| `gap_start` | last reading before the gap |
| `gap_end` | first reading after the gap; `now()` while the gap is open |
| `open` | the sensor is still silent |
| `missed` | expected readings that did not arrive |

- **Closed gap:** two consecutive readings of a sensor more than 1.5 intervals apart,
  with the interval of the period covering the earlier reading. A 10-minute pause at a
  1-minute interval has `missed = 9`.
- **Open gap:** the sensor's latest reading is more than 1.5 intervals old and a period
  covers now (a retired sensor has none). `gap_end` is `now()`, so a filter on
  `gap_end` keeps it.
- Flags don't matter: a flagged reading still ends a gap. Sensors without
  `expected_interval`, readings outside every period, and the time before a sensor's
  first reading are not judged. A reading that arrives after retirement anyway (flagged
  `no_config`) shows the pause before it as a closed gap.

Filter on `gap_end`: that filter reaches the index on `reading` and skips old chunks.
Once raw data has a retention period, gaps older than it disappear with it.

```sh
# gaps that ended in the last day, per sensor
just psql -c "select s.site, s.signal, g.gap_start, g.gap_end, g.open, g.missed
  from reading_gap g join sensor s on s.id = g.sensor_id
  where g.gap_end > now() - interval '1 day' order by 1, 2, 3"
# sensors silent right now
just psql -c "select s.site, s.signal, g.gap_start as last_reading, g.missed
  from reading_gap g join sensor s on s.id = g.sensor_id where g.open"
# missed readings per sensor in a range
just psql -c "select s.site, s.signal, count(*) as gaps, sum(g.missed) as missed
  from reading_gap g join sensor s on s.id = g.sensor_id
  where g.gap_end > '2026-12-12' and g.gap_end <= '2026-12-14' group by 1, 2 order by 1, 2"
```

## Drift detection

A drifting probe (fouling, ageing) reports values that creep away from the truth a
little every day. Without a reference measurement the demo can only look for that
creep: the view `sensor_drift` fits a straight line through a sensor's daily means over
the last `drift_window` days and marks the day *suspect* when the slope exceeds
`max_drift` (unit per day). Nothing is corrected and no reading gets a flag.

| column | meaning |
|---|---|
| `sensor_id` | the sensor |
| `day` | UTC day; the last day of the window |
| `days` | complete days in the window |
| `slope` | trend of the daily means, unit per day (NULL with fewer than 2 complete days) |
| `suspect` | `abs(slope) > max_drift`; NULL until the window has all its days |

- **Daily means** come from the clean hourly means in `reading_1h` (flagged readings
  don't count), each hour weighing the same. A day is complete with at least 22 hourly
  means. The current day is incomplete, so a day is judged after midnight UTC.
- **Why daily means:** a daily cycle doesn't cancel out of a regression on hourly
  values, even over whole days (a daily amplitude of 3 °C can fake 0.6 °C/day over
  3 days); the mean of a complete day removes it.
- **Periods:** the thresholds come from the period covering the day, and days before
  that period's start don't count, so after a recalibration nothing is judged until the
  window has filled again.
- **Limitation:** a real trend (a lake warming for a week) looks the same as drift.
  `suspect` means "check the probe", not "wrong". The simulated signals have no trend,
  so in the demo only the simulator's drift fault produces one.
- **A view, not a flag bit:** drift belongs to days, not readings, and a bit computed
  from the clean rollups would remove its own input. The view reads only `reading_1h`,
  so it keeps working once raw data has a retention period, and it is as fresh as the
  rollups (see [Rollups](rollups.md#rollups)).

```sh
# suspect days per sensor
just psql -c "select s.site, s.signal, d.day::date, round(d.slope::numeric, 3) as slope
  from sensor_drift d join sensor s on s.id = d.sensor_id where d.suspect order by 1, 2, 3"
# trend history of one sensor
just psql -c "select d.day::date, d.days, round(d.slope::numeric, 3) as slope, d.suspect
  from sensor_drift d join sensor s on s.id = d.sensor_id
  where (s.site, s.signal) = ('aare-bern', 'conductivity') order by 1"
```
