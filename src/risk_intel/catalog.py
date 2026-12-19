"""Small catalog of which source files have already been imported."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from risk_intel.config import Settings


SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    rel_path TEXT PRIMARY KEY,
    source_sig TEXT,
    content_sha TEXT,
    loaded_sha TEXT,
    size_bytes INTEGER,
    dataset TEXT,
    status TEXT NOT NULL,
    message TEXT,
    row_count INTEGER,
    columns_json TEXT,
    parquet_json TEXT,
    ingested_at TEXT,
    updated_at TEXT
);
"""


def connect(settings: Settings) -> sqlite3.Connection:
    settings.warehouse.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(settings.warehouse / "catalog.sqlite", timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=5000")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute(SCHEMA)
    return connection


def _run(settings: Settings, fn):
    connection = connect(settings)
    try:
        result = fn(connection)
        connection.commit()
        return result
    finally:
        connection.close()


def get_source(settings: Settings, rel_path: str) -> dict | None:
    def run(connection: sqlite3.Connection):
        row = connection.execute(
            "SELECT * FROM sources WHERE rel_path = ?",
            (rel_path,),
        ).fetchone()
        return dict(row) if row else None

    return _run(settings, run)


def upsert_source(settings: Settings, row: dict) -> None:
    columns = (
        "rel_path",
        "source_sig",
        "content_sha",
        "loaded_sha",
        "size_bytes",
        "dataset",
        "status",
        "message",
        "row_count",
        "columns_json",
        "parquet_json",
        "ingested_at",
        "updated_at",
    )
    payload = {name: row.get(name) for name in columns}

    def run(connection: sqlite3.Connection):
        connection.execute(
            f"""
            INSERT INTO sources ({", ".join(columns)})
            VALUES ({", ".join(":" + name for name in columns)})
            ON CONFLICT(rel_path) DO UPDATE SET
              source_sig = excluded.source_sig,
              content_sha = excluded.content_sha,
              loaded_sha = excluded.loaded_sha,
              size_bytes = excluded.size_bytes,
              dataset = excluded.dataset,
              status = excluded.status,
              message = excluded.message,
              row_count = excluded.row_count,
              columns_json = excluded.columns_json,
              parquet_json = excluded.parquet_json,
              ingested_at = excluded.ingested_at,
              updated_at = excluded.updated_at
            """,
            payload,
        )

    _run(settings, run)


def touch_signature(settings: Settings, rel_path: str, source_sig: str) -> None:
    def run(connection: sqlite3.Connection):
        connection.execute(
            "UPDATE sources SET source_sig = ? WHERE rel_path = ?",
            (source_sig, rel_path),
        )

    _run(settings, run)


def list_sources(settings: Settings) -> list[dict]:
    def run(connection: sqlite3.Connection):
        rows = connection.execute(
            "SELECT * FROM sources ORDER BY rel_path"
        ).fetchall()
        return [dict(row) for row in rows]

    if not (settings.warehouse / "catalog.sqlite").is_file():
        return []
    return _run(settings, run)


def mark_missing(settings: Settings, rel_path: str, updated_at: str) -> None:
    def run(connection: sqlite3.Connection):
        connection.execute(
            """
            UPDATE sources
            SET status = 'missing',
                message = 'This file is no longer in the data folder. Its rows were removed from search.',
                updated_at = ?
            WHERE rel_path = ?
            """,
            (updated_at, rel_path),
        )

    _run(settings, run)


def parquet_paths(settings: Settings, dataset: str) -> list[str]:
    def run(connection: sqlite3.Connection):
        rows = connection.execute(
            """
            SELECT parquet_json FROM sources
            WHERE dataset = ? AND status = 'ingested' AND parquet_json IS NOT NULL
            """,
            (dataset,),
        ).fetchall()
        paths: list[str] = []
        for row in rows:
            for item in json.loads(row["parquet_json"] or "[]"):
                if Path(item).is_file():
                    paths.append(Path(item).as_posix())
        return paths

    if not (settings.warehouse / "catalog.sqlite").is_file():
        return []
    return _run(settings, run)


def revision(settings: Settings) -> str:
    rows = [row for row in list_sources(settings) if row["status"] == "ingested"]
    stamp = max((row["updated_at"] or "" for row in rows), default="")
    names = ",".join(sorted(row["rel_path"] for row in rows))
    return f"{len(rows)}:{stamp}:{names}"
