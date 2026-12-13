-- migrate:up
-- Sensor identity plus time-versioned thresholds. sensors.yaml is the source;
-- `just sync-sensors` writes it here.
CREATE EXTENSION IF NOT EXISTS btree_gist;  -- int equality inside a gist exclusion constraint

CREATE TABLE sensor (
  id      serial PRIMARY KEY,
  site    text NOT NULL,
  signal  text NOT NULL,
  UNIQUE (site, signal)
);

-- One row per validity period. NULL threshold: that check does not apply.
CREATE TABLE sensor_config (
  sensor_id          int NOT NULL REFERENCES sensor,
  period             tstzrange NOT NULL,  -- [valid_from, valid_to); unbounded = since/until forever
  unit               text NOT NULL,
  valid_min          double precision,
  valid_max          double precision,
  expected_interval  interval,
  max_rate           double precision,    -- spike: max |change| in unit per minute
  flatline_window    interval,            -- flatline: max - min over this window ...
  flatline_tolerance double precision,    -- ... at most this much
  EXCLUDE USING gist (sensor_id WITH =, period WITH &&),
  CHECK (NOT isempty(period)),
  CHECK (valid_min <= valid_max),
  CHECK ((flatline_window IS NULL) = (flatline_tolerance IS NULL))
);

-- migrate:down
DROP TABLE sensor_config;
DROP TABLE sensor;
DROP EXTENSION btree_gist;
