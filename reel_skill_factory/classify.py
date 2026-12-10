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
from .library import draft_dir, write_json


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
    skill = draft_dir(config, item_id) / "SKILL.md"
    metadata_path = skill.parent / "metadata.json"
    metadata = _metadata(metadata_path)
    old = metadata.get("classification")
    old = old if isinstance(old, dict) else {}
    classification = {"category": category, "confidence": 1.0, "use_when": old.get("use_when", ""),
                      "techniques": old.get("techniques", []), "overlaps": old.get("overlaps", []),
                      "revision_sha256": _revision(skill), "classified_at": datetime.now(UTC).isoformat(),
                      "source": "manual"}
    write_json(metadata_path, {**metadata, "classification": classification})
    return classification
