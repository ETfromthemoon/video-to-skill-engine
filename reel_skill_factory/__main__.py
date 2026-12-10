"""Command-line entry points for the local video-to-skill worker."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

from .core import ROOT, Config, WorkflowError, configure_models, load_config
from .doctor import diagnose
from .worker import ProcessOptions, print_status, process_inbox
from .vault import write_vault
from .vault_server import serve
from .lifecycle import activate, evaluate, rename_installed, sync_approved
from .harness import HARNESS_NAMES, detect_harnesses, profiles
from .setup_config import configure
from .worker import JOBS_DIR, STATE_DIR, load_state, worker_lock
from .catalog_export import _state as read_catalog_state
from . import transitions


def _load(path: Path) -> Config:
    """Load the config and apply its model backend/cache choice to this process."""
    config = load_config(path)
    configure_models(config)
    return config


def main() -> int:
    parser = argparse.ArgumentParser(description="Videos de Instagram, YouTube o TikTok a skills privadas revisables")
    parser.add_argument("--config", type=Path, default=ROOT / "config.local.json")
    sub = parser.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser("doctor", help="comprueba equipo, herramientas e integraciones")
    doctor.add_argument("--preinstall", action="store_true")
    doctor.add_argument("--url", help="Reel público para probar acceso de yt-dlp")
    configuration = sub.add_parser("configure", help="guarda la carpeta de entrada privada")
    configuration.add_argument("--inbox", required=True, type=Path)
    configuration.add_argument("--harness", choices=HARNESS_NAMES,
                               help="agente de código que usarás: codex, claude, opencode o custom")
    sub.add_parser("harnesses", help="muestra los agentes de código detectados en este equipo")
    once = sub.add_parser("once", help="procesa videos y enlaces nuevos una vez")
    once.add_argument("--retry-failed", action="store_true")
    retry = sub.add_parser("retry", help="reprocesa un video concreto, incluso si necesita revisión")
    retry.add_argument("item_id", help="código del Reel o video-<hash> mostrado por status")
    retry.add_argument("--model", choices=("tiny", "base", "small", "medium"))
    retry.add_argument("--use-transcript", action="store_true",
                       help="usa la transcripción editada guardada en .local-state/jobs/<ID>/transcript.txt")
    retry.add_argument("--refresh-draft", action="store_true",
                       help="regenera un borrador local usando transcripción y frames guardados")
    retry.add_argument("--feedback", help="indica qué corregir al regenerar el borrador")
    retry.add_argument("--intent", help="para qué quieres la skill; llega al prompt de generación")
    status = sub.add_parser("status", help="muestra resultados y rutas de revisión")
    status.add_argument("item_id", nargs="?")
    catalog = sub.add_parser("export-catalog", help="exporta metadatos privados de la bóveda, solo lectura")
    catalog.add_argument("--json", action="store_true", help="JSON estructurado (formato predeterminado)")
    catalog.add_argument("--schema-version", type=int, choices=(1, 2), default=1)
    classify = sub.add_parser("classify", help="clasifica skills privadas")
    classify.add_argument("item_id", nargs="?")
    classify.add_argument("--all", action="store_true", help="incluye borradores y aprobadas sin clasificación vigente")
    classify_mode = classify.add_mutually_exclusive_group()
    classify_mode.add_argument("--dry-run", action="store_true", help="propone sin escribir (predeterminado para --all)")
    classify_mode.add_argument("--apply", action="store_true", help="escribe solo metadata.json")
    manual = sub.add_parser("set-category", help="fija manualmente una categoría")
    manual.add_argument("item_id")
    manual.add_argument("category")
    vault = sub.add_parser("vault", help="actualiza o abre la bóveda local")
    vault.add_argument("--serve", action="store_true", help="bóveda interactiva en 127.0.0.1:8766")
    evaluation = sub.add_parser("evaluate", help="prueba un borrador en un directorio temporal")
    evaluation.add_argument("item_id")
    evaluation.add_argument("--scenario", required=True)
    evaluation.add_argument("--expected", required=True)
    demo = sub.add_parser("demo", help="crea una demostración automática para un borrador existente")
    demo.add_argument("item_id")
    activation = sub.add_parser("activate", help="aprueba e instala localmente una skill evaluada")
    activation.add_argument("item_id")
    activation.add_argument("--target", type=Path, action="append", help="carpeta adicional de skills del agente")
    activation.add_argument("--accept-gaps", action="store_true", help="confirmo que revisé los vacíos del evaluador")
    activation.add_argument("--name", help="nombre para invocar la skill: minúsculas y guiones")
    activation.add_argument("--overwrite-local", action="store_true",
                            help="reemplaza una skill instalada editada a mano (tu edición queda en el historial)")
    rename = sub.add_parser("rename", help="cambia el nombre de una skill ya instalada por este workflow")
    rename.add_argument("item_id")
    rename.add_argument("name")
    for command, text in (("discard", "descarta un borrador o análisis; el worker no lo vuelve a procesar"),
                          ("archive", "archiva un elemento no instalado y lo oculta de la lista principal"),
                          ("restore", "restaura un elemento descartado o archivado"),
                          ("reinstall", "vuelve a instalar una skill desinstalada")):
        sub.add_parser(command, help=text).add_argument("item_id")
    uninstall = sub.add_parser("uninstall", help="quita la skill de las carpetas del agente y la guarda en privado")
    uninstall.add_argument("item_id")
    uninstall.add_argument("--force", action="store_true",
                           help="desinstala aunque la editaras a mano (tu edición queda en el historial)")
    synchronize = sub.add_parser("sync-skills", help="instala skills aprobadas de la biblioteca privada")
    synchronize.add_argument("--target", type=Path, action="append", help="carpeta de skills del agente")
    sub.add_parser("watch", help="vigila la carpeta mientras este proceso esté abierto")
    args = parser.parse_args()
    if args.command == "export-catalog":
        from .catalog_export import export_catalog
        print(json.dumps(export_catalog(ROOT, args.config, schema_version=args.schema_version), ensure_ascii=True, sort_keys=True))
        return 0
    if args.command == "set-category":
        from .classify import set_category
        config = _load(args.config)
        with worker_lock():
            result = set_category(config, args.item_id, args.category)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 0
    if args.command == "classify":
        from .classify import classify_path, classify_skill, current
        from .library import draft_dir
        if args.all == bool(args.item_id):
            parser.error("indica ID o --all")
        config = _load(args.config)
        with worker_lock():
            state = read_catalog_state(ROOT / ".local-state")
            if args.all:
                candidates = []
                for item_id, record in sorted(state.items()):
                    if not isinstance(record, dict):
                        continue
                    skill = draft_dir(config, item_id) / "SKILL.md"
                    if skill.is_file():
                        candidates.append((item_id, skill, record))
                approved_root = config.library_dir / "approved"
                if approved_root.is_dir():
                    for skill in sorted(approved_root.glob("*/SKILL.md")):
                        metadata_path = skill.parent / "metadata.json"
                        if not metadata_path.is_file():
                            continue
                        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                        item_id = metadata.get("item_id")
                        if isinstance(item_id, str):
                            candidates.append((item_id, skill, state.get(item_id, {})))
                existing: dict[str, list[dict]] = {}
                for item_id, skill, _ in candidates:
                    metadata = json.loads((skill.parent / "metadata.json").read_text(encoding="utf-8"))
                    classification = metadata.get("classification")
                    if isinstance(classification, dict) and classification.get("category"):
                        existing.setdefault(classification["category"], []).append({
                            "item_id": item_id, "title": metadata.get("title"), "slug": metadata.get("slug")})
                proposals = []
                for item_id, skill, record in candidates:
                    metadata = json.loads((skill.parent / "metadata.json").read_text(encoding="utf-8"))
                    revision = hashlib.sha256(skill.read_bytes()).hexdigest()
                    if current(metadata, revision):
                        continue
                    proposed = classify_path(skill, task_intent=record.get("task_intent"),
                                             existing=existing, apply=args.apply)
                    proposals.append({"item_id": item_id, "path": str(skill), "classification": proposed})
                print(json.dumps(proposals, ensure_ascii=True, sort_keys=True))
            else:
                record = state.get(args.item_id, {})
                result = classify_skill(config, args.item_id, task_intent=record.get("task_intent"),
                                        apply=not args.dry_run, force=True)
                print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 0
    if args.command == "doctor":
        return diagnose(args.config, preinstall=args.preinstall, sample_url=args.url)
    if args.command == "configure":
        print(configure(args.config, args.inbox, harness=args.harness))
        return 0
    if args.command == "harnesses":
        found = detect_harnesses()
        for name, profile in profiles().items():
            mark = "detectado" if name in found else ("configurable" if name == "custom" else "no encontrado")
            print(f"{name:9} {profile.label:22} {mark}")
        return 0
    if args.command == "status":
        print_status(args.item_id)
        return 0
    if args.command == "vault":
        if args.serve:
            serve(args.config)
            return 0
        vault_config = load_config(args.config) if args.config.is_file() else None
        print(write_vault(load_state(), JOBS_DIR, STATE_DIR, config=vault_config))
        return 0
    if args.command == "evaluate":
        print(evaluate(_load(args.config), args.item_id, args.scenario, args.expected))
        return 0
    if args.command == "demo":
        from .worker import retry_demo
        print(retry_demo(_load(args.config), args.item_id))
        return 0
    if args.command == "activate":
        config = _load(args.config)
        with worker_lock():
            paths = activate(config, args.item_id, targets=args.target, accept_gaps=args.accept_gaps,
                             name=args.name, overwrite_local=args.overwrite_local)
        for path in paths:
            print(path)
        return 0
    if args.command == "rename":
        config = _load(args.config)
        with worker_lock():
            paths = rename_installed(config, args.item_id, args.name)
        for path in paths:
            print(path)
        return 0
    if args.command in {"discard", "archive", "restore"}:
        with worker_lock():
            state = getattr(transitions, args.command)(args.item_id)
        print(f"{args.item_id}: {transitions.LABELS[state]}")
        return 0
    if args.command in {"uninstall", "reinstall"}:
        config = _load(args.config)
        with worker_lock():
            if args.command == "uninstall":
                paths = transitions.uninstall(config, args.item_id, force=args.force)
            else:
                paths = transitions.reinstall(config, args.item_id)
        for path in paths:
            print(path)
        return 0
    if args.command == "sync-skills":
        sync_config = load_config(args.config) if args.config.is_file() else None
        installed = sync_approved(library_dir=sync_config.library_dir if sync_config else None,
                                  targets=args.target, config=sync_config)
        print(f"{len(installed)} instalaciones verificadas" if installed else "No hay skills aprobadas todavía")
        return 0
    if args.command == "retry":
        if args.use_transcript and args.model:
            parser.error("--model y --use-transcript son alternativas")
        if args.refresh_draft and args.model:
            parser.error("--refresh-draft usa la transcripción guardada; no acepta --model")
        options = ProcessOptions(target_id=args.item_id, model_override=args.model,
                                 use_saved_transcript=args.use_transcript,
                                 refresh_draft=args.refresh_draft, feedback=args.feedback,
                                 task_intent=args.intent)
        _, failures = process_inbox(args.config, options)
        return 1 if failures else 0
    if args.command == "once":
        _, failures = process_inbox(args.config, ProcessOptions(retry_failed=args.retry_failed))
        return 1 if failures else 0
    config = _load(args.config)
    print(f"Vigilando {config.inbox_dir} cada {config.poll_seconds} s. Ctrl+C para detener.")
    while True:
        process_inbox(args.config)
        time.sleep(config.poll_seconds)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0) from None
    except (WorkflowError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
