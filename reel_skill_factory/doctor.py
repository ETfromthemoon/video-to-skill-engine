from __future__ import annotations

import json

import platform
import shutil
import subprocess
import sys
from pathlib import Path

from .core import Config, WorkflowError, load_config, normalize_source_url
from .harness import detect_harnesses, find_executable, get_profile
from .lifecycle import install_targets


def _tool(name: str) -> str | None:
    suffix = ".exe" if platform.system() == "Windows" else ""
    local = Path(sys.executable).parent / (name + suffix)
    return str(local) if local.is_file() else shutil.which(name)


def _probe(command: list[str], timeout: int = 20) -> bool:
    try:
        return subprocess.run(command, capture_output=True, text=True,
                              timeout=timeout, check=False,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _output(command: list[str], timeout: int = 20) -> str | None:
    try:
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=timeout, check=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _memory_gb() -> float | None:
    system = platform.system()
    try:
        if sys.platform == "win32":
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status.ullTotalPhys / 1024 ** 3
        elif system == "Darwin":
            return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True,
                                               creationflags=0).strip()) / 1024 ** 3
        elif system == "Linux":
            line = next(line for line in Path("/proc/meminfo").read_text().splitlines()
                        if line.startswith("MemTotal:"))
            return int(line.split()[1]) / 1024 ** 2
    except (OSError, ValueError, StopIteration):
        pass
    return None


PING_TIMEOUT_SECONDS = 120


def ping_harness(config: Config) -> tuple[bool, str]:
    """One tiny real call through the same adapter the workflow uses.

    Status commands are not enough: ``claude auth status`` reports a session
    as logged in even after its token was revoked.
    """
    import tempfile

    from .core import configure_models, run
    from .backends import get_backend

    configure_models(config)
    backend = get_backend(config.harness, config.harness_command, config.harness_model)
    schema = Path(__file__).resolve().parent.parent / "prompts" / "evaluate_skill_schema.json"
    prompt = ("Prueba de conexión. No uses herramientas. Devuelve verdict \"pass\", gaps vacío, "
              "summary \"conexión correcta\" y los demás campos que exija el esquema.")
    with tempfile.TemporaryDirectory(prefix="rsf-ping-", ignore_cleanup_errors=True) as temp:
        workdir = Path(temp)
        try:
            raw = backend.complete_json(prompt=prompt, schema_path=schema, output_file=workdir / "ping.json",
                                        workdir=workdir, image_paths=[], search=False,
                                        runner=lambda *a, **k: run(*a, **{**k, "timeout": PING_TIMEOUT_SECONDS}))
            json.loads(raw)
        except (WorkflowError, ValueError, OSError) as exc:
            return False, f"{exc} — revisa la sesión, el modelo o la cuota de tu agente"
    return True, "el agente respondió con JSON válido"


def _check_harness(config: Config | None, report, *, ping: bool = False) -> None:
    """Check only the harness the user chose; nothing here assumes Codex."""
    name = config.harness if config else (detect_harnesses() or ["codex"])[0]
    profile = get_profile(name)
    if name == "custom":
        command = config.harness_command if config else ()
        found = _tool(command[0]) if command else None
        report("OK" if found else "FALTA", "Comando personalizado", found or "revisa harness_command")
    else:
        found = _tool(profile.executable or name) or find_executable(profile.executable or name)
        report("OK" if found else "FALTA", profile.label, found or profile.install_hint)
        if found and name == "codex":
            report("OK" if _probe([found, "login", "status"]) else "FALTA", "Codex login", "usa codex login si falta")
            help_text = _output([found, "exec", "--help"]) or ""
            required = ("--image", "--output-schema", "--ephemeral", "--ignore-user-config", "--strict-config")
            missing = [flag for flag in required if flag not in help_text]
            report("FALTA" if missing else "OK", "Codex compatible",
                   "actualiza Codex CLI; faltan: " + ", ".join(missing) if missing else "opciones del motor disponibles")
        elif found and not _probe([profile.executable or name, "--version"]):
            report("FALTA", f"{profile.label} operativo", profile.install_hint)
    if config is not None and ping:
        ok, detail = ping_harness(config)
        report("OK" if ok else "FALTA", "Respuesta real del modelo", detail)
    if not profile.supports_trial:
        report("REVISAR", "Prueba adicional (evaluate)",
               f"{profile.label} no ofrece un sandbox de escritura acotado; usa la demostración automática")
    others = [n for n in detect_harnesses() if n != name]
    if others:
        report("OK", "Otros agentes detectados", ", ".join(others) + " (cámbialo con harness en config.local.json)")


def diagnose(config_path: Path, *, preinstall: bool = False, sample_url: str | None = None) -> int:
    hard_fail = False

    def report(level: str, label: str, detail: str = "") -> None:
        nonlocal hard_fail
        shown = "INSTALAR" if preinstall and level == "FALTA" else level
        print(f"{shown:7} {label}" + (f": {detail}" if detail else ""))
        if level == "FALTA" and not preinstall:
            hard_fail = True

    report("OK", "Sistema", f"{platform.system()} {platform.release()}")
    if sys.version_info[:2] in {(3, 11), (3, 12)}:
        report("OK", "Python", platform.python_version())
    else:
        report("FALTA", "Python", "se recomienda 3.11 o 3.12 para Whisper")
        hard_fail = True
    memory = _memory_gb()
    if memory is None:
        report("REVISAR", "RAM", "no se pudo medir")
    else:
        report("OK" if memory >= 4 else "REVISAR", "RAM", f"{memory:.1f} GB; con menos de 4 GB usa tiny o transcripción externa")
    free = shutil.disk_usage(config_path.parent).free / 1024 ** 3
    report("OK" if free >= 3 else "REVISAR", "Disco", f"{free:.1f} GB libres; Whisper puede descargar modelos grandes")
    for name in ("ffmpeg", "ffprobe", "yt-dlp", "whisper"):
        found = _tool(name)
        report("OK" if found else "FALTA", name, found or "no encontrado en PATH")
    visual_ready = _probe([sys.executable, "-c",
                           "from watch_skill.watch import watch; import rapidocr"], timeout=30)
    report("OK" if visual_ready else "FALTA", "Watch Skill + OCR",
           "módulos importables" if visual_ready else "repite el instalador")
    from .demo import _browser
    browser = _browser()
    report("OK" if browser else "REVISAR", "Navegador para pruebas de movimiento",
           str(browser) if browser else "instala Edge o Chrome/Chromium para capturar tres estados animados")

    config: Config | None = None
    if config_path.is_file():
        try:
            config = load_config(config_path)
            profile, detail = config.editorial
            report("AVISO" if config.brand_profile and not profile else "OK", "Perfil de marca", detail)
            report("OK", "Carpeta Drive", str(config.inbox_dir))
            report("OK", "Biblioteca privada", str(config.library_dir))
            report("OK", "Whisper de revisión", config.review_whisper_model or "desactivado")
            report("OK", "Límite de frames", str(config.visual_max_frames))
            report("OK", "Agente de código", get_profile(config.harness).label
                   + (" con caché" if config.model_cache else " sin caché"))
            report("OK", "Carpetas de skills", ", ".join(map(str, install_targets(config))))
        except WorkflowError as exc:
            report("FALTA", "Configuración", str(exc))
    else:
        report("REVISAR" if preinstall else "FALTA", "Configuración",
               f"copia config.example.json a {config_path.name} y edita sus valores")

    _check_harness(config, report, ping=not preinstall)

    if sample_url:
        try:
            url, _ = normalize_source_url(sample_url)
            tool = _tool("yt-dlp")
            available = tool is not None and _probe(
                [tool, "--simulate", "--skip-download", "--no-playlist", url], timeout=90)
            report("OK" if available else "REVISAR", "Enlace de video",
                   "metadata accesible" if available else "video inaccesible; puede ser privado o estar bloqueado")
        except WorkflowError as exc:
            report("FALTA", "Enlace de video", str(exc))
    report("REVISAR", "Entrada móvil", "sube un video o un .txt con enlace de Reel, YouTube o TikTok a Drive y confirma que llega a la carpeta")
    return 1 if hard_fail else 0
