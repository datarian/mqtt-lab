---
title: Simulator
description: "Sensor simulator reference: sim.yaml keys, hot reload, backfill of history, and fault injection."
created: 2026-12-26
last_updated: 2026-12-26
---

# Simulator

`just sim` starts simulated probes that publish ChirpStack uplinks (see the
[message contract](architecture.md#message-contract)), configured
in [`sim.yaml`](../sim.yaml). **Edit the file while the simulator runs and the changes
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
| `devices[].signals.<name>.faults.<fault>` | off | value faults `out_of_range`, `spike`, `flatline`, `drift`, see [Faults](#faults) |
| `devices[].faults.<fault>` | off | transport faults `duplicate`, `late`, `outage`, see [Faults](#faults) |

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

The simulator logs published vs. acknowledged (PUBACK) counts every minute and on exit,
and publishes them on `lab/stats/sim` every minute; a backfill publishes its counters
once at the end on `lab/stats/backfill` (see [Broker metrics](monitoring.md#broker-metrics)).

## Backfill

`just backfill [days] [config]` publishes N days (default 14) of history through MQTT as
fast as the broker accepts, so rollup, retention and late-data demos have data to work
with. Messages carry historic timestamps (`time` = `measured_at`) and go through the
same topic and format as live traffic. Every 1000 messages it waits for a PUBACK, which
keeps memory bounded. It uses its own MQTT client ID, so it can run while `just sim` is
running. With the example `sim.yaml`, one day is 5760 messages.

Backfilled readings are older than the windows of the spike job (6 h) and the flatline
job (8 h), so they get no `spike` or `flatline` bits on their own, and the rollups'
policy covers only the last day. Once the ingest has caught up, run
`just recheck <backfill start>`: it rechecks spikes and flatlines and refreshes the
[rollups](rollups.md#rollups). After `just backfill 14`, `just recheck 15d` covers it (14d counts
back from the recheck, which runs a little after the backfill started).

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

## Faults

Faults are switched on in `sim.yaml` and, like everything else there, can be changed
while `just sim` runs. They apply to `backfill` too. Fault decisions use their own
seeded random generator, so turning a fault on doesn't change the generated values.

| Fault | Where | Example config | Simulates |
|---|---|---|---|
| [`duplicate`](#duplicate) | device | `{p: 0.05, copies: 2}` | QoS 1 redelivery |
| [`late`](#late) | device | `{p: 0.05, delay: 2h}` | a device forwarding buffered readings |
| [`outage`](#outage) | device | `{p: 0.002, duration: 30m, mode: offline}` | a silent device, or uplinks lost on the way |
| [`out_of_range`](#out_of_range) | signal | `{p: 0.01, value: -999}` | a sensor error code |
| [`spike`](#spike) | signal | `{p: 0.005, magnitude: 8}` | a single outlier |
| [`flatline`](#flatline) | signal | `{p: 0.001, duration: 3h}` | a stuck sensor |
| [`drift`](#drift) | signal | `{p: 0.0002, rate: -10, duration: 7d}` | a fouled probe until a service visit |

Device faults (transport) go under `devices[].faults:`, signal faults (values) under
`devices[].signals.<name>.faults:`. `p` is always a probability per uplink (device
faults) or per reading (signal faults).

`sim.yaml` has a commented-out example of each: `duplicate` and `out_of_range`
(temperature) on `river-probe-1`, `late`, `flatline` and `drift` (conductivity) on
`river-probe-2`, `outage` and `spike` (temperature) on `lake-probe-1`. Uncomment one to
try.

### `duplicate`

With probability `p`, the uplink is followed by `copies` (default 1) extra byte-identical messages
(same `deduplicationId`, same `fCnt`).

The simulator's log line then reads `published N (incl. D duplicates), acked N`, and the
ingest logs `0 rows inserted` for each duplicate: the primary key absorbs them. Check
that duplicates didn't add rows (one day of backfill with the fault on):

```sh
just psql -c "delete from reading"     # start empty
just ingest                            # terminal 1
just backfill 1                        # terminal 2: "published 5922 (incl. 162 duplicates)"
just psql -c "select count(*) from reading"   # still 12960: one row per signal per uplink
```

### `late`

With probability `p`, the reading is held back and sent `delay` later. `measured_at`
keeps the measurement time, `time` is when it was sent, and `fCnt` is the next frame
counter at sending.

- Late uplinks land in `reading` at their `measured_at`, so rows appear in the past: the
  late-data case that rollups have to handle.
- In `just sim`, held-back readings wait in memory and are discarded (with a log line)
  on Ctrl-C. A device removed by hot reload still sends the readings it holds.
- In `just backfill`, readings due after the end of the backfill are sent at the end
  with a shorter delay.

### `outage`

With probability `p` per reading, an outage starts: every reading scheduled within
`duration` (required) is lost. Every outage start is logged with device, mode and end time.

| `mode` | Meaning | `fCnt` |
|---|---|---|
| `offline` (default) | the device doesn't transmit | no gap |
| `lost` | uplinks are sent but lost on the way | jumps by the number lost |

Outages show up as gaps longer than the device's interval. Readings already held back by
`late` are still sent during an outage (a simplification). Find the gaps with the
[gap view](data-quality.md#gap-detection):

```sh
just psql -c "select g.* from reading_gap g join sensor s on s.id = g.sensor_id
  where s.site = 'greifensee' and s.signal = 'temperature' order by gap_start"
```

### `out_of_range`

With probability `p`, the signal reports `value` instead of the simulated value. The
ingest flags it `out_of_range` if `value` is outside the sensor's range (see
[Data quality](data-quality.md#data-quality)).

### `spike`

With probability `p`, the signal jumps by `magnitude` up or down (random sign) for that
one reading. The [spike check](data-quality.md#spike-check) flags it `spike` within a
minute (after a backfill: `just recheck`). If `out_of_range` hits the same reading,
`out_of_range` wins.

### `flatline`

With probability `p`, the signal freezes at its current value for `duration`. Every
flatline start is logged with device, signal, frozen value and end time.

- While frozen, the signal has no noise and no other value faults; other signals keep
  going.
- Readings lost in an outage stay lost, and the freeze ends on time.
- Removing the fault during a freeze lets it run to its end.
- The [flatline check](data-quality.md#flatline-check) flags the whole stretch once it
  has lasted the sensor's `flatline_window` (2 h), within 5 minutes (after a backfill:
  `just recheck`).

### `drift`

With probability `p`, the signal starts to drift: an offset growing by `rate` (unit per
day, the sign gives the direction) is added for `duration`, then the signal is clean
again. Every drift start is logged with device, signal, rate and end time.

- A freeze during drift holds the drifted value; spikes come on top.
- Removing the fault during a drift lets it run to its end.
- The [drift view](data-quality.md#drift-detection) marks days suspect once the sensor's
  `drift_window` (3 days) lies inside the episode, after midnight UTC (after a backfill:
  `just recheck`, which refreshes the rollups).
- The reset at the end is a step, which the view also reads as a trend for the days
  whose window contains it.
