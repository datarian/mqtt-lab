-- migrate:up
-- Spike = out-and-back outlier: the rate from the previous reading and the rate to the
-- next one (unit per minute, by measured time) both exceed max_rate, in opposite
-- directions. Re-evaluates bit 4 (spike) for readings in [p_from, p_to), optionally for
-- one sensor; other bits stay. Returns the number of flags changed.
CREATE FUNCTION spike_check(p_from timestamptz, p_to timestamptz, p_sensor_id int DEFAULT NULL)
RETURNS int LANGUAGE sql AS $$
  WITH judged AS (
    SELECT r.sensor_id, r.time,
           coalesce(
             abs(r.value - p.value) / (extract(epoch FROM r.time - p.time) / 60) > c.max_rate
             AND abs(n.value - r.value) / (extract(epoch FROM n.time - r.time) / 60) > c.max_rate
             AND sign(r.value - p.value) <> sign(n.value - r.value),
             false) AS spike
      FROM reading r
      LEFT JOIN sensor_config c ON c.sensor_id = r.sensor_id AND c.period @> r.time
      LEFT JOIN LATERAL (SELECT time, value FROM reading
                          WHERE sensor_id = r.sensor_id AND time < r.time
                          ORDER BY time DESC LIMIT 1) p ON true
      LEFT JOIN LATERAL (SELECT time, value FROM reading
                          WHERE sensor_id = r.sensor_id AND time > r.time
                          ORDER BY time LIMIT 1) n ON true
     WHERE r.time >= p_from AND r.time < p_to
       AND (p_sensor_id IS NULL OR r.sensor_id = p_sensor_id)
  ), changed AS (
    UPDATE reading r
       SET flag = CASE WHEN j.spike THEN r.flag | 4 ELSE r.flag & ~4 END
      FROM judged j
     WHERE r.sensor_id = j.sensor_id AND r.time = j.time
       AND ((r.flag & 4) <> 0) <> j.spike
    RETURNING 1
  )
  SELECT count(*)::int FROM changed
$$;

-- Run by TimescaleDB every minute over the last `lookback`: late uplinks inside it are
-- handled automatically, older ones need `just recheck-spikes`. Change the window with
-- alter_job (no migration needed).
CREATE PROCEDURE spike_job(job_id int, config jsonb) LANGUAGE plpgsql AS $$
BEGIN
  PERFORM spike_check(now() - (config->>'lookback')::interval, 'infinity');
END
$$;

SELECT add_job('spike_job', '1 minute', config => '{"lookback": "6 hours"}');

COMMENT ON COLUMN reading.flag IS
  'quality bitmask: 1 out_of_range, 2 no_config, 4 spike (see README "Data quality")';

-- Evaluate the readings already stored.
SELECT spike_check('-infinity', 'infinity');

-- migrate:down
SELECT delete_job(job_id) FROM timescaledb_information.jobs WHERE proc_name = 'spike_job';
DROP PROCEDURE spike_job(int, jsonb);
DROP FUNCTION spike_check(timestamptz, timestamptz, int);
UPDATE reading SET flag = flag & ~4;
COMMENT ON COLUMN reading.flag IS
  'quality bitmask: 1 out_of_range, 2 no_config (see README "Data quality")';
