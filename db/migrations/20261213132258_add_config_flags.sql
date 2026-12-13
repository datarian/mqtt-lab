-- migrate:up
-- Quality bits that depend on sensor_config: 1 out_of_range, 2 no_config.
-- One definition, used by the ingest insert and by the sensor sync's recheck.
-- A period with NULL valid_min/valid_max means the range check is off (no bit).
CREATE FUNCTION config_flags(p_sensor_id int, p_time timestamptz, p_value double precision)
RETURNS smallint LANGUAGE sql STABLE AS $$
  SELECT coalesce(
    (SELECT CASE WHEN p_value < c.valid_min OR p_value > c.valid_max THEN 1 ELSE 0 END
       FROM sensor_config c
      WHERE c.sensor_id = p_sensor_id AND c.period @> p_time),
    2)::smallint
$$;

COMMENT ON COLUMN reading.flag IS
  'quality bitmask: 1 out_of_range, 2 no_config (see README "Data quality")';

-- Flag the readings already stored (no-op on a fresh database).
UPDATE reading SET flag = flag | config_flags(sensor_id, time, value);

-- migrate:down
UPDATE reading SET flag = flag & ~3;
COMMENT ON COLUMN reading.flag IS NULL;
DROP FUNCTION config_flags(int, timestamptz, double precision);
