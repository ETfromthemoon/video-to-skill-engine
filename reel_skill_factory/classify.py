"""Closed taxonomy classification for private skill metadata."""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from . import core
from .core import Config, ROOT, WorkflowError
from .library import ITEM_ID, draft_dir, write_json


def taxonomy() -> dict:
    return json.loads((ROOT / "prompts" / "taxonomy.json").read_text(encoding="utf-8"))


def categories() -> set[str]:
    return {item["id"] for item in taxonomy()["categories"]}


def _metadata(path: Path) -> dict:
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise WorkflowError(f"Metadatos inválidos: {path}")
    return value


def _revision(skill: Path) -> str:
    return hashlib.sha256(skill.read_bytes()).hexdigest()


def current(metadata: dict, revision: str) -> bool:
    classification = metadata.get("classification")
    return (isinstance(classification, dict) and classification.get("source") == "manual") or (
        isinstance(classification, dict) and classification.get("category") in categories()
        and classification.get("revision_sha256") == revision)


def classification_candidates(config: Config, state: dict) -> list[tuple[str, Path, dict]]:
    """Read both library copies, excluding parked videos without mutating job state."""
    candidates = []
    for folder in ("approved", "drafts"):
        root = config.library_dir / folder
        for skill in sorted(root.glob("*/SKILL.md")):
            if not skill.resolve().is_relative_to(root.resolve()):
                raise WorkflowError("Skill fuera de la biblioteca privada")
            metadata = _metadata(skill.parent / "metadata.json")
            item_id = metadata.get("item_id", skill.parent.name if folder == "drafts" else None)
            if not isinstance(item_id, str) or not ITEM_ID.fullmatch(item_id):
                continue
            record = state.get(item_id, {})
            if (metadata.get("lifecycle") in {"discarded", "archived"}
                    or record.get("lifecycle") in {"discarded", "archived"}):
                continue
            candidates.append((item_id, skill, metadata))
    return candidates


def classified_index(config: Config, *, state: dict | None = None) -> dict[str, list[dict]]:
    """Category context for classification; drafts take precedence over approved copies."""
    if state is None:
        from .catalog_export import _state
        from .worker import STATE_DIR
        state = _state(STATE_DIR)
    selected: dict[str, tuple[str, dict]] = {}
    for item_id, skill, metadata in classification_candidates(config, state):
        # An unclassified/stale draft must not inherit its approved copy's category.
        selected.pop(item_id, None)
        classification = metadata.get("classification")
        if (not isinstance(classification, dict) or classification.get("category") not in categories()
                or not current(metadata, _revision(skill))):
            continue
        selected[item_id] = (classification["category"], {
            "item_id": item_id, "slug": metadata.get("slug"), "title": metadata.get("title")})
    index: dict[str, list[dict]] = {}
    for item_id in sorted(selected):
        category, item = selected[item_id]
        index.setdefault(category, []).append(item)
    return index


def _validate(answer: dict) -> None:
    if not isinstance(answer, dict):
        raise WorkflowError("Clasificación inválida")
    if set(answer) != {"category", "confidence", "use_when", "techniques", "overlaps"}:
        raise WorkflowError("Campos de clasificación inválidos")
    confidence = answer.get("confidence")
    if (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
            or not math.isfinite(confidence) or not 0 <= confidence <= 1):
        raise WorkflowError("Confianza de clasificación inválida")
    if not isinstance(answer.get("category"), str) or not isinstance(answer.get("use_when"), str):
        raise WorkflowError("Campos de clasificación inválidos")
    if not isinstance(answer.get("techniques"), list) or not all(isinstance(x, str) for x in answer["techniques"]):
        raise WorkflowError("Técnicas de clasificación inválidas")
    overlaps = answer.get("overlaps")
    if not isinstance(overlaps, list) or any(
        not isinstance(x, dict) or set(x) != {"item_id", "score"} or not isinstance(x.get("item_id"), str)
        or isinstance(x.get("score"), bool) or not isinstance(x.get("score"), (int, float))
        or not math.isfinite(x["score"]) or not 0 <= x["score"] <= 1 for x in overlaps
    ):
        raise WorkflowError("Solapamientos de clasificación inválidos")


def classify_path(skill: Path, *, task_intent: str | None = None, existing: dict | None = None,
                  apply: bool = True, force: bool = False) -> dict:
    metadata_path = skill.parent / "metadata.json"
    metadata = _metadata(metadata_path)
    revision = _revision(skill)
    previous = metadata.get("classification")
    if isinstance(previous, dict) and previous.get("source") == "manual":
        return previous
    if not force and current(metadata, revision):
        return previous if isinstance(previous, dict) else {}
    payload = {"skill_md": skill.read_text(encoding="utf-8"), "task_intent": task_intent,
               "taxonomy": taxonomy(), "classified_skills": existing or {}}
    with tempfile.TemporaryDirectory(prefix="reel-classify-") as temp:
        answer = core._model_json("classify_skill.md", "classify_skill_schema.json", "classification.json",
                                  Path(temp), payload, search=False, cache=False)
    _validate(answer)
    category = answer["category"]
    if category not in categories() or answer["confidence"] < taxonomy()["min_confidence"]:
        category = "bandeja"
    classification = {**answer, "category": category, "revision_sha256": revision,
                      "classified_at": datetime.now(UTC).isoformat(), "source": "model"}
    if apply:
        write_json(metadata_path, {**metadata, "classification": classification})
    return classification


def classify_skill(config: Config, item_id: str, job_dir: Path | None = None, *,
                   task_intent: str | None = None, existing: dict | None = None,
                   apply: bool = True, force: bool = False) -> dict:
    return classify_path(draft_dir(config, item_id) / "SKILL.md", task_intent=task_intent,
                         existing=existing, apply=apply, force=force)


def set_category(config: Config, item_id: str, category: str) -> dict:
    if category not in categories():
        raise WorkflowError(f"Categoría desconocida: {category}")
    draft = draft_dir(config, item_id) / "SKILL.md"  # Validate the ID even for approved-only members.
    copies = [(skill, metadata) for candidate_id, skill, metadata in classification_candidates(config, {})
              if candidate_id == item_id]
    if not copies:
        raise WorkflowError(f"No hay una skill clasificable para {item_id}")
    updates = []
    classification: dict = {}
    for skill, metadata in copies:
        old = metadata.get("classification")
        old = old if isinstance(old, dict) else {}
        value = {"category": category, "confidence": 1.0, "use_when": old.get("use_when", ""),
                 "techniques": old.get("techniques", []), "overlaps": old.get("overlaps", []),
                 "revision_sha256": _revision(skill), "classified_at": datetime.now(UTC).isoformat(),
                 "source": "manual"}
        updates.append((skill.parent / "metadata.json", {**metadata, "classification": value}))
        if not classification or skill == draft:
            classification = value
    for path, metadata in updates:
        write_json(path, metadata)
    return classification
