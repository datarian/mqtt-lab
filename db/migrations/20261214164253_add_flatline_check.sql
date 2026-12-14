-- migrate:up
-- Longest flatline window of any sensor. A window ending after a recheck's start reaches
-- back up to this far, so flatline_check() and the rollup refreshes after a recheck
-- start this much earlier. A function, not a subquery: CALL refuses subqueries in its
-- arguments.
CREATE FUNCTION flatline_reach() RETURNS interval LANGUAGE sql STABLE AS $$
  SELECT coalesce(max(flatline_window), '0') FROM sensor_config
$$;

-- Flatline = stuck sensor. The window ending at reading s (thresholds from the period
-- covering s) holds the sensor's readings in [s - flatline_window, s], any flag. It is
-- flat when it has at least 2 readings, its first one is no later than one
-- expected_interval after the window start (a short stretch after a gap doesn't
-- count), and max - min <= flatline_tolerance. Every reading inside a flat window gets
-- bit 8, so the whole stuck stretch is flagged. Re-evaluates bit 8 for readings in
-- [p_from - flatline_reach(), p_to), optionally for one sensor; other bits stay.
-- Returns the number of flags changed.
CREATE FUNCTION flatline_check(p_from timestamptz, p_to timestamptz, p_sensor_id int DEFAULT NULL)
RETURNS int LANGUAGE sql AS $$
  WITH bounds AS (
    SELECT p_from - flatline_reach() AS lo, p_to + flatline_reach() AS hi
  ), flat AS (
    -- windows ending up to one reach after p_to still cover readings in range
    SELECT s.sensor_id, range_agg(tstzrange(w.first_time, s.time, '[]')) AS ranges
      FROM bounds b
      JOIN reading s ON s.time >= b.lo AND s.time < b.hi
      JOIN sensor_config c ON c.sensor_id = s.sensor_id AND c.period @> s.time
      CROSS JOIN LATERAL (SELECT count(*) AS n, min(time) AS first_time,
                                 max(value) - min(value) AS spread
                            FROM reading
                           WHERE sensor_id = s.sensor_id
                             AND time >= s.time - c.flatline_window
                             AND time <= s.time) w
     WHERE (p_sensor_id IS NULL OR s.sensor_id = p_sensor_id)
       AND w.n >= 2
       AND w.first_time <= s.time - c.flatline_window + c.expected_interval
       AND w.spread <= c.flatline_tolerance
     GROUP BY s.sensor_id
  ), judged AS (
    SELECT r.sensor_id, r.time, coalesce(f.ranges @> r.time, false) AS flat
      FROM bounds b
      JOIN reading r ON r.time >= b.lo AND r.time < p_to
      LEFT JOIN flat f ON f.sensor_id = r.sensor_id
     WHERE p_sensor_id IS NULL OR r.sensor_id = p_sensor_id
  ), changed AS (
    UPDATE reading r
       SET flag = CASE WHEN j.flat THEN r.flag | 8 ELSE r.flag & ~8 END
      FROM judged j
     WHERE r.sensor_id = j.sensor_id AND r.time = j.time
       AND ((r.flag & 8) <> 0) <> j.flat
    RETURNING 1
  )
  SELECT count(*)::int FROM changed
$$;

-- Run by TimescaleDB every 5 minutes over the last `lookback`: 8 h = the 6 h of lateness
-- the spike job allows plus the 2 h window. Older late data needs `just recheck`.
-- Change the window with alter_job (no migration needed).
CREATE PROCEDURE flatline_job(job_id int, config jsonb) LANGUAGE plpgsql AS $$
BEGIN
  PERFORM flatline_check(now() - (config->>'lookback')::interval, 'infinity');
END
$$;

SELECT add_job('flatline_job', '5 minutes', config => '{"lookback": "8 hours"}');

COMMENT ON COLUMN reading.flag IS
  'quality bitmask: 1 out_of_range, 2 no_config, 4 spike, 8 flatline (see README "Data quality")';

-- Evaluate the readings already stored (the next two migrations refresh the rollups).
SELECT flatline_check('-infinity', 'infinity');

-- migrate:down
-- Clearing bit 8 changes old flags: run `just refresh-rollups -infinity` after a rollback.
SELECT delete_job(job_id) FROM timescaledb_information.jobs WHERE proc_name = 'flatline_job';
DROP PROCEDURE flatline_job(int, jsonb);
DROP FUNCTION flatline_check(timestamptz, timestamptz, int);
DROP FUNCTION flatline_reach();
UPDATE reading SET flag = flag & ~8;
COMMENT ON COLUMN reading.flag IS
  'quality bitmask: 1 out_of_range, 2 no_config, 4 spike (see README "Data quality")';
