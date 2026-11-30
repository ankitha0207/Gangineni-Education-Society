import re
import sqlite3
from pathlib import Path

from psycopg2.extras import execute_values

from db import _AUTO_ID_TABLES


def _quote(name):
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", name):
        raise RuntimeError(f"Unexpected table or column name in the source database: {name!r}")
    return f'"{name}"'


def _source_tables(source):
    return {
        row[0]
        for row in source.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _table_order(source, tables):
    dependencies = {table: set() for table in tables}
    for table in tables:
        for row in source.execute(f"PRAGMA foreign_key_list({_quote(table)})"):
            referenced_table = row[2]
            if referenced_table in tables and referenced_table != table:
                dependencies[table].add(referenced_table)

    ordered = []
    visited = set()
    visiting = set()

    def visit(table):
        if table in visiting:
            raise RuntimeError("The SQLite schema contains a foreign-key cycle; migration stopped.")
        if table in visited:
            return
        visiting.add(table)
        for dependency in sorted(dependencies[table]):
            visit(dependency)
        visiting.remove(table)
        visited.add(table)
        ordered.append(table)

    for table in sorted(tables):
        visit(table)
    return ordered


def _target_tables(connection):
    rows = connection.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema=current_schema() AND table_type='BASE TABLE'"
    ).fetchall()
    return {row["table_name"] for row in rows if row["table_name"] != "ges_migration_log"}


def _target_columns(connection, table):
    rows = connection.execute(
        "SELECT column_name, is_nullable, column_default, is_identity "
        "FROM information_schema.columns "
        "WHERE table_schema=current_schema() AND table_name=? ORDER BY ordinal_position",
        (table,),
    ).fetchall()
    return rows


def migrate():
    import app

    source_path = Path(app.DB)
    if not source_path.is_file():
        raise FileNotFoundError(f"SQLite source database was not found: {source_path}")

    source_file = sqlite3.connect(str(source_path))
    source = sqlite3.connect(":memory:")
    try:
        source_file.backup(source)
    finally:
        source_file.close()
    source.row_factory = sqlite3.Row
    source.executescript(app.SCHEMA)
    app.upgrade(source)
    connection = app.connect_postgres()
    try:
        source_tables = _source_tables(source)
        target_tables = _target_tables(connection)
        unknown_tables = source_tables - target_tables
        if unknown_tables:
            names = ", ".join(sorted(unknown_tables))
            raise RuntimeError(
                f"Migration stopped because Neon has no matching schema for these SQLite tables: {names}"
            )

        with connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS ges_migration_log "
                "(name TEXT PRIMARY KEY, completed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            if connection.execute(
                "SELECT 1 FROM ges_migration_log WHERE name=?", ("sqlite_to_neon_v1",)
            ).fetchone():
                raise RuntimeError("The SQLite-to-Neon migration has already been completed.")

            for table in sorted(target_tables - {"reg_counter"}):
                if connection.execute(
                    f"SELECT EXISTS(SELECT 1 FROM {_quote(table)} LIMIT 1) AS has_rows"
                ).fetchone()["has_rows"]:
                    raise RuntimeError(
                        f"Migration stopped because Neon table {table!r} already contains records."
                    )

            for table in _table_order(source, source_tables):
                columns = _target_columns(connection, table)
                source_columns = {
                    row[1] for row in source.execute(f"PRAGMA table_info({_quote(table)})")
                }
                copy_columns = [row["column_name"] for row in columns if row["column_name"] in source_columns]
                missing_required = [
                    row["column_name"]
                    for row in columns
                    if row["column_name"] not in source_columns
                    and row["is_nullable"] == "NO"
                    and row["column_default"] is None
                    and row["is_identity"] == "NO"
                ]
                if missing_required:
                    raise RuntimeError(
                        f"Migration stopped: SQLite table {table!r} is missing required columns "
                        + ", ".join(missing_required)
                    )

                if table == "reg_counter":
                    row = source.execute(
                        "SELECT id, last_no FROM reg_counter WHERE id=1"
                    ).fetchone()
                    if row:
                        connection.execute(
                            "INSERT INTO reg_counter(id,last_no) VALUES(?,?) "
                            "ON CONFLICT(id) DO UPDATE SET last_no=GREATEST(reg_counter.last_no, EXCLUDED.last_no)",
                            (row["id"], row["last_no"]),
                        )
                    continue

                cursor = source.execute(f"SELECT * FROM {_quote(table)}")
                if not copy_columns:
                    continue
                insert = (
                    f"INSERT INTO {_quote(table)} "
                    f"({', '.join(_quote(column) for column in copy_columns)}) VALUES %s"
                )
                with connection.cursor() as target_cursor:
                    target_cursor._preserve_sql_literals = True
                    while True:
                        batch = cursor.fetchmany(500)
                        if not batch:
                            break
                        values = [tuple(row[column] for column in copy_columns) for row in batch]
                        execute_values(target_cursor, insert, values, page_size=500)

            for table in sorted(_AUTO_ID_TABLES & target_tables):
                connection.execute(
                    f"SELECT setval(pg_get_serial_sequence(?, 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {_quote(table)}), 1), "
                    f"EXISTS(SELECT 1 FROM {_quote(table)}))",
                    (table,),
                )

            connection.execute(
                "INSERT INTO ges_migration_log(name) VALUES(?)", ("sqlite_to_neon_v1",)
            )
    finally:
        source.close()
        connection.close()

    print("Migration completed. SQLite records are now in Neon; uploaded files were left in place.")


if __name__ == "__main__":
    migrate()
