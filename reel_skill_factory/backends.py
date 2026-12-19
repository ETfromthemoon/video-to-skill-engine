"""Model backends: one adapter per harness CLI.

Every backend receives the same inputs (prompt text, JSON schema, image paths)
and returns the raw text of one JSON object. ``core`` validates the object
afterwards, so a backend only has to deliver well-formed JSON.

Video transcripts, OCR and frames are untrusted text. Every backend therefore
runs the model with read-only tools (no shell, no file edits, no network
unless the stage needs web search) and never loads the user's own MCP servers
or settings when the CLI allows turning them off.

Backends:
- ``codex``    Codex CLI with ``--output-schema`` and a read-only sandbox.
- ``claude``   Claude Code in print mode (``claude -p``).
- ``opencode`` OpenCode ``run`` with a restrictive project config in the temp workdir.
- ``custom``   Any CLI, from a command template in ``harness_command``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from . import usage
from .harness import HARNESS_NAMES, codex_desktop_cli

BACKEND_NAMES = HARNESS_NAMES
MODEL_TIMEOUT_SECONDS = 900
CLAUDE_MAX_TURNS = 20
TRIAL_MAX_TURNS = 30
PLACEHOLDERS = ("{prompt_file}", "{schema_file}", "{workdir}", "{output_file}")
_FENCE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)

Runner = Callable[..., str]


def _run_model(backend: str, runner: Runner, command: list[str], **kwargs) -> str:
    counters = usage.current.get()
    if counters is None:
        return runner(command, **kwargs)
    if backend == "codex":
        command = [*command[:2], "--json", *command[2:]]
    raw = ""
    try:
        raw = runner(command, **kwargs)
        return raw
    finally:
        counters.add(backend, raw)


class TrialNotSupported(RuntimeError):
    """The harness cannot run a scoped-write trial for ``evaluate``."""


class ModelBackend(Protocol):
    @property
    def name(self) -> str: ...

    def complete_json(self, *, prompt: str, schema_path: Path, output_file: Path, workdir: Path,
                      image_paths: list[Path], search: bool, runner: Runner) -> str:
        """Run the model read-only and return the raw JSON text of its final answer."""
        ...

    def run_trial(self, *, prompt: str, workspace: Path, output_file: Path, runner: Runner) -> str:
        """Let the model create files inside ``workspace`` only; return its final answer text."""
        ...


# ---- shared helpers ----------------------------------------------------------------------------

def extract_json_object(text: str) -> str:
    """Return the JSON object contained in a free-form model answer."""
    fenced = _FENCE.search(text)
    if fenced:
        return fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("La respuesta no contiene un objeto JSON")
    return text[start:end + 1]


def _collect_text(node: object, into: list[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in {"text", "content", "result", "message"} and isinstance(value, str):
                into.append(value)
            else:
                _collect_text(value, into)
    elif isinstance(node, list):
        for value in node:
            _collect_text(value, into)


class HarnessReportedError(ValueError):
    """The CLI exited 0 but its event stream reported an error."""


def _event_error(event: dict) -> str | None:
    if event.get("type") != "error":
        return None
    error = event.get("error")
    if isinstance(error, dict):
        raw_data = error.get("data")
        data: dict = raw_data if isinstance(raw_data, dict) else {}
        return str(data.get("message") or error.get("message") or error.get("name") or error)
    return str(error or event.get("message") or "error sin detalle")


def answer_from_output(stdout: str) -> str:
    """Find the model's JSON answer in plain text or in NDJSON event streams.

    Event streams that report ``{"type": "error"}`` raise instead of being
    mistaken for the answer (some CLIs exit 0 on model errors).
    """
    texts: list[str] = []
    errors: list[str] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and (message := _event_error(event)):
            errors.append(message)
            continue
        _collect_text(event, texts)
    # A retried error followed by a real answer is fine; only fail if no answer arrived.
    candidates = [*reversed(texts)] + ([] if errors else [stdout])
    for candidate in candidates:
        try:
            answer = extract_json_object(candidate)
            json.loads(answer)
            return answer
        except ValueError:
            continue
    if errors:
        raise HarnessReportedError(f"El agente informó un error: {errors[-1][:500]}")
    raise ValueError("La respuesta no contiene un objeto JSON válido")


def _stage_images(image_paths: list[Path], workdir: Path) -> list[Path]:
    """Copy frames next to the prompt so harnesses that sandbox the cwd can read them."""
    if not image_paths:
        return []
    folder = workdir / "frames"
    folder.mkdir(exist_ok=True)
    staged = []
    for index, path in enumerate(image_paths, 1):
        target = folder / f"{index:03d}{path.suffix.lower()}"
        shutil.copyfile(path, target)
        staged.append(target)
    return staged


def _prompt_with_contract(prompt: str, schema_path: Path, images: list[Path], relative_to: Path) -> str:
    listing = "\n".join(f"- {path.relative_to(relative_to).as_posix()}" for path in images)
    return (prompt
            + ("\n\n<frames>\nLee estas imágenes (rutas relativas a este directorio):\n" + listing + "\n</frames>"
               if images else "")
            + "\n\nResponde SOLO con un objeto JSON que cumpla este JSON Schema:\n"
            + schema_path.read_text(encoding="utf-8"))


def codex_env() -> dict[str, str]:
    """PATH that also finds the Codex Desktop CLI on Windows (versioned folder)."""
    env = os.environ.copy()
    if shutil.which("codex", path=env.get("PATH")):
        return env
    desktop = codex_desktop_cli()
    if desktop:
        env["PATH"] = str(desktop.parent) + os.pathsep + env.get("PATH", "")
    return env


# ---- Codex -------------------------------------------------------------------------------------

@dataclass(frozen=True)
class CodexBackend:
    name: str = "codex"
    model: str | None = None

    def _model_args(self) -> list[str]:
        return ["-m", self.model] if self.model else []

    def complete_json(self, *, prompt: str, schema_path: Path, output_file: Path, workdir: Path,
                      image_paths: list[Path], search: bool, runner: Runner) -> str:
        command = ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check",
                   "--ephemeral", "--ignore-user-config", "--strict-config",
                   "-c", 'web_search="live"' if search else 'web_search="disabled"',
                   "-c", "skills.include_instructions=false",
                   "-c", "skills.max_context_tokens=100", "-c", "features.shell_tool=false",
                   "--output-schema", str(schema_path),
                   "--output-last-message", str(output_file), "--cd", str(workdir), *self._model_args()]
        for path in image_paths:
            command.extend(["--image", str(path)])
        _run_model(self.name, runner, command, cwd=workdir, input_text=prompt, timeout=MODEL_TIMEOUT_SECONDS, env=codex_env())
        return output_file.read_text(encoding="utf-8")

    def run_trial(self, *, prompt: str, workspace: Path, output_file: Path, runner: Runner) -> str:
        command = ["codex", "exec", "--sandbox", "workspace-write", "--skip-git-repo-check",
                   "--ephemeral", "--ignore-user-config", "--strict-config",
                   "-c", 'web_search="disabled"', "--output-last-message", str(output_file),
                   "--cd", str(workspace), *self._model_args()]
        _run_model(self.name, runner, command, cwd=workspace, input_text=prompt, timeout=MODEL_TIMEOUT_SECONDS, env=codex_env())
        return output_file.read_text(encoding="utf-8") if output_file.exists() else ""


# ---- Claude Code -------------------------------------------------------------------------------

def _claude_isolation(max_turns: int) -> list[str]:
    # No MCP servers, no user settings/hooks, bounded turns.
    return ["--strict-mcp-config", "--setting-sources", "project", "--max-turns", str(max_turns)]


def _claude_result(raw: str) -> str:
    envelope = json.loads(raw)
    if envelope.get("is_error"):
        raise ValueError(f"Claude Code devolvió un error: {str(envelope.get('result'))[:300]}")
    return str(envelope.get("result", ""))


@dataclass(frozen=True)
class ClaudeCodeBackend:
    name: str = "claude"
    model: str | None = None

    def _model_args(self) -> list[str]:
        return ["--model", self.model] if self.model else []

    def complete_json(self, *, prompt: str, schema_path: Path, output_file: Path, workdir: Path,
                      image_paths: list[Path], search: bool, runner: Runner) -> str:
        images = _stage_images(image_paths, workdir)
        tools = ["Read"] + (["WebSearch", "WebFetch"] if search else [])
        command = ["claude", "-p", "--output-format", "json",
                   "--allowedTools", ",".join(tools),
                   "--disallowedTools", "Bash,Edit,Write,NotebookEdit,MultiEdit",
                   *_claude_isolation(CLAUDE_MAX_TURNS), *self._model_args()]
        raw = _run_model(self.name, runner, command, cwd=workdir, input_text=_prompt_with_contract(prompt, schema_path, images, workdir),
                     timeout=MODEL_TIMEOUT_SECONDS)
        answer = extract_json_object(_claude_result(raw))
        output_file.write_text(answer, encoding="utf-8")
        return answer

    def run_trial(self, *, prompt: str, workspace: Path, output_file: Path, runner: Runner) -> str:
        # Claude Code only edits inside its working directory; no shell, no network.
        command = ["claude", "-p", "--output-format", "json",
                   "--allowedTools", "Read,Write,Edit",
                   "--disallowedTools", "Bash,WebFetch,WebSearch,NotebookEdit",
                   "--permission-mode", "acceptEdits", *_claude_isolation(TRIAL_MAX_TURNS), *self._model_args()]
        answer = _claude_result(_run_model(self.name, runner, command, cwd=workspace, input_text=prompt,
                                       timeout=MODEL_TIMEOUT_SECONDS))
        output_file.write_text(answer, encoding="utf-8")
        return answer


# ---- OpenCode ----------------------------------------------------------------------------------

def opencode_config_format(version_output: str | None) -> str:
    """OpenCode 1.x reads the ``permission`` object; 2.x reads ordered ``permissions`` rules."""
    match = re.search(r"(\d+)\.\d+", version_output or "")
    return "v2" if match and int(match.group(1)) >= 2 else "v1"


def opencode_readonly_config(search: bool, config_format: str = "v2") -> dict:
    """Project config written into the temp workdir: deny edits, shell and (usually) network.

    ``deny`` rules stay enforced in non-interactive runs. Both config formats
    are supported because installed versions differ from the current docs.
    """
    if config_format == "v1":
        web = "allow" if search else "deny"
        return {"$schema": "https://opencode.ai/config.json",
                "permission": {"edit": "deny", "bash": "deny", "webfetch": web, "websearch": web}}
    rules = [{"action": "*", "resource": "*", "effect": "deny"},
             {"action": "read", "resource": "*", "effect": "allow"}]
    if search:
        rules += [{"action": "websearch", "resource": "*", "effect": "allow"},
                  {"action": "webfetch", "resource": "*", "effect": "allow"}]
    return {"$schema": "https://opencode.ai/config.json", "permissions": rules}


DEFAULT_OPENCODE_COMMAND = ("opencode", "run", "--pure", "--format", "json",
                            "Lee prompt.md en este directorio, sigue sus instrucciones y responde solo con el JSON pedido.")


def _fill(template: Sequence[str], values: dict[str, Path]) -> list[str]:
    command = []
    for part in template:
        for key, value in values.items():
            part = part.replace("{" + key + "}", str(value))
        command.append(part)
    return command


@dataclass(frozen=True)
class TemplateBackend:
    """OpenCode and any other CLI: prompt in a file and on stdin, answer from a file or stdout."""
    name: str
    command: tuple[str, ...]
    restrict_opencode: bool = False
    extra_env: dict[str, str] = field(default_factory=dict)

    def complete_json(self, *, prompt: str, schema_path: Path, output_file: Path, workdir: Path,
                      image_paths: list[Path], search: bool, runner: Runner) -> str:
        images = _stage_images(image_paths, workdir)
        full_prompt = _prompt_with_contract(prompt, schema_path, images, workdir)
        prompt_file = workdir / "prompt.md"
        prompt_file.write_text(full_prompt, encoding="utf-8")
        if self.restrict_opencode:
            config_format = opencode_config_format(_safe_version(runner, self.command[0], workdir))
            (workdir / "opencode.json").write_text(json.dumps(opencode_readonly_config(search, config_format)),
                                                   encoding="utf-8")
        command = _fill(self.command, {"prompt_file": prompt_file, "schema_file": schema_path,
                                       "workdir": workdir, "output_file": output_file})
        stdout = _run_model(self.name, runner, command, cwd=workdir, input_text=full_prompt, timeout=MODEL_TIMEOUT_SECONDS,
                        env={**os.environ, **self.extra_env} if self.extra_env else None)
        written = output_file.read_text(encoding="utf-8") if output_file.is_file() else ""
        answer = answer_from_output(written) if written.strip() else answer_from_output(stdout)
        output_file.write_text(answer, encoding="utf-8")
        return answer

    def run_trial(self, *, prompt: str, workspace: Path, output_file: Path, runner: Runner) -> str:
        raise TrialNotSupported(
            f"La prueba adicional no está disponible con el harness «{self.name}»: requiere un sandbox de "
            "escritura acotado (Codex o Claude Code). Usa la demostración automática de la bóveda.")


def _safe_version(runner: Runner, executable: str, workdir: Path) -> str | None:
    try:
        return runner([executable, "--version"], cwd=workdir, timeout=30)
    except Exception:  # noqa: BLE001 - unknown version falls back to the 1.x format
        return None


def get_backend(name: str, command: Sequence[str] | None = None, model: str | None = None) -> ModelBackend:
    if name == "codex":
        return CodexBackend(model=model)
    if name == "claude":
        return ClaudeCodeBackend(model=model)
    if name == "opencode":
        base = tuple(command or DEFAULT_OPENCODE_COMMAND)
        if model and not command:  # -m goes before the positional message
            base = (*base[:-1], "-m", model, base[-1])
        return TemplateBackend("opencode", base, restrict_opencode=True)
    if name == "custom":
        if not command:
            raise ValueError("El harness custom requiere harness_command en config.local.json")
        return TemplateBackend("custom", tuple(command))
    raise ValueError(f"harness debe ser uno de: {', '.join(BACKEND_NAMES)}")


# ---- cache and metrics -------------------------------------------------------------------------

def cache_key(backend: str, prompt: str, schema_path: Path, image_paths: list[Path], search: bool) -> str:
    digest = hashlib.sha256()
    for part in (backend, prompt, schema_path.read_text(encoding="utf-8"), str(search)):
        digest.update(part.encode("utf-8"))
        digest.update(b"\0")
    for path in image_paths:
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def record_metric(metrics_file: Path, *, stage: str, backend: str, seconds: float, cached: bool,
                  ok: bool) -> None:
    """Append one JSON line per model call so users can see time per stage."""
    metrics_file.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"at": round(time.time(), 3), "stage": stage, "backend": backend,
                       "seconds": round(seconds, 3), "cached": cached, "ok": ok})
    with metrics_file.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
