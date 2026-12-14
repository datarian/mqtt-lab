-- migrate:up
-- Gaps: stretches with fewer readings than expected_interval asks for. Computed on
-- every query (no job, no flag bit), so late data closes or splits gaps by itself.
-- Closed gap: consecutive readings of a sensor more than 1.5 intervals apart, the
-- interval taken from the period covering the earlier reading. Open gap: the sensor's
-- latest reading is more than 1.5 intervals old and a period covers now(); gap_end is
-- then now(). Filter on gap_end: it reaches the reading index and chunk exclusion.
CREATE VIEW reading_gap AS
SELECT r.sensor_id,
       p.time AS gap_start,
       r.time AS gap_end,
       false AS open,
       (round(extract(epoch FROM r.time - p.time)
              / extract(epoch FROM c.expected_interval)) - 1)::int AS missed
  FROM reading r
 CROSS JOIN LATERAL (SELECT time FROM reading
                      WHERE sensor_id = r.sensor_id AND time < r.time
                      ORDER BY time DESC LIMIT 1) p
  JOIN sensor_config c ON c.sensor_id = r.sensor_id AND c.period @> p.time
 WHERE r.time - p.time > 1.5 * c.expected_interval
UNION ALL
SELECT c.sensor_id,
       l.time,
       now(),
       true,
       floor(extract(epoch FROM now() - l.time)
             / extract(epoch FROM c.expected_interval))::int
  FROM sensor_config c
 CROSS JOIN LATERAL (SELECT time FROM reading
                      WHERE sensor_id = c.sensor_id
                      ORDER BY time DESC LIMIT 1) l
 WHERE c.period @> now()
   AND now() - l.time > 1.5 * c.expected_interval;

COMMENT ON VIEW reading_gap IS
  'Missed readings per sensor: closed gaps (gap_end = next reading) and open gaps '
  '(open, gap_end = now()). missed = expected readings that did not arrive.';

-- migrate:down
DROP VIEW reading_gap;
