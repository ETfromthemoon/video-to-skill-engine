"""Human review, isolated trials, and promotion of generated skills."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from datetime import datetime, UTC
from pathlib import Path

from . import harness
from . import worker as _worker
from .backends import TrialNotSupported, get_backend
from .core import Config, WorkflowError, _model_json, run
from .library import SLUG, approved_dir, draft_dir, write_json, write_text
from .demo import motion_evidence_ready, read_demo, requires_motion
from .worker import JOBS_DIR, load_state
from .fsutil import atomic_write_json, atomic_write_text
from .installs import (file_sha, local_edits, owned_targets, read_activation, read_manifest, sha as _sha,
                       version_of)


ID = re.compile(r"^[A-Za-z0-9_-]+$")
APPROVED_FILES = ("SKILL.md", "source.md", "metadata.json")


def _job(config: Config, item_id: str) -> tuple[Path, Path]:
    if not ID.fullmatch(item_id):
        raise WorkflowError("ID de video inválido")
    record = load_state().get(item_id)
    if not isinstance(record, dict) or record.get("status") != "draft":
        raise WorkflowError("El video no tiene un borrador local listo")
    if record.get("lifecycle") in {"discarded", "archived", "uninstalled"}:
        raise WorkflowError("Esta skill está descartada, archivada o desinstalada; restáurala o reinstálala primero")
    job = JOBS_DIR / item_id
    draft = draft_dir(config, item_id)
    if not (draft / "SKILL.md").is_file():
        raise WorkflowError("Falta el archivo del borrador privado")
    return job, draft


def _write_json(path: Path, payload: dict) -> None:
    atomic_write_json(path, payload)


def archive_version(config: Config, item_id: str, activation: dict, edited: list[Path], *,
                    label: str | None = None) -> Path:
    """Copy the approved files (and any hand-edited installs) of the current version to history.

    Idempotent for retries: ``activation.json`` is written last, so a folder that
    holds this exact record is complete and reused untouched, and a folder
    without it was cut short before anything else changed and is rewritten.
    """
    version = version_of(activation.get("version"))
    history = config.library_dir / "history" / item_id / (label or f"v{version}")
    if history.is_symlink():
        raise WorkflowError(f"El historial {history.name} es un enlace; no se reemplazó")
    record = history / "activation.json"
    if record.exists():
        try:
            previous = json.loads(record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        if previous == activation:
            return history
        raise WorkflowError(f"El historial {history.name} ya existe; no se reemplazó")
    approved = Path(activation["approved"]).parent
    for name in APPROVED_FILES:
        source = approved / name
        if source.is_file() and not source.is_symlink():
            write_text(history / name, source.read_text(encoding="utf-8"))
    if edited:
        index = {}
        for number, path in enumerate(edited):
            if path.is_file() and not path.is_symlink():
                copy = history / "local-edits" / f"{number}-SKILL.md"
                copy.parent.mkdir(parents=True, exist_ok=True)
                copy.write_bytes(path.read_bytes())  # keep the user's bytes even if not UTF-8
                index[copy.name] = str(path)
        write_json(history / "local-edits" / "index.json", index)
    write_json(record, activation)
    return history


def _promote_version(config: Config, item_id: str, job: Path, *, skill: str, revision: str,
                     original_name: str, name: str | None, overwrite_local: bool,
                     details: dict) -> list[Path]:
    """Replace an approved skill with a reviewed newer draft, keeping the old one in history."""
    activation = read_activation(job)
    try:
        current_name = str(activation["name"])
        approved_skill = Path(activation["approved"])
    except (KeyError, TypeError) as exc:
        raise WorkflowError("No se pudo leer la instalación local de esta skill") from exc
    targets = owned_targets(activation)
    if activation.get("revision") == revision:
        raise WorkflowError("Esta versión ya está instalada; pide un cambio para crear una nueva")
    if name is not None and name.strip() != current_name:
        raise WorkflowError("Para cambiar el nombre de una skill instalada usa rename")
    if (approved_skill != approved_dir(config) / current_name / "SKILL.md" or not approved_skill.is_file()
            or approved_skill.is_symlink()):
        raise WorkflowError("La skill aprobada falta en el catálogo privado; reinstálala antes de aprobar otra versión")
    installed_skill = skill.replace(f"---\nname: {original_name}\n", f"---\nname: {current_name}\n", 1)
    new_hash = _sha(installed_skill)
    # A copy already holding the new content comes from an interrupted earlier attempt.
    edited = local_edits(activation, also_ok=new_hash)
    if any(path.is_symlink() or path.parent.is_symlink() for path in edited):
        raise WorkflowError("Destino enlazado no admitido; no se reemplazó")
    if edited and not overwrite_local:
        raise WorkflowError("Editaste a mano la skill instalada (" + ", ".join(map(str, edited)) + "). "
                            "No se reemplazó: confirma con --overwrite-local o la casilla de la bóveda; "
                            "tu edición se guardará en el historial")
    if file_sha(approved_skill) not in {activation.get("sha256"), new_hash}:
        raise WorkflowError("La copia aprobada en el catálogo privado cambió; no se reemplazó")
    manifest_path, manifest = read_manifest(config.library_dir)
    version = version_of(activation.get("version")) + 1
    history = archive_version(config, item_id, activation, edited)
    approved = approved_skill.parent
    write_text(approved / "SKILL.md", installed_skill)
    write_text(approved / "source.md", (draft_dir(config, item_id) / "source.md").read_text(encoding="utf-8"))
    write_json(approved / "metadata.json", {"item_id": item_id, "slug": current_name, "sha256": new_hash,
                                            "source_revision": revision, "version": version,
                                            "approved_at": datetime.now(UTC).isoformat()})
    for target in targets:
        write_text(target, installed_skill)
    manifest.update({str(path): new_hash for path in targets})
    write_json(manifest_path, manifest)
    previous = [*(activation.get("previous_versions") or []),
                {"version": version - 1, "sha256": activation.get("sha256"), "history": str(history),
                 "local_edits_saved": len(edited)}]
    _write_json(job / "activation.json", {**activation, **details, "revision": revision, "sha256": new_hash,
                                          "version": version, "previous_versions": previous})
    _worker.update_record(item_id, {"version": version, "lifecycle": "active", "active": True,
                                    "updated_at": datetime.now(UTC).timestamp()})
    return targets


def install_targets(config: Config | None, targets: list[Path] | None = None) -> list[Path]:
    """Skill folders to install into: explicit targets, else the user's harness profile."""
    if targets:
        return list(targets)
    if config is None:
        return harness.skill_dirs("codex")
    return harness.skill_dirs(getattr(config, "harness", "codex"), tuple(getattr(config, "skill_dirs", ()) or ()))


def sync_approved(*, library_dir: Path | None = None, targets: list[Path] | None = None,
                  config: Config | None = None) -> list[Path]:
    """Install skills approved in the user's private library."""
    library = library_dir or Path.home() / ".reel-skill-factory" / "library"
    catalog = library / "approved"
    if not catalog.exists():
        return []
    if not catalog.is_dir() or catalog.is_symlink():
        raise WorkflowError("El catálogo privado aprobado no es una carpeta normal")
    destinations = install_targets(config, targets)
    manifest_path = library / "installed-skills.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    except (OSError, ValueError) as exc:
        raise WorkflowError("No se pudo leer el registro de skills instaladas") from exc
    if not isinstance(manifest, dict):
        raise WorkflowError("Registro de skills instaladas inválido")
    planned = []
    for folder in sorted(catalog.iterdir()):
        if folder.is_symlink() or not folder.is_dir() or not SLUG.fullmatch(folder.name):
            raise WorkflowError(f"Carpeta de skill inválida: {folder.name}")
        source = folder / "SKILL.md"
        if not source.is_file() or source.is_symlink():
            raise WorkflowError(f"Falta SKILL.md válido en {folder.name}")
        content = source.read_text(encoding="utf-8")
        if not content.startswith(f"---\nname: {folder.name}\ndescription: "):
            raise WorkflowError(f"Frontmatter inválido en {folder.name}")
        for root in destinations:
            target = root.expanduser() / folder.name / "SKILL.md"
            if target.parent.is_symlink() or target.is_symlink():
                raise WorkflowError(f"Destino enlazado no admitido: {target}")
            previous_hash = manifest.get(str(target))
            if target.exists():
                existing = target.read_text(encoding="utf-8")
                if existing != content and hashlib.sha256(existing.encode()).hexdigest() != previous_hash:
                    raise WorkflowError(f"La skill local fue modificada: {target}; no se reemplazó")
            planned.append((target, content))
    installed = []
    for target, content in planned:
        atomic_write_text(target, content)
        manifest[str(target)] = hashlib.sha256(content.encode()).hexdigest()
        installed.append(target)
    _write_json(manifest_path, manifest)
    return installed


def _judge(trial: Path, scenario: str, expected: str, answer: str, files: dict) -> dict:
    """Independent read-only verdict, produced by the user's own harness."""
    payload = {"scenario": scenario, "expected": expected, "answer": answer, "files": files}
    judgment = _model_json("evaluate_skill.md", "evaluate_skill_schema.json", "judge.json", trial,
                           payload, search=False, cache=False)
    if judgment.get("verdict") not in {"pass", "review"} or not isinstance(judgment.get("gaps"), list):
        raise WorkflowError("El evaluador no devolvió un veredicto válido")
    return judgment


def evaluate(config: Config, item_id: str, scenario: str, expected: str) -> Path:
    """Run the candidate in a disposable workspace and retain a reviewable report."""
    if not 20 <= len(scenario.strip()) <= 2000 or not 20 <= len(expected.strip()) <= 2000:
        raise WorkflowError("Describe un caso y el resultado esperado (20 a 2000 caracteres cada uno)")
    job, draft = _job(config, item_id)
    path = draft / "SKILL.md"
    skill = path.read_text(encoding="utf-8")
    revision = hashlib.sha256(skill.encode()).hexdigest()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    trial = job / "evaluations" / stamp
    trial.mkdir(parents=True, exist_ok=False)
    report_path = trial / "report.json"
    _write_json(report_path, {"status": "running", "revision": revision, "scenario": scenario,
                              "expected": expected, "skill_path": str(path)})
    with tempfile.TemporaryDirectory(prefix="skill-trial-", ignore_cleanup_errors=True) as tmp:
        workspace = Path(tmp) / "workspace"
        workspace.mkdir()
        output = Path(tmp) / "answer.txt"
        prompt = ("Prueba esta skill en este directorio desechable. Aplica sus instrucciones al caso. "
                  "No accedas a archivos externos, no instales dependencias, no uses red y no publiques nada. "
                  "Crea los archivos mínimos que demuestren el resultado.\n\n"
                  f"<skill>\n{skill}\n</skill>\n\n<caso>\n{scenario}\n</caso>\n\n"
                  f"<resultado_esperado>\n{expected}\n</resultado_esperado>")
        backend = get_backend(getattr(config, "harness", "codex"), getattr(config, "harness_command", ()),
                              getattr(config, "harness_model", None))
        try:
            answer = backend.run_trial(prompt=prompt, workspace=workspace, output_file=output,
                                       runner=lambda *a, **k: run(*a, **k))
            files: dict[str, str] = {}
            total_size = 0
            for file in workspace.rglob("*"):
                if file.is_symlink():
                    raise WorkflowError("La prueba creó un enlace simbólico; se detuvo la evaluación")
                if file.is_file():
                    relative = file.relative_to(workspace).as_posix()
                    if len(files) >= 30 or file.stat().st_size > 500_000:
                        raise WorkflowError("La prueba excedió el límite de 30 archivos o 500 KB por archivo")
                    total_size += file.stat().st_size
                    if total_size > 200_000:
                        raise WorkflowError("La prueba excedió el límite de 200 KB total")
                    files[relative] = file.read_text(encoding="utf-8", errors="replace")
            judgment = _judge(trial, scenario, expected, answer, files)
            _write_json(report_path, {"status": "review", "revision": revision,
                                      "scenario": scenario, "expected": expected,
                                      "skill_path": str(path), "answer": answer, "files": files,
                                      "judgment": judgment})
        except TrialNotSupported as exc:
            _write_json(report_path, {"status": "failed", "revision": revision,
                                      "scenario": scenario, "expected": expected, "error": str(exc)})
            raise WorkflowError(str(exc)) from exc
        except (WorkflowError, OSError, ValueError) as exc:
            _write_json(report_path, {"status": "failed", "revision": revision,
                                      "scenario": scenario, "expected": expected, "error": str(exc)})
            raise
    return report_path


def activate(config: Config, item_id: str, *, targets: list[Path] | None = None,
             accept_gaps: bool = False, name: str | None = None,
             overwrite_local: bool = False) -> list[Path]:
    """Approve one reviewed private draft and install it for local code agents.

    When the skill is already installed, the reviewed draft becomes a new
    version: the previous one is copied to ``library/history/<id>/v<N>`` and a
    hand-edited installed ``SKILL.md`` is only replaced with ``overwrite_local``.
    """
    job, draft = _job(config, item_id)
    skill = (draft / "SKILL.md").read_text(encoding="utf-8")
    revision = hashlib.sha256(skill.encode()).hexdigest()
    reports = sorted((job / "evaluations").glob("*/report.json")) if (job / "evaluations").is_dir() else []
    matching = [report for p in reports
                if (report := json.loads(p.read_text(encoding="utf-8"))).get("status") == "review"
                and report.get("revision") == revision]
    demo = read_demo(job, revision)
    if not matching and not demo:
        raise WorkflowError("La versión actual del borrador necesita una demostración o prueba terminada")
    review: dict = matching[-1] if matching else (demo or {})
    source_result = json.loads((job / "result.json").read_text(encoding="utf-8")) if (job / "result.json").is_file() else {}
    motion = requires_motion(source_result.get("source_map", {}))
    motion_proven = motion_evidence_ready(job, demo)
    if (review.get("judgment", {}).get("verdict") != "pass" or (motion and not motion_proven)) and not accept_gaps:
        raise WorkflowError("El evaluador dejó vacíos: revísalos y usa --accept-gaps si los comprobaste")
    metadata = json.loads((draft / "metadata.json").read_text(encoding="utf-8"))
    original_name = metadata.get("slug")
    if not isinstance(original_name, str) or not SLUG.fullmatch(original_name) or not skill.startswith(f"---\nname: {original_name}\n"):
        raise WorkflowError("El borrador tiene un nombre de skill inválido")
    details = {"accepted_gaps": accept_gaps, "review_mode": "manual_trial" if matching else "generated_demo",
               "motion_evidence": motion_proven}
    if (job / "activation.json").exists():
        return _promote_version(config, item_id, job, skill=skill, revision=revision, original_name=original_name,
                                name=name, overwrite_local=overwrite_local, details=details)
    name = original_name if name is None else name.strip()
    if not SLUG.fullmatch(name) or len(name) > 48:
        raise WorkflowError("Usa un nombre de hasta 48 caracteres: minúsculas, números y guiones")
    installed_skill = skill.replace(f"---\nname: {original_name}\n", f"---\nname: {name}\n", 1)
    installed_revision = hashlib.sha256(installed_skill.encode()).hexdigest()
    approved = approved_dir(config) / name
    approved_skill = approved / "SKILL.md"
    if approved.exists() or approved.is_symlink():
        raise WorkflowError(f"Ya hay otra skill aprobada con el nombre {name}")
    destinations = install_targets(config, targets)
    for root in destinations:
        target = root.expanduser() / name / "SKILL.md"
        if target.parent.exists() or target.parent.is_symlink():
            raise WorkflowError(f"Ya existe una skill distinta en {target}; no se reemplazó")
    write_text(approved_skill, installed_skill)
    write_text(approved / "source.md", (draft / "source.md").read_text(encoding="utf-8"))
    write_json(approved / "metadata.json", {"item_id": item_id, "slug": name,
               "sha256": installed_revision, "source_revision": revision, "version": 1,
               "approved_at": datetime.now(UTC).isoformat()})
    installed = []
    for root in destinations:
        target = root.expanduser() / name / "SKILL.md"
        write_text(target, installed_skill)
        installed.append(target)
    manifest_path = config.library_dir / "installed-skills.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    manifest.update({str(path): installed_revision for path in installed})
    write_json(manifest_path, manifest)
    _write_json(job / "activation.json", {"revision": revision, "approved": str(approved_skill),
                "name": name, "sha256": installed_revision,
                "installed": [str(p) for p in installed], "version": 1, **details})
    _worker.update_record(item_id, {"version": 1, "lifecycle": "active", "active": True,
                                    "updated_at": datetime.now(UTC).timestamp()})
    return installed


def rename_installed(config: Config, item_id: str, new_name: str) -> list[Path]:
    """Rename a workflow-owned installation after checking every old and new path."""
    if not ID.fullmatch(item_id) or not SLUG.fullmatch(new_name) or len(new_name) > 48:
        raise WorkflowError("Usa un nombre de hasta 48 caracteres: minúsculas, números y guiones")
    job = JOBS_DIR / item_id
    activation_path = job / "activation.json"
    try:
        activation = json.loads(activation_path.read_text(encoding="utf-8"))
        old_approved = Path(activation["approved"])
        old_name = old_approved.parent.name
        targets = [Path(value) for value in activation["installed"]]
        old_content = old_approved.read_text(encoding="utf-8")
        manifest_path = config.library_dir / "installed-skills.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise WorkflowError("No se pudo leer la instalación local de esta skill") from exc
    if new_name == old_name:
        return targets
    if (not SLUG.fullmatch(old_name) or old_approved != approved_dir(config) / old_name / "SKILL.md"
            or not old_content.startswith(f"---\nname: {old_name}\n") or not isinstance(manifest, dict)
            or hashlib.sha256(old_content.encode()).hexdigest() != activation.get("sha256")):
        raise WorkflowError("La instalación aprobada cambió; no se renombró")
    old_folder = old_approved.parent
    if (old_folder.is_symlink() or old_approved.is_symlink()
            or {path.name for path in old_folder.iterdir()} != {"SKILL.md", "source.md", "metadata.json"}
            or any((old_folder / name).is_symlink() for name in ("source.md", "metadata.json"))):
        raise WorkflowError("La carpeta aprobada contiene archivos adicionales o enlaces; no se renombró")
    for path in targets:
        if (path.name != "SKILL.md" or path.parent.name != old_name or path.is_symlink()
                or path.parent.is_symlink() or not path.is_file()
                or path.read_text(encoding="utf-8") != old_content
                or manifest.get(str(path)) != activation["sha256"]
                or {entry.name for entry in path.parent.iterdir()} != {"SKILL.md"}):
            raise WorkflowError(f"La instalación local fue modificada: {path}; no se renombró")
    new_content = old_content.replace(f"---\nname: {old_name}\n", f"---\nname: {new_name}\n", 1)
    new_hash = hashlib.sha256(new_content.encode()).hexdigest()
    new_approved = approved_dir(config) / new_name
    new_targets = [path.parent.parent / new_name / "SKILL.md" for path in targets]
    if new_approved.exists() or new_approved.is_symlink() or any(
            path.parent.exists() or path.parent.is_symlink() for path in new_targets):
        raise WorkflowError(f"Ya existe una skill con el nombre {new_name}; no se reemplazó")
    approved_metadata = json.loads((old_folder / "metadata.json").read_text(encoding="utf-8"))
    approved_metadata.update({"slug": new_name, "sha256": new_hash})
    for path in [new_approved / "SKILL.md", *new_targets]:
        write_text(path, new_content)
    write_text(new_approved / "source.md", (old_folder / "source.md").read_text(encoding="utf-8"))
    write_json(new_approved / "metadata.json", approved_metadata)
    for old, new in zip(targets, new_targets, strict=True):
        manifest.pop(str(old), None)
        manifest[str(new)] = new_hash
    activation.update({"approved": str(new_approved / "SKILL.md"), "installed": [str(path) for path in new_targets],
                       "name": new_name, "sha256": new_hash})
    write_json(manifest_path, manifest)
    _write_json(activation_path, activation)
    for path in targets:
        path.unlink()
        path.parent.rmdir()
    for name in ("SKILL.md", "source.md", "metadata.json"):
        (old_folder / name).unlink()
    old_folder.rmdir()
    return new_targets
