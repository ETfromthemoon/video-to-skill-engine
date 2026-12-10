"""Explicit local plugin copies; never discovers or registers system marketplaces.

Callers hold ``worker_lock``. Each destination is supplied by the caller. Local
Codex HOME contains .agents/plugins/marketplace.json and .codex/plugins;
Claude roots contain .claude-plugin/marketplace.json and plugin folders;
the supplied Codex TOML only receives the plugin's enabled setting. This module
does not invoke either agent, a marketplace command, or any network service.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
import tomllib
import uuid
from pathlib import Path

from .classify import categories
from .core import Config, WorkflowError
from .fsutil import atomic_write_bytes, atomic_write_json
from .library import SLUG


def _safe(path: Path) -> None:
    """Refuse symbolic links, Windows junctions and non-directory parents."""
    for candidate in (path, *path.parents):
        if candidate.is_symlink() or (candidate.exists() and
                getattr(candidate.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise WorkflowError(f"Ruta enlazada no admitida: {candidate}")
        if candidate != path and candidate.exists() and not candidate.is_dir():
            raise WorkflowError(f"La ruta padre no es una carpeta: {candidate}")


def _json(path: Path) -> dict:
    _safe(path)
    try:
        value = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError) as exc:
        raise WorkflowError(f"No se pudo leer el manifiesto local: {path}") from exc
    if not isinstance(value, dict):
        raise WorkflowError(f"Manifiesto local inválido: {path}")
    return value


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _approved(config: Config, plugin_id: str) -> dict[str, bytes]:
    if plugin_id not in categories() - {"bandeja"}:
        raise WorkflowError("Categoría no instalable")
    root = config.library_dir / "plugins" / plugin_id
    lock = _json(root / "plugin.lock.json")
    if (lock.get("plugin") != plugin_id or not isinstance(lock.get("version"), str)
            or not re.fullmatch(r"\d+\.\d+\.\d+", lock["version"])):
        raise WorkflowError("Falta un plugin aprobado con versión válida")
    names = [".claude-plugin/plugin.json", ".codex-plugin/plugin.json", "plugin.lock.json", "CHANGELOG.md"]
    for agent in ("claude", "codex"):
        manifest = _json(root / f".{agent}-plugin" / "plugin.json")
        if manifest.get("name") != plugin_id or manifest.get("version") != lock["version"]:
            raise WorkflowError("Los manifiestos del plugin no coinciden con la versión aprobada")
    expected = {f"skills/{plugin_id}/SKILL.md": lock.get("index_sha256")}
    if not isinstance(lock.get("members"), list):
        raise WorkflowError("Miembros del plugin inválidos")
    for member in lock["members"]:
        slug = member.get("slug") if isinstance(member, dict) else None
        if not isinstance(slug, str) or not SLUG.fullmatch(slug) or f"skills/{slug}/SKILL.md" in expected:
            raise WorkflowError("Nombre de miembro inválido o duplicado")
        expected[f"skills/{slug}/SKILL.md"] = member.get("sha256")
    files = {}
    for name in [*names, *expected]:
        path = root / name
        _safe(path)
        if not path.is_file():
            raise WorkflowError(f"Falta un archivo aprobado: {name}")
        content = path.read_bytes()
        if name in expected and _sha(content) != expected[name]:
            raise WorkflowError(f"El archivo aprobado cambió de hash: {name}")
        files[name] = content
    return files


def _marketplace(path: Path, plugin_id: str, version: str, codex_name: str | None = None) -> tuple[dict, dict | None, dict]:
    manifest = _json(path)
    if not path.exists():
        manifest = {"name": codex_name, "plugins": []} if codex_name else {"name": "crececonia", "owner": {"name": "CrececonIA"}, "plugins": []}
    entries = manifest.get("plugins")
    if (manifest.get("name") != (codex_name or "crececonia") or not isinstance(entries, list)
            or any(not isinstance(entry, dict) or not isinstance(entry.get("name"), str) for entry in entries)
            or len({entry["name"] for entry in entries}) != len(entries)):
        raise WorkflowError("El marketplace local es ajeno o tiene entradas inválidas")
    previous = next((entry for entry in entries if entry["name"] == plugin_id), None)
    entry: dict = {"name": plugin_id, "version": version, "source": f"./{plugin_id}"}
    if codex_name:
        entry = {"name": plugin_id, "source": {"source": "local", "path": f"./.codex/plugins/{plugin_id}"},
                 "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Productivity"}
        if previous and previous.get("source") == entry["source"]:
            # Category and policy are user presentation choices; keep them when the source matches.
            entry.update({key: previous[key] for key in ("policy", "category") if key in previous})
    return {**manifest, "plugins": [x for x in entries if x["name"] != plugin_id] + [entry]}, previous, entry


def _codex_settings(path: Path, plugin_id: str, marketplace_name: str) -> tuple[bytes, dict | None]:
    _safe(path)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    key = f"{plugin_id}@{marketplace_name}"
    try:
        data = tomllib.loads(text)
        plugins = data.get("plugins", {})
        current = plugins.get(key) if isinstance(plugins, dict) else None
        if not isinstance(plugins, dict) or (current is not None and not isinstance(current, dict)):
            raise WorkflowError("Configuración de plugins de Codex inválida")
        old = {"enabled": current["enabled"]} if current is not None and "enabled" in current else None
        if old is not None and not isinstance(old["enabled"], bool):
            raise WorkflowError("El valor enabled del plugin debe ser booleano")
        headers = list(re.finditer(r"(?m)^[ \t]*\[(?!\[)[^\n]+\][ \t]*(?:#[^\n]*)?$", text))
        for number, header in enumerate(headers):
            # Parse the header, rather than guessing how its TOML key is quoted.
            table = tomllib.loads(header.group() + "\n__rsf_marker__ = true\n")
            if table.get("plugins", {}).get(key, {}).get("__rsf_marker__") is not True:
                continue
            end = headers[number + 1].start() if number + 1 < len(headers) else len(text)
            body = text[header.end():end]
            if old is None:
                body = "\nenabled = true" + body
            else:
                body, count = re.subn(r"(?m)^([ \t]*enabled[ \t]*=[ \t]*)(true|false)\b", r"\g<1>true", body)
                if count != 1:
                    raise WorkflowError("La configuración del plugin no usa una tabla TOML editable")
            result = text[:header.end()] + body + text[end:]
            break
        else:
            if current is not None:
                raise WorkflowError("La configuración del plugin no usa una tabla TOML editable")
            result = text.rstrip("\n") + f'\n\n[plugins."{key}"]\nenabled = true\n'
        tomllib.loads(result)
    except (ValueError, AttributeError, TypeError) as exc:
        raise WorkflowError("No se pudo leer o actualizar el TOML local de Codex") from exc
    return result.encode("utf-8"), old


def _registry_record(registry: dict, plugin_id: str) -> dict:
    plugins = registry.setdefault("plugins", {})
    if not isinstance(plugins, dict):
        raise WorkflowError("Registro de plugins instalados inválido")
    record = plugins.get(plugin_id, {})
    if not isinstance(record, dict):
        raise WorkflowError("Registro de plugins instalados inválido")
    for key in ("files", "registrations", "configs", "pending_files", "pending_registrations", "pending_configs"):
        if not isinstance(record.get(key, {}), dict):
            raise WorkflowError("Registro de plugins instalados inválido")
    return record


def _edited(current: object, record: dict, field: str, key: str) -> bool:
    if current is None:
        return False
    return all(current != record.get(name, {}).get(key) for name in (field, f"pending_{field}"))


def install_plugin(config: Config, plugin_id: str, *, codex_home: Path,
                   codex_marketplace_name: str = "sergio-local", codex_config: Path,
                   claude_marketplace_root: Path, overwrite_local: bool = False) -> list[Path]:
    """Copy one approved plugin to two supplied local roots, guarding manual edits.

    Registry hashes cover every owned file. Shared manifests are compared per
    plugin entry, so other registrations and unrelated TOML settings survive.
    A pending registry allows retrying interrupted writes without treating this
    operation's own files as user changes. Explicit overwrites preserve bytes
    beneath the private plugin's history/local-edits/ before changing anything.
    """
    if not SLUG.fullmatch(codex_marketplace_name):
        raise WorkflowError("Nombre de marketplace Codex inválido")
    files = _approved(config, plugin_id)
    roots = [Path(codex_home).absolute(), Path(claude_marketplace_root).absolute()]
    settings = Path(codex_config).absolute()
    for path in [*roots, settings]:
        _safe(path)
    roots = [path.resolve() for path in roots]
    settings = settings.resolve()
    library = config.library_dir.resolve()
    destinations = [roots[0] / ".codex/plugins" / plugin_id, roots[1] / plugin_id]
    marketplace_paths = [roots[0] / ".agents/plugins/marketplace.json",
                         roots[1] / ".claude-plugin/marketplace.json"]
    managed_paths = [*destinations, *marketplace_paths]
    for path in [*managed_paths, settings]:
        _safe(path)
        if path.is_relative_to(library) or library.is_relative_to(path):
            raise WorkflowError("Los destinos deben estar fuera de la biblioteca privada")
    if (any(left.is_relative_to(right) or right.is_relative_to(left)
            for number, left in enumerate(managed_paths) for right in managed_paths[number + 1:])
            or any(settings.is_relative_to(path) or path.is_relative_to(settings) for path in managed_paths)):
        raise WorkflowError("Los destinos de instalación no pueden solaparse")
    registry_path = config.library_dir / "installed-plugins.json"
    registry = _json(registry_path)
    record = _registry_record(registry, plugin_id)
    planned = {destination / name: value for destination in destinations for name, value in files.items()}
    existing: set[Path] = set()
    for destination in destinations:
        _safe(destination)
        if destination.exists() and not destination.is_dir():
            raise WorkflowError(f"El destino del plugin no es una carpeta: {destination}")
        if destination.exists():
            for existing_path in destination.rglob("*"):
                _safe(existing_path)
                if existing_path.is_file():
                    existing.add(existing_path)
    edited = []
    for path in existing | set(planned):
        _safe(path)
        if path.exists() and not path.is_file():
            raise WorkflowError(f"Un archivo del plugin está ocupado por una carpeta: {path}")
        if (path.is_file() and path.read_bytes() != planned.get(path)
                and _edited(_sha(path.read_bytes()), record, "files", str(path))):
            edited.append(path)
    version = json.loads(files["plugin.lock.json"])["version"]
    manifests = {}
    registrations = {}
    for number, path in enumerate(marketplace_paths):
        manifest, previous, entry = _marketplace(path, plugin_id, version,
                                                 codex_marketplace_name if number == 0 else None)
        manifests[path] = manifest
        registrations[str(path)] = entry
        if previous != entry and _edited(previous, record, "registrations", str(path)):
            edited.append(path)
    settings_bytes, previous_settings = _codex_settings(settings, plugin_id, codex_marketplace_name)
    if previous_settings != {"enabled": True} and _edited(previous_settings, record, "configs", str(settings)):
        edited.append(settings)
    if edited and not overwrite_local:
        raise WorkflowError("Hay archivos o entradas locales modificados o ajenos; usa --overwrite-local "
                            "para conservarlos en el historial y reemplazarlos")
    hashes = {str(path): _sha(content) for path, content in planned.items()}
    configs = {str(settings): {"enabled": True}}
    # Save all overwritten bytes before either agent's tree is changed.
    if edited:
        backup = config.library_dir / "plugins" / plugin_id / "history" / "local-edits" / uuid.uuid4().hex
        _safe(backup)
        index = {}
        for number, path in enumerate(sorted(set(edited))):
            name = str(number)
            atomic_write_bytes(backup / name, path.read_bytes())
            index[name] = str(path)
        atomic_write_json(backup / "index.json", index)
    registry["plugins"][plugin_id] = {**record, "pending_files": hashes,
                                       "pending_registrations": registrations, "pending_configs": configs}
    atomic_write_json(registry_path, registry)
    for path, content in planned.items():
        atomic_write_bytes(path, content)
    for path in existing - set(planned):
        path.unlink()
    for path, manifest in manifests.items():
        atomic_write_json(path, manifest)
    atomic_write_bytes(settings, settings_bytes)
    owned = {key: value for key, value in record.get("files", {}).items()
             if key not in {str(path) for path in existing}}
    registry["plugins"][plugin_id] = {"files": {**owned, **hashes},
        "registrations": {**record.get("registrations", {}), **registrations},
        "configs": {**record.get("configs", {}), **configs}}
    atomic_write_json(registry_path, registry)
    return [*destinations, *marketplace_paths, settings]
