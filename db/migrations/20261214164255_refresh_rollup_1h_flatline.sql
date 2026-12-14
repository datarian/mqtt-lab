-- migrate:up transaction:false
-- Refresh reading_1h after add_flatline_check's initial evaluation changed flags of
-- stored readings. Alone in its file: dbmate sends a file as one request, and Postgres
-- runs a multi-statement request as a transaction, which refresh_continuous_aggregate
-- refuses.
CALL refresh_continuous_aggregate('reading_1h', NULL, NULL);

-- migrate:down
-- Nothing to undo: the refresh only brought the rollup up to date.
