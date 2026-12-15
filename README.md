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
    meta["sensors.yaml<br/>just sync-sensors"]
    metrics["Metrics bridge<br/>just metrics"]

    sim -- "application/…/event/up QoS 1<br/>lab/stats/sim" --> broker
    cs -. "same topic + format,<br/>replaces the simulator later" .-> broker
    broker -- "application/+/device/+/event/up<br/>QoS 1" --> ingest
    ingest -- "lab/stats/ingest" --> broker
    ingest -- "to_readings() + sensor_id lookup →<br/>INSERT … ON CONFLICT DO NOTHING" --> db
    db --> grafana
    meta -- "sensor, sensor_config" --> db
    broker -- "$SYS/broker/#, lab/stats/+" --> metrics
    metrics -- "INSERT metric" --> db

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

### Ingest

The ingest subscribes (in `on_connect`, so it resubscribes after a reconnect) to every
uplink, validates it against the message contract, and inserts one row per signal.
Uplinks it can't accept (bad JSON, missing `site` tag or decoded `object`, unknown
sensor) are logged and stored in the `dead_letter` table (see [Dead letters](#dead-letters)). Duplicates (QoS 1 redelivery, retransmissions) hit the primary key
`(sensor_id, time)` and are logged as `0 rows inserted`. Every 60 s the ingest
publishes its counters on `lab/stats/ingest` (see [Broker metrics](#broker-metrics)).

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

### Dead letters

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

To fix an `unknown_sensor`: add the sensor to `sensors.yaml`, `just sync-sensors`, then
`just replay-dead-letters`. The readings that were already stored are absorbed by the
primary key.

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
arrived are absorbed by the primary key. The [Sensor readings](#dashboards) dashboard
shows the dead-letter count of the last 24 h and the latest 10; an alert is still missing.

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
once at the end on `lab/stats/backfill` (see [Broker metrics](#broker-metrics)).

### Backfill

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
[rollups](#rollups). After `just backfill 14`, `just recheck 15d` covers it (14d counts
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

### Faults

Transport faults are configured per device under `faults:`, value faults per signal
under `signals.<name>.faults:`. Like everything else in `sim.yaml`, they can be switched
on and off while `just sim` runs. They apply to `backfill` too. Fault decisions use their own seeded random generator, so turning a fault on
doesn't change the generated values.

| Fault | Config | What it simulates |
|---|---|---|
| `duplicate` | `{p: 0.05, copies: 2}` | with probability `p` per uplink, `copies` extra byte-identical messages (same `deduplicationId`, same `fCnt`), as with QoS 1 redelivery |
| `late` | `{p: 0.05, delay: 2h}` | with probability `p`, the reading is held back and sent `delay` later: `measured_at` keeps the measurement time, `time` is when it was sent, and `fCnt` is the next frame counter at sending (like a device forwarding buffered readings) |
| `outage` | `{p: 0.002, duration: 30m, mode: offline}` | with probability `p` per reading, an outage starts: every reading scheduled within `duration` is lost. `offline`: the device doesn't transmit, `fCnt` has no gap. `lost`: uplinks are sent but lost on the way, so `fCnt` jumps by the number lost |
| `out_of_range` (per signal) | `{p: 0.01, value: -999}` | with probability `p` per reading, the signal reports `value` (e.g. a sensor error code) instead of the simulated value; the ingest flags it `out_of_range` if `value` is outside the sensor's range (see [Data quality](#data-quality)) |
| `spike` (per signal) | `{p: 0.005, magnitude: 8}` | with probability `p` per reading, the signal jumps by `magnitude` up or down (random sign) for that one reading; the [spike check](#spike-check) flags it `spike` within a minute (after a backfill: `just recheck`). If `out_of_range` hits the same reading, `out_of_range` wins |
| `flatline` (per signal) | `{p: 0.001, duration: 3h}` | with probability `p` per reading, the signal freezes at its current value for `duration` (a stuck sensor): no noise and no other value faults while frozen; other signals keep going. Readings lost in an outage stay lost, and the freeze ends on time. The [flatline check](#flatline-check) flags the whole stretch once it has lasted the sensor's `flatline_window` (2 h), within 5 minutes (after a backfill: `just recheck`) |
| `drift` (per signal) | `{p: 0.0002, rate: -10, duration: 7d}` | with probability `p` per reading, the signal starts to drift: an offset growing by `rate` (unit per day, the sign gives the direction) is added for `duration`, then the signal is clean again (a fouled probe until a service visit). A freeze during drift holds the drifted value, spikes come on top. The [drift view](#drift-detection) marks days suspect once the sensor's `drift_window` (3 days) lies inside the episode, after midnight UTC (after a backfill: `just recheck`, which refreshes the rollups). The reset at the end is a step, which the view also reads as a trend for the days whose window contains it |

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
[gap view](#gap-detection):

```sh
just psql -c "select g.* from reading_gap g join sensor s on s.id = g.sensor_id
  where s.site = 'greifensee' and s.signal = 'temperature' order by gap_start"
```

## Sensor metadata

Every measured series is a **sensor**: one `(site, signal)` pair, for example
`limmat-zurich / temperature`. Its thresholds live in [`sensors.yaml`](sensors.yaml),
and `just sync-sensors` writes them to the `sensor` and `sensor_config` tables. The
data-quality checks read them from there (see [Data quality](#data-quality)). `reading` points at its
sensor (`sensor_id`); the ingest looks the id up from `(site, signal)`.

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

**Stored periods are append-only.** `just sync-sensors` compares the file with the
database, in one transaction, and only ever:

- creates sensors that are new,
- appends periods the database doesn't have yet,
- closes the stored open period (when a new entry follows it, or `retired_at` is added).

Any other difference (an edited threshold, a moved `valid_from`, a removed entry,
an un-retired sensor) is refused with an error naming the sensor and period, and
nothing is written. History in the database can't be rewritten from the file: to fix
a stored period, correct it by SQL (and recheck flags, see below), then make the file
match.

New periods may start in the past (a recalibration recorded a day late). The readings
such a period takes over are **rechecked** in the same transaction: their
`out_of_range`/`no_config` bits are recomputed with `config_flags()` and their `spike`
bit with `spike_check()` (a new `max_rate` changes what counts as a spike) and their
`flatline` bit with `flatline_check()`.
Retiring a sensor in the past turns its later readings into `no_config`.

```
$ just sync-sensors
7 sensors (0 new), 1 config periods appended, 41 flags changed by recheck; not in file: none
```

Running it twice changes nothing. A sensor that is in the database but no longer in
the file is left unchanged and reported as a warning.

Recheck by hand (after fixing a period by SQL):

```sh
just psql -c "update reading set flag = (flag & ~3) | config_flags(sensor_id, time, value)
  where flag <> ((flag & ~3) | config_flags(sensor_id, time, value))"
just recheck -infinity
```

```mermaid
erDiagram
    sensor ||--o{ sensor_config : "validity periods"
    sensor ||--o{ reading : "readings"
    sensor {
        serial id PK
        text site "unique with signal"
        text signal
    }
    reading {
        timestamptz time
        int sensor_id FK
        float value
        smallint flag
    }
    sensor_config {
        int sensor_id FK
        tstzrange period "no overlaps per sensor"
        text unit
        float valid_min
        float valid_max
        interval expected_interval
        float max_rate "unit per minute"
        interval flatline_window
        float flatline_tolerance
    }
```

## Data quality

Each reading has a `flag` bitmask; `value` is never changed. A reading with
`flag = 0` passed every check that applies to it.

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
rechecks the affected readings (see [Sensor metadata](#sensor-metadata)). The spike
and flatline checks also change flags after insert. The [rollups](#rollups) pick up such changes
within a day automatically; the sync and `just recheck` refresh older ranges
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

### Spike check

A spike is a single reading that jumps out and back: the rate from the previous
reading and the rate to the next one (|Δvalue| / Δt in unit per minute, by measured
time) both exceed the sensor's `max_rate`, in opposite directions. Only the outlier
is flagged; a level shift (jump without return) is not, and neither is a jump after a
gap, because the long Δt keeps the rate small. Readings without `max_rate` or without
a neighbour on both sides are never spikes.

Known limitations: the check sees only one neighbour on each side, so it misjudges
spikes that come close together.

- A normal reading between two spikes in the same direction looks like a spike
  itself and is flagged too. For example, in `16.5, 8.5, 16.5, 8.4, 16.5` the middle
  `16.5` gets the bit along with both `8.x` readings (seen in a live run with the
  [spike fault](#faults) at `p: 0.3`).
- Two consecutive spikes in the same direction look like a short level shift: neither
  is flagged.
- The newest reading has no successor yet; it is judged on the first job run after
  the next reading arrives.

At realistic fault rates the first two cases are rare, since spikes must arrive back
to back or one reading apart. A check against the median of a wider window (a Hampel
filter) would resolve them, at the cost of waiting for more later readings.

The check needs the *next* reading, so it can't run at insert. It runs in the
database: the function `spike_check(from, to, sensor_id)` re-evaluates the `spike` bit
for a time range, and a TimescaleDB job (`spike_job`) calls it every minute for the
last 6 hours. A late reading inside those 6 hours updates its neighbours' bits on the
next run. For readings that arrive later than that, including everything a
[backfill](#backfill) writes, rerun the check by hand once the ingest has caught up:

```sh
just jobs                                           # job status, last run, failures
just recheck 2026-12-01                             # spike and flatline, all sensors from a time on
just recheck 14d                                    # ... from 14 days before now (also 2h, 30m, '3 days')
just recheck 2026-12-01 limmat-zurich/temperature   # one sensor (an unknown name rechecks all)
just psql -c "select alter_job(job_id, config => '{\"lookback\": \"1 day\"}')
  from timescaledb_information.jobs where proc_name = 'spike_job'"   # widen the window
```

### Flatline check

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
Older late data and backfills: `just recheck <since>` (see [Spike check](#spike-check)).

```sh
# stuck stretches per sensor
just psql -c "select s.site, s.signal, min(r.time), max(r.time), count(*)
  from reading r join sensor s on s.id = r.sensor_id where r.flag & 8 <> 0
  group by 1, 2 order by 1, 2"
```

### Gap detection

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

### Drift detection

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
  rollups (see [Rollups](#rollups)).

```sh
# suspect days per sensor
just psql -c "select s.site, s.signal, d.day::date, round(d.slope::numeric, 3) as slope
  from sensor_drift d join sensor s on s.id = d.sensor_id where d.suspect order by 1, 2, 3"
# trend history of one sensor
just psql -c "select d.day::date, d.days, round(d.slope::numeric, 3) as slope, d.suspect
  from sensor_drift d join sensor s on s.id = d.sensor_id
  where (s.site, s.signal) = ('aare-bern', 'conductivity') order by 1"
```

## Rollups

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
  data older than a day. A [backfill](#backfill) needs `just recheck <start>`,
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

## Broker metrics

`just metrics` runs a small bridge (`src/mqtt_lab/metrics.py`) that stores broker and
client counters in the `metric` hypertable, one row per value received:

| column | meaning |
|---|---|
| `time` | when the bridge received the value |
| `source` | `broker`, or the client that published the counter (`sim`, `backfill`, `ingest`) |
| `name` | e.g. `publish/messages/dropped`, `clients/connected`, `acked` |
| `value` | the number |

- **Broker:** Mosquitto checks about 70 `$SYS/broker/...` topics every 10 s
  (`sys_interval` in `mosquitto.conf`) and publishes those whose value changed; a new
  subscriber gets all of them (retained). So `uptime` and the load averages arrive every
  10 s, `publish/messages/dropped` only when it changes. The bridge stores every numeric one under its
  topic minus the `$SYS/broker/` prefix (`19010 seconds` becomes 19010; the version
  string is skipped). Counters such as `publish/messages/dropped` are cumulative since
  the broker started; the `load/.../1min` values are Mosquitto's own moving averages per
  minute.
- **Clients:** counters published as a flat JSON object on `lab/stats/<source>`
  (model `ClientStats` in `models.py`), cumulative since the client started, QoS 0.
  Invalid payloads are logged and skipped.

  | source | when | counters |
  |---|---|---|
  | `sim` | every minute | `published` (incl. duplicates), `duplicates`, `acked` (PUBACKs) |
  | `backfill` | once at the end | same as `sim` |
  | `ingest` | every 60 s | `uplinks` (received), `rejected` (dead-lettered), `inserted` / `duplicate` (reading rows) |

  `acked` counts PUBACKs of uplinks only; the stats messages themselves (QoS 0)
  are not counted. Rows that a partially known uplink stored before it was
  dead-lettered are not in `inserted`.

The bridge is independent of the ingest, so broker metrics keep coming while the ingest
is down. It writes up to roughly half a million rows a day; retention comes with the
retention task.

```sh
# latest value of a few broker metrics
just psql -c "select distinct on (name) name, value, time from metric
  where source = 'broker' and name in ('clients/connected', 'publish/messages/dropped', 'store/messages/count')
  order by name, time desc"
```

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
  [Gap detection](#gap-detection)).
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

## Quick start

Requirements: Docker (Docker Desktop or Colima), [uv](https://docs.astral.sh/uv/),
[just](https://just.systems).

```sh
just up          # Mosquitto :1883, TimescaleDB :5432, Grafana :3000, applies DB migrations
uv sync
just sync-sensors  # sensor metadata from sensors.yaml -> DB (required: unknown sensors are dead-lettered)
just ingest      # terminal 1: MQTT -> TimescaleDB
just sim         # terminal 2: live simulated sensors
just metrics     # optional, terminal 3: broker metrics -> TimescaleDB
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
| `just sync-sensors [file]` | write sensor metadata from `sensors.yaml` (or another file) to the DB |
| `just recheck <since> [site/signal]` | re-evaluate spike and flatline flags from a time on (data later than the jobs' windows, backfills), then refresh the rollups; `<since>` is a timestamp (`2026-12-01`, `-infinity`) or a span back from now (`14d`, `2h`) |
| `just refresh-rollups <since>` | refresh both rollups from a time on (changes older than their 1-day window); `<since>` as for `recheck` |
| `just jobs` | TimescaleDB background jobs (spike and flatline checks, rollup refresh policies) and their last runs |
| `just ingest` | run the ingest service (MQTT → TimescaleDB) |
| `just metrics` | run the metrics bridge (`$SYS` and client counters → `metric` table) |
| `just dead-letters` | list the latest rejected uplinks |
| `just replay-dead-letters` | re-run rejected uplinks through the ingest; deletes the accepted ones |
| `just watch [topic]` | print broker messages matching a topic filter (default `#`) |
| `just psql` | psql shell on the database |
| `just check` | run the pre-commit hooks on all files |
| `just test [args]` | run the test suite (pytest; no broker or DB needed) |

Check what arrived:

```sh
just watch 'application/#'    # raw uplinks on the broker
just psql -c "select s.site, s.signal, count(*), max(r.time) from reading r join sensor s on s.id = r.sensor_id group by 1, 2"
```

- Grafana: http://localhost:3000 (admin / admin). The TimescaleDB datasource and the
  dashboards (folder mqtt_lab, see [Dashboards](#dashboards)) are provisioned automatically.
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
`schema_migrations` table. `just up` applies pending migrations automatically. The
resulting schema (tables, views, jobs) is drawn in [docs/schema.md](docs/schema.md);
update it with every migration.

```sh
just new-migration add_sensor_table   # creates db/migrations/<timestamp>_add_sensor_table.sql
# write the SQL under "-- migrate:up" (and the undo under "-- migrate:down")
just migrate                          # apply
just migrate status                   # what's applied / pending
just migrate rollback                 # undo the latest
```

Never edit a migration that has been applied or committed; add a new one. Some
TimescaleDB statements refuse to run inside a transaction (e.g.
`refresh_continuous_aggregate`). Put such a statement alone in its own file marked
`-- migrate:up transaction:false`: dbmate sends a file as one request, and Postgres
runs a request with several statements as a transaction anyway.

## Repository layout

```
docker-compose.yaml         Mosquitto, TimescaleDB, Grafana (pinned images, named volumes)
mosquitto.conf              broker config (anonymous, lab only, persistence)
grafana/provisioning/       Grafana datasource and dashboards (JSON in dashboards/json/), loaded at startup
src/main.py                 ingest entry point
src/mqtt_lab/db.py          DB connection
db/migrations/              database schema (dbmate SQL migrations)
docs/schema.md              schema reference (mermaid ER diagram, functions, jobs)
src/mqtt_lab/subscriber.py  MQTT → reading table; rejects → dead_letter, replay
src/mqtt_lab/metrics.py     $SYS + client counters → metric table (mqtt-lab-metrics)
src/mqtt_lab/models.py      message contracts: ChirpStack uplink, client stats
src/mqtt_lab/mapping.py     uplink → reading rows
src/mqtt_lab/sensors.py     sensors.yaml models + sync into sensor / sensor_config
src/mqtt_lab/admin.py       mqtt-lab-admin CLI (sync-sensors, replay-dead-letters)
src/mqtt_lab/sim/           sensor simulator (config, values, publisher, run loop, CLI)
sim.yaml                    simulator config
sensors.yaml                sensor metadata (units, thresholds, validity periods)
tests/                      pytest suite
AGENTS.md                   conventions, design notes, task list
.pre-commit-config.yaml     ruff format + pyright on every commit
justfile                    shortcuts: `just` lists them
```
