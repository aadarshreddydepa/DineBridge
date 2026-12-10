"""Enable login for the restricted API role. Run as the owner after migrations."""
import os
import sys
from pathlib import Path

import psycopg
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db.migrate import connection_options  # noqa: E402  (also loads .env)


def set_password(conn, password):
    if len(password) < 16:
        raise RuntimeError("APP_DB_PASSWORD must be at least 16 characters")
    conn.execute(sql.SQL("ALTER ROLE dinebridge_app LOGIN PASSWORD {}").format(sql.Literal(password)))


if __name__ == "__main__":
    with psycopg.connect(autocommit=True, **connection_options()) as connection:
        set_password(connection, os.environ["APP_DB_PASSWORD"])
    print("dinebridge_app can now log in.")
