import psycopg


def create_db_connection() -> psycopg.Connection:
    """Connect to TimescaleDB. The schema comes from db/migrations (`just migrate`)."""
    return psycopg.connect(
        "postgresql://postgres:lab@localhost:5432/postgres", autocommit=True
    )
