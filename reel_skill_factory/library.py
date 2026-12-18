"""Private skill drafts and approved catalog outside the shared repository."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .brand import clean
from .core import Config, WorkflowError, skill_markdown, source_markdown
from .fsutil import atomic_write_json, atomic_write_text
from .installs import read_activation


ITEM_ID = re.compile(r"^[A-Za-z0-9_-]+$")
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def draft_dir(config: Config, item_id: str) -> Path:
    if not ITEM_ID.fullmatch(item_id):
        raise WorkflowError("ID de video inválido")
    return config.library_dir / "drafts" / item_id


def approved_dir(config: Config) -> Path:
    return config.library_dir / "approved"


def write_json(path: Path, payload: dict) -> None:
    atomic_write_json(path, payload)


def write_text(path: Path, content: str) -> None:
    atomic_write_text(path, content)


def record_slug(config: Config, item_id: str, previous_metadata: object) -> str | None:
    # Both modules import library during initialization.
    from .plugins import approved_member_slug
    from .worker import JOBS_DIR

    return (approved_member_slug(config, item_id)
            or read_activation(JOBS_DIR / item_id).get("name")
            or (previous_metadata.get("slug") if isinstance(previous_metadata, dict) else None))


def save_draft(config: Config, item_id: str, source: str, result: dict, *, update: bool = False) -> Path:
    location = draft_dir(config, item_id)
    metadata_path = location / "metadata.json"
    previous = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.is_file() else {}
    slug = result["slug"]
    if update:
        slug = record_slug(config, item_id, previous) or slug
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise WorkflowError("Nombre de skill inválido")
    # The worker persists this same result in result.json after saving the draft.
    result["slug"] = slug
    skill = clean(skill_markdown(slug, result), config.editorial[0])
    source_text = source_markdown(source, result)
    skill_path = location / "SKILL.md"
    if skill_path.exists() and skill_path.read_text(encoding="utf-8") != skill and not update:
        raise WorkflowError("Ya existe un borrador distinto para este video; usa retry --refresh-draft")
    write_text(skill_path, skill)
    write_text(location / "source.md", source_text)
    revision = hashlib.sha256(skill.encode()).hexdigest()
    metadata = {"item_id": item_id, "slug": slug, "title": result["title"], "sha256": revision}
    classification = previous.get("classification") if isinstance(previous, dict) else None
    if isinstance(classification, dict) and (classification.get("source") == "manual"
                                              or classification.get("revision_sha256") == revision):
        metadata["classification"] = classification
    write_json(metadata_path, metadata)
    return skill_path
