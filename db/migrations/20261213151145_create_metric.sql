-- migrate:up
-- Broker ($SYS) values and client counters (lab/stats/<source>), one row per value
-- received; written by `just metrics` (src/mqtt_lab/metrics.py).
CREATE TABLE metric (
    time   timestamptz      NOT NULL,
    source text             NOT NULL,  -- broker | sim | backfill | ingest
    name   text             NOT NULL,  -- e.g. publish/messages/dropped, acked
    value  double precision NOT NULL,
    PRIMARY KEY (source, name, time)
);

SELECT create_hypertable('metric', by_range('time'));

-- migrate:down
DROP TABLE metric;
