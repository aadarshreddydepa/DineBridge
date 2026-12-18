"""Apply unapplied SQL migrations to local or hosted PostgreSQL."""

import os
from pathlib import Path
import re
import sys

import psycopg
from psycopg import sql
from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = Path(__file__).resolve().parent / "migrations"
load_dotenv(ROOT / ".env", override=False)


def connection_options(dbname=None):
    """Owner connection. OWNER_DATABASE_URL wins so DATABASE_URL can hold the app role."""
    url = os.environ.get("OWNER_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if url:
        options = {"conninfo": url}
    else:
        options = {
            "host": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
            "port": int(os.environ.get("POSTGRES_PORT", "5432")),
            "dbname": os.environ.get("POSTGRES_DB", "dinebridge"),
            "user": os.environ.get("POSTGRES_USER", "dinebridge"),
            "password": os.environ["POSTGRES_PASSWORD"],
        }
    if dbname:
        options["dbname"] = dbname
    return options


def _apply_index(conn, version, index, statement):
    """Apply one concurrent index statement and recover a failed build on the next run."""
    if not conn.autocommit:
        raise RuntimeError(f"{version} requires an autocommit connection")
    qualified = f"public.{index}"
    entry = conn.execute("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)", [qualified]).fetchone()
    if entry is not None and not entry[0]:
        conn.execute(sql.SQL("DROP INDEX CONCURRENTLY {}").format(sql.Identifier("public", index)))
    conn.execute(statement)
    valid = conn.execute("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)", [qualified]).fetchone()
    if valid != (True,):
        raise RuntimeError(f"{version} did not build a valid {qualified} index")
    conn.execute("INSERT INTO schema_migration(version) VALUES (%s) ON CONFLICT DO NOTHING", [version])


def apply_migrations(conn, log=print):
    migrations = sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql"))
    if not migrations:
        raise RuntimeError("No SQL migrations found")
    exists = conn.execute("SELECT to_regclass('public.schema_migration') IS NOT NULL").fetchone()[0]
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migration")} if exists else set()
    for migration in migrations:
        if migration.stem in applied:
            log(f"Already applied: {migration.stem}")
            continue
        source = migration.read_text()
        first, _, body = source.partition("\n")
        marker = re.fullmatch(r"-- index-concurrently: ([a-z][a-z0-9_]*)", first)
        if marker:
            _apply_index(conn, migration.stem, marker[1], body)
        else:
            conn.execute(source)
        log(f"Applied: {migration.stem}")


def main() -> int:
    with psycopg.connect(autocommit=True, **connection_options()) as conn:
        apply_migrations(conn)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, psycopg.Error) as exc:
        print(f"Migration failed: {exc}", file=sys.stderr)
        sys.exit(1)
