"""Transactional job state backed by SQLite (standard library).

Replaces the single ``results.json`` file that was rewritten in full on every
change. Each job is one row; ``save_state`` only upserts rows that changed and
runs inside one transaction, so a crash never leaves a half-written state and
concurrent readers (the vault) see a consistent snapshot.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path


class StateError(RuntimeError):
    pass


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    item_id TEXT PRIMARY KEY,
    record  TEXT NOT NULL,
    updated REAL NOT NULL DEFAULT (julianday('now'))
)
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=30000")
    connection.execute(_SCHEMA)
    return connection


def _migrate_legacy(db_path: Path, legacy_json: Path | None) -> None:
    if db_path.exists() or legacy_json is None or not legacy_json.is_file():
        return
    claimed = legacy_json.with_name(legacy_json.name + ".migrating")
    try:
        legacy_json.rename(claimed)  # atomic: a concurrent process loses the race and skips
    except OSError:
        return
    try:
        legacy = json.loads(claimed.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        claimed.rename(legacy_json)
        raise StateError(f"Estado local dañado: {legacy_json}: {exc}") from exc
    if not isinstance(legacy, dict):
        claimed.rename(legacy_json)
        raise StateError(f"Estado local inválido: {legacy_json}")
    save_state(db_path, legacy)
    claimed.rename(legacy_json.with_name(legacy_json.name + ".migrated"))


def load_state(db_path: Path, legacy_json: Path | None = None) -> dict:
    _migrate_legacy(db_path, legacy_json)
    if not db_path.exists():
        return {}
    try:
        with closing(_connect(db_path)) as connection:
            rows = connection.execute("SELECT item_id, record FROM jobs ORDER BY item_id").fetchall()
        return {item_id: json.loads(record) for item_id, record in rows}
    except (sqlite3.Error, json.JSONDecodeError) as exc:
        raise StateError(f"Estado local dañado: {db_path}: {exc}") from exc


def save_state(db_path: Path, state: dict) -> None:
    """Persist ``state`` atomically, writing only rows whose content changed."""
    if not isinstance(state, dict):
        raise StateError("El estado debe ser un diccionario")
    encoded = {key: json.dumps(value, ensure_ascii=False, sort_keys=True) for key, value in state.items()}
    try:
        with closing(_connect(db_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                current = dict(connection.execute("SELECT item_id, record FROM jobs").fetchall())
                for key, record in encoded.items():
                    if current.get(key) != record:
                        connection.execute(
                            "INSERT INTO jobs(item_id, record) VALUES(?, ?) ON CONFLICT(item_id) "
                            "DO UPDATE SET record=excluded.record, updated=julianday('now')", (key, record))
                for key in current.keys() - encoded.keys():
                    connection.execute("DELETE FROM jobs WHERE item_id=?", (key,))
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
    except sqlite3.Error as exc:
        raise StateError(f"No se pudo guardar el estado local: {exc}") from exc


def update_record(db_path: Path, item_id: str, changes: dict) -> dict:
    """Merge ``changes`` into one job record inside a single transaction."""
    try:
        with closing(_connect(db_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute("SELECT record FROM jobs WHERE item_id=?", (item_id,)).fetchone()
                record = {**(json.loads(row[0]) if row else {}), **changes}
                record = {key: value for key, value in record.items() if value is not None}
                connection.execute(
                    "INSERT INTO jobs(item_id, record) VALUES(?, ?) ON CONFLICT(item_id) "
                    "DO UPDATE SET record=excluded.record, updated=julianday('now')",
                    (item_id, json.dumps(record, ensure_ascii=False, sort_keys=True)))
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
    except (sqlite3.Error, json.JSONDecodeError) as exc:
        raise StateError(f"No se pudo actualizar {item_id}: {exc}") from exc
    return record
