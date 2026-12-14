-- migrate:up
-- Drift detection: thresholds per config period, and a view of suspect sensor-days.
-- On an existing database the stored periods have no drift thresholds and conflict
-- with a sensors.yaml that sets them (periods are append-only): reset sensor_config
-- (delete, then `just sync-sensors`) or start fresh.
ALTER TABLE sensor_config
  ADD COLUMN drift_window interval,          -- drift: trend of daily means over this ...
  ADD COLUMN max_drift double precision,     -- ... suspect above this, unit per day
  ADD CHECK ((drift_window IS NULL) = (max_drift IS NULL)),
  ADD CHECK (drift_window >= interval '2 days'
             AND extract(epoch FROM drift_window)::bigint % 86400 = 0),
  ADD CHECK (max_drift > 0);

-- Per sensor and UTC day: the regression slope (unit per day) of the complete daily
-- means (>= 22 clean hourly means from reading_1h) in the window of drift_window days
-- ending with that day, counting only days inside the config period covering it.
-- suspect = |slope| > max_drift once the window has all its days, else NULL (not
-- judged). Daily means, not hourly ones: a daily cycle doesn't cancel out of a
-- regression on hourly values. Statistical only: a real trend looks the same.
CREATE VIEW sensor_drift AS
WITH daily AS (
  SELECT sensor_id, time_bucket('1 day', bucket) AS day,
         avg(avg) AS mean, count(avg) AS hours
    FROM reading_1h
   GROUP BY 1, 2
)
SELECT d.sensor_id, d.day, w.days, w.slope,
       CASE WHEN w.days = extract(epoch FROM c.drift_window) / 86400
            THEN abs(w.slope) > c.max_drift END AS suspect
  FROM daily d
  JOIN sensor_config c ON c.sensor_id = d.sensor_id AND c.period @> d.day
 CROSS JOIN LATERAL (
   SELECT count(*)::int AS days,
          regr_slope(x.mean, extract(epoch FROM x.day)) * 86400 AS slope
     FROM daily x
    WHERE x.sensor_id = d.sensor_id
      AND x.hours >= 22
      AND x.day > d.day - c.drift_window
      AND x.day <= d.day
      AND (lower_inf(c.period) OR x.day >= lower(c.period))
 ) w
 WHERE c.drift_window IS NOT NULL;

COMMENT ON VIEW sensor_drift IS
  'Drift suspects per sensor and UTC day: trend (unit/day) of complete daily means '
  'over drift_window; suspect NULL = not judged.';

-- migrate:down
DROP VIEW sensor_drift;
ALTER TABLE sensor_config DROP COLUMN drift_window, DROP COLUMN max_drift;
