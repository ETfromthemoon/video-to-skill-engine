"""Private, reviewable brand plugins. Mutations require the caller's worker_lock.

Nothing here registers or installs into an agent. Model stages are isolated in
temporary folders; a failed stage leaves the previous proposal intact.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

from . import core
from .classify import set_category, taxonomy
from .core import Config, WorkflowError, skill_markdown
from .fsutil import atomic_write_bytes
from .library import ITEM_ID, SLUG, write_json, write_text


MERGE_THRESHOLD = 0.85


def _hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def canonical_json_sha256(value: object) -> str:
    return _hash(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())


def _json_hash(value: object) -> str:
    return canonical_json_sha256(value)


def _safe(path: Path) -> None:
    for part in (path, *path.parents):
        if part.is_symlink() or (part.exists() and getattr(part.lstat(), "st_file_attributes", 0) & 1024):
            raise WorkflowError(f"Ruta enlazada no admitida: {part}")


def _object(path: Path) -> dict:
    _safe(path)
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkflowError(f"JSON inválido: {path.name}") from exc
    if not isinstance(value, dict):
        raise WorkflowError(f"Objeto inválido: {path.name}")
    return value


def _category(plugin_id: str) -> dict:
    for category in taxonomy()["categories"]:
        if category["id"] == plugin_id and plugin_id != "bandeja":
            return category
    raise WorkflowError(f"Plugin desconocido o no ensamblable: {plugin_id}")


def _root(config: Config, plugin_id: str) -> Path:
    _category(plugin_id)
    root = config.library_dir / "plugins" / plugin_id
    _safe(root)
    return root


def _tree(folder: Path, *, approved: bool = False) -> dict[str, bytes]:
    _safe(folder)
    if not folder.exists():
        return {}
    result = {}
    names = (".claude-plugin", ".codex-plugin", "skills", "CHANGELOG.md", "plugin.lock.json")
    roots = [folder / name for name in names] if approved else list(folder.iterdir())
    for root in roots:
        _safe(root)
        paths = [root, *root.rglob("*")] if root.is_dir() else [root]
        for path in paths:
            _safe(path)
            if path.is_file():
                result[path.relative_to(folder).as_posix()] = path.read_bytes()
    return result


def _tree_hash(folder: Path) -> str:
    return _json_hash({name: _hash(data) for name, data in _tree(folder).items()})


def show(config: Config, plugin_id: str) -> dict | None:
    folder = _root(config, plugin_id) / "proposal"
    proposal = _object(folder / "proposal.json")
    if not proposal:
        return None
    digest = _tree_hash(folder)
    return {**proposal, "sha256": digest, "proposal_sha256": digest}


def _plugin_locks(config: Config) -> Iterator[tuple[str, Path, dict]]:
    for category in taxonomy()["categories"]:
        plugin_id = category["id"]
        if plugin_id == "bandeja":
            continue
        root = _root(config, plugin_id)
        lock = _object(root / "plugin.lock.json")
        yield plugin_id, root, lock


def _member_slugs(lock: dict) -> dict[str, str]:
    return {source["item_id"]: member["slug"] for member in lock.get("members", [])
            for source in member["source_videos"]}


def approved_member_sources(config: Config, item_id: str) -> list[str]:
    if (config.library_dir / "plugins").is_dir():
        for _, _, lock in _plugin_locks(config):
            for member in lock.get("members", []):
                ids = [video["item_id"] for video in member["source_videos"]]
                if item_id in ids:
                    return list(dict.fromkeys(ids))
    return [item_id]


def approved_member_slug(config: Config, item_id: str) -> str | None:
    if not (config.library_dir / "plugins").is_dir():
        return None
    for _, _, lock in _plugin_locks(config):
        for member in lock.get("members", []):
            sources = member["source_videos"]
            if len(sources) == 1 and sources[0]["item_id"] == item_id:
                return str(member["slug"])
    return None


def list_plugins(config: Config) -> list[dict]:
    result = []
    for plugin_id, root, lock in _plugin_locks(config):
        ids = _member_slugs(lock)
        result.append({"id": plugin_id, "version": lock.get("version"), "members": sorted(ids),
                       "pending_proposal": (root / "proposal" / "proposal.json").is_file()})
    return result


def _sources(config: Config, plugin_id: str) -> list[dict]:
    from .classify import classified_index

    sources = []
    for entry in classified_index(config).get(plugin_id, []):
        item_id = entry["item_id"]
        if not ITEM_ID.fullmatch(item_id):
            raise WorkflowError("ID de origen inválido")
        folder = config.library_dir / "drafts" / item_id
        if not (folder / "SKILL.md").is_file():
            folder = config.library_dir / "approved" / entry["slug"]
        _safe(folder)
        metadata = _object(folder / "metadata.json")
        slug = metadata.get("slug", entry["slug"])
        if not SLUG.fullmatch(slug) or slug == plugin_id:
            raise WorkflowError("Nombre de miembro inválido o reservado para el índice")
        skill_path = folder / "SKILL.md"
        _safe(skill_path)
        data = skill_path.read_bytes()
        source_path = folder / "source.md"
        _safe(source_path)
        source_text = source_path.read_text(encoding="utf-8") if source_path.is_file() else ""
        match = re.search(r"^Fuente:\s*(.+)$", source_text, re.MULTILINE)
        source = match.group(1).strip() if match else metadata.get("source", item_id)
        classification = metadata["classification"]
        sources.append({"item_id": item_id, "slug": slug, "skill_md": data.decode("utf-8"),
                        "sha256": _hash(data), "source": source, "classification": classification})
    return sorted(sources, key=lambda item: item["item_id"])


def _diff(before: str, after: str, name: str) -> str:
    return "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                        fromfile=f"vigente/{name}", tofile=f"propuesta/{name}"))


def _description(text: str) -> str:
    match = re.search(r"^description:\s*(.+)$", text, re.MULTILINE)
    return match.group(1).strip().strip('"') if match else ""


def _answer(answer: dict, *, merge: bool = False, ids: set[str] | None = None) -> None:
    fields = {"description", "instructions_md"}
    if merge:
        fields |= {"slug", "sections", "removed"}
    if not isinstance(answer, dict) or set(answer) != fields or any(
        not isinstance(answer.get(key), str) or not answer[key].strip() for key in ("description", "instructions_md")
    ):
        raise WorkflowError("Respuesta de plugin inválida")
    if not merge:
        return
    if not isinstance(answer["slug"], str) or not SLUG.fullmatch(answer["slug"]):
        raise WorkflowError("Slug de fusión inválido")
    sections, removed = answer["sections"], answer["removed"]
    if not isinstance(sections, list) or not sections or not isinstance(removed, list):
        raise WorkflowError("La fusión debe declarar secciones y todo lo retirado")
    covered = set()
    for section in sections:
        if (not isinstance(section, dict) or set(section) != {"title", "source_item_ids"}
                or not isinstance(section["title"], str) or not section["title"].strip()
                or not isinstance(section["source_item_ids"], list) or not section["source_item_ids"]
                or any(not isinstance(item, str) or item not in (ids or set()) for item in section["source_item_ids"])):
            raise WorkflowError("Trazabilidad de fusión inválida")
        covered.update(section["source_item_ids"])
        if not re.search(r"^#{1,6}\s+" + re.escape(section["title"]) + r"\s*$",
                         answer["instructions_md"], re.MULTILINE):
            raise WorkflowError("Una sección atribuida no existe en el cuerpo de la fusión")
    if covered != ids:
        raise WorkflowError("La fusión perdió la trazabilidad de un vídeo")
    if any(not isinstance(item, dict) or set(item) != {"text", "reason"}
           or any(not isinstance(item[k], str) or not item[k].strip() for k in ("text", "reason")) for item in removed):
        raise WorkflowError("Cada retirada debe declarar texto y motivo")


def _model(prompt: str, payload: dict) -> dict:
    with tempfile.TemporaryDirectory(prefix="reel-plugin-model-") as temp:
        return core._model_json(f"{prompt}.md", f"{prompt}_schema.json", "result.json", Path(temp),
                                payload, search=False, cache=False)


def _merge_score(source: dict, group: list[dict]) -> float:
    """Require the seed and reject any explicitly incompatible group member."""
    ids = {member["item_id"] for member in group}
    overlaps = [overlap for overlap in source["classification"].get("overlaps", [])
                if overlap["item_id"] in ids]
    if any(overlap["score"] < MERGE_THRESHOLD for overlap in overlaps):
        return 0.0
    return max((overlap["score"] for overlap in overlaps
                if overlap["item_id"] == group[0]["item_id"]), default=0.0)


def _groups(sources: list[dict], previous: list[dict], rejected: set[str]) -> list[list[dict]]:
    """Retain approved grouping, then fold candidates by explicit classifier overlap."""
    by_id = {source["item_id"]: source for source in sources}
    groups: list[list[dict]] = []
    assigned: set[str] = set()
    for member in previous:
        group = [by_id[s["item_id"]] for s in member["source_videos"]
                 if s["item_id"] in by_id and s["item_id"] not in rejected]
        if group:
            groups.append(group)
            assigned.update(s["item_id"] for s in group)
    # Corrections of existing members may introduce overlap with another member.
    for source in sources:
        old = next((m for m in previous if source["item_id"] in m.get("source_revisions", {})), None)
        if old is None or old["source_revisions"][source["item_id"]] == source["sha256"]:
            continue
        own = next((g for g in groups if source in g), None)
        if own is None or any(s["item_id"] in rejected for s in own):
            continue
        targets = [(score, g) for g in groups if g is not own
                   and (score := _merge_score(source, g)) >= MERGE_THRESHOLD]
        if targets:
            max(targets, key=lambda target: target[0])[1].extend(own)
            groups.remove(own)
    remaining = [s for s in sources if s["item_id"] not in assigned]
    while remaining:
        waiting_ids = {s["item_id"] for s in remaining}
        source = next((s for s in remaining if not any(
            o["score"] >= MERGE_THRESHOLD and o["item_id"] in waiting_ids - {s["item_id"]}
            for o in s["classification"].get("overlaps", []))), remaining[0])
        remaining.remove(source)
        matches = []
        for group in groups:
            score = _merge_score(source, group)
            if score >= MERGE_THRESHOLD and source["item_id"] not in rejected:
                matches.append((score, group))
        if matches:
            max(matches, key=lambda match: match[0])[1].append(source)
        else:
            groups.append([source])
    return groups


def _member(group: list[dict], old: dict | None, root: Path, plugin_id: str) -> tuple[dict, str]:
    revisions = {source["item_id"]: source["sha256"] for source in group}
    videos = [{"item_id": source["item_id"], "source": source["source"]} for source in group]
    first = group[0]
    before = (root / "skills" / old["slug"] / "SKILL.md").read_bytes().decode("utf-8") if old else ""
    unchanged = bool(old and old.get("source_revisions") == revisions)
    if unchanged and old is not None:
        return {**old, "contribution": "unchanged", "diff": "", "merge_item_ids": []}, before
    text = first["skill_md"]
    slug = first["slug"]
    sections: list[dict] = []
    removed: list[dict] = []
    processed = 1
    if old and all(revisions.get(item) == revision for item, revision in old["source_revisions"].items()):
        # Extend the accepted synthesis instead of asking the model to recreate it.
        existing_ids = set(old["source_revisions"])
        group = [s for s in group if s["item_id"] in existing_ids] + [s for s in group if s["item_id"] not in existing_ids]
        videos = [{"item_id": source["item_id"], "source": source["source"]} for source in group]
        processed = len(existing_ids)
        text, slug = before, old["slug"]
        sections, removed = old["sections"], list(old["removed"])
    for number, source in enumerate(group[processed:], processed + 1):
        answer = _model("merge_skills", {"existing": {"slug": slug, "skill_md": text,
                                                      "source_videos": videos[:number - 1]},
                                         "new": source, "source_videos": videos[:number]})
        _answer(answer, merge=True, ids={v["item_id"] for v in videos[:number]})
        # A merger may suggest a name, but retaining the reviewed member name keeps references stable.
        sections = answer["sections"]
        removed.extend(answer["removed"])
        text = skill_markdown(slug, answer)
    if sections:
        text += "\n## Trazabilidad de vídeos\n"
        source_map = {v["item_id"]: v["source"] for v in videos}
        for section in sections:
            text += f"\n### {section['title']}\n" + "".join(
                f"- {item}: {source_map[item]}\n" for item in section["source_item_ids"])
    if slug == plugin_id:
        raise WorkflowError("El miembro no puede reemplazar la skill índice")
    contribution = "merged" if len(group) > 1 else "corrected" if old else "new"
    member = {"item_id": first["item_id"], "slug": slug, "sha256": _hash(text.encode()),
              "source_videos": videos, "source_revisions": revisions, "contribution": contribution,
              "confidence": min(s["classification"].get("confidence", 0) for s in group),
              "sections": sections, "removed": removed,
              "merge_item_ids": [s["item_id"] for s in group[processed:]] if contribution == "merged" else [],
              "diff": _diff(before, text, slug), "use_when": [s["classification"].get("use_when", "") for s in group]}
    return member, text


def _version(previous: str | None, members: list[dict], removed: bool, major: bool) -> str:
    if previous is None:
        return "1.0.0"
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", previous)
    if not match:
        raise WorkflowError("Versión semántica inválida")
    x, y, z = map(int, match.groups())
    if major:
        return f"{x + 1}.0.0"
    if removed or any(member["contribution"] in {"new", "merged"} for member in members):
        return f"{x}.{y + 1}.0"
    return f"{x}.{y}.{z + 1}"


def _remove(folder: Path, root: Path) -> None:
    _safe(folder)
    if not folder.resolve().is_relative_to(root.resolve()) or folder == root:
        raise WorkflowError("Carpeta fuera del plugin")
    _tree(folder)  # reject nested links before recursive deletion
    if folder.exists():
        shutil.rmtree(folder)


def propose(config: Config, plugin_id: str, *, major: bool = False,
            _rejected: set[str] | None = None) -> dict | None:
    root = _root(config, plugin_id)
    previous = _object(root / "plugin.lock.json")
    pending = show(config, plugin_id)
    sources = _sources(config, plugin_id)
    rejected = _rejected if _rejected is not None else set((pending or {}).get("rejected_merges", []))
    major = major or bool((pending or {}).get("major"))
    fingerprint = _json_hash(sources)
    if (pending and pending.get("inputs_sha256") == fingerprint
            and pending.get("rejected_merges") == sorted(rejected) and pending.get("major") == major):
        return pending
    if previous:
        _validate_tree(root, previous)
    if not sources and not previous:
        _remove(root / "proposal", root)
        return None
    root.mkdir(parents=True, exist_ok=True)
    previous_members = previous.get("members", [])
    members, texts = [], {}
    for group in _groups(sources, previous_members, rejected):
        old = next((m for m in previous_members if group[0]["item_id"] in m.get("source_revisions", {})), None)
        member, text = _member(group, old, root, plugin_id)
        if member["slug"] in texts:
            raise WorkflowError(f"Dos miembros tienen el mismo nombre: {member['slug']}")
        members.append(member)
        texts[member["slug"]] = text
    removed_members = sorted({m["slug"] for m in previous_members} - set(texts))
    if previous and not major and not removed_members and all(m["contribution"] == "unchanged" for m in members):
        _remove(root / "proposal", root)
        return None
    version = _version(previous.get("version"), members, bool(removed_members), major)
    answer = _model("plugin_index", {"plugin": _category(plugin_id), "members": [
        {"slug": m["slug"], "description": _description(texts[m["slug"]]), "use_when": m["use_when"]} for m in members]})
    _answer(answer)
    index = skill_markdown(plugin_id, answer)
    before_path = root / "skills" / plugin_id / "SKILL.md"
    before_index = before_path.read_bytes().decode("utf-8") if before_path.exists() else ""
    lock = {"plugin": plugin_id, "version": version, "members": members, "index_sha256": _hash(index.encode())}
    proposal = {"plugin": plugin_id, "version": version, "base_version": previous.get("version"),
                "base_lock_sha256": _json_hash(previous), "inputs_sha256": fingerprint,
                "source_videos": [{"item_id": s["item_id"], "source": s["source"]} for s in sources],
                "members": members, "removed_members": removed_members,
                "index_diff": _diff(before_index, index, plugin_id), "major": major,
                "rejected_merges": sorted(rejected)}
    changelog_path = root / "CHANGELOG.md"
    changelog = changelog_path.read_text(encoding="utf-8") if changelog_path.exists() else "# Cambios\n"
    entry = f"\n## {version}\n\n" + "".join(f"- {m['slug']}: {m['contribution']}\n" for m in members)
    entry += "".join(f"- {name}: retirado de esta categoría\n" for name in removed_members)
    with tempfile.TemporaryDirectory(prefix=".build-", dir=root) as temporary:
        stage = Path(temporary) / "proposal"
        for slug, text in {**texts, plugin_id: index}.items():
            write_text(stage / "skills" / slug / "SKILL.md", text)
        manifest = {"name": plugin_id, "version": version, "description": answer["description"]}
        write_json(stage / ".claude-plugin" / "plugin.json", {**manifest, "author": {"name": "CrececonIA"}})
        write_json(stage / ".codex-plugin" / "plugin.json", {**manifest, "skills": "./skills/"})
        write_json(stage / "plugin.lock.json", lock)
        write_json(stage / "proposal.json", proposal)
        write_text(stage / "CHANGELOG.md", changelog + entry)
        backup = root / ".proposal-previous"
        _remove(backup, root)
        if (root / "proposal").exists():
            os.replace(root / "proposal", backup)
        try:
            os.replace(stage, root / "proposal")
        except OSError:
            if backup.exists():
                os.replace(backup, root / "proposal")
            raise
        _remove(backup, root)
    return show(config, plugin_id)


def _validate_tree(folder: Path, lock: dict) -> None:
    plugin_id, version = lock["plugin"], lock["version"]
    for prefix in (".claude-plugin", ".codex-plugin"):
        manifest = _object(folder / prefix / "plugin.json")
        if manifest.get("name") != plugin_id or manifest.get("version") != version:
            raise WorkflowError("Las versiones de los manifiestos no coinciden")
    for member in [*lock["members"], {"slug": plugin_id, "sha256": lock["index_sha256"]}]:
        slug = member["slug"]
        if not SLUG.fullmatch(slug):
            raise WorkflowError("Miembro inválido")
        path = folder / "skills" / slug / "SKILL.md"
        _safe(path)
        if not path.is_file() or _hash(path.read_bytes()) != member["sha256"]:
            raise WorkflowError("El contenido del plugin cambió respecto al lock")


def _archive(root: Path, previous: dict) -> None:
    history = root / "history" / f"v{previous['version']}"
    _safe(history)
    marker = history / "plugin.lock.json"
    if marker.exists():
        if _object(marker) == previous:
            return
        raise WorkflowError("El historial ya existe; no se reemplazó")
    _validate_tree(root, previous)
    for name, data in _tree(root, approved=True).items():
        if name != "plugin.lock.json":
            atomic_write_bytes(history / name, data)
    write_json(marker, previous)  # completion marker, written last like archive_version


def _marketplace(config: Config) -> None:
    path = config.library_dir / "plugins" / ".claude-plugin" / "marketplace.json"
    _safe(path)
    write_json(path, {"name": "crececonia", "owner": {"name": "CrececonIA"}, "plugins": [
        {"name": p["id"], "version": p["version"], "source": f"./{p['id']}"}
        for p in list_plugins(config) if p["version"]]})


def approve(config: Config, plugin_id: str, expected_proposal_sha256: str) -> dict:
    root = _root(config, plugin_id)
    pending = show(config, plugin_id)
    receipt = _object(root / "approval.json")
    previous = _object(root / "plugin.lock.json")
    if (receipt.get("proposal_sha256") == expected_proposal_sha256
            and receipt.get("lock_sha256") == _json_hash(previous)):
        _validate_tree(root, previous)
        _marketplace(config)
        # Cleanup can fail halfway on Windows. A completed receipt identifies the
        # already approved document, without mistaking a newer pending proposal for it.
        document = _object(root / "proposal" / "proposal.json")
        if not document or _json_hash(document) == receipt.get("document_sha256"):
            _remove(root / "proposal", root)
        return previous
    if pending is None:
        raise WorkflowError("No hay propuesta pendiente con ese hash")
    if pending["sha256"] != expected_proposal_sha256:
        raise WorkflowError("La propuesta cambió; revisa su SHA-256 antes de aprobar")
    if pending["inputs_sha256"] != _json_hash(_sources(config, plugin_id)):
        raise WorkflowError("Los orígenes cambiaron; recalcula la propuesta antes de aprobar")
    folder = root / "proposal"
    lock = _object(folder / "plugin.lock.json")
    _validate_tree(folder, lock)
    if previous != lock:
        if _json_hash(previous) != pending["base_lock_sha256"]:
            raise WorkflowError("La versión vigente cambió; recalcula la propuesta")
        if previous:
            _archive(root, previous)
        # Keep the proposal until all writes finish, so interrupted approval is retryable.
        for name, data in _tree(folder, approved=True).items():
            if name != "plugin.lock.json":
                target = root / name
                _safe(target)
                atomic_write_bytes(target, data)
        keep = {m["slug"] for m in lock["members"]} | {plugin_id}
        for child in (root / "skills").iterdir():
            if child.name not in keep:
                _remove(child, root)
        write_json(root / "plugin.lock.json", lock)
    _marketplace(config)
    write_json(root / "approval.json", {"proposal_sha256": expected_proposal_sha256, "version": lock["version"],
                                        "lock_sha256": _json_hash(lock),
                                        "document_sha256": _json_hash(_object(folder / "proposal.json"))})
    _remove(folder, root)
    return lock


def reject_merge(config: Config, plugin_id: str, item_id: str) -> dict | None:
    pending = show(config, plugin_id)
    if not pending or not any(item_id in m["merge_item_ids"] for m in pending["members"]):
        raise WorkflowError("El vídeo no tiene una fusión pendiente")
    return propose(config, plugin_id, _rejected=set(pending["rejected_merges"]) | {item_id})


def move(config: Config, item_id: str, category: str) -> dict[str, dict | None]:
    from .classify import classified_index

    affected = {key for key, values in classified_index(config).items()
                if any(value["item_id"] == item_id for value in values)}
    set_category(config, item_id, category)
    affected.add(category)
    return {key: propose(config, key) for key in sorted(affected - {"bandeja"})}


def install_plugin(config: Config, plugin_id: str, *, codex_home: Path,
                   codex_marketplace_name: str = "sergio-local", codex_config: Path,
                   claude_marketplace_root: Path, overwrite_local: bool = False) -> list[Path]:
    """Explicit, injected destinations only; see plugin_installs for ownership checks."""
    from .plugin_installs import install_plugin as install

    return install(config, plugin_id, codex_home=codex_home, codex_marketplace_name=codex_marketplace_name, codex_config=codex_config,
                   claude_marketplace_root=claude_marketplace_root, overwrite_local=overwrite_local)
