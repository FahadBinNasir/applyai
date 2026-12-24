"""Run python -m scripts.migrate_database SNAPSHOT.sqlite [--apply].

Stop writers first. Use a consistent SQLite backup and a new empty PostgreSQL
schema selected through MIGRATION_TARGET_URL. Default rehearsal rolls back.
Keep the old database, encryption key and attachment volumes for rollback.
"""
import argparse
import json
import os
from pathlib import Path
import sqlite3

from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.engine import make_url

from app.board import Base as Board
from app.db.models import Base


def _copy(src, dst):
    inspector = inspect(src)
    existing = set(inspector.get_table_names())
    models = [Base.metadata, Board.metadata]
    known = set().union(*(m.tables.keys() for m in models))
    # SQLite FTS5 maintains its own derived index and shadow tables.
    if src.dialect.name == "sqlite" and "jobs" in existing:
        ddl = src.exec_driver_sql("SELECT sql FROM sqlite_master WHERE name='jobs_fts'").scalar()
        if ddl and "using fts5" in ddl.lower():
            existing -= {"jobs_fts"+suffix for suffix in ("","_data","_idx","_content","_docsize","_config")}
    if not existing or existing - known:
        raise ValueError("Empty snapshot or unknown source tables. Review schema first.")
    if inspect(dst).get_table_names() or inspect(dst).get_view_names():
        raise ValueError("Target schema must be empty")
    counts = {}
    for metadata in models:
        metadata.create_all(dst, checkfirst=False)
        for table in metadata.sorted_tables:
            n = 0
            if table.name in existing:
                columns = {c["name"] for c in inspector.get_columns(table.name)}
                if columns != set(table.columns.keys()):
                    raise ValueError(f"Unexpected columns in {table.name}")
                n = src.scalar(select(func.count()).select_from(table))
                for rows in src.execute(select(table)).mappings().partitions(250):
                    dst.execute(table.insert(), [dict(r) for r in rows])
            if n != dst.scalar(select(func.count()).select_from(table)):
                raise RuntimeError(f"Count mismatch in {table.name}")
            counts[table.name] = n
            if n and dst.dialect.name == "postgresql" and table.autoincrement_column is not None:
                # All sequences are new and owned by tables created in this transaction.
                col = table.autoincrement_column
                dst.exec_driver_sql(
                    f"SELECT setval(pg_get_serial_sequence('{table.name}', '{col.name}'), "
                    f"GREATEST(MAX({col.name}),1), true) FROM {table.name}"
                )
    return counts


def migrate(snapshot, target, apply=False):
    uri = Path(snapshot).resolve(strict=True).as_uri() + "?mode=ro"
    source = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    try:
        with source.connect() as src, target.connect() as dst:
            src.exec_driver_sql("BEGIN")
            if src.exec_driver_sql("PRAGMA integrity_check").scalars().all() != ["ok"]:
                raise ValueError("SQLite integrity check failed")
            if src.exec_driver_sql("PRAGMA foreign_key_check").first():
                raise ValueError("Invalid SQLite references")
            with dst.begin() as txn:
                if dst.dialect.name == "sqlite":  # offline rehearsal tests
                    dst.exec_driver_sql("BEGIN")
                counts = _copy(src, dst)
                if not apply:
                    txn.rollback()
                return counts
    finally:
        source.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    url = make_url(os.environ["MIGRATION_TARGET_URL"])
    if url.get_backend_name() != "postgresql" or not url.database:
        parser.error("MIGRATION_TARGET_URL must identify a dedicated PostgreSQL database")
    target = create_engine(url.set(drivername="postgresql+psycopg"), hide_parameters=True)
    try:
        counts = migrate(args.snapshot, target, args.apply)
        print(json.dumps({"committed": args.apply, "counts": counts}))
    finally:
        target.dispose()


if __name__ == "__main__":
    main()
