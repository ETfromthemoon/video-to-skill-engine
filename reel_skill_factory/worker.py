"""Local job orchestration, review artifacts, and idempotent inbox processing."""

from __future__ import annotations

import errno
import json
import hashlib
import re
import sys
import tempfile
import time
import uuid
import contextlib
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from . import state_store
from .core import ROOT, TIMESTAMP, Config, TransientError, WorkflowError, configure_models, generate, load_config, transcribe
from .fsutil import atomic_write_json, atomic_write_text
from .library import draft_dir, save_draft, write_json
from .classify import classified_index, classify_skill
from .demo import create_demo
from .inputs import InboxItem, clean_task_intent, inbox_files, read_inbox_item, rename_input
from .visual import inspect_video
from .vault import write_vault


LOCK_WAIT_SECONDS = 600
STATE_DIR = ROOT / ".local-state"
STATE_PATH = STATE_DIR / "results.sqlite3"
LEGACY_STATE_PATH = STATE_DIR / "results.json"
JOBS_DIR = STATE_DIR / "jobs"

# Lifecycle states the scheduled worker must never reprocess on its own.
PARKED_LIFECYCLES = frozenset({"discarded", "archived"})
# Record keys owned by the review lifecycle; a regenerated draft must keep them.
PRESERVED_KEYS = ("created_at", "lifecycle", "active", "version", "task_intent")

# Automatic retries for transient failures (network, timeouts, model quota).
MAX_AUTO_RETRIES = 3
RETRY_BASE_SECONDS = 15 * 60


@dataclass(frozen=True)
class ProcessOptions:
    retry_failed: bool = False
    target_id: str | None = None
    model_override: str | None = None
    use_saved_transcript: bool = False
    refresh_draft: bool = False
    feedback: str | None = None
    task_intent: str | None = None
    no_wait: bool = False


# Config of the current process, so the static vault shows the configured harness invocation.
_vault_config: dict = {}


def remember_vault_config(config) -> None:
    _vault_config["config"] = config


def _write_text(path: Path, value: str) -> None:
    atomic_write_text(path, value)


def _refresh_vault(state: dict) -> None:
    try:
        write_vault(state, JOBS_DIR, STATE_DIR, config=_vault_config.get("config"))
    except (OSError, ValueError) as exc:
        print(f"No se pudo actualizar la bóveda local: {exc}", file=sys.stderr, flush=True)


def save_state(state: dict) -> None:
    try:
        state_store.save_state(STATE_PATH, state)
    except state_store.StateError as exc:
        raise WorkflowError(str(exc)) from exc
    _refresh_vault(state)


def _write_json(path: Path, value: dict) -> None:
    if path == STATE_PATH:
        save_state(value)
        return
    atomic_write_json(path, value)


def load_state() -> dict:
    try:
        return state_store.load_state(STATE_PATH, LEGACY_STATE_PATH)
    except state_store.StateError as exc:
        raise WorkflowError(str(exc)) from exc


def update_record(item_id: str, changes: dict) -> dict:
    """Merge ``changes`` into one record (None removes a key) and refresh the static vault."""
    try:
        record = state_store.update_record(STATE_PATH, item_id, changes)
    except state_store.StateError as exc:
        raise WorkflowError(str(exc)) from exc
    with contextlib.suppress(WorkflowError):
        _refresh_vault(load_state())
    return record


def recover_interrupted_demos(state: dict) -> bool:
    """Call only with worker_lock held: no legitimate demo writer can be active."""
    changed = False
    for record in state.values():
        if record.get("status") == "demo_processing":
            record.update(status="draft", demo_error="La demostración se interrumpió. Pulsa Crear ejemplo para reintentar.")
            changed = True
    return changed


def reconcile_lifecycles(state: dict) -> bool:
    """Record ``lifecycle``/``active`` on items approved before these states existed.

    Call with ``worker_lock`` held; returns True when ``state`` changed.
    """
    changed = False
    for item_id, record in state.items():
        if (not isinstance(record, dict) or "lifecycle" in record
                or not re.fullmatch(r"[A-Za-z0-9_-]+", str(item_id))):
            continue
        if (JOBS_DIR / item_id / "activation.json").is_file():
            record.update(lifecycle="active", active=True, version=record.get("version") or 1)
            changed = True
    return changed


def retry_demo(config, item_id: str) -> Path:
    """Shared UI/CLI recovery; never regenerate the skill or approve it implicitly."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", item_id):
        raise WorkflowError("ID de video inválido")
    with worker_lock():
        return retry_demo_locked(config, item_id)[0]


def retry_demo_locked(config, item_id: str, expected_revision: str | None = None) -> tuple[Path, Path, dict]:
    state = load_state()
    record = state.get(item_id, {})
    if record.get("status") not in {"draft", "demo_processing"}:
        raise WorkflowError("Este video no tiene un borrador listo")
    job = JOBS_DIR / item_id
    draft = draft_dir(config, item_id) / "SKILL.md"
    if expected_revision is not None and hashlib.sha256(draft.read_bytes()).hexdigest() != expected_revision:
        raise WorkflowError("La skill cambió en la Bóveda; vuelve a revisarla")
    result = json.loads((job / "result.json").read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise WorkflowError("Resultado local inválido")
    record["status"] = "demo_processing"
    save_state(state)
    try:
        path = create_demo(draft, job, result)
        record.pop("demo_error", None)
        return path, draft, result
    except Exception as exc:
        record["demo_error"] = str(exc)
        raise
    finally:
        record["status"] = "draft"
        save_state(state)


def retry_delay(attempts: int) -> float:
    """Exponential backoff: 15 min, 30 min, 60 min..."""
    return RETRY_BASE_SECONDS * 2 ** max(attempts - 1, 0)


def is_auto_retry_due(record: dict, now: float | None = None) -> bool:
    if record.get("status") != "failed" or not record.get("transient"):
        return False
    if int(record.get("attempts", 0)) >= MAX_AUTO_RETRIES:
        return False
    return (time.time() if now is None else now) >= float(record.get("next_retry_at", 0))


def _failure_record(previous: dict, exc: Exception) -> dict:
    attempts = int(previous.get("attempts", 0)) + 1 if previous.get("status") == "failed" else 1
    transient = isinstance(exc, TransientError)
    record = {**previous, "status": "failed", "error": str(exc), "attempts": attempts,
              "transient": transient, "created_at": previous.get("created_at") or time.time()}
    if transient and attempts < MAX_AUTO_RETRIES:
        record["next_retry_at"] = time.time() + retry_delay(attempts)
    else:
        record.pop("next_retry_at", None)
    return record


@contextmanager
def worker_lock(*, skip_if_busy: bool = False, wait: bool = False):
    """Prevent a manual retry from racing the scheduled worker."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with (STATE_DIR / "worker.lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if wait and exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise WorkflowError("La Bóveda está ocupada; inténtalo más tarde") from exc
                    time.sleep(min(0.1, remaining))
                    continue
                if skip_if_busy:
                    yield False
                    return
                raise WorkflowError("Ya hay otro procesamiento en curso; inténtalo al terminar") from exc
        try:
            yield True
        finally:
            handle.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _attempt_dir(job_dir: Path, model: str) -> Path:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    path = job_dir / "attempts" / f"{stamp}-{model}-{uuid.uuid4().hex[:6]}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def _save_transcript(path: Path, transcript: dict, model: str) -> None:
    _write_text(path / "transcript.txt", transcript["transcripcion"].strip() + "\n")
    _write_json(path / "transcript-meta.json", {
        "model": model,
        "duration_seconds": transcript.get("duracion_seg"),
        "segments": transcript.get("n_segmentos"),
        "method": transcript.get("fuente"),
    })


def _saved_transcript(job_dir: Path) -> dict:
    try:
        transcript = (job_dir / "transcript.txt").read_text(encoding="utf-8").strip()
        metadata = json.loads((job_dir / "transcript-meta.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkflowError("No hay una transcripción guardada para este video; usa retry sin --use-transcript") from exc
    lines = [line for line in transcript.splitlines() if line.strip()]
    if not lines and metadata.get("method") == "video sin audio":
        return {"transcripcion": "", "duracion_seg": metadata.get("duration_seconds"),
                "n_segmentos": 0, "fuente": "video sin audio"}
    if not lines or any(not TIMESTAMP.match(line) for line in lines):
        raise WorkflowError("Cada línea de la transcripción editada debe comenzar con [mm:ss] o [hh:mm:ss]")
    return {"transcripcion": transcript, "duracion_seg": metadata.get("duration_seconds"),
            "n_segmentos": len(lines), "fuente": "transcripción revisada"}


def _analyze(item: InboxItem, model: str, job_dir: Path, visual: dict, *,
             use_saved: bool = False, force_whisper: bool = False,
             feedback: str | None = None, task_intent: str | None = None) -> tuple[dict, dict]:
    attempt = _attempt_dir(job_dir, "edited" if use_saved else model)
    with tempfile.TemporaryDirectory(prefix="reel-skill-", ignore_cleanup_errors=True) as temp:
        workdir = Path(temp)
        if use_saved:
            transcript = _saved_transcript(job_dir)
        elif visual.get("captions") and not force_whisper:
            transcript = visual["captions"]
        elif not visual["has_audio"]:
            transcript = {"transcripcion": "", "duracion_seg": visual["duration_seconds"],
                          "n_segmentos": 0, "fuente": "video sin audio"}
        else:
            media_path = visual.get("media_path")
            media = media_path if media_path and Path(media_path).is_file() else item.media
            transcript = transcribe(media, model, workdir)
        _save_transcript(attempt, transcript, "edited" if use_saved else model)
        try:
            result = generate(item.source, transcript, workdir, source_type=item.source_type,
                              visual=visual, task_intent=task_intent, revision_feedback=feedback)
        finally:
            for name in ("source-map.json", "source-map-revision.json", "generation.json", "fidelity.json",
                         "revision.json", "fidelity-revision.json", "metrics.jsonl"):
                artifact = workdir / name
                if artifact.is_file():
                    _write_text(attempt / name, artifact.read_text(encoding="utf-8"))
    _write_json(attempt / "result.json", result)
    return transcript, result


def _save_current(job_dir: Path, transcript: dict, result: dict, model: str) -> None:
    _save_transcript(job_dir, transcript, model)
    _write_text(job_dir / "analysis.md", result["analysis"].strip() + "\n")
    _write_json(job_dir / "result.json", result)


def new_history_dir(job_dir: Path) -> Path:
    history = job_dir / "history" / (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
                                     + "-" + uuid.uuid4().hex[:6])
    history.mkdir(parents=True, exist_ok=False)
    return history


def classify_draft(config: Config, item_id: str, job_dir: Path, task_intent: str | None, state: dict) -> dict:
    return classify_skill(config, item_id, job_dir, task_intent=task_intent,
                          existing=classified_index(config, state=state))


def propose_category(config: Config, classification: dict) -> str | None:
    category = classification.get("category")
    if category and category != "bandeja":
        from .plugins import propose
        propose(config, category)
        return category
    return None


def _process_item(item: InboxItem, config, state: dict, options: ProcessOptions) -> None:
    job_dir = JOBS_DIR / item.item_id
    previous = state.get(item.item_id, {}).copy()
    if options.refresh_draft:
        old_result = job_dir / "result.json"
        if not old_result.is_file():
            raise WorkflowError("Falta el resultado local anterior")
        history = new_history_dir(job_dir)
        _write_text(history / "result.json", old_result.read_text(encoding="utf-8"))
        _write_text(history / "analysis.md", (job_dir / "analysis.md").read_text(encoding="utf-8"))
    # Precedence: an explicit correction, then the .txt second line, then the saved intent.
    task_intent = options.task_intent or item.task_intent or previous.get("task_intent")
    previous["created_at"] = previous.get("created_at") or time.time()
    if task_intent:
        previous["task_intent"] = task_intent
    state[item.item_id] = {**previous, "status": "processing", "source": item.source,
                           "filename": item.filename, "job_dir": str(job_dir)}
    _write_json(STATE_PATH, state)
    model = options.model_override or config.whisper_model
    visual = inspect_video(item.media, job_dir,
                           max_frames=getattr(config, "visual_max_frames", 48))
    use_saved = options.use_saved_transcript or options.refresh_draft
    transcript, result = _analyze(item, model, job_dir, visual, use_saved=use_saved,
                                  feedback=options.feedback, task_intent=task_intent)
    chosen_model = "edited" if use_saved else model
    fallback_error = None
    fallback = config.review_whisper_model
    if (not use_saved and result["status"] == "needs_review"
            and result["review_reason"] == "transcription" and fallback and fallback != model):
        print(f"Transcripción dudosa; reintentando con Whisper {fallback}", flush=True)
        try:
            improved_transcript, improved_result = _analyze(item, fallback, job_dir, visual,
                                                            force_whisper=True, task_intent=task_intent)
            # A contradictory "not_skillable" result is not enough to discard a method.
            if improved_result["status"] != "not_skillable":
                transcript, result, chosen_model = improved_transcript, improved_result, fallback
        except (OSError, UnicodeError, WorkflowError) as exc:
            fallback_error = str(exc)
    draft_path = None
    plugin_error = None
    if result["status"] == "skillable":
        draft_path = save_draft(config, item.item_id, item.source, result,
                                update=options.refresh_draft)
        try:
            classification = classify_draft(config, item.item_id, job_dir, task_intent, state)
        except Exception as exc:
            metadata_path = draft_path.parent / "metadata.json"
            if draft_path.is_file():
                with contextlib.suppress(OSError, ValueError):
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.is_file() else {}
                    metadata["classification"] = {"status": "error", "error_type": type(exc).__name__,
                                                  "revision_sha256": hashlib.sha256(draft_path.read_bytes()).hexdigest()}
                    write_json(metadata_path, metadata)
        else:
            try:
                propose_category(config, classification)
            except Exception as exc:
                plugin_error = str(exc)
    _save_current(job_dir, transcript, result, chosen_model)
    record = {"status": result["status"], "source": item.source, "filename": item.filename,
              "job_dir": str(job_dir), "model": chosen_model,
              "review_reason": result["review_reason"], "analysis": result["analysis"]}
    record.update({key: previous[key] for key in PRESERVED_KEYS if key in previous})
    if plugin_error is not None:
        record["plugin_error"] = plugin_error
    record['original_filename'] = previous.get('original_filename', item.filename)
    if result['status'] == 'skillable' and result.get('title'):
        try:
            old_path = config.inbox_dir / item.filename
            # Analysis can take minutes: never rename newly replaced content.
            current = read_inbox_item(old_path)
            if current is not None and current.item_id == item.item_id:
                renamed = rename_input(old_path, result['title'], item.item_id)
                record['filename'] = renamed.name
                if renamed != old_path and visual.get('media_path') == str(old_path):
                    visual['media_path'] = str(renamed)
                    _write_json(job_dir / 'visual.json', visual)
        except (OSError, WorkflowError) as exc:
            record['rename_error'] = str(exc)
            print(f'No se pudo actualizar el nombre del video: {exc}', file=sys.stderr, flush=True)
    if fallback_error:
        record["fallback_error"] = fallback_error
    if options.refresh_draft and previous.get("draft_path"):
        record["draft_path"] = previous["draft_path"]
    state[item.item_id] = record
    _write_json(STATE_PATH, state)
    if result["status"] == "skillable":
        record["draft_path"] = str(draft_path)
        record["status"] = "demo_processing"
        state[item.item_id] = record
        _write_json(STATE_PATH, state)
        if draft_path is not None and draft_path.is_file():
            try:
                create_demo(draft_path, job_dir, result)
            except (OSError, ValueError, WorkflowError) as exc:
                record["demo_error"] = str(exc)
        record["status"] = "draft"
        print(f"Borrador local: {draft_path}", flush=True)
    else:
        print(f"{record['status']}: {job_dir / 'analysis.md'}", flush=True)


def _skip_failed(record: dict, options: ProcessOptions) -> bool:
    if record.get("status") != "failed" or options.retry_failed or options.target_id:
        return False
    return not is_auto_retry_due(record)


def process_inbox(config_path: Path, options: ProcessOptions | None = None) -> tuple[int, int]:
    options = options or ProcessOptions()
    if (options.use_saved_transcript or options.refresh_draft) and not options.target_id:
        raise WorkflowError("--use-transcript requiere un ID de video")
    if options.feedback and (not options.refresh_draft or not 10 <= len(options.feedback.strip()) <= 2000):
        raise WorkflowError("La corrección requiere --refresh-draft y un comentario de 10 a 2000 caracteres")
    if options.task_intent is not None:
        if not options.target_id:
            raise WorkflowError("La intención requiere un ID de video")
        options = replace(options, task_intent=clean_task_intent(options.task_intent))
    config = load_config(config_path)
    remember_vault_config(config)
    if hasattr(config, "model_cache"):
        configure_models(config)
    count = failures = 0
    found_target = False
    with worker_lock(skip_if_busy=options.no_wait or not options.target_id) as acquired:
        if not acquired:
            if options.no_wait:
                raise WorkflowError("Procesador ocupado")
            print("Otro procesamiento está en curso; esta pasada se omite", flush=True)
            return 0, 0
        state = load_state()
        recovered = recover_interrupted_demos(state)
        if reconcile_lifecycles(state) or recovered:
            save_state(state)
        for path in inbox_files(config.inbox_dir):
            key = path.name
            previous = state.get(key, {}).copy()
            try:
                if _skip_failed(previous, options):
                    continue
                item = read_inbox_item(path)
                if item is None:
                    continue
                key = item.item_id
                if options.target_id and key != options.target_id:
                    continue
                found_target = found_target or bool(options.target_id)
                previous = state.get(key, {}).copy()
                if previous.get("lifecycle") in PARKED_LIFECYCLES:
                    if options.target_id:
                        raise WorkflowError("Este video está descartado o archivado; restáuralo antes de reprocesarlo")
                    continue
                if previous.get("status") == "draft" and options.target_id and not options.refresh_draft:
                    raise WorkflowError("Este video ya tiene un borrador local; usa --refresh-draft")
                if options.refresh_draft and previous.get("status") not in {"draft", "needs_review"}:
                    raise WorkflowError("Solo se puede actualizar un borrador o análisis pendiente")
                if previous.get("status") in {"draft", "demo_processing", "not_skillable", "needs_review"} and not options.target_id:
                    continue
                if _skip_failed(previous, options):
                    continue
                print(f"Procesando {path.name}", flush=True)
                _process_item(item, config, state, options)
                count += 1
            except (OSError, UnicodeError, WorkflowError) as exc:
                if options.target_id and key == path.name:
                    # An unrelated malformed file must not affect a targeted retry.
                    continue
                failures += 1
                if options.target_id and previous.get("status") in {"needs_review", "not_skillable", "draft"}:
                    state[key] = {**previous, "retry_error": str(exc)}
                else:
                    state[key] = _failure_record(state.get(key, {}), exc)
                print(f"Error en {path.name}: {exc}", file=sys.stderr, flush=True)
            finally:
                _write_json(STATE_PATH, state)
        if options.target_id and not found_target:
            raise WorkflowError(f"No se encontró el video {options.target_id} en la carpeta de entrada")
    return count, failures


def print_status(item_id: str | None = None) -> None:
    state = load_state()
    if item_id:
        if item_id not in state:
            raise WorkflowError(f"No hay estado para {item_id}")
        print(json.dumps({item_id: state[item_id]}, ensure_ascii=False, indent=2))
    elif state:
        for key, value in sorted(state.items()):
            lifecycle = value.get("lifecycle")
            extra = f" [{lifecycle}" + (f" v{value['version']}" if value.get("version") else "") + "]" if lifecycle else ""
            print(f"{key}: {value.get('status', 'desconocido')}{extra}"
                     + (f" — {value['job_dir']}" if value.get("job_dir") else ""))
    else:
        print("No hay videos procesados")
