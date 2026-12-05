"""Read-only checks of what this workflow installed for the user's harness.

Kept free of worker/vault imports so both the vault renderer and the lifecycle
commands can use it without import cycles.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .core import WorkflowError

MAX_INSTALLED_PREVIEW_BYTES = 200_000


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def read_activation(job: Path) -> dict:
    """The installation record of one job, or {} when it was never approved."""
    path = job / "activation.json"
    if not path.is_file():
        return {}
    try:
        activation = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkflowError("No se pudo leer la instalación local de esta skill") from exc
    if not isinstance(activation, dict):
        raise WorkflowError("Registro de instalación inválido")
    return activation


def file_sha(path: Path) -> str | None:
    """Hash of a text file, or None when it cannot be read as UTF-8 (treated as foreign)."""
    try:
        return sha(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


def owned_targets(activation: dict) -> list[Path]:
    """Installed paths from activation.json, refusing anything but <root>/<name>/SKILL.md."""
    name = activation.get("name")
    paths = [Path(value) for value in activation.get("installed") or [] if isinstance(value, str)]
    if not isinstance(name, str) or any(path.name != "SKILL.md" or path.parent.name != name for path in paths):
        raise WorkflowError("El registro de instalación apunta a rutas inesperadas; no se modificó nada")
    return paths


def local_edits(activation: dict, *, also_ok: str | None = None) -> list[Path]:
    """Installed copies whose content no longer matches what this workflow wrote.

    ``also_ok`` accepts a second hash, so a retry after a partial write does not
    mistake this workflow's own newer copy for a manual edit.
    """
    accepted = {activation.get("sha256"), also_ok} - {None}
    edited = []
    for path in owned_targets(activation):
        linked = path.is_symlink() or path.parent.is_symlink()
        if linked or (path.exists() and file_sha(path) not in accepted):
            edited.append(path)
    return edited


def installed_preview(activation: dict) -> tuple[Path, str] | None:
    """Real content of the first installed SKILL.md, for the vault (never follows links)."""
    try:
        targets = owned_targets(activation)
    except WorkflowError:
        return None
    for path in targets:
        try:
            if (path.is_file() and not path.is_symlink() and not path.parent.is_symlink()
                    and path.stat().st_size <= MAX_INSTALLED_PREVIEW_BYTES):
                return path, path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return None


def read_manifest(library_dir: Path) -> tuple[Path, dict]:
    """The hash registry of installed copies; validated before anything is written."""
    path = library_dir / "installed-skills.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError) as exc:
        raise WorkflowError("No se pudo leer el registro de skills instaladas") from exc
    if not isinstance(manifest, dict):
        raise WorkflowError("Registro de skills instaladas inválido")
    return path, manifest


def version_of(*values: object) -> int:
    """First positive integer among ``values``; 1 for legacy or malformed records."""
    for value in values:
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return 1
