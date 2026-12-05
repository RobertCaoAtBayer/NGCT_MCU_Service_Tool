"""Export the Service Tool serial register to CSV files or a reconstructable SQL dump."""
from __future__ import annotations

import csv
import os
import sqlite3
from pathlib import Path


class DbExportError(Exception):
    """Raised when the serial register cannot be exported."""


def _open_snapshot(db_path: str | os.PathLike[str]) -> sqlite3.Connection:
    path = os.fspath(db_path)
    if not os.path.isfile(path):
        raise DbExportError(f"Serial register not found: {path}")
    source = None
    try:
        source = sqlite3.connect(path, timeout=5)
        snapshot = sqlite3.connect(":memory:")
        source.backup(snapshot)
    except sqlite3.Error as exc:
        raise DbExportError(f"Cannot read serial register {path}: {exc}") from exc
    finally:
        if source is not None:
            source.close()
    return snapshot


def _user_tables(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [name for (name,) in rows]


def export_db_to_csv(db_path: str | os.PathLike[str], destination_dir: str | os.PathLike[str]) -> list[str]:
    """Write one CSV per user table into destination_dir. Returns written file paths."""
    dest = Path(destination_dir)
    if not dest.is_dir():
        raise DbExportError(f"CSV destination is not a directory: {dest}")
    connection = _open_snapshot(db_path)
    written: list[str] = []
    try:
        for table in _user_tables(connection):
            cursor = connection.execute(f'SELECT * FROM "{table}"')
            columns = [description[0] for description in cursor.description]
            out_path = dest / f"{table}.csv"
            with out_path.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(columns)
                writer.writerows(cursor)
            written.append(os.fspath(out_path))
    except (OSError, sqlite3.Error) as exc:
        raise DbExportError(f"Cannot export CSV from {db_path}: {exc}") from exc
    finally:
        connection.close()
    return written


def export_db_to_sql(db_path: str | os.PathLike[str], destination_path: str | os.PathLike[str]) -> str:
    """Write a reconstructable SQLite dump to destination_path. Returns the written path."""
    out_path = Path(destination_path)
    connection = _open_snapshot(db_path)
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8", newline="\n") as handle:
            for line in connection.iterdump():
                handle.write(line)
                handle.write("\n")
    except (OSError, sqlite3.Error) as exc:
        raise DbExportError(f"Cannot export SQL from {db_path}: {exc}") from exc
    finally:
        connection.close()
    return os.fspath(out_path)
