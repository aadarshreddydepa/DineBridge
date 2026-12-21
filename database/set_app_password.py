"""Enable login for the restricted API role and the outbox worker role. Run as the owner after migrations."""
import os
import sys
from pathlib import Path

import psycopg
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from database.migrate import connection_options  # noqa: E402  (also loads .env)


def set_password(conn, password, role="dinebridge_app"):
    if len(password) < 16:
        raise RuntimeError(f"The password for {role} must be at least 16 characters")
    conn.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))


if __name__ == "__main__":
    with psycopg.connect(autocommit=True, **connection_options()) as connection:
        set_password(connection, os.environ["APP_DB_PASSWORD"])
        print("dinebridge_app can now log in.")
        if os.environ.get("WORKER_DB_PASSWORD"):
            set_password(connection, os.environ["WORKER_DB_PASSWORD"], role="dinebridge_worker")
            print("dinebridge_worker can now log in.")
