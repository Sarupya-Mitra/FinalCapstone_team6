"""
Raw-SQL schema migrations.

Every file in backend/sql/migrations/ named NNN_description.sql is applied
once, in filename order, each inside its own transaction. Applied files are
recorded in the schema_migrations table, so running this again is safe.

Usage (from the backend folder):
    python migrate.py            # apply pending migrations
    python migrate.py --status   # list applied / pending migrations

init_db.py calls apply_migrations() automatically after creating the base
tables, so a fresh setup only needs `python init_db.py`.

Rules for new migrations:
  * never edit a migration that teammates may already have applied;
    add a new numbered file instead
  * prefer IF NOT EXISTS / IF EXISTS so a file is safe to re-run by hand
"""
import argparse
import re
from pathlib import Path

from app.db.database import get_connection_db

MIGRATIONS_DIR = Path(__file__).resolve().parent / "sql" / "migrations"
_NAME = re.compile(r"^\d{3}_[a-z0-9_]+\.sql$")


def migration_files(directory: Path = MIGRATIONS_DIR) -> list[Path]:
    files = sorted(p for p in directory.glob("*.sql") if _NAME.match(p.name))
    numbers = [p.name[:3] for p in files]
    duplicates = {n for n in numbers if numbers.count(n) > 1}
    if duplicates:
        raise RuntimeError(f"Duplicate migration numbers: {sorted(duplicates)}")
    return files


def _ensure_table(cursor) -> None:
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            filename   VARCHAR(255) PRIMARY KEY,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )


def _applied(cursor) -> set[str]:
    cursor.execute("SELECT filename FROM schema_migrations")
    return {row[0] for row in cursor.fetchall()}


def apply_migrations(conn=None, directory: Path = MIGRATIONS_DIR, verbose: bool = True) -> list[str]:
    """Apply pending migrations; returns the filenames that were applied."""
    own_conn = conn is None
    conn = conn or get_connection_db()
    applied_now = []
    try:
        with conn.cursor() as cursor:
            _ensure_table(cursor)
            conn.commit()
            done = _applied(cursor)

        for path in migration_files(directory):
            if path.name in done:
                continue
            try:
                with conn.cursor() as cursor:
                    cursor.execute(path.read_text(encoding="utf-8"))
                    cursor.execute(
                        "INSERT INTO schema_migrations (filename) VALUES (%s)",
                        (path.name,),
                    )
                conn.commit()
            except Exception as e:
                conn.rollback()
                raise RuntimeError(f"Migration {path.name} failed: {e}") from e
            applied_now.append(path.name)
            if verbose:
                print(f"  applied {path.name}")
    finally:
        if own_conn:
            conn.close()
    return applied_now


def migration_status(conn=None, directory: Path = MIGRATIONS_DIR) -> list[tuple[str, bool]]:
    own_conn = conn is None
    conn = conn or get_connection_db()
    try:
        with conn.cursor() as cursor:
            _ensure_table(cursor)
            conn.commit()
            done = _applied(cursor)
        return [(p.name, p.name in done) for p in migration_files(directory)]
    finally:
        if own_conn:
            conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply raw-SQL migrations.")
    parser.add_argument("--status", action="store_true", help="list migrations without applying")
    args = parser.parse_args()

    if args.status:
        for name, applied in migration_status():
            print(f"  [{'x' if applied else ' '}] {name}")
        return
    applied = apply_migrations()
    print(f"{len(applied)} migration(s) applied." if applied else "Database is up to date.")


if __name__ == "__main__":
    main()
