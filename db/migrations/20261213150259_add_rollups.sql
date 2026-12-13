-- migrate:up
-- Rollups per sensor and bucket. avg/min/max use clean readings only (flag = 0), so a
-- -999 or a spike can't distort them; the counts show how much was left out.
-- Filled by the next two migrations (refresh_continuous_aggregate needs a file each).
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

-- Refresh the last day automatically: covers late uplinks (simulator `late` fault: hours)
-- and the spike job's 6 h window. Older changes need refresh_continuous_aggregate
-- (`just refresh-rollups`; the sensor sync and `just recheck-spikes` do it themselves).
-- Data newer than end_offset comes from real-time aggregation.
SELECT add_continuous_aggregate_policy('reading_5m',
  start_offset => INTERVAL '1 day', end_offset => INTERVAL '5 minutes',
  schedule_interval => INTERVAL '5 minutes');
SELECT add_continuous_aggregate_policy('reading_1h',
  start_offset => INTERVAL '1 day', end_offset => INTERVAL '1 hour',
  schedule_interval => INTERVAL '30 minutes');

-- migrate:down
DROP MATERIALIZED VIEW reading_1h;  -- also removes its refresh policy
DROP MATERIALIZED VIEW reading_5m;
