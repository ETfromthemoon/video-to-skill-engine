"""Shared vault corrections."""

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from . import brand, library, worker
from .core import Config, WorkflowError
from .repair import redact

ITEM_ID = re.compile(r"[A-Za-z0-9_-]+")


def _read_skill(path: Path) -> tuple[str, str]:
    limit = 200 * 1024
    with path.open("rb") as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise WorkflowError("El archivo supera los 200 KB")
    try:
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as exc:
        raise WorkflowError("El archivo debe estar en UTF-8") from exc
    return text, hashlib.sha256(raw).hexdigest()


def _reviewed_text(path: Path, slug: str, config: Config) -> str:
    text, _ = _read_skill(path)
    closing = re.search(r"(?m)^---$", text[4:])
    if not text.startswith("---\n") or closing is None:
        raise WorkflowError("Falta el frontmatter YAML")
    header = text[4:4 + closing.start()]
    match = re.search(r'''(?m)^name:[ \t]*+(["']?)([^"'\n]*+)\1[ \t]*$''', header)
    if not match or not match[2].strip():
        raise WorkflowError("Falta name en el frontmatter YAML")
    if match[2].strip() != slug:
        raise WorkflowError("El name debe coincidir con el slug del registro")
    return brand.clean(text, config.editorial[0])


def _import_locked(config: Config, item_id: str, path: Path, expected: str, origin: str, result: dict) -> None:
    state = worker.load_state()
    record = state.get(item_id)
    if not record:
        raise WorkflowError("No existe el elemento en la Bóveda")
    result["status"] = record.get("status")
    if result["status"] not in ("draft", "needs_review"):
        raise WorkflowError("Solo se pueden importar borradores en draft o needs_review")
    folder = library.draft_dir(config, item_id)
    skill, meta = folder / "SKILL.md", folder / "metadata.json"
    if not skill.is_file() or not meta.is_file():
        raise WorkflowError("Falta el borrador o su metadata.json")
    old = skill.read_bytes()
    previous = hashlib.sha256(old).hexdigest()
    result.update(previous_revision_sha256=previous, revision_sha256=previous)
    if previous != expected.lower():
        raise WorkflowError("La skill cambió en la Bóveda; vuelve a revisarla")
    metadata = json.loads(meta.read_bytes())
    slug = library.record_slug(config, item_id, metadata)
    if not slug:
        raise WorkflowError("Falta el slug del registro")
    text = _reviewed_text(path, slug, config)
    if text.encode() == old:
        if metadata.get("slug") != slug:
            metadata["slug"] = slug
            library.write_json(meta, metadata)
        result.update(ok=True, message="Sin cambios")
        return

    job = worker.JOBS_DIR / item_id
    revision = hashlib.sha256(text.encode()).hexdigest()
    classification = metadata.get("classification")
    if not isinstance(classification, dict) or classification.get("source") != "manual":
        metadata.pop("classification", None)
    metadata.update(slug=slug, sha256=revision, imported=dict(origin=origin, at=datetime.now(UTC).isoformat(),
                                                   previous_sha256=previous))
    (worker.new_history_dir(job) / "SKILL.md").write_bytes(old)
    library.write_text(skill, text)
    library.write_json(meta, metadata)
    record["status"] = "draft"
    worker.remember_vault_config(config)
    worker.save_state(state)
    result.update(ok=True, status="draft", revision_sha256=revision, message="Revisión importada")
    try:
        category = worker.classify_draft(config, item_id, job, record.get("task_intent"), state)
        result["plugin"] = worker.propose_category(config, category)
    except Exception as exc:
        result["plugin_error"] = public_error(exc)


def import_revision(config_path: Path, item_id: str, skill_file: Path, expected_revision: str,
                    origin: str = "") -> dict:
    valid = bool(ITEM_ID.fullmatch(item_id))
    result = dict(ok=False, action="import-revision", item_id=item_id if valid else None,
                  message="", revision_sha256=None, previous_revision_sha256=None,
                  plugin=None, plugin_error=None, status=None)
    try:
        if not valid:
            raise WorkflowError("ID inválido")
        config = worker.load_config(config_path)
        worker.configure_models(config)
        with worker.worker_lock(wait=True):
            _import_locked(config, item_id, skill_file, expected_revision, origin, result)
    except Exception as exc:
        result["message"] = public_error(exc) if isinstance(exc, WorkflowError) else "No se pudo leer o guardar la revisión"
    return result


class CorrectionError(WorkflowError):
    def __init__(self, record: dict):
        super().__init__(record.get("retry_error") or record.get("error") or "No se pudo corregir")
        self.status = record.get("status")


def correct(config_path: Path, item_id: str, feedback: str | None, intent: str | None = None,
            *, no_wait: bool = False) -> str:
    _, failures = worker.process_inbox(config_path, worker.ProcessOptions(
        target_id=item_id, refresh_draft=True, feedback=feedback,
        task_intent=(intent or "").strip() or None, no_wait=no_wait))
    if failures:
        raise CorrectionError(worker.load_state().get(item_id, {}))
    return "Borrador corregido. Revisa la nueva demostración."


def public_error(exc: Exception) -> str:
    message = redact(exc)
    # Paths can contain spaces. Omit the rest of the line from the first path.
    return re.sub(r"(?:[A-Za-z]:[\\/]|[\\/]|\.{1,2}[\\/]).*", "[ruta omitida]", message)


def _file_demo(config: Config, item_id: str, file: Path) -> tuple[Path, str, dict]:
    from .demo import generate_demo
    from .plugins import approved_member_sources

    record = worker.load_state().get(item_id)
    if record is None or "discarded" in (record.get("status"), record.get("lifecycle")):
        raise WorkflowError("Item inexistente o descartado")
    text, sha = _read_skill(file)
    job = worker.JOBS_DIR / item_id
    result = json.loads((job / "result.json").read_text(encoding="utf-8"))
    sources = approved_member_sources(config, item_id)
    if len(sources) > 1:
        lessons = []
        for source in sources:
            if not ITEM_ID.fullmatch(source):
                raise WorkflowError("ID de fuente inválido")
            path = worker.JOBS_DIR / source / "result.json"
            context = result if source == item_id else json.loads(path.read_text(encoding="utf-8"))
            for lesson in (context.get("source_map") or {}).get("lessons", []):
                lessons.append(dict(lesson, id=f"{source}:{lesson['id']}"))
        result["source_map"] = dict(result.get("source_map") or {}, lessons=lessons)
    draft = library.draft_dir(config, item_id) / "SKILL.md"
    try:
        same = draft.read_text(encoding="utf-8-sig") == text
    except (OSError, UnicodeError):
        same = False
    if not same:
        result.pop("fidelity_review", None)
    return generate_demo(text, job, result), sha, result


def test_demo(config_path: Path, item_id: str, expected_revision: str | None = None,
              skill_file: Path | None = None) -> dict:
    from .demo import demo_evidence

    valid = bool(ITEM_ID.fullmatch(item_id))
    tested = "file" if skill_file is not None else "draft"
    response = dict(ok=False, action="test", item_id=item_id if valid else None, tested=tested)
    try:
        if not valid:
            raise WorkflowError("ID inválido")
        config = worker.load_config(config_path)
        worker.configure_models(config)
        with worker.worker_lock(wait=True):
            if skill_file is None:
                path, draft, result = worker.retry_demo_locked(config, item_id, expected_revision)
                sha = hashlib.sha256(draft.read_bytes()).hexdigest()
            else:
                path, sha, result = _file_demo(config, item_id, skill_file)
            data = json.loads(path.read_text(encoding="utf-8"))
            evidence = demo_evidence(worker.JOBS_DIR / item_id, data)
        label = {"document": "documento", "code": "código", "interface_static": "interfaz estática",
                 "interface_motion": "interfaz en movimiento"}[data["proof_kind"]]
        fidelity = result.get("fidelity_review")
        verdict = fidelity.get("verdict") if isinstance(fidelity, dict) else None
        return dict(ok=True, action="test", item_id=item_id, tested=tested, message="Demo completada",
                    revision_sha256=sha, normalized_revision=data["revision"],
                    verdict=data["judgment"]["verdict"], summary=evidence.pop("demo_summary"),
                    demo=dict(scenario=data["scenario"], input=data["sample_input_md"],
                              output=data["sample_output_md"], expected=data["expected"],
                              steps=data["motion_stages"] or data["checklist"]),
                    fidelity_verdict=verdict if isinstance(verdict, str) else None,
                    proof_source="vault_demo_review",
                    proof_scope=f"Demo automática de {label} revisada por un modelo independiente con citas "
                                "cotejadas; no es una ejecución en un proyecto real.", **evidence)
    except Exception as exc:
        return dict(response, message=public_error(exc))
