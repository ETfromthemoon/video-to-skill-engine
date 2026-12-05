"""Lifecycle transitions of a vault item: discard, archive, uninstall, reinstall, restore.

States (persisted in the record and mirrored to SQLite columns):

* ``review``      — draft or analysis waiting for the user (nothing installed).
* ``active``      — approved and installed in the harness skill folders.
* ``uninstalled`` — approved before, removed from the harness; kept privately.
* ``discarded``   — the user rejected it; the worker never reprocesses it.
* ``archived``    — hidden from the main vault list; never reprocessed.

Every function here mutates files and state, so callers must hold
``worker.worker_lock()`` (the CLI and the vault server both do). Nothing is
ever deleted for good: approved files move to ``library/uninstalled`` and a
hand-edited installed ``SKILL.md`` is copied to ``library/history`` first.
"""

from __future__ import annotations

import os
from datetime import datetime, UTC
from pathlib import Path

from . import worker
from .core import Config, WorkflowError
from .installs import file_sha, local_edits, owned_targets, read_activation, read_manifest, version_of
from .library import ITEM_ID, SLUG, approved_dir, write_json, write_text
from .lifecycle import APPROVED_FILES, archive_version
from .state_store import effective_lifecycle

BUSY_STATUSES = frozenset({"processing", "demo_processing", "skillable"})
ALLOWED_FROM = {
    "discard": frozenset({"review"}),
    "archive": frozenset({"review", "discarded", "uninstalled"}),
    "restore": frozenset({"discarded", "archived"}),
    "uninstall": frozenset({"active"}),
    "reinstall": frozenset({"uninstalled"}),
}
LABELS = {"review": "pendiente de revisión", "active": "activa", "uninstalled": "desinstalada",
          "discarded": "descartada", "archived": "archivada"}


def uninstalled_dir(config: Config) -> Path:
    return config.library_dir / "uninstalled"


def _now() -> float:
    return datetime.now(UTC).timestamp()


def current_lifecycle(item_id: str) -> tuple[dict, str]:
    if not ITEM_ID.fullmatch(item_id):
        raise WorkflowError("ID de video inválido")
    record = worker.load_state().get(item_id)
    if not isinstance(record, dict):
        raise WorkflowError(f"No hay estado para {item_id}")
    installed = (worker.JOBS_DIR / item_id / "activation.json").is_file()
    return record, effective_lifecycle(record, installed=installed)


def _check(action: str, item_id: str) -> tuple[dict, str]:
    record, lifecycle = current_lifecycle(item_id)
    if lifecycle not in ALLOWED_FROM[action]:
        raise WorkflowError(f"No se puede {_VERB[action]} un elemento {LABELS[lifecycle]}")
    if record.get("status") in BUSY_STATUSES:
        raise WorkflowError("El video se está procesando; espera a que termine")
    return record, lifecycle


_VERB = {"discard": "descartar", "archive": "archivar", "restore": "restaurar",
         "uninstall": "desinstalar", "reinstall": "reinstalar"}


def _set(item_id: str, lifecycle: str, **extra: object) -> str:
    worker.update_record(item_id, {"lifecycle": lifecycle, "active": lifecycle == "active",
                                   "updated_at": _now(), **extra})
    return lifecycle


def discard(item_id: str) -> str:
    """Reject a draft or analysis; it stays on disk but the worker skips it."""
    _check("discard", item_id)
    return _set(item_id, "discarded")


def archive(item_id: str) -> str:
    """Hide a non-installed item from the main vault list."""
    _check("archive", item_id)
    return _set(item_id, "archived")


def restore(item_id: str) -> str:
    """Bring a discarded or archived item back: to review, or uninstalled if it was approved."""
    _check("restore", item_id)
    was_installed = (worker.JOBS_DIR / item_id / "activation.json").is_file()
    return _set(item_id, "uninstalled" if was_installed else "review")


def _installation(item_id: str) -> tuple[Path, dict, str, list[Path]]:
    job = worker.JOBS_DIR / item_id
    activation = read_activation(job)
    name = activation.get("name")
    if not isinstance(name, str) or not SLUG.fullmatch(name):
        raise WorkflowError("Nombre de skill instalada inválido")
    targets = owned_targets(activation)
    if any(path.is_symlink() or path.parent.is_symlink() for path in targets):
        raise WorkflowError("Destino enlazado no admitido; no se modificó nada")
    return job, activation, name, targets


def _move_folder(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_dir():
        raise WorkflowError(f"La carpeta aprobada no es una carpeta normal: {source}")
    if {entry.name for entry in source.iterdir()} - set(APPROVED_FILES):
        raise WorkflowError(f"La carpeta aprobada contiene archivos adicionales: {source}")
    if destination.exists() or destination.is_symlink():
        raise WorkflowError(f"Ya existe {destination}; no se reemplazó")
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, destination)


def _holds(folder: Path, expected: object) -> bool:
    skill = folder / "SKILL.md"
    return not folder.is_symlink() and skill.is_file() and not skill.is_symlink() and file_sha(skill) == expected


def uninstall(config: Config, item_id: str, *, force: bool = False) -> list[Path]:
    """Remove the skill from the harness folders and park its approved files privately.

    A hand-edited installed copy is only removed with ``force``; it is copied to
    ``library/history`` first. ``sync-skills`` will not reinstall it because the
    approved folder moves out of ``library/approved``. Steps run in an order
    that a retry can finish: harness copies first, then the folder move, and
    the records last.
    """
    _check("uninstall", item_id)
    job, activation, name, targets = _installation(item_id)
    edited = local_edits(activation)
    if edited and not force:
        raise WorkflowError("Editaste a mano la skill instalada (" + ", ".join(map(str, edited)) + "). "
                            "No se desinstaló: confirma con --force o la casilla de la bóveda; "
                            "tu edición se guardará en el historial")
    approved = approved_dir(config) / name
    parked = uninstalled_dir(config) / name
    if Path(activation.get("approved", "")) != approved / "SKILL.md":
        raise WorkflowError("La instalación aprobada cambió; no se desinstaló")
    already_parked = not approved.exists() and _holds(parked, activation.get("sha256"))
    if not already_parked and not _holds(approved, activation.get("sha256")):
        raise WorkflowError("La copia aprobada en el catálogo privado cambió; no se desinstaló")
    manifest_path, manifest = read_manifest(config.library_dir)
    if edited:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        archive_version(config, item_id, activation, edited,
                        label=f"v{version_of(activation.get('version'))}-desinstalada-{stamp}")
    removed = []
    for target in targets:
        if target.is_file():
            target.unlink()
            removed.append(target)
        if target.parent.is_dir() and not any(target.parent.iterdir()):
            target.parent.rmdir()
    if not already_parked:
        _move_folder(approved, parked)
    for target in targets:
        manifest.pop(str(target), None)
    write_json(manifest_path, manifest)
    write_json(job / "activation.json", {**activation, "approved": str(parked / "SKILL.md"),
                                         "uninstalled_at": datetime.now(UTC).isoformat()})
    _set(item_id, "uninstalled")
    return removed


def reinstall(config: Config, item_id: str) -> list[Path]:
    """Put a previously uninstalled skill back into the catalog and harness folders.

    Harness copies are written before the folder moves back, so a retry after a
    partial failure recognises its own copies (same hash) instead of refusing.
    """
    _check("reinstall", item_id)
    job, activation, name, targets = _installation(item_id)
    expected = activation.get("sha256")
    parked = uninstalled_dir(config) / name
    approved = approved_dir(config) / name
    if Path(activation.get("approved", "")) != parked / "SKILL.md":
        raise WorkflowError("No se encontró la copia privada de esta skill desinstalada")
    moved_back = not parked.exists() and _holds(approved, expected)
    source = approved if moved_back else parked
    if not _holds(source, expected):
        raise WorkflowError("La copia privada de la skill falta o cambió; no se reinstaló")
    content = (source / "SKILL.md").read_text(encoding="utf-8")
    for target in targets:
        own_copy = (target.is_file() and file_sha(target) == expected
                    and {entry.name for entry in target.parent.iterdir()} == {"SKILL.md"})
        if (target.parent.exists() or target.parent.is_symlink()) and not own_copy:
            raise WorkflowError(f"Ya existe una skill distinta en {target.parent}; no se reemplazó")
    if not moved_back and (approved.exists() or approved.is_symlink()):
        raise WorkflowError(f"Ya existe otra skill aprobada con el nombre {name}; no se reinstaló")
    manifest_path, manifest = read_manifest(config.library_dir)
    for target in targets:
        write_text(target, content)
    if not moved_back:
        _move_folder(parked, approved)
    manifest.update({str(target): expected for target in targets})
    write_json(manifest_path, manifest)
    restored = {key: value for key, value in activation.items() if key != "uninstalled_at"}
    write_json(job / "activation.json", {**restored, "approved": str(approved / "SKILL.md")})
    _set(item_id, "active")
    return targets
