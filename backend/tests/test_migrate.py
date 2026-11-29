"""Tests for the raw-SQL migration runner (migrate.py)."""
import pytest

import migrate
from tests.conftest import FakeConnection


def _write(directory, *names):
    for name in names:
        (directory / name).write_text(f"-- {name}\nSELECT 1;", encoding="utf-8")


def test_files_are_sorted_and_non_matching_names_ignored(tmp_path):
    _write(tmp_path, "002_b.sql", "001_a.sql", "notes.sql", "10_bad.sql")
    assert [p.name for p in migrate.migration_files(tmp_path)] == ["001_a.sql", "002_b.sql"]


def test_duplicate_numbers_are_rejected(tmp_path):
    _write(tmp_path, "001_a.sql", "001_b.sql")
    with pytest.raises(RuntimeError, match="Duplicate"):
        migrate.migration_files(tmp_path)


def test_only_pending_migrations_are_applied(tmp_path):
    _write(tmp_path, "001_a.sql", "002_b.sql")
    # fetchall() for the applied list -> 001 already applied
    conn = FakeConnection(results=[[("001_a.sql",)]])

    applied = migrate.apply_migrations(conn, tmp_path, verbose=False)

    assert applied == ["002_b.sql"]
    sql = [q for q, _ in conn.executed]
    assert any("-- 002_b.sql" in q for q in sql)
    assert not any("-- 001_a.sql" in q for q in sql)
    assert ("INSERT INTO schema_migrations (filename) VALUES (%s)", ("002_b.sql",)) in conn.executed
    assert conn.committed


def test_failed_migration_rolls_back_and_stops(tmp_path):
    _write(tmp_path, "001_a.sql", "002_b.sql")
    # CREATE TABLE, SELECT applied, then 001 body fails
    conn = FakeConnection(results=[[]], errors=[None, None, Exception("syntax error")])

    with pytest.raises(RuntimeError, match="001_a.sql failed"):
        migrate.apply_migrations(conn, tmp_path, verbose=False)

    assert conn.rolled_back
    assert not any("-- 002_b.sql" in q for q, _ in conn.executed)


def test_real_migration_files_are_valid_names():
    files = migrate.migration_files()
    assert files and files[0].name == "001_agent_observability.sql"
