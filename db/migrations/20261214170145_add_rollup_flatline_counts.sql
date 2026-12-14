-- migrate:up
-- Recreate both rollups with n_flatline (flag bit 8). A continuous aggregate's columns
-- can't be changed in place, and nothing else depends on these two. avg/min/max still
-- use clean readings only (flag = 0), so flatlined readings already left them.
-- Filled by the next two migrations (refresh_continuous_aggregate needs a file each).
DROP MATERIALIZED VIEW reading_1h;  -- also removes its refresh policy
DROP MATERIALIZED VIEW reading_5m;

CREATE MATERIALIZED VIEW reading_5m
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT sensor_id,
       time_bucket('5 minutes', time) AS bucket,
       count(*) AS n,
       count(*) FILTER (WHERE flag = 0) AS n_clean,
       avg(value) FILTER (WHERE flag = 0) AS avg,
       min(value) FILTER (WHERE flag = 0) AS min,
       max(value) FILTER (WHERE flag = 0) AS max,
       count(*) FILTER (WHERE flag & 1 <> 0) AS n_out_of_range,
       count(*) FILTER (WHERE flag & 2 <> 0) AS n_no_config,
       count(*) FILTER (WHERE flag & 4 <> 0) AS n_spike,
       count(*) FILTER (WHERE flag & 8 <> 0) AS n_flatline
  FROM reading
 GROUP BY sensor_id, bucket
WITH NO DATA;

CREATE MATERIALIZED VIEW reading_1h
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT sensor_id,
       time_bucket('1 hour', time) AS bucket,
       count(*) AS n,
       count(*) FILTER (WHERE flag = 0) AS n_clean,
       avg(value) FILTER (WHERE flag = 0) AS avg,
       min(value) FILTER (WHERE flag = 0) AS min,
       max(value) FILTER (WHERE flag = 0) AS max,
       count(*) FILTER (WHERE flag & 1 <> 0) AS n_out_of_range,
       count(*) FILTER (WHERE flag & 2 <> 0) AS n_no_config,
       count(*) FILTER (WHERE flag & 4 <> 0) AS n_spike,
       count(*) FILTER (WHERE flag & 8 <> 0) AS n_flatline
  FROM reading
 GROUP BY sensor_id, bucket
WITH NO DATA;

-- Refresh the last day automatically: covers late uplinks (simulator `late` fault: hours),
-- the spike job's 6 h and the flatline job's 8 h windows. Older changes need
-- refresh_continuous_aggregate (`just refresh-rollups`; the sensor sync and `just recheck`
-- do it themselves). Data newer than end_offset comes from real-time aggregation.
SELECT add_continuous_aggregate_policy('reading_5m',
  start_offset => INTERVAL '1 day', end_offset => INTERVAL '5 minutes',
  schedule_interval => INTERVAL '5 minutes');
SELECT add_continuous_aggregate_policy('reading_1h',
  start_offset => INTERVAL '1 day', end_offset => INTERVAL '1 hour',
  schedule_interval => INTERVAL '30 minutes');

-- migrate:down
-- The old definition, without n_flatline. It starts with nothing materialized:
-- queries fall back to real-time aggregation until `just refresh-rollups -infinity`.
DROP MATERIALIZED VIEW reading_1h;
DROP MATERIALIZED VIEW reading_5m;

CREATE MATERIALIZED VIEW reading_5m
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT sensor_id,
       time_bucket('5 minutes', time) AS bucket,
       count(*) AS n,
       count(*) FILTER (WHERE flag = 0) AS n_clean,
       avg(value) FILTER (WHERE flag = 0) AS avg,
       min(value) FILTER (WHERE flag = 0) AS min,
       max(value) FILTER (WHERE flag = 0) AS max,
       count(*) FILTER (WHERE flag & 1 <> 0) AS n_out_of_range,
       count(*) FILTER (WHERE flag & 2 <> 0) AS n_no_config,
       count(*) FILTER (WHERE flag & 4 <> 0) AS n_spike
  FROM reading
 GROUP BY sensor_id, bucket
WITH NO DATA;

CREATE MATERIALIZED VIEW reading_1h
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT sensor_id,
       time_bucket('1 hour', time) AS bucket,
       count(*) AS n,
       count(*) FILTER (WHERE flag = 0) AS n_clean,
       avg(value) FILTER (WHERE flag = 0) AS avg,
       min(value) FILTER (WHERE flag = 0) AS min,
       max(value) FILTER (WHERE flag = 0) AS max,
       count(*) FILTER (WHERE flag & 1 <> 0) AS n_out_of_range,
       count(*) FILTER (WHERE flag & 2 <> 0) AS n_no_config,
       count(*) FILTER (WHERE flag & 4 <> 0) AS n_spike
  FROM reading
 GROUP BY sensor_id, bucket
WITH NO DATA;

SELECT add_continuous_aggregate_policy('reading_5m',
  start_offset => INTERVAL '1 day', end_offset => INTERVAL '5 minutes',
  schedule_interval => INTERVAL '5 minutes');
SELECT add_continuous_aggregate_policy('reading_1h',
  start_offset => INTERVAL '1 day', end_offset => INTERVAL '1 hour',
  schedule_interval => INTERVAL '30 minutes');
