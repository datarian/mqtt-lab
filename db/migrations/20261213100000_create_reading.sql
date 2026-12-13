-- migrate:up
-- Baseline: the schema db.py used to create at startup. IF NOT EXISTS lets databases
-- created by that bootstrap adopt migrations without a reset.
CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS reading (
    time   timestamptz NOT NULL,
    site   text NOT NULL,
    signal text NOT NULL,
    value  double precision,
    flag   smallint NOT NULL DEFAULT 0,
    PRIMARY KEY (site, signal, time)
);

SELECT create_hypertable('reading', by_range('time'), if_not_exists => TRUE);

-- migrate:down
DROP TABLE reading;
