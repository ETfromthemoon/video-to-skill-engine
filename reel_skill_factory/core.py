from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit, urlunsplit

from functools import cached_property

from . import backends, brand
from .fsutil import atomic_write_text
import contextlib


ROOT = Path(__file__).resolve().parent.parent
REEL_PATH = re.compile(r"^/reel/([A-Za-z0-9_-]+)/?$")
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
URLS = re.compile(r"https?://[^\s<>\"']+")
TIMESTAMP = re.compile(r"\[(?:\d{2}:)?\d{2}:\d{2}\]")
WHISPER_MODELS = ("tiny", "base", "small", "medium")
DEFAULT_LIBRARY = Path.home() / ".reel-skill-factory" / "library"
MODEL_CACHE_DIR = ROOT / ".local-state" / "model-cache"
# stderr fragments that indicate a temporary condition worth retrying later.
TRANSIENT_PATTERNS = re.compile(
    r"rate.?limit|429 too many requests|timed? ?out|temporarily|try again later|"
    r"connection (reset|refused|aborted)|network (is )?unreachable|http error 50[234]|"
    r"service unavailable|overloaded", re.IGNORECASE)
# Permanent conditions that must never be retried even if a transient word appears.
PERMANENT_PATTERNS = re.compile(r"video unavailable|private video|has been removed|not available in your country",
                                re.IGNORECASE)


class WorkflowError(RuntimeError):
    pass


class InboxUnavailableError(WorkflowError):
    """The configured inbox is missing; a mounted Drive may return later."""

    def __init__(self, inbox: Path):
        self.inbox = inbox
        super().__init__(f"No existe la carpeta de Drive sincronizada: {inbox}")


class TransientError(WorkflowError):
    """A failure that may succeed if retried later (network, quota, timeout)."""


@dataclass(frozen=True)
class Config:
    inbox_dir: Path
    whisper_model: str
    poll_seconds: int
    review_whisper_model: str | None = None
    visual_max_frames: int = 48
    library_dir: Path = DEFAULT_LIBRARY
    harness: str = "codex"
    model_cache: bool = True
    harness_command: tuple[str, ...] = ()
    skill_dirs: tuple[Path, ...] = ()
    invocation_hint: str | None = None
    harness_model: str | None = None

    brand_profile: Path | None = None

    @cached_property
    def editorial(self) -> tuple[brand.Profile | None, str]:
        return brand.read_profile(self.brand_profile)

    @property
    def model_backend(self) -> str:
        """Backwards-compatible name for ``harness``."""
        return self.harness


@dataclass(frozen=True)
class _Field:
    """Declarative validation rule for one config.local.json key."""
    key: str
    default: Any
    parse: Callable[[Any], Any]
    check: Callable[[Any], bool]
    message: str


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("bool no es entero")
    return int(value)


def _as_bool(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("se esperaba true o false")
    return value


def _identity(value: Any) -> Any:
    return value


_FIELDS = (
    _Field("whisper_model", "base", str, lambda v: v in WHISPER_MODELS,
           "whisper_model debe ser tiny, base, small o medium"),
    _Field("review_whisper_model", None, _identity, lambda v: v is None or v in WHISPER_MODELS,
           "review_whisper_model debe ser tiny, base, small, medium o null"),
    _Field("poll_seconds", 60, _as_int, lambda v: v >= 15,
           "poll_seconds debe ser un número entero de al menos 15"),
    _Field("visual_max_frames", 48, _as_int, lambda v: 3 <= v <= 96,
           "visual_max_frames debe ser un número entero entre 3 y 96"),
    _Field("harness", "codex", str, lambda v: v in backends.BACKEND_NAMES,
           "harness debe ser " + ", ".join(backends.BACKEND_NAMES)),
    _Field("model_cache", True, _as_bool, lambda v: True, "model_cache debe ser true o false"),
    _Field("harness_command", (), lambda v: _as_str_tuple(v), lambda v: True,
           "harness_command debe ser una lista de textos, por ejemplo [\"mi-cli\", \"--json\", \"{prompt_file}\"]"),
    _Field("skill_dirs", (), lambda v: tuple(_absolute_dir(x) for x in _as_str_tuple(v)), lambda v: True,
           "skill_dirs debe ser una lista de rutas absolutas"),
    _Field("invocation_hint", None, _identity,
           lambda v: v is None or (isinstance(v, str) and "{name}" in v and len(v) <= 40),
           "invocation_hint debe contener {name}, por ejemplo \"/{name}\""),
    _Field("harness_model", None, _identity,
           lambda v: v is None or (isinstance(v, str) and 0 < len(v) <= 120 and not v.startswith("-")),
           "harness_model debe ser el nombre de un modelo, por ejemplo \"provider/model\""),
)


def _as_str_tuple(value: Any) -> tuple[str, ...]:
    if value is None or value == ():
        return ()
    if not isinstance(value, (list, tuple)) or not all(isinstance(x, str) and x for x in value):
        raise ValueError("se esperaba una lista de textos")
    return tuple(value)


def _absolute_dir(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("ruta relativa")
    return path

# Model settings for this process. Entry points call configure_models(config);
# until then the default backend is used and the cache stays off.
_ACTIVE: dict[str, Any] = {"backend": "codex", "cache": False, "command": (), "model": None}


# Cache files written during the current generate() call; removed if validation fails,
# so a retry re-runs the model instead of replaying an answer that was rejected.
_PENDING_CACHE: list[Path] = []


def configure_models(config: Config) -> None:
    """Apply the user's backend and cache choice to every later model call."""
    profile = config.editorial[0] if isinstance(config, Config) else None
    _ACTIVE.update(brand_profile=profile.prompt if profile else None,
                   backend=getattr(config, "harness", None) or config.model_backend,
                   cache=config.model_cache, command=tuple(getattr(config, "harness_command", ()) or ()),
                   model=getattr(config, "harness_model", None))


def load_config(path: Path) -> Config:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkflowError(f"No se pudo leer {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise WorkflowError(f"{path} debe contener un objeto JSON")
    if "repository" in data or "base_branch" in data:
        raise WorkflowError("La configuración antigua de GitHub ya no se usa; elimina repository y base_branch")
    if "model_backend" in data and "harness" not in data:  # older config files
        data = {**data, "harness": data["model_backend"]}
    values: dict[str, Any] = {}
    for field in _FIELDS:
        try:
            value = field.parse(data.get(field.key, field.default))
        except (TypeError, ValueError) as exc:
            raise WorkflowError(field.message) from exc
        if not field.check(value):
            raise WorkflowError(field.message)
        values[field.key] = value
    inbox = Path(str(data.get("inbox_dir", ""))).expanduser()
    library = Path(str(data.get("library_dir", DEFAULT_LIBRARY))).expanduser()
    if not library.is_absolute():
        raise WorkflowError("library_dir debe ser una ruta absoluta fuera del repositorio")
    library = library.resolve()
    if library.is_relative_to(ROOT.resolve()) or library.is_relative_to(inbox.resolve()):
        raise WorkflowError("library_dir debe quedar fuera del repositorio y de la carpeta de entrada")
    if values["harness"] == "custom" and not values["harness_command"]:
        raise WorkflowError("harness custom requiere harness_command en config.local.json")
    if not inbox.exists():
        raise InboxUnavailableError(inbox)
    if not inbox.is_dir():
        raise WorkflowError(f"La entrada no es una carpeta: {inbox}")
    path_value = data.get("brand_profile")
    if path_value is not None:
        values["brand_profile"] = Path(path_value if isinstance(path_value, str) else "")
    return Config(inbox_dir=inbox.resolve(), library_dir=library, **values)


def _parse_https(value: str, label: str):
    try:
        parsed = urlsplit(value.strip().rstrip(".,;!?)"))
        port = parsed.port
    except ValueError as exc:
        raise WorkflowError(f"El enlace de {label} no es válido") from exc
    if parsed.scheme != "https" or not parsed.hostname:
        raise WorkflowError(f"Se requiere un enlace HTTPS de {label}")
    if parsed.username or parsed.password or port:
        raise WorkflowError(f"El enlace de {label} contiene componentes no permitidos")
    return parsed


def normalize_reel_url(value: str) -> tuple[str, str]:
    """Canonical Instagram Reel URL and its code."""
    parsed = _parse_https(value, "Instagram")
    if parsed.hostname not in {"instagram.com", "www.instagram.com"}:
        raise WorkflowError("Se requiere un enlace HTTPS de un Reel de Instagram")
    match = REEL_PATH.fullmatch(parsed.path)
    if not match:
        raise WorkflowError("El enlace debe tener formato instagram.com/reel/CODIGO/")
    return urlunsplit(("https", "www.instagram.com", f"/reel/{match.group(1)}/", "", "")), match.group(1)


_YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_TIKTOK_PATH = re.compile(r"^/@[A-Za-z0-9_.-]+/video/(\d{8,25})/?$")


def _normalize_youtube(parsed) -> tuple[str, str]:
    if parsed.hostname == "youtu.be":
        video_id = parsed.path.strip("/")
    elif parsed.path.startswith("/shorts/"):
        video_id = parsed.path.removeprefix("/shorts/").strip("/")
    elif parsed.path == "/watch":
        video_id = (parse_qs(parsed.query).get("v") or [""])[0]
    else:
        video_id = ""
    if not _YOUTUBE_ID.fullmatch(video_id):
        raise WorkflowError("El enlace debe ser un video o Short de YouTube")
    return f"https://www.youtube.com/watch?v={video_id}", f"yt-{video_id}"


def _normalize_tiktok(parsed) -> tuple[str, str]:
    match = _TIKTOK_PATH.fullmatch(parsed.path)
    if not match:
        raise WorkflowError("El enlace debe tener formato tiktok.com/@usuario/video/NUMERO")
    return f"https://www.tiktok.com{parsed.path.rstrip('/')}", f"tt-{match.group(1)}"


def _normalize_instagram(parsed) -> tuple[str, str]:
    return normalize_reel_url(urlunsplit(parsed))


# Allow-list of supported platforms: host -> normalizer. Anything else is rejected.
_SOURCES = {
    "instagram.com": _normalize_instagram, "www.instagram.com": _normalize_instagram,
    "youtube.com": _normalize_youtube, "www.youtube.com": _normalize_youtube,
    "m.youtube.com": _normalize_youtube, "youtu.be": _normalize_youtube,
    "tiktok.com": _normalize_tiktok, "www.tiktok.com": _normalize_tiktok,
}


def normalize_source_url(value: str) -> tuple[str, str]:
    """Canonical URL and job ID for a supported platform (Instagram, YouTube, TikTok)."""
    parsed = _parse_https(value, "video")
    normalizer = _SOURCES.get(parsed.hostname)
    if normalizer is None:
        raise WorkflowError("Plataforma no soportada: usa Instagram Reels, YouTube o TikTok")
    return normalizer(parsed)


def find_source_url(text: str) -> tuple[str, str]:
    threads_link = False
    for match in URLS.finditer(text):
        try:
            return normalize_source_url(match.group(0))
        except WorkflowError:
            with contextlib.suppress(ValueError):
                threads_link |= urlsplit(match.group(0)).hostname in {"threads.com", "www.threads.com", "threads.net", "www.threads.net"}
    if threads_link:
        raise WorkflowError("Este enlace de Threads no se puede descargar con el motor actual. Guarda el video .mp4 o .mov en la carpeta de entrada para analizarlo.")
    raise WorkflowError("El archivo no contiene un enlace válido de Instagram, YouTube o TikTok")


def find_reel_url(text: str) -> tuple[str, str]:
    """Backwards-compatible alias; accepts every supported platform."""
    return find_source_url(text)


def _failure_reason(stdout: str, stderr: str) -> str:
    """Short reason for a failed CLI call.

    Some CLIs (claude -p, opencode run) report the reason on stdout as JSON
    instead of stderr; extract the message rather than raw HTTP noise.
    """
    if stderr.strip():
        return stderr.strip()[-800:]
    for line in reversed(stdout.splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            message = backends._event_error(event) or (event.get("result") if event.get("is_error") else None)
            if message:
                return str(message)[:800]
    return stdout.strip()[-800:]


def _resolve_executable(command: list[str], env: dict[str, str] | None) -> list[str]:
    """Resolve the program like a shell would (PATHEXT on Windows: npm installs ``tool.cmd``)."""
    if not command or os.path.dirname(command[0]):
        return command
    found = shutil.which(command[0], path=(env or os.environ).get("PATH"))
    return [found, *command[1:]] if found else command


def _windows_job(process: subprocess.Popen) -> int | None:
    """Group descendants before timeout, even where taskkill is denied."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.windll.kernel32
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    job = kernel.CreateJobObjectW(None, None)
    if job:
        handle = getattr(process, "_handle", None)
        if handle and kernel.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(handle)):
            return job
        kernel.CloseHandle(wintypes.HANDLE(job))
    return None


def _kill_tree(process: subprocess.Popen) -> None:
    """Kill a CLI and everything it spawned.

    npm installs CLIs on Windows as ``tool.cmd`` wrappers: killing only the
    wrapper orphans the real process, which keeps the pipes open and hangs
    the worker forever. On POSIX the child runs in its own session.
    """
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True,
                           check=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)  # type: ignore[attr-defined,unused-ignore]
    except (OSError, subprocess.SubprocessError):
        process.kill()


def _run_process(command: list[str], *, cwd: Path | None, input_text: str | None, timeout: int,
                 env: dict[str, str] | None) -> subprocess.CompletedProcess:
    """subprocess.run with a timeout that also kills grandchildren."""
    process = subprocess.Popen(command, cwd=cwd, env=env, text=True, encoding="utf-8", errors="replace",
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                               start_new_session=os.name != "nt")
    job = None
    if sys.platform == "win32":
        import ctypes
        job = _windows_job(process)
    try:
        stdout, stderr = process.communicate(input_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        if sys.platform != "win32" or not job or not ctypes.windll.kernel32.TerminateJobObject(ctypes.c_void_p(job), 1):
            _kill_tree(process)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.communicate(timeout=10)
        raise
    finally:
        if sys.platform == "win32" and job:
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(job))
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def run(command: list[str], *, cwd: Path | None = None, input_text: str | None = None,
        timeout: int = 900, env: dict[str, str] | None = None) -> str:
    try:
        result = _run_process(_resolve_executable(command, env), cwd=cwd, input_text=input_text,
                              timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        raise TransientError(f"Falló {command[0]}: tiempo agotado ({timeout} s)") from exc
    except FileNotFoundError as exc:
        raise WorkflowError(f"Falló {command[0]}: no está instalado o no está en PATH") from exc
    except OSError as exc:
        raise TransientError(f"Falló {command[0]}: {exc}") from exc
    if result.returncode:
        # CLI errors can include user data; keep logs short and local.
        tail = _failure_reason(result.stdout, result.stderr)
        transient = TRANSIENT_PATTERNS.search(tail) and not PERMANENT_PATTERNS.search(tail)
        error = TransientError if transient else WorkflowError
        raise error(f"Falló {command[0]} (código {result.returncode}): {tail}")
    return result.stdout.strip()


def transcribe(url: str, model: str, workdir: Path) -> dict:
    script = ROOT / "scripts" / "transcribe_media.py"
    env = os.environ.copy()
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    output = run([sys.executable, str(script), url, "--outdir", str(workdir),
                  "--model", model, "--lang", "auto"], timeout=3600, env=env)
    try:
        payload = json.loads(output.splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise WorkflowError("El transcriptor no devolvió JSON válido") from exc
    if not payload.get("ok") or not payload.get("transcripcion", "").strip() or not payload.get("n_segmentos"):
        raise WorkflowError("No se obtuvo una transcripción del audio; el caption no basta para crear una skill")
    return payload


def _model_json(prompt_name: str, schema_name: str, output_name: str, workdir: Path,
                payload: dict, image_paths: list[Path] | None = None, *, search: bool = True,
                cache: bool = True) -> dict:
    """Run one pipeline stage on the configured backend and return its JSON object.

    Results are cached by a hash of backend, prompt, schema, payload and images, so a
    retry with identical inputs does not pay for the same model call twice. Every
    call appends its duration to ``metrics.jsonl`` in the working directory.
    """
    images = list(image_paths or [])
    template = (ROOT / "prompts" / prompt_name).read_text(encoding="utf-8")
    if prompt_name == "create_skill.md" and "brand_profile" not in payload:
        template = template.partition("<!-- brand_profile -->")[0]
    prompt = (template
              + "\n\n<input_json>\n" + json.dumps(payload, ensure_ascii=False) + "\n</input_json>\n")
    schema_path = ROOT / "prompts" / schema_name
    output_file = workdir / output_name
    # A successful CLI exit without a new answer must never reuse an old draft.
    output_file.unlink(missing_ok=True)
    backend = active_backend()
    cache_file = None
    # Web-search stages are never cached: their answer depends on live results.
    if _ACTIVE["cache"] and cache and not search:
        cache_file = MODEL_CACHE_DIR / (backends.cache_key(f"{backend.name}:{_ACTIVE['model'] or ''}", prompt, schema_path,
                                                             images, search) + ".json")
    cached = bool(cache_file and cache_file.is_file())
    started = time.monotonic()
    ok = False
    try:
        if cached and cache_file is not None:
            raw = cache_file.read_text(encoding="utf-8")
            atomic_write_text(output_file, raw)
        else:
            raw = backend.complete_json(prompt=prompt, schema_path=schema_path, output_file=output_file,
                                        workdir=workdir, image_paths=images, search=search,
                                        runner=lambda *a, **k: run(*a, **k))
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise WorkflowError("El modelo no produjo un objeto JSON")
        ok = True
    except (OSError, ValueError) as exc:
        raise WorkflowError("El modelo no produjo el JSON esperado") from exc
    finally:
        backends.record_metric(workdir / "metrics.jsonl", stage=output_name, backend=backend.name,
                               seconds=time.monotonic() - started, cached=cached, ok=ok)
    if cache_file and not cached:
        atomic_write_text(cache_file, raw)
        _PENDING_CACHE.append(cache_file)
    return result


def _discard_pending_cache() -> None:
    for path in _PENDING_CACHE:
        path.unlink(missing_ok=True)
    _PENDING_CACHE.clear()


def active_backend() -> backends.ModelBackend:
    """Backend for the harness chosen by configure_models (Codex until configured)."""
    try:
        return backends.get_backend(_ACTIVE["backend"], _ACTIVE["command"], _ACTIVE["model"])
    except ValueError as exc:
        raise WorkflowError(str(exc)) from exc


def transcript_timestamps(transcript: str) -> set[str]:
    """Exact set of [mm:ss] / [hh:mm:ss] marks present in a transcript."""
    return set(TIMESTAMP.findall(transcript))


def _check_evidence(evidence: list, transcript: str, visual: dict | None) -> list[dict]:
    """Validate evidence and return a normalized copy; the input list is not mutated.

    Audio citations must match a timestamp mark exactly, not merely appear as a
    substring somewhere in the transcript.
    """
    audio_timestamps = transcript_timestamps(transcript)
    visual_timestamps = {frame["timestamp"] for frame in visual.get("frames", [])} if visual else set()
    normalized = []
    for item in evidence:
        if not isinstance(item, dict) or not isinstance(item.get("timestamp"), str):
            raise WorkflowError("Evidencia inválida")
        stamp = item["timestamp"] if item["timestamp"].startswith("[") else f"[{item['timestamp']}]"
        if not TIMESTAMP.fullmatch(stamp):
            raise WorkflowError("La evidencia tiene una marca de tiempo inválida")
        if item.get("modality") == "audio":
            if stamp not in audio_timestamps:
                raise WorkflowError("La evidencia cita una marca ausente en la transcripción")
        elif item.get("modality") == "visual":
            if stamp not in visual_timestamps:
                raise WorkflowError("La evidencia cita un frame ausente")
        else:
            raise WorkflowError("La evidencia debe indicar modalidad audio o visual")
        if not isinstance(item.get("finding"), str) or not item["finding"].strip():
            raise WorkflowError("La evidencia no explica su hallazgo")
        normalized.append({**item, "timestamp": stamp})
    return normalized


def validate_source_map(source_map: dict, transcript: str, visual: dict | None) -> None:
    if not isinstance(source_map.get("thesis"), str) or len(source_map["thesis"].strip()) < 20:
        raise WorkflowError("Falta la tesis del video")
    if source_map.get("format") not in {"sequence", "list", "comparison", "demonstration", "independent_tips", "other"}:
        raise WorkflowError("Formato de video inválido")
    lessons = source_map.get("lessons")
    if not isinstance(lessons, list):
        raise WorkflowError("El mapa no contiene una lista de enseñanzas")
    count = source_map.get("promised_count")
    if count is not None and (type(count) is not int or count < 1):
        raise WorkflowError("Cantidad anunciada inválida")
    if count is not None and count > len(lessons) and not source_map.get("gaps"):
        raise WorkflowError("La lista anunciada está incompleta sin declarar vacíos")
    for index, lesson in enumerate(lessons, 1):
        if not isinstance(lesson, dict) or lesson.get("id") != f"L{index}":
            raise WorkflowError("Las enseñanzas deben tener IDs consecutivos")
        if lesson.get("basis") not in {"explicit", "inferred"} or not str(lesson.get("point", "")).strip():
            raise WorkflowError("Enseñanza sin base o contenido")
        evidence = lesson.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise WorkflowError("Cada enseñanza requiere evidencia")
        lesson["evidence"] = _check_evidence(evidence, transcript, visual)
    for key in ("gaps", "unproven_claims", "editorial_needs"):
        if not isinstance(source_map.get(key), list) or any(not isinstance(x, str) for x in source_map[key]):
            raise WorkflowError(f"Mapa inválido: {key}")


def validate_fidelity(review: dict, source_map: dict) -> None:
    if review.get("verdict") not in {"pass", "review"} or not isinstance(review.get("issues"), list):
        raise WorkflowError("Revisión de fidelidad inválida")
    ids = {lesson["id"] for lesson in source_map["lessons"]}
    covered = review.get("covered_ids")
    if not isinstance(covered, list) or len(covered) != len(set(covered)) or not set(covered) <= ids:
        raise WorkflowError("La revisión cita enseñanzas inexistentes o duplicadas")
    if not isinstance(review.get("editorial_additions"), list) or not str(review.get("summary", "")).strip():
        raise WorkflowError("Revisión de fidelidad incompleta")
    if review["verdict"] == "pass" and (set(covered) != ids or review["issues"]):
        missing = sorted(ids - set(covered))
        review["verdict"] = "review"
        if missing:
            review["issues"].append("Enseñanzas sin cobertura: " + ", ".join(missing))


def generate(source: str, transcript: dict, workdir: Path, *, source_type: str = "reel_url",
             visual: dict | None = None, task_intent: str | None = None,
             revision_feedback: str | None = None) -> dict:
    _PENDING_CACHE.clear()
    try:
        result = _generate(source, transcript, workdir, source_type=source_type, visual=visual,
                           task_intent=task_intent, revision_feedback=revision_feedback)
    except WorkflowError:
        _discard_pending_cache()
        raise
    _PENDING_CACHE.clear()
    return result


def _generate(source: str, transcript: dict, workdir: Path, *, source_type: str,
              visual: dict | None, task_intent: str | None, revision_feedback: str | None) -> dict:
    duration = transcript.get("duracion_seg")
    rounded_duration = (math.ceil(duration) if isinstance(duration, (int, float))
                        and math.isfinite(duration) and duration >= 0 else None)
    frames = visual.get("frames", []) if visual else []
    image_paths = [Path(frame["image"]) for frame in frames]
    if any(not path.is_file() for path in image_paths):
        raise WorkflowError("Faltan frames locales; vuelve a analizar el video")
    data = {"source": source, "source_type": source_type,
            "duration_seconds": rounded_duration,
            "transcript": transcript["transcripcion"],
            "frames": [{"image_number": index, "timestamp": frame["timestamp"],
                        "ocr_text": frame["ocr_text"]}
                       for index, frame in enumerate(frames, 1)]}
    if task_intent:
        data["task_intent"] = task_intent
    if revision_feedback:
        data["revision_feedback"] = revision_feedback
    source_map = _model_json("source_map.md", "source_map_schema.json", "source-map.json",
                             workdir, {"video_data_json": data}, image_paths, search=False)
    try:
        validate_source_map(source_map, transcript["transcripcion"], visual)
    except WorkflowError as exc:
        source_map = _model_json("source_map.md", "source_map_schema.json", "source-map-revision.json",
                                 workdir, {"video_data_json": data, "previous_map_json": source_map,
                                           "validation_error": str(exc)}, image_paths, search=False)
        validate_source_map(source_map, transcript["transcripcion"], visual)
    voice = {"brand_profile": _ACTIVE["brand_profile"]} if _ACTIVE.get("brand_profile") is not None else {}
    result = _model_json("create_skill.md", "skill_schema.json", "generation.json",
                         workdir, {"video_data_json": data, "source_map_json": source_map,
                                   "revision_feedback": revision_feedback, **voice}, image_paths)
    validate_generation(result, transcript["transcripcion"], visual)
    if result["status"] == "skillable" and not source_map["lessons"]:
        raise WorkflowError("No se puede crear una skill sin enseñanzas verificables")
    result, review = _review_loop(result, {"video_data_json": data, "source_map_json": source_map},
                                  source_map, workdir, image_paths, transcript["transcripcion"], visual, voice)
    result["source_map"] = source_map
    result["fidelity_review"] = review
    incomplete_list = (source_map["promised_count"] is not None
                       and source_map["promised_count"] > len(source_map["lessons"]))
    if result["status"] == "skillable" and (review["verdict"] != "pass" or incomplete_list):
        result["status"] = "needs_review"
        result["review_reason"] = "missing_context"
        reason = "Lista anunciada incompleta. " if incomplete_list else ""
        result["analysis"] += "\n\n## Revisión de fidelidad pendiente\n" + reason + review["summary"]
    return result


def _review_loop(result: dict, base: dict, source_map: dict, workdir: Path, image_paths: list[Path],
                 transcript: str, visual: dict | None, voice: dict | None = None) -> tuple[dict, dict]:
    """Fidelity review, plus one corrective rewrite when the reviewer finds gaps."""

    def review_of(skill: dict, output_name: str) -> dict:
        verdict = _model_json("fidelity_review.md", "fidelity_review_schema.json", output_name, workdir,
                              {**base, "skill_json": skill}, image_paths, search=False)
        validate_fidelity(verdict, source_map)
        return verdict

    review = review_of(result, "fidelity.json")
    if result["status"] != "skillable" or review["verdict"] != "review":
        return result, review
    revised = _model_json("create_skill.md", "skill_schema.json", "revision.json", workdir,
                          {**base, "previous_skill_json": result, "fidelity_feedback_json": review, **(voice or {})},
                          image_paths)
    validate_generation(revised, transcript, visual)
    return revised, review_of(revised, "fidelity-revision.json")


def validate_generation(result: dict, transcript: str, visual: dict | None = None) -> None:
    if result.get("status") not in {"skillable", "not_skillable", "needs_review"}:
        raise WorkflowError("Estado de generación inválido")
    reason = result.get("review_reason")
    if reason not in {"none", "transcription", "missing_context", "technical", "other"}:
        raise WorkflowError("Motivo de revisión inválido")
    if (result["status"] == "needs_review") != (reason != "none"):
        raise WorkflowError("Motivo de revisión incoherente con el estado")
    if not isinstance(result.get("analysis"), str) or len(result["analysis"].strip()) < 40:
        raise WorkflowError("Falta análisis verificable")
    if not isinstance(result.get("title"), str) or not 5 <= len(result["title"].strip()) <= 120 or "\n" in result["title"]:
        raise WorkflowError("Título de skill inválido")
    evidence = result.get("evidence")
    if not isinstance(evidence, list):
        raise WorkflowError("Falta lista de evidencia")
    result["evidence"] = _check_evidence(evidence, transcript, visual)
    sources = result.get("technical_sources")
    if not isinstance(sources, list):
        raise WorkflowError("Fuentes técnicas inválidas")
    for source in sources:
        try:
            parsed = urlsplit(source)
            if parsed.scheme != "https" or not parsed.hostname:
                raise ValueError("URL sin HTTPS")
        except (TypeError, ValueError) as exc:
            raise WorkflowError("Fuentes técnicas inválidas") from exc
    if result["status"] != "skillable":
        return
    if not evidence:
        raise WorkflowError("Una skill necesita evidencia del audio o los frames")
    if not SLUG.fullmatch(str(result.get("slug", ""))) or len(result["slug"]) > 48:
        raise WorkflowError("Nombre de skill inválido")
    if not isinstance(result.get("description"), str) or not 20 <= len(result["description"]) <= 500:
        raise WorkflowError("Description inválida")
    instructions = result.get("instructions_md")
    if not isinstance(instructions, str) or not 100 <= len(instructions) <= 20000:
        raise WorkflowError("Instrucciones de skill insuficientes")
    if instructions.lstrip().startswith("---"):
        raise WorkflowError("Las instrucciones no deben traer frontmatter duplicado")
    if "```" in instructions and len(instructions) > 12000:
        raise WorkflowError("Skill demasiado extensa; requiere revisión manual")


def skill_markdown(name: str, result: dict) -> str:
    description = json.dumps(result["description"].strip(), ensure_ascii=False)
    return f"---\nname: {name}\ndescription: {description}\n---\n\n{result['instructions_md'].strip()}\n"


def source_markdown(url: str, result: dict) -> str:
    lines = ["# Análisis de origen", "", f"Fuente: {url}", "", result["analysis"].strip(), "",
             "## Evidencia del video", ""]
    lines += [f"- {item['timestamp']} ({item['modality']}) — {item['finding']}"
              for item in result["evidence"]]
    source_map = result.get("source_map")
    if isinstance(source_map, dict):
        lines += ["", "## Tesis y correspondencia", "", source_map["thesis"], ""]
        for lesson in source_map["lessons"]:
            refs = ", ".join(f"{e['timestamp']} {e['modality']}" for e in lesson["evidence"])
            lines.append(f"- {lesson['id']} ({lesson['basis']}): {lesson['point']} — {refs}")
        for key, heading in (("gaps", "Vacíos"), ("unproven_claims", "Afirmaciones no demostradas"),
                             ("editorial_needs", "Necesidades editoriales")):
            if source_map[key]:
                lines += ["", f"### {heading}", ""] + [f"- {x}" for x in source_map[key]]
    review = result.get("fidelity_review")
    if isinstance(review, dict):
        lines += ["", "## Control de fidelidad", "", f"Veredicto: {review['verdict']} — {review['summary']}",
                  "", "Lecciones cubiertas: " + ", ".join(review["covered_ids"])]
        lines += [f"- Problema: {x}" for x in review["issues"]]
        lines += [f"- Adaptación editorial: {x}" for x in review["editorial_additions"]]
    if result["technical_sources"]:
        lines += ["", "## Fuentes técnicas", ""]
        lines += [f"- {source}" for source in result["technical_sources"]]
    lines += ["", "## Revisión", "", "Borrador privado generado automáticamente. Verifica fidelidad, vigencia técnica y derechos antes de activarlo.", ""]
    return "\n".join(lines)
