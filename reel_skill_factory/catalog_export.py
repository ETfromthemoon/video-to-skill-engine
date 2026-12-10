"""Read-only integration contract for local consumers of the private vault."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .core import DEFAULT_LIBRARY, Config, WorkflowError


def _object(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _state(state_dir: Path) -> dict:
    db = state_dir / "results.sqlite3"
    legacy = state_dir / "results.json.migrating"
    if not legacy.exists():
        legacy = state_dir / "results.json"
    if db.exists():
        # Do not use load_state: it initializes schema/WAL and migrates legacy files.
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            rows = connection.execute("SELECT item_id, record FROM jobs ORDER BY item_id").fetchall()
            has_markers = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='migrations'").fetchone()
            migrated = has_markers and connection.execute("SELECT 1 FROM migrations WHERE name='legacy-json-v1'").fetchone()
        state = {key: json.loads(value) for key, value in rows}
        if legacy.exists() and not migrated:
            state = {**_object(legacy), **state}
    else:
        state = _object(legacy) if legacy.exists() else {}
    if not isinstance(state, dict) or any(not isinstance(value, dict) for value in state.values()):
        raise ValueError("Invalid job state")
    return state


def _artifact(path: Path, warnings: list[str]) -> dict:
    if not path.exists():
        return {}
    if not path.resolve().is_relative_to(path.parent.resolve()):
        warnings.append(f"outside_job:{path.name}")
        return {}
    try:
        return _object(path)
    except (OSError, ValueError):
        warnings.append(f"unreadable:{path.name}")
        return {}


def _file(path: Path, root: Path) -> str | None:
    resolved = path.resolve()
    return str(resolved) if resolved.is_relative_to(root.resolve()) and resolved.is_file() else None


def _revision(path: str | None) -> tuple[str | None, str | None]:
    if not path:
        return None, None
    content = Path(path).read_bytes()
    # External consumers hash exact bytes. Existing demo/activation revisions
    # hash UTF-8 text with universal newline normalization.
    normalized = content.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(content).hexdigest(), hashlib.sha256(normalized.encode()).hexdigest()


def _entry(source_id: str, record: dict, state_dir: Path, library: Path) -> dict:
    warnings: list[str] = []
    valid_id = bool(re.fullmatch(r"[A-Za-z0-9_-]+", source_id))
    job = state_dir / "jobs" / source_id if valid_id else None
    if job and not job.resolve().is_relative_to((state_dir / "jobs").resolve()):
        job = None
        warnings.append("job_outside_root")
    result = _artifact(job / "result.json", warnings) if job else {}
    demo = _artifact(job / "auto-demo.json", warnings) if job else {}
    activation = _artifact(job / "activation.json", warnings) if job else {}
    draft = Path(record.get("draft_path") or library / "drafts" / source_id / "SKILL.md") if valid_id else None
    skill = _file(draft, library / "drafts") if draft and draft.is_absolute() and draft.name == "SKILL.md" else None
    revision, normalized_revision = _revision(skill)
    if draft and not skill:
        warnings.append("draft_missing_or_outside_library")
    approved_path = activation.get("approved")
    approved = _file(Path(approved_path), library / "approved") if isinstance(approved_path, str) and Path(approved_path).is_absolute() else None
    approved_revision, approved_normalized = _revision(approved)
    approval_verified = bool(approved_normalized and activation.get("sha256") == approved_normalized)
    fidelity = result.get("fidelity_review")
    fidelity = fidelity if isinstance(fidelity, dict) else {}
    judgment = demo.get("judgment")
    judgment = judgment if isinstance(judgment, dict) else {}
    evidence = result.get("evidence")
    evidence = [item for item in evidence if isinstance(item, dict)] if isinstance(evidence, list) else []
    paths = {
        "skill": skill,
        "source": _file(Path(skill).parent / "source.md", library / "drafts") if skill else None,
        "demo": _file(job / "auto-demo.json", job) if job else None,
        "result": _file(job / "result.json", job) if job else None,
        "approved_skill": approved,
    }
    return {
        "source_id": source_id,
        "title": str(result.get("title") or record.get("filename") or source_id),
        "status": str(record.get("status") or "unknown"),
        "revision_sha256": revision,
        "paths": paths,
        "approval": {
            "status": "verified" if approval_verified else "unverified" if activation else "not_approved",
            "revision_sha256": approved_revision,
            "matches_draft": bool(approval_verified and normalized_revision and activation.get("revision") == normalized_revision),
            "accepted_gaps": activation.get("accepted_gaps") is True,
        },
        "evidence": {
            "fidelity_verdict": fidelity.get("verdict"),
            "observation_count": len(evidence),
            "modalities": sorted({str(item["modality"]) for item in evidence if item.get("modality")}),
            "demo_status": demo.get("status"),
            "demo_verdict": judgment.get("verdict"),
            "proof_kind": demo.get("proof_kind"),
            "demo_matches_revision": bool(normalized_revision and demo.get("revision") == normalized_revision),
        },
        "warnings": warnings,
    }


def export_catalog(root: Path, config_path: Path, *, schema_version: int = 1) -> dict:
    """Return private metadata; never migrate state, invoke models or write artifacts."""
    try:
        config = _object(config_path) if config_path.exists() else {}
        library = Path(config.get("library_dir", DEFAULT_LIBRARY)).expanduser()
        if not library.is_absolute():
            raise ValueError("library_dir must be absolute")
        state_dir = root / ".local-state"
        state = _state(state_dir)
        if schema_version not in (1, 2):
            raise ValueError("Unsupported schema version")
        entries = [_entry(key, record, state_dir, library) for key, record in sorted(state.items())]
        if schema_version == 2:
            for entry in entries:
                classification = None
                for skill in (entry["paths"]["skill"], entry["paths"]["approved_skill"]):
                    if not skill or classification is not None:
                        continue
                    metadata_path = Path(skill).parent / "metadata.json"
                    if metadata_path.is_file():
                        metadata = _artifact(metadata_path, entry["warnings"])
                        value = metadata.get("classification")
                        classification = value if isinstance(value, dict) else None
                entry["classification"] = classification
        result = {"schema_version": schema_version, "entries": entries}
        if schema_version == 2:
            from .plugins import list_plugins
            result["plugins"] = list_plugins(Config(root, "base", 60, library_dir=library))
        return result
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        raise WorkflowError(f"No se pudo exportar el catálogo privado: {exc}") from exc
