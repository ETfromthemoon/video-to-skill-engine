"""Loopback-only review controls for the local vault."""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from collections.abc import Callable
from urllib.parse import parse_qs

from .core import ROOT, Config, WorkflowError, configure_models, load_config
from .classify import categories
from .demo import read_demo, skill_revision
from .fsutil import atomic_write_json
from .library import draft_dir
from .lifecycle import activate, evaluate, rename_installed
from .vault import presentation, render_vault
from . import plugins, transitions
from .worker import JOBS_DIR, STATE_DIR, ProcessOptions, load_state, process_inbox, retry_demo, worker_lock
from .repair import WORKFLOW_ID, repair_context, launch_repair as run_repair, redact
import contextlib

DEFAULT_PORT = 8766
MAX_FORM_BYTES = 10_000
MAX_IMAGE_BYTES = 2_000_000
MAX_PREVIEW_CHARS = 60_000
MAX_ACTIVITY_ENTRIES = 200
ITEM_ID = re.compile(r"[A-Za-z0-9_-]+")
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
ACTIONS = {"evaluate": "Evaluando…", "activate": "Activando…",
           "correct": "Corrigiendo borrador y preparando nueva muestra…",
           "repair": "Codex está revisando el problema…", "demo": "Preparando demostración…", "rename": "Cambiando nombre de la skill instalada…",
           "discard": "Descartando…", "archive": "Archivando…", "restore": "Restaurando…",
           "uninstall": "Desinstalando…", "reinstall": "Reinstalando…",
           "plugin-approve": "Aprobando versión del plugin…",
           "plugin-reject-merge": "Separando la skill fusionada…", "plugin-move": "Moviendo skill…"}
MAX_INTENT_CHARS = 500
SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
                    "Referrer-Policy": "no-referrer", "X-Frame-Options": "SAMEORIGIN"}


def allowed_hosts(port: int) -> set[str]:
    """Host headers accepted on every request; anything else is a DNS-rebinding attempt."""
    return {f"127.0.0.1:{port}", f"localhost:{port}"}


class ActivityLog:
    """Bounded, persisted progress messages shown on each vault card.

    Survives restarts (stored next to the job state) and never grows beyond
    ``MAX_ACTIVITY_ENTRIES``; messages from a run interrupted by a restart are
    marked as interrupted instead of staying "in progress" forever.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.busy: set[str] = set()
        self.messages: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {key: ({**value, "text": "Interrumpido al reiniciar la bóveda; vuelve a intentarlo."}
                      if value.get("running") else value)
                for key, value in data.items() if isinstance(value, dict)}

    def _save(self) -> None:
        newest = sorted(self.messages.items(), key=lambda kv: kv[1].get("at", 0))[-MAX_ACTIVITY_ENTRIES:]
        self.messages = dict(newest)
        with contextlib.suppress(OSError):
            atomic_write_json(self.path, self.messages)

    def start(self, item_id: str, text: str) -> bool:
        with self.lock:
            if item_id in self.busy:
                return False
            self.busy.add(item_id)
            self.messages[item_id] = {"text": text, "at": time.time(), "running": True}
            self._save()
            return True

    def finish(self, item_id: str, text: str) -> None:
        with self.lock:
            self.messages[item_id] = {"text": text, "at": time.time(), "running": False}
            self.busy.discard(item_id)
            self._save()

    def texts(self) -> dict[str, str]:
        with self.lock:
            return {key: value.get("text", "") for key, value in self.messages.items()}


@dataclass
class VaultApp:
    config_path: Path
    port: int = DEFAULT_PORT
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    activity: ActivityLog = field(default_factory=lambda: ActivityLog(STATE_DIR / "vault-activity.json"))

    def __post_init__(self) -> None:
        self.config_error = ""
        self.config: Config | None = None
        try:
            self.config = load_config(self.config_path)
            configure_models(self.config)
        except WorkflowError as exc:
            self.config = None
            self.config_error = redact(exc)

    # ---- actions (run in a background thread) -------------------------------------------
    def run_action(self, action: str, item_id: str, form: Callable[[str], str | None]) -> str:
        if action == "repair":
            with worker_lock():
                error = self.config_error
                try:
                    state = load_state()
                except WorkflowError as exc:
                    if item_id != WORKFLOW_ID:
                        raise
                    state, error = {}, redact(exc)
                context = repair_context(ROOT, item_id, state, JOBS_DIR)
                if error:
                    context["workflow_error"] = error
            return run_repair(ROOT, STATE_DIR, item_id, context)
        if self.config is None:
            raise WorkflowError(self.config_error)
        if action == "demo":
            return f"Demostración preparada: {retry_demo(self.config, item_id)}"
        if action == "correct":
            # process_inbox takes the worker lock itself.
            _, failures = process_inbox(self.config_path, ProcessOptions(
                target_id=item_id, refresh_draft=True, feedback=form("feedback"),
                task_intent=(form("intent") or "").strip() or None))
            if failures:
                record = load_state().get(item_id, {})
                raise WorkflowError(record.get("retry_error") or record.get("error") or "No se pudo corregir")
            return "Borrador corregido. Revisa la nueva demostración."
        # Every other action touches the draft, library or state: serialize with the worker.
        with worker_lock():
            if action == "plugin-approve":
                plugins.approve(self.config, form("plugin_id") or "", form("sha256") or "")
                return "Versión del plugin aprobada en tu biblioteca."
            if action == "plugin-reject-merge":
                plugins.reject_merge(self.config, form("plugin_id") or "", item_id)
                return "Fusión rechazada. Revisa la propuesta con la skill separada."
            if action == "plugin-move":
                plugins.move(self.config, item_id, form("category") or "")
                return "Skill movida. Revisa las propuestas de las categorías afectadas."
            if action == "evaluate":
                path = evaluate(self.config, item_id, form("scenario") or "", form("expected") or "")
                return f"Prueba terminada: {path}. Revisa los archivos y el resultado."
            if action == "activate":
                paths = activate(self.config, item_id, accept_gaps=form("accept_gaps") == "1",
                                 name=form("skill_name"), overwrite_local=form("overwrite_local") == "1")
                return "Skill aprobada e instalada localmente: " + ", ".join(map(str, paths))
            if action == "rename":
                paths = rename_installed(self.config, item_id, form("skill_name") or "")
                invocation, label = presentation(self.config)
                return (f"Skill renombrada. Invócala en {label} como "
                        f"{invocation.replace('{name}', form('skill_name') or '')}. Instalada en "
                        + ", ".join(map(str, paths)))
            if action in {"discard", "archive", "restore"}:
                state = getattr(transitions, action)(item_id)
                if action == "discard" and form("plugin_id"):
                    plugins.propose(self.config, form("plugin_id") or "")
                return f"Listo: ahora está {transitions.LABELS[state]}."
            if action == "uninstall":
                paths = transitions.uninstall(self.config, item_id, force=form("force") == "1")
                return "Skill desinstalada; queda guardada en tu biblioteca privada. " + ", ".join(map(str, paths))
            if action == "reinstall":
                paths = transitions.reinstall(self.config, item_id)
                return "Skill reinstalada en " + ", ".join(map(str, paths))
            raise WorkflowError("Acción no disponible")



def validate_form(data: dict[str, list[str]], token: str) -> tuple[str, str, Callable[[str], str | None]]:
    """Return (action, item_id, accessor) or raise ValueError with an HTTP status code."""

    def one(key: str) -> str | None:
        values = data.get(key, [])
        return values[0] if len(values) == 1 else None

    item_id, action = one("item_id"), one("action")
    if (not secrets.compare_digest(one("token") or "", token) or not item_id
            or not ITEM_ID.fullmatch(item_id) or action not in ACTIONS):
        raise ValueError(403)
    if action == "correct" and not 10 <= len((one("feedback") or "").strip()) <= 2000:
        raise ValueError(400)
    if len(one("intent") or "") > MAX_INTENT_CHARS:
        raise ValueError(400)
    if action in {"activate", "rename"}:
        name = one("skill_name") or ""
        if len(name) > 48 or not SKILL_NAME.fullmatch(name):
            raise ValueError(400)
    if ((action in {"plugin-approve", "plugin-reject-merge"} or "plugin_id" in data)
            and one("plugin_id") not in categories() - {"bandeja"}):
        raise ValueError(400)
    if action == "plugin-approve" and not re.fullmatch(r"[a-f0-9]{64}", one("sha256") or ""):
        raise ValueError(400)
    if action == "plugin-move" and one("category") not in categories():
        raise ValueError(400)
    return action, item_id, one


def make_handler(app: VaultApp) -> type[BaseHTTPRequestHandler]:
    hosts = allowed_hosts(app.port)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002 - stdlib signature
            return  # keep private item IDs out of the console

        def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            for key, value in {**SECURITY_HEADERS, **(extra or {})}.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self) -> bool:
            return self.headers.get("Host") in hosts

        def _reject(self, status: int) -> None:
            """Drain a small unread body before an error so the client sees the response.

            Closing a socket with unread data makes Windows reset the connection,
            and the client then gets ConnectionAborted instead of the status code.
            """
            try:
                pending = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                pending = 0
            if 0 < pending <= MAX_FORM_BYTES:
                self.rfile.read(pending)
            self.close_connection = True
            self.send_error(status)

        # ---- GET routes ---------------------------------------------------------------------
        def do_GET(self) -> None:
            if not self._host_ok():
                self.send_error(403)
                return
            for pattern, route in ROUTES:
                match = pattern.fullmatch(self.path)
                if match:
                    try:
                        route(self, *match.groups())
                    except (OSError, ValueError, KeyError, IndexError, TypeError, WorkflowError):
                        self.send_error(404)
                    return
            self.send_error(404)

        def health(self) -> None:
            body = json.dumps({"app": "reel-skill-factory-vault", "pid": os.getpid(), "port": app.port})
            self._send(200, body.encode("utf-8"), "application/json")

        def page(self) -> None:
            invocation, label = presentation(app.config)
            error = app.config_error
            try:
                state = load_state()
            except WorkflowError as exc:
                state, error = {}, redact(exc)
            html = render_vault(state, JOBS_DIR, STATE_DIR, token=app.token, activity=app.activity.texts(),
                                invocation=invocation, harness_label=label, workflow_error=error, config=app.config)
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8", {
                "Content-Security-Policy": "default-src 'none'; img-src 'self'; frame-src 'self'; "
                                           "style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"})

        def motion(self, item_id: str, index: str) -> None:
            if app.config is None:
                raise WorkflowError(app.config_error)
            demo = read_demo(JOBS_DIR / item_id, skill_revision(draft_dir(app.config, item_id) / "SKILL.md"))
            name = (demo or {}).get("motion_screenshots", [])[int(index)]
            if not re.fullmatch(r"motion-[a-f0-9]{16}-[0-2]\.png", name):
                raise ValueError("Captura inválida")
            self._image(JOBS_DIR / item_id / name)

        def demo(self, item_id: str) -> None:
            if app.config is None:
                raise WorkflowError(app.config_error)
            demo = read_demo(JOBS_DIR / item_id, skill_revision(draft_dir(app.config, item_id) / "SKILL.md"))
            html = demo.get("preview_html") if demo else None
            if not isinstance(html, str) or not html or len(html) > MAX_PREVIEW_CHARS:
                raise ValueError("Vista no disponible")
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8", {
                "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; "
                                           "img-src data:; font-src data:"})

        def frame(self, item_id: str) -> None:
            visual = json.loads((JOBS_DIR / item_id / "visual.json").read_text(encoding="utf-8"))
            self._image(Path(visual["frames"][0]["image"]))

        def _image(self, path: Path) -> None:
            image = path.resolve()
            suffix = image.suffix.lower()
            if (not image.is_relative_to(JOBS_DIR.resolve()) or suffix not in {".jpg", ".jpeg", ".png"}
                    or not image.is_file() or image.stat().st_size > MAX_IMAGE_BYTES):
                raise ValueError("Imagen no permitida")
            self._send(200, image.read_bytes(), "image/png" if suffix == ".png" else "image/jpeg")

        # ---- POST /action -------------------------------------------------------------------
        def do_POST(self) -> None:
            if (self.path != "/action" or not self._host_ok()
                    or self.headers.get("Origin") != f"http://{self.headers.get('Host')}"):
                self._reject(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400)
                return
            if length <= 0 or length > MAX_FORM_BYTES:
                self.close_connection = True
                self.send_error(413)
                return
            try:
                data = parse_qs(self.rfile.read(length).decode("utf-8"), strict_parsing=True)
                action, item_id, form = validate_form(data, app.token)
            except UnicodeDecodeError:
                self.send_error(400)
                return
            except ValueError as exc:
                self.send_error(exc.args[0] if exc.args and isinstance(exc.args[0], int) else 400)
                return
            if not app.activity.start(item_id, ACTIONS[action]):
                self.send_error(409)  # body already consumed
                return

            def work() -> None:
                message = "Error inesperado; revisa la consola de la bóveda."
                try:
                    message = app.run_action(action, item_id, form)
                except (WorkflowError, OSError, ValueError) as exc:
                    message = f"Error: {exc}"
                except Exception as exc:  # noqa: BLE001 - never leave the item stuck as busy
                    message = f"Error inesperado ({type(exc).__name__}): {exc}"
                finally:
                    app.activity.finish(item_id, message)

            threading.Thread(target=work, daemon=True).start()
            self._send(303, b"", "text/plain", {"Location": "/"})

    ROUTES: list[tuple[re.Pattern[str], Callable[..., None]]] = [
        (re.compile(r"/health"), Handler.health),
        (re.compile(r"/"), Handler.page),
        (re.compile(r"/motion/([A-Za-z0-9_-]+)/([0-2])"), Handler.motion),
        (re.compile(r"/demo/([A-Za-z0-9_-]+)"), Handler.demo),
        (re.compile(r"/frame/([A-Za-z0-9_-]+)"), Handler.frame),
    ]
    return Handler


class ExclusiveThreadingHTTPServer(ThreadingHTTPServer):
    """Prevent multiple vault processes from sharing a listening port on Windows."""

    allow_reuse_address = False

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(config_path: Path, port: int = DEFAULT_PORT) -> tuple[ThreadingHTTPServer, VaultApp]:
    app = VaultApp(config_path, port)
    server = ExclusiveThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    if port == 0:  # tests: bind an ephemeral port, then accept its real Host header
        app.port = server.server_address[1]
        server.RequestHandlerClass = make_handler(app)
    return server, app


def serve(config_path: Path, port: int = DEFAULT_PORT) -> None:
    server, app = make_server(config_path, port)
    print(f"Bóveda interactiva: http://127.0.0.1:{app.port}/", flush=True)
    server.serve_forever()
