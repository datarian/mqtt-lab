import psycopg


def create_db_connection() -> psycopg.Connection:
    conn =psycopg.connect(
        "postgresql://postgres:lab@localhost:5432/postgres", autocommit=True
    )
    conn.execute("""
    CREATE TABLE IF NOT EXISTS reading (
        time   timestamptz NOT NULL,
        site   text NOT NULL,
        signal text NOT NULL,
        value  double precision,
        flag   smallint NOT NULL DEFAULT 0,
        PRIMARY KEY (site, signal, time))""")
    conn.execute("SELECT create_hypertable('reading', 'time', if_not_exists => TRUE)")
    
    return conn

    