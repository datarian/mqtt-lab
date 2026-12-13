-- migrate:up
-- Link reading to sensor: (site, signal) becomes sensor_id. Existing rows are kept;
-- sensors that readings refer to but `sensor` lacks are created (no config until
-- `just sync-sensors`).
INSERT INTO sensor (site, signal)
  SELECT DISTINCT site, signal FROM reading
  ON CONFLICT (site, signal) DO NOTHING;
ALTER TABLE reading ADD COLUMN sensor_id int;
UPDATE reading r SET sensor_id = s.id
  FROM sensor s WHERE s.site = r.site AND s.signal = r.signal;
ALTER TABLE reading ALTER COLUMN sensor_id SET NOT NULL;
ALTER TABLE reading DROP CONSTRAINT reading_pkey;
ALTER TABLE reading ADD PRIMARY KEY (sensor_id, time);
ALTER TABLE reading ADD FOREIGN KEY (sensor_id) REFERENCES sensor (id);
ALTER TABLE reading DROP COLUMN site, DROP COLUMN signal;

-- migrate:down
-- The sensor rows stay: they belong to the sensor table.
ALTER TABLE reading ADD COLUMN site text, ADD COLUMN signal text;
UPDATE reading r SET site = s.site, signal = s.signal
  FROM sensor s WHERE s.id = r.sensor_id;
ALTER TABLE reading ALTER COLUMN site SET NOT NULL, ALTER COLUMN signal SET NOT NULL;
ALTER TABLE reading DROP CONSTRAINT reading_pkey;
ALTER TABLE reading ADD PRIMARY KEY (site, signal, time);
ALTER TABLE reading DROP COLUMN sensor_id;  -- drops the foreign key with it
