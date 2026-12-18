"""Read-only integration contract for local consumers of the private vault."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from .core import DEFAULT_LIBRARY, Config, WorkflowError
from .demo import demo_evidence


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


def _entry(source_id: str, record: dict, state_dir: Path, library: Path, *, v3: bool = False) -> dict:
    warnings: list[str] = []

    def read_skill(path: Path | None, folder: str):
        if not path or not path.is_absolute():
            return None, None, None
        try:
            if v3 and not path.resolve().is_relative_to(library.resolve()):
                warnings.append(f"outside_library:{folder}")
                return None, None, None
            skill = _file(path, library / folder)
            return skill, *_revision(skill)
        except (OSError, ValueError):
            if not v3:
                raise
            warnings.append(f"unreadable:{folder}/SKILL.md")
            return None, None, None

    valid_id = bool(re.fullmatch(r"[A-Za-z0-9_-]+", source_id))
    job = state_dir / "jobs" / source_id if valid_id else None
    if job and not job.resolve().is_relative_to((state_dir / "jobs").resolve()):
        job = None
        warnings.append("job_outside_root")
    result = _artifact(job / "result.json", warnings) if job else {}
    demo = _artifact(job / "auto-demo.json", warnings) if job else {}
    activation = _artifact(job / "activation.json", warnings) if job else {}
    draft = Path(record.get("draft_path") or library / "drafts" / source_id / "SKILL.md") if valid_id else None
    skill, revision, normalized_revision = read_skill(draft if draft and draft.name == "SKILL.md" else None, "drafts")
    if draft and not skill:
        warnings.append("draft_missing_or_outside_library")
    approved_path = activation.get("approved")
    approved, approved_revision, approved_normalized = read_skill(
        Path(approved_path) if isinstance(approved_path, str) else None, "approved")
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
    matches = bool(normalized_revision and demo.get("revision") == normalized_revision)
    extra = {}
    if v3:
        if matches and job:
            extra = demo_evidence(job, demo)
        else:
            extra = dict(status="stale", demo_summary=None, gaps=[], checks=[], excluded=[],
                         motion_evidence=False, proof_kind=None)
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
            "demo_matches_revision": matches,
            **extra,
        },
        "warnings": warnings,
    }


def _history(library: Path, entry: dict, jobs: Path) -> list[dict]:
    from .plugins import _safe

    item = entry["source_id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", item):
        return []
    folder = library / "history" / item
    try:
        _safe(folder)
        versions = list(folder.iterdir())
    except FileNotFoundError:
        return []
    except (WorkflowError, OSError):
        entry["warnings"].append("unreadable:history")
        return []
    revisions = []
    for version in versions:
        if not re.fullmatch(r"v[0-9]+", version.name):
            continue
        path = version / "SKILL.md"
        try:
            _safe(path)
            sha, normalized = _revision(str(path))
            activation = _artifact(version / "activation.json", entry["warnings"])
            revision: dict = dict(version=int(version.name[1:]), sha256=sha, demo_verdict=None,
                                  status=None, accepted_gaps=activation.get("accepted_gaps"))
            job = jobs / item
            if normalized and (job / "demos").resolve().is_relative_to(jobs.resolve() / item):
                demo = _artifact(job / "demos" / f"{normalized[:16]}.json", entry["warnings"])
                judgment = demo.get("judgment")
                if demo.get("revision") == normalized and isinstance(judgment, dict):
                    revision.update(demo_verdict=judgment.get("verdict"), status=demo_evidence(job, demo)["status"])
            revisions.append(revision)
        except (WorkflowError, OSError, ValueError):
            entry["warnings"].append(f"unreadable:history/{version.name}/SKILL.md")
    return sorted(revisions, key=lambda revision: revision["version"])


def _plugin(library: Path, category: dict) -> dict:
    from .plugins import _safe, canonical_json_sha256

    plugin_id = category["id"]
    if not re.fullmatch(r"[a-z0-9_-]+", plugin_id):
        raise ValueError("Invalid plugin ID")
    folder = library / "plugins" / plugin_id
    warnings = []

    def read(name):
        path = folder / name
        try:
            _safe(path)
            return _object(path)
        except FileNotFoundError:
            return None
        except (WorkflowError, OSError, ValueError):
            warnings.append(f"unreadable:{name}")
            return None

    lock = read("plugin.lock.json")
    receipt = read("approval.json")
    approval = None
    if receipt is not None:
        approval = {key: receipt.get(key) for key in ("version", "lock_sha256", "document_sha256")}
        approval["lock_verified"] = lock is not None and canonical_json_sha256(lock) == approval["lock_sha256"]
    approved = []
    ids = set()
    members = (lock or {}).get("members", [])
    if not isinstance(members, list):
        warnings.append("invalid:members")
        members = []
    for member in members:
        try:
            videos = {video["item_id"] for video in member.get("source_videos", [])}
            sources = set(member.get("source_revisions", {}).keys()) | videos
            if not all(isinstance(source, str) for source in sources):
                raise ValueError
            approved.append({"slug": member["slug"], "item_id": member["item_id"], "sha256": member["sha256"],
                             "source_item_ids": sorted(sources), "merge_item_ids": member.get("merge_item_ids", [])})
            ids.update(videos or sources)
        except (KeyError, AttributeError, TypeError, ValueError):
            warnings.append("invalid:member")
    proposal = folder / "proposal" / "proposal.json"
    try:
        _safe(proposal)
        pending = proposal.is_file()
    except (WorkflowError, OSError):
        warnings.append("unreadable:proposal.json")
        pending = False
    result = {"id": plugin_id, "version": (lock or {}).get("version"), "members": sorted(ids),
              "pending_proposal": pending, "label": category["label"], "approval": approval, "approved_members": approved}
    if warnings:
        result["warnings"] = warnings
    return result


def export_catalog(root: Path, config_path: Path, *, schema_version: int = 1) -> dict:
    """Return private metadata; never migrate state, invoke models or write artifacts."""
    try:
        config = _object(config_path) if config_path.exists() else {}
        library = Path(config.get("library_dir", DEFAULT_LIBRARY)).expanduser()
        if not library.is_absolute():
            raise ValueError("library_dir must be absolute")
        state_dir = root / ".local-state"
        state = _state(state_dir)
        if schema_version not in (1, 2, 3):
            raise ValueError("Unsupported schema version")
        entries = [_entry(key, record, state_dir, library, v3=schema_version == 3) for key, record in sorted(state.items())]
        if schema_version >= 2:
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
                if schema_version == 3:
                    entry["revisions"] = _history(library, entry, state_dir / "jobs")
        result: dict[str, Any] = {"schema_version": schema_version, "entries": entries}
        if schema_version == 2:
            from .plugins import list_plugins
            result["plugins"] = list_plugins(Config(root, "base", 60, library_dir=library))
        elif schema_version == 3:
            from .classify import taxonomy
            result.update(taxonomy=[], plugins=[])
            try:
                for category in taxonomy()["categories"]:
                    result["taxonomy"].append({key: category[key] for key in ("id", "label", "description")})
                    if category["id"] != "bandeja":
                        result["plugins"].append(_plugin(library, category))
            except (OSError, KeyError, TypeError, ValueError):
                result["warnings"] = ["unreadable:taxonomy.json"]
        return result
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        raise WorkflowError(f"No se pudo exportar el catálogo privado: {exc}") from exc
