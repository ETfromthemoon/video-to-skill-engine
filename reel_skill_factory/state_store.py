"""Transactional job state backed by SQLite (standard library).

Replaces the single ``results.json`` file that was rewritten in full on every
change. Each job is one row; ``save_state`` only upserts rows that changed and
runs inside one transaction, so a crash never leaves a half-written state and
concurrent readers (the vault) see a consistent snapshot.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path


class StateError(RuntimeError):
    pass


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    item_id   TEXT PRIMARY KEY,
    record    TEXT NOT NULL,
    updated   REAL NOT NULL DEFAULT (julianday('now')),
    lifecycle TEXT,
    active    INTEGER NOT NULL DEFAULT 0
)
"""

# Columns derived from each record so other tools can query them with plain SQL.
# The JSON record stays the single source of truth; these mirror two of its keys.
_DERIVED_COLUMNS = {"lifecycle": "TEXT", "active": "INTEGER NOT NULL DEFAULT 0"}
LIFECYCLE_STATES = ("review", "active", "discarded", "archived", "uninstalled")


def effective_lifecycle(record: dict, *, installed: bool) -> str:
    """Lifecycle of a record; legacy records without the key derive it from their install."""
    lifecycle = record.get("lifecycle")
    if lifecycle in LIFECYCLE_STATES:
        return str(lifecycle)
    return "active" if installed else "review"


def _derived(record: dict) -> tuple[str | None, int]:
    lifecycle = record.get("lifecycle")
    return (lifecycle if lifecycle in LIFECYCLE_STATES else None), (1 if record.get("active") is True else 0)


def _upsert(connection: sqlite3.Connection, item_id: str, record: dict) -> None:
    lifecycle, active = _derived(record)
    connection.execute(
        "INSERT INTO jobs(item_id, record, lifecycle, active) VALUES(?, ?, ?, ?) ON CONFLICT(item_id) "
        "DO UPDATE SET record=excluded.record, lifecycle=excluded.lifecycle, active=excluded.active, "
        "updated=julianday('now')",
        (item_id, json.dumps(record, ensure_ascii=False, sort_keys=True), lifecycle, active))


def _ensure_columns(connection: sqlite3.Connection) -> None:
    """Add the derived columns to databases created by older releases.

    The check repeats inside ``BEGIN IMMEDIATE`` so two processes opening the
    same old database never both run ``ALTER TABLE``; existing rows are
    backfilled from their JSON record in the same transaction.
    """
    def missing() -> list[str]:
        present = {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}
        return [name for name in _DERIVED_COLUMNS if name not in present]

    if not missing():
        return
    connection.execute("BEGIN IMMEDIATE")
    try:
        columns = missing()
        for name in columns:
            connection.execute(f"ALTER TABLE jobs ADD COLUMN {name} {_DERIVED_COLUMNS[name]}")  # noqa: S608 - fixed names
        if columns:
            for item_id, record in connection.execute("SELECT item_id, record FROM jobs").fetchall():
                try:
                    decoded = json.loads(record)
                except json.JSONDecodeError:
                    continue
                lifecycle, active = _derived(decoded if isinstance(decoded, dict) else {})
                connection.execute("UPDATE jobs SET lifecycle=?, active=? WHERE item_id=?",
                                   (lifecycle, active, item_id))
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    try:
        connection.execute("PRAGMA busy_timeout=30000")
        deadline = time.monotonic() + 30
        while True:
            try:
                connection.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        connection.execute(_SCHEMA)
        _ensure_columns(connection)
        return connection
    except BaseException:
        connection.close()
        raise


def _migrate_legacy(db_path: Path, legacy_json: Path | None) -> None:
    if legacy_json is None:
        return
    claimed = legacy_json.with_name(legacy_json.name + ".migrating")
    if not legacy_json.is_file() and not claimed.is_file():
        return
    # Keep the source until import AND its completion marker commit together.
    # BEGIN IMMEDIATE serializes readers migrating the same file. A pre-existing
    # empty database or an old .migrating file is not evidence of completion.
    try:
        with closing(_connect(db_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute("CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY)")
                imported = connection.execute("SELECT 1 FROM migrations WHERE name='legacy-json-v1'").fetchone()
                source = claimed if claimed.is_file() else legacy_json
                if not imported and source.is_file():
                    _import_legacy(connection, source)
                    connection.execute("INSERT INTO migrations VALUES ('legacy-json-v1')")
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
        archive = legacy_json.with_name(legacy_json.name + ".migrated")
        if source.is_file() and not archive.exists():
            try:
                source.rename(archive)
            except FileNotFoundError:
                if not archive.is_file():
                    raise
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise StateError(f"No se pudo migrar el estado {legacy_json}: {exc}") from exc


def _import_legacy(connection: sqlite3.Connection, source: Path) -> None:
    legacy = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(legacy, dict) or any(not isinstance(value, dict) for value in legacy.values()):
        raise StateError(f"Estado local inválido: {source}")
    for key, value in legacy.items():
        # Preserve newer records if an older release left a partially migrated DB.
        if connection.execute("SELECT 1 FROM jobs WHERE item_id=?", (key,)).fetchone() is None:
            _upsert(connection, key, value)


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
                        _upsert(connection, key, state[key])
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
                _upsert(connection, item_id, record)
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
    except (sqlite3.Error, json.JSONDecodeError) as exc:
        raise StateError(f"No se pudo actualizar {item_id}: {exc}") from exc
    return record


def active_items(db_path: Path) -> list[str]:
    """IDs whose skill is installed and enabled, read from the indexed column."""
    if not db_path.exists():
        return []
    try:
        with closing(_connect(db_path)) as connection:
            return [row[0] for row in connection.execute(
                "SELECT item_id FROM jobs WHERE active=1 ORDER BY item_id").fetchall()]
    except sqlite3.Error as exc:
        raise StateError(f"Estado local dañado: {db_path}: {exc}") from exc
