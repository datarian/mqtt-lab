# AGENTS.md

Guidance for coding agents working in this repository.

## What this project is

A self-contained demo of a distributed sensor network: simulated sensors publish
readings over MQTT, an ingest service writes them to TimescaleDB, and Grafana shows
both the readings and the health of the MQTT broker. Everything runs locally via
Docker Compose; the Python services run on the host.

The demo exists to show how to handle these concerns, so they matter more than features:

1. **Idempotency**: the same message can arrive more than once (MQTT QoS 1, LoRaWAN
   retransmissions, ChirpStack multi-gateway reception).
2. **Data quality**: gaps, out-of-range values, spikes, flatlines, and a strategy for drift.
3. **TimescaleDB lifecycle**: rollups (continuous aggregates), retention, late-arriving data.
4. **Observability**: Grafana dashboards for sensor readings and for Mosquitto and client status.

Sensor traffic is simulated. Nothing talks to real hardware.

## Architecture

Target data flow (★ = not built yet, see [Task list](#task-list)):

```
★ sensor simulator ──► ★ ChirpStack v4 (+ gateway bridge, Redis) ──► Mosquitto ──► ingest (subscriber.py) ──► TimescaleDB ──► Grafana
                                                                       │                                  ▲
                                                                       └── $SYS topics ──► metrics bridge ──┘
```

| Component | Where | Status |
|---|---|---|
| Mosquitto 2.1 | `docker-compose.yaml`, `mosquitto.conf` | running, anonymous, persistence on a volume |
| TimescaleDB 2.32 (PG16) | `docker-compose.yaml` service `db` | running, data on a volume |
| Grafana OSS 13 | `docker-compose.yaml`, `grafana/provisioning/` | running, TimescaleDB datasource and dashboards "Sensor readings" and "Broker and clients" provisioned |
| Ingest subscriber | `src/mqtt_lab/subscriber.py`, `src/main.py` | ChirpStack uplinks → `reading`; rejected uplinks go to `dead_letter` (`just replay-dead-letters`); no persistent session yet; counters published on `lab/stats/ingest` |
| Schema | `db/migrations/` (dbmate) | `reading` hypertable, `sensor` + `sensor_config`, `dead_letter`; applied by `just up` |
| Sensor simulator | `src/mqtt_lab/sim/`, `sim.yaml` | live mode with hot reload (`just sim`), backfill (`just backfill`); faults: `duplicate`, `late`, `outage`, `out_of_range`, `spike`, `flatline`, `drift`; counters on `lab/stats/sim` / `lab/stats/backfill` |
| ChirpStack v4 | — | missing |
| Sensor metadata | `sensors.yaml`, `src/mqtt_lab/sensors.py`, `just sync-sensors` | `sensor` + `sensor_config` (validity periods) synced from YAML; `reading.sensor_id` references `sensor` |
| Data-quality checks | `config_flags()`, `spike_check()` + `spike_job`, `flatline_check()` + `flatline_job`, views `reading_gap`, `sensor_drift` (migrations), `subscriber.py` | out-of-range and no-config bits set on insert; spike bit by a TimescaleDB job (every minute, 6 h window); flatline bit by a job (every 5 minutes, 8 h window); gaps listed by the view (closed and open); drift suspects by `sensor_drift` (trend of daily means) |
| Rollups / retention | `reading_5m`, `reading_1h` (migrations), `just refresh-rollups` | continuous aggregates (clean-only avg/min/max, flag counts), real-time, 1-day refresh policies; retention missing |
| Broker metrics | `src/mqtt_lab/metrics.py`, `just metrics`, `metric` table | numeric `$SYS/broker/#` values and `lab/stats/+` client counters stored; sim, backfill and ingest publish their counters; dashboard "Broker and clients" |

## Repository layout

```
docker-compose.yaml        # mosquitto, db (timescaledb), grafana
mosquitto.conf             # listener 1883, anonymous (lab only), persistence
grafana/provisioning/      # datasource and dashboards (JSON in dashboards/json/) loaded at Grafana start
pyproject.toml / uv.lock   # Python 3.13, managed with uv
src/main.py                # entry point: DB connection + MQTT loop
src/mqtt_lab/db.py    # DB connection only
db/migrations/             # schema: dbmate SQL migrations
docs/                      # topic docs linked from the README: architecture, simulator, sensors,
                           # data-quality, rollups, monitoring, development
docs/schema.md             # schema reference: mermaid ER diagram, functions, jobs
src/mqtt_lab/subscriber.py  # MQTT → reading table; rejects → dead_letter, replay
src/mqtt_lab/metrics.py     # $SYS + client counters → metric table
src/mqtt_lab/models.py     # message contracts: ChirpStack uplink, client stats
src/mqtt_lab/mapping.py    # uplink -> reading rows
src/mqtt_lab/sensors.py    # sensors.yaml models + sync
src/mqtt_lab/admin.py      # mqtt-lab-admin CLI
src/mqtt_lab/sim/          # simulator: config, values, faults, publisher, runner, backfill, cli
sim.yaml                   # simulator config (hot-reloaded)
sensors.yaml               # sensor metadata (just sync-sensors)
tests/                     # pytest
```

## Running locally

```sh
just up                       # broker, db, grafana; applies DB migrations
uv sync                       # Python deps
just sync-sensors             # sensor metadata from sensors.yaml -> DB
just ingest                   # ingest service (runs on the host)
just metrics                  # broker metrics + client counters -> metric table
just watch 'lab/#'            # print broker traffic for a topic filter
just dead-letters              # rejected uplinks (replay: just replay-dead-letters)
uv run pre-commit install     # once: ruff format + pyright on every commit
just check                    # run the hooks on all files
```

All everyday commands are recipes in the `justfile` (`just` lists them). When adding a
runnable component (simulator, jobs), add a recipe for it and list it in
`docs/development.md` (and in the README's short table if it is an everyday command).

- Grafana: http://localhost:3000 (admin/admin on first login).
- Postgres: `postgres` / `lab`, database `postgres`.

### Hostnames: host vs. container

- Code running **on the host** (everything under `src/`) uses `localhost:1883` and
  `localhost:5432`.
- Config running **inside a container** (Grafana datasources, ChirpStack config) uses
  the Compose service names: `db:5432`, `mosquitto:1883`.
- `db` does not resolve on the host. Don't "fix" a host-side connection error by
  switching to `db`.

### Known environment pitfalls (macOS + Colima)

- **Bind mounts need the project folder shared with the Colima VM.** If
  `~/.colima/default/colima.yaml` has an explicit `mounts:` list, it replaces the
  default `$HOME` share. A missing share makes Docker create an empty *directory* at
  the mount source, which shows up as "mount a directory onto a file". Check with
  `docker run --rm -v "$PWD":/w alpine ls /w`.
- **Local Homebrew Postgres steals `localhost:5432`.** A native Postgres bound to
  `127.0.0.1`/`::1` wins over Colima's port forward, so host code silently talks to
  the wrong server (symptoms: `create_hypertable ... does not exist`,
  `role "postgres" does not exist`). Check with `lsof -nP -iTCP:5432 -sTCP:LISTEN`:
  only the `ssh` (Colima) line should be listening. Several `postgresql@NN` Homebrew
  services may be installed; `brew services list`.

## Conventions

### Working style (from the repo owner)

- Ask before making non-trivial design decisions. Several are listed as open below;
  don't settle them silently.
- Simplest thing that works; no abstractions that weren't asked for.
- Don't touch code unrelated to the task.
- Small, single-topic PRs (aim for < ~250 changed lines, ~10 files). Never commit to
  `main`; one feature branch per topic, merged locally by the owner. The remote is
  `origin` = `github.com/datarian/mqtt-lab` (private).
  Keep schema changes in separate commits from feature code.
- Keep the docs current with every change, including their mermaid diagrams. `README.md`
  stays short (overview, quick start, running a simulation, everyday commands);
  details go in the topic page under `docs/`, linked from the README's documentation
  table. Each page in `docs/` has YAML frontmatter (`title`, `description`, `created`,
  `last_updated`): set `last_updated` to the date of every change. Update the task list in this file as items get done.

### Python

- Python 3.13, `uv` for everything (`uv add`, `uv run`; dev tools via `uv add --dev`).
- The pre-commit hook runs `ruff format` and `pyright` (standard mode, `src/`). Code must
  pass both; don't bypass with `--no-verify`.
- Libraries in use: `paho-mqtt` 2.x (always `CallbackAPIVersion.VERSION2`),
  `psycopg` 3, `orjson`, `pydantic` 2. Prefer these and the standard library over new
  dependencies.
- Message contracts are pydantic models in `mqtt_lab/models.py`, shared by simulator and
  ingest. Tests: `just test` (pytest, no broker or DB needed).

### MQTT

- Contract: ChirpStack v4 uplink events (JSON) on
  `application/<application_id>/device/<dev_eui>/event/up`, modelled in
  `mqtt_lab/models.py`. The simulator publishes them; real ChirpStack will later publish
  the same topic and format.
- The ingest subscribes to `application/+/device/+/event/up` with QoS 1, in `on_connect`.
- Broker limit: `max_queued_messages 100000` in `mosquitto.conf`. With the default
  (1000), a backfill (~5000 msg/s) outran the ingest (~230 msg/s, one insert per uplink)
  and Mosquitto silently dropped 3873 of 5760 messages. PUBACKs to the publisher don't
  reveal this; only `$SYS/broker/publish/messages/dropped` does. Backfills well beyond
  100k messages need a faster (batching) ingest.

### Database

- Raw readings live in the `reading` hypertable, partitioned on `time`.
  Primary key `(sensor_id, time)`; `sensor_id` references `sensor`.
- Treat raw readings as **immutable**: quality flags and corrections go in their own
  columns or tables, never overwrite `value`. *(Proposed; confirm with the owner.)*
- Config-based quality bits come from `config_flags()` only (ingest insert, and later the
  sensor sync's recheck).
- The spike bit comes from `spike_check()` only (the `spike_job` TimescaleDB job, the
  sensor sync's recheck, `just recheck`). Jobs are created in migrations
  (`add_job`), never by hand.
- The flatline bit comes from `flatline_check()` only (the `flatline_job` TimescaleDB
  job, the sensor sync's recheck, `just recheck`). It rechecks from
  `from − flatline_reach()`, and refreshes after a recheck start that much earlier.
- Gaps come from the view `reading_gap` only (computed on read, no flag bit). Filter it
  on `gap_end`, which reaches the `reading` index and chunk exclusion.
- Drift suspects come from the view `sensor_drift` only (daily means from
  `reading_1h`, computed on read; no flag bit, no correction).
- Rollups (`reading_5m`, `reading_1h`) aggregate clean readings only (`flag = 0`) plus
  per-bit flag counts. Anything that changes flags or inserts data older than one day
  must refresh them (`refresh_continuous_aggregate`, outside a transaction): the sensor
  sync and `just recheck` do; otherwise `just refresh-rollups <since>`. All three
  round the start down to the full hour (a refresh skips buckets only partly inside its
  window). The sync and `just recheck` first go back by `flatline_reach()`.
- `sensor_config` periods are append-only: the sync appends and closes the open period,
  refuses other changes, and rechecks flags from the new period's start.
- Schema changes only through new dbmate migration files in `db/migrations/`
  (`just new-migration <name>`, then `just migrate`). Never edit a migration once it is
  applied or committed; never create schema from application code.
- Each migration has a `-- migrate:down` section that undoes it.
- Update `docs/schema.md` (diagram, objects, functions and jobs) with every migration.
- TimescaleDB statements that refuse to run in a transaction (e.g. creating a
  continuous aggregate with data, `refresh_continuous_aggregate`) go **alone** in a file
  marked `-- migrate:up transaction:false`: dbmate sends a file as one request, and
  Postgres runs a multi-statement request as a transaction (see the `fill_rollup_*`
  migrations).
- Migrations are committed separately from the code that uses them.

## Topic notes

### Idempotency

**Now:** natural key `(sensor_id, time)` plus `INSERT ... ON CONFLICT DO NOTHING`.
Exact duplicates are dropped.

**Gaps to address:**
- A re-sent message with the same key but a *different* value is silently discarded.
  Decide whether to keep first, keep last, or log the conflict.
- The client uses a clean session with a random client ID, so the broker queues nothing
  while the ingest is down. QoS 1 only covers outages with a fixed `client_id` plus a
  persistent session (MQTT 5 `clean_start=False` with a session expiry).
- Mosquitto persists queued messages of persistent sessions on the `mosquitto_data`
  volume, so they survive broker restarts (verified manually).
- With ChirpStack, `deduplicationId` and the device frame counter (`fCnt`) are the
  natural dedup keys for uplinks.
- The simulator should deliberately produce duplicates (re-publish, DUP flag) so
  idempotency can be demonstrated.

### Data quality

`reading.flag` is a quality bitmask (encoding below). Checks:

| Check | Needs | Notes |
|---|---|---|
| Out-of-range | per-sensor min/max (metadata) | per message, can run at ingest |
| Spike | previous value(s), max rate of change | out and back vs. `max_rate`; scheduled SQL job (`spike_check()`) |
| Flatline | window ending at each reading, tolerance, expected interval | whole stuck stretch; scheduled SQL job (`flatline_check()`) |
| Gap | previous reading, expected interval | view `reading_gap` (closed and open gaps, `missed`), computed on read; no flag bit |
| Drift | daily means from `reading_1h`, `drift_window`, `max_drift` | view `sensor_drift` (trend slope of daily means, suspect only), computed on read; no flag bit, no correction |

Threshold semantics (in `sensor_config`, from `sensors.yaml`): `max_rate` is
|Δvalue| / Δt in unit per minute between consecutive readings ordered by measured
time; flatline is max − min over `flatline_window` ≤ `flatline_tolerance`; drift is the
`regr_slope` (unit per day) of complete daily means over `drift_window` (whole days)
vs. `max_drift`. Checks use the config period that covers the reading's measured time
(`period @> time`).

Flag encoding (decided): bitmask in `reading.flag`, 1 = `out_of_range`, 2 = `no_config`,
4 = `spike`, 8 = `flatline`; new checks take the next free bit. Per-message checks that only need
`sensor_config` run in the ingest insert via the SQL function `config_flags()` (single
definition; changing it needs a migration). Windowed checks (decided with spike) run
as TimescaleDB jobs that re-evaluate a lookback window (spike: every minute, 6 h;
flatline: every 5 minutes, 8 h); older late data, including every backfill, is
rechecked by hand (`just recheck <start>`, after the ingest has caught up).

### Rollups, retention, late data

- Continuous aggregates `reading_5m` and `reading_1h` (decided: clean-only avg/min/max,
  count, per-bit flag counts; real-time aggregation). A daily level can be added when
  ranges grow to months.
- Refresh policy windows (`start_offset`) set how late data can arrive and still be
  folded into rollups automatically. Anything later needs a manual
  `refresh_continuous_aggregate`. Policy window: 1 day (covers the simulator's `late`
  fault, the spike job's 6 h and the flatline job's 8 h).
- Flags change after insert too: a sensor-sync recheck (backdated period or
  retirement) rewrites flags of old readings, and the spike and flatline jobs rewrite
  bits 4 and 8 for readings up to 6 h / 8 h old (older via `just recheck`). Continuous
  aggregates record those changes but refresh them only inside their policy window.
  The sync refreshes both aggregates from the earliest `recheck_from` after its commit;
  `just recheck` refreshes from its `since`. Both go back by `flatline_reach()` first.
- Retention: drop raw chunks after a short period, keep rollups longer. The raw
  retention period must be longer than the aggregates' 1-day refresh window, or late
  data can be dropped before it is aggregated. Every explicit refresh (sync,
  `recheck`, `refresh-rollups`) must then start no earlier than the retention
  cutoff: refreshing a range whose raw chunks were dropped deletes those rollup buckets.
  The cap applies to the rounded start.
- Optional: compression (columnstore) on older raw chunks. Note how it interacts with
  late inserts.

### Grafana / broker monitoring

- Sensor panels: raw and rolled-up readings, with flagged points highlighted.
- Broker panels from Mosquitto `$SYS/broker/...` (published every `sys_interval`
  seconds): clients connected, messages received/sent, publish messages
  received/sent/dropped, stored/retained message counts, load averages, bytes.
  `dropped` is the key panel: it is the only signal for queue overflow (see MQTT above).
- Mosquitto publishes a `$SYS` topic only when its value changed (all of them, retained,
  on subscribe), so broker rows in `metric` are sparse: panels take the latest value
  regardless of the time range, carry the last sample into the range and up to its end,
  and draw steps.
  Counter increases come from the previous sample; a decrease is a restart.
- Mosquitto `$SYS` does **not** expose PUBACK counts. "Acknowledged" has to come from
  the clients: the simulator counts publishes vs. PUBACKs (`on_publish` fires on PUBACK
  for QoS 1), and the ingest counts messages received vs. rows actually inserted
  (inserted vs. dropped as duplicates). Both publish their counters on
  `lab/stats/<source>` (`ClientStats`); the simulator's `acked` counts PUBACKs of
  uplinks only.
- Broker metrics (decided): a small `$SYS` → TimescaleDB bridge (`just metrics`) writes
  the `metric` table; client counters travel over MQTT (`lab/stats/<source>`,
  `ClientStats`) and are stored by the same bridge. No Prometheus.
- Grafana datasources and dashboards are provisioned from `grafana/provisioning/`, never
  created by hand. The datasource has the fixed uid `timescaledb`; reference it by uid
  in dashboard JSON. Dashboard JSON lives in `grafana/provisioning/dashboards/json/`; UI
  saves are refused (`allowUiUpdates: false`): edit in the UI, export as JSON (not "for
  sharing externally"), replace the file, commit. `tests/test_dashboards.py` checks the
  datasource uids.

## Open decisions

Ask the owner before implementing any of these:

1. **ChirpStack integration depth:** full LoRaWAN path (simulated devices → gateway
   bridge → ChirpStack → application MQTT topic) or simulation at the application
   integration level only. Also whether ChirpStack shares the TimescaleDB container
   (separate database) or gets its own Postgres. ChirpStack v4 also needs Redis.
2. ~~**Topic and payload contract**~~ (decided): ChirpStack v4 uplink format; the
   simulator publishes it directly for now, real ChirpStack is added later.
3. **Duplicate-with-different-value policy** (see Idempotency).
4. **Data-quality execution:** ~~flag encoding~~ (decided: bitmask, see Data quality); per-message checks run in the insert (`config_flags()`); windowed checks run as scheduled SQL jobs (decided with spike).
5. ~~**Broker metrics storage**~~ (decided): `$SYS` bridge into TimescaleDB (`metric` table, `just metrics`).
6. ~~**Schema management**~~ (decided): dbmate, plain SQL migrations in `db/migrations/`,
   run by a one-shot Compose service.
7. **QC tiers and flag provenance:** `reading.flag` is a mutable bitmask without history:
   jobs and rechecks overwrite it, and nothing records which test or config version set
   a bit. Option (a): document it as *provisional* real-time QC and stop there. Option
   (b): add a delayed-mode tier: versioned batch QC code writes a `qc_annotation` layer
   (reading, test, result, code and config version, run id), expert overrides sit on
   top, and published snapshots are built from it. Related: adopt a standard flag
   vocabulary (e.g. QARTOD 1 pass / 2 not evaluated / 3 suspect / 4 fail / 9 missing)?

## Task list

Legend: `[x]` done · `[~]` partial · `[ ]` not started.

### Infrastructure
- [x] Mosquitto, TimescaleDB, Grafana in Docker Compose
- [x] Named volumes for TimescaleDB, Grafana and Mosquitto data
- [x] Mosquitto persistence so queued QoS 1 messages survive restarts
- [x] Pin images (Mosquitto by digest, since no `2.1.x` tag is published)
- [x] Database migrations with dbmate (`just migrate`, applied by `just up`)
- [ ] ChirpStack v4 + gateway bridge + Redis in Compose (depends on open decision 1)
- [ ] Move connection settings (DB DSN, broker host) out of the code into environment variables

### Simulation
- [x] Sensor simulator: several sites and signals, configurable interval (YAML, hot reload)
- [x] Fault injection: `duplicate`, `late`, `outage` (modes `offline`/`lost`) and value faults `out_of_range`, `spike`, `flatline`, `drift` (per signal). Fault logic lives in `sim/faults.py` (`plan_reading()` decides all faults for one scheduled reading, shared by run and backfill) with its own seeded RNG per device; state that lasts across readings (outage end, frozen and drifting signals) lives in `FaultState`; transport faults per device, value faults per signal (schema sketch in the simulator spec). `fCnt` always follows transmission order (late uplinks get the next counter when sent), so later fCnt-gap detection means lost packets, not late ones
- [x] Backfill of historic data (`just backfill`)
- [x] Client-side publish/PUBACK counters (logged and published on `lab/stats/sim` every minute, `lab/stats/backfill` at the end)

### Ingest
- [x] Subscriber writes ChirpStack uplinks to `reading` with QoS 1 (`subscriber.py`)
- [x] Subscribe in `on_connect` so subscriptions survive reconnects
- [ ] Fixed client ID + persistent session
- [~] Handle malformed payloads without crashing the loop (rejected uplinks dead-lettered; DB errors still stop the ingest)
- [x] Replace `print` with `logging`
- [x] Ingest counters (received, inserted, duplicate, rejected; `lab/stats/ingest` every 60 s)
- [x] ChirpStack uplink parsing via `models` + `mapping`
- [ ] Store uplink metadata (`deduplicationId`, `fCnt`, receive time) in an `uplink` table, with the idempotency / gap-detection work
- [ ] Faster ingest (batched inserts) for large backfills
- [x] Dead-letter table for rejected uplinks, with replay (`just dead-letters`, `just replay-dead-letters`)
- [ ] Single entry point: `pyproject.toml` `[project.scripts]` points at the stub
      `mqtt_lab:main`, while the real entry is `src/main.py`

### Idempotency
- [~] Natural-key dedup via primary key + `ON CONFLICT DO NOTHING`
- [ ] Policy for conflicting duplicates (open decision 3)
- [ ] Demonstrate redelivery after ingest outage (persistent session) and after broker restart (persistence)

### Sensor metadata
- [x] `sensor` + `sensor_config` tables (validity periods, all thresholds), `sensors.yaml` + `just sync-sensors`
- [ ] Calibration/reference events table for drift correction
- [x] Link `reading` to sensor metadata (`reading.sensor_id` → `sensor`)

### Data quality
- [x] Flag bitmask definition (1 out_of_range, 2 no_config, 4 spike, 8 flatline)
- [x] Out-of-range check (`config_flags()` in the ingest insert; recheck on sensor changes in PR 6b)
- [x] Recheck flags when sensor periods change; append-only periods
- [x] Spike check (TimescaleDB job `spike_job`, `just recheck`)
- [x] Flatline check (TimescaleDB job `flatline_job`, `just recheck`; whole stuck stretch)
- [x] Gap detection (view `reading_gap`)
- [x] Drift detection (view `sensor_drift`; statistical, no correction)

### TimescaleDB lifecycle
- [x] `reading` hypertable on `time`
- [x] Continuous aggregates (`reading_5m`, `reading_1h`)
- [x] Refresh aggregates from `recheck_from` after a sensor-sync recheck (old flags change outside the policy window)
- [x] Refresh policies sized for expected lateness, plus a documented manual refresh for very late data
- [ ] Retention policy on raw data (longer than the refresh window), longer retention on aggregates
- [ ] Optional: compression on old raw chunks

### Grafana
- [x] TimescaleDB datasource provisioned from `grafana/provisioning/datasources/`
- [x] Broker metrics pipeline (`$SYS` bridge, `metric` table, `just metrics`)
- [x] Dashboard: sensor readings (raw + rollups, flags highlighted, gaps visible)
- [x] Dashboard: broker status (clients, msg rates, dropped, stored, published vs. acknowledged)
- [x] Provision dashboards as JSON in the repo
- [~] Dead-letter panel and alert (panel on "Sensor readings"; alert missing)

### Project hygiene
- [x] README with a quick start
- [x] Dev dependency group (`ruff`, `pyright`, `pre-commit`)
- [x] Pre-commit hook: `ruff format` + `pyright`
- [x] `justfile` with recipes for the stack, ingest, watching traffic, psql, checks
- [~] Tests: contract and mapping covered; quality checks and DB inserts not yet
- [x] Initial commit
