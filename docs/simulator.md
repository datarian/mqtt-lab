---
title: Simulator
description: "Sensor simulator reference: sim.yaml keys, hot reload, backfill of history, and fault injection."
created: 2026-12-26
last_updated: 2026-12-26
---

# Simulator

`just sim` starts simulated probes that publish the uplinks described above, configured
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
| `devices[].signals.<name>.faults.out_of_range.p` / `.value` | off | value fault, see [Faults](#faults) |
| `devices[].signals.<name>.faults.spike.p` / `.magnitude` | off | value fault, see [Faults](#faults) |
| `devices[].signals.<name>.faults.flatline.p` / `.duration` | off | value fault, see [Faults](#faults) |
| `devices[].signals.<name>.faults.drift.p` / `.rate` / `.duration` | off | value fault, see [Faults](#faults) |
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

Transport faults are configured per device under `faults:`, value faults per signal
under `signals.<name>.faults:`. Like everything else in `sim.yaml`, they can be switched
on and off while `just sim` runs. They apply to `backfill` too. Fault decisions use their own seeded random generator, so turning a fault on
doesn't change the generated values.

| Fault | Config | What it simulates |
|---|---|---|
| `duplicate` | `{p: 0.05, copies: 2}` | with probability `p` per uplink, `copies` extra byte-identical messages (same `deduplicationId`, same `fCnt`), as with QoS 1 redelivery |
| `late` | `{p: 0.05, delay: 2h}` | with probability `p`, the reading is held back and sent `delay` later: `measured_at` keeps the measurement time, `time` is when it was sent, and `fCnt` is the next frame counter at sending (like a device forwarding buffered readings) |
| `outage` | `{p: 0.002, duration: 30m, mode: offline}` | with probability `p` per reading, an outage starts: every reading scheduled within `duration` is lost. `offline`: the device doesn't transmit, `fCnt` has no gap. `lost`: uplinks are sent but lost on the way, so `fCnt` jumps by the number lost |
| `out_of_range` (per signal) | `{p: 0.01, value: -999}` | with probability `p` per reading, the signal reports `value` (e.g. a sensor error code) instead of the simulated value; the ingest flags it `out_of_range` if `value` is outside the sensor's range (see [Data quality](data-quality.md#data-quality)) |
| `spike` (per signal) | `{p: 0.005, magnitude: 8}` | with probability `p` per reading, the signal jumps by `magnitude` up or down (random sign) for that one reading; the [spike check](data-quality.md#spike-check) flags it `spike` within a minute (after a backfill: `just recheck`). If `out_of_range` hits the same reading, `out_of_range` wins |
| `flatline` (per signal) | `{p: 0.001, duration: 3h}` | with probability `p` per reading, the signal freezes at its current value for `duration` (a stuck sensor): no noise and no other value faults while frozen; other signals keep going. Readings lost in an outage stay lost, and the freeze ends on time. The [flatline check](data-quality.md#flatline-check) flags the whole stretch once it has lasted the sensor's `flatline_window` (2 h), within 5 minutes (after a backfill: `just recheck`) |
| `drift` (per signal) | `{p: 0.0002, rate: -10, duration: 7d}` | with probability `p` per reading, the signal starts to drift: an offset growing by `rate` (unit per day, the sign gives the direction) is added for `duration`, then the signal is clean again (a fouled probe until a service visit). A freeze during drift holds the drifted value, spikes come on top. The [drift view](data-quality.md#drift-detection) marks days suspect once the sensor's `drift_window` (3 days) lies inside the episode, after midnight UTC (after a backfill: `just recheck`, which refreshes the rollups). The reset at the end is a step, which the view also reads as a trend for the days whose window contains it |

`sim.yaml` has commented-out examples: `duplicate` on `river-probe-1`, `late` on
`river-probe-2`, `outage` on `lake-probe-1`, `out_of_range` on `river-probe-1` temperature,
`spike` on `lake-probe-1` temperature, `flatline` and `drift` on `river-probe-2`
conductivity; uncomment one to try. Every outage start is logged with device, mode and
end time, every flatline start with device, signal, frozen value and end time, every
drift start with device, signal, rate and end time. Removing the fault during a freeze
or drift lets it run to its end.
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
`late` are still sent during an outage (a simplification). Find them with the
[gap view](data-quality.md#gap-detection):

```sh
just psql -c "select g.* from reading_gap g join sensor s on s.id = g.sensor_id
  where s.site = 'greifensee' and s.signal = 'temperature' order by gap_start"
```
