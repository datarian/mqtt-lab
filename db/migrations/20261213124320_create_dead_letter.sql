-- migrate:up
-- Uplinks the ingest rejected, kept for inspection and replay
-- (`just dead-letters`, `just replay-dead-letters`). A plain table, not a
-- hypertable: it stays small and replay deletes from it.
CREATE TABLE dead_letter (
  id           bigserial PRIMARY KEY,
  received_at  timestamptz NOT NULL DEFAULT now(),
  topic        text NOT NULL,
  payload      bytea NOT NULL,   -- raw bytes, so invalid JSON fits too
  reason       text NOT NULL,    -- invalid_payload | unmappable | unknown_sensor (defined in Python)
  detail       text NOT NULL     -- error message
);

-- migrate:down
DROP TABLE dead_letter;
