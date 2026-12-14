-- migrate:up transaction:false
-- Fill the recreated reading_1h with the readings already stored. Alone in its file:
-- dbmate sends a file as one request, and Postgres runs a multi-statement request as a
-- transaction, which refresh_continuous_aggregate refuses.
CALL refresh_continuous_aggregate('reading_1h', NULL, NULL);

-- migrate:down
-- Nothing to undo: rolling back add_rollup_flatline_counts recreates the aggregate.
