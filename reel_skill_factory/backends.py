"""Pluggable model backends for the generation pipeline.

Every backend receives the same inputs (prompt text, JSON schema, image paths)
and must return one JSON object. ``core`` validates the object afterwards, so a
backend only needs to deliver well-formed JSON.

Supported backends:
- ``codex``  (default): Codex CLI with ``--output-schema``.
- ``claude``: Claude Code CLI in print mode: read-only tools, no MCP servers,
  no user settings. ``evaluate`` still needs Codex (workspace-write sandbox).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from collections.abc import Callable

BACKEND_NAMES = ("codex", "claude")
MODEL_TIMEOUT_SECONDS = 900
CLAUDE_MAX_TURNS = 20

Runner = Callable[..., str]


class ModelBackend(Protocol):
    @property
    def name(self) -> str: ...

    def complete_json(self, *, prompt: str, schema_path: Path, output_file: Path, workdir: Path,
                      image_paths: list[Path], search: bool, runner: Runner) -> str:
        """Run the model and return the raw JSON text of its final answer."""
        ...


@dataclass(frozen=True)
class CodexBackend:
    name: str = "codex"

    def complete_json(self, *, prompt: str, schema_path: Path, output_file: Path, workdir: Path,
                      image_paths: list[Path], search: bool, runner: Runner) -> str:
        command = ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check",
                   "--ephemeral", "--ignore-user-config", "--strict-config",
                   "-c", 'web_search="live"' if search else 'web_search="disabled"',
                   "-c", "skills.include_instructions=false",
                   "-c", "skills.max_context_tokens=100", "-c", "features.shell_tool=false",
                   "--output-schema", str(schema_path),
                   "--output-last-message", str(output_file), "--cd", str(workdir)]
        for path in image_paths:
            command.extend(["--image", str(path)])
        runner(command, cwd=workdir, input_text=prompt, timeout=MODEL_TIMEOUT_SECONDS)
        return output_file.read_text(encoding="utf-8")


_FENCE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)


def extract_json_object(text: str) -> str:
    """Return the JSON object contained in a free-form model answer."""
    fenced = _FENCE.search(text)
    if fenced:
        return fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("La respuesta no contiene un objeto JSON")
    return text[start:end + 1]


@dataclass(frozen=True)
class ClaudeCodeBackend:
    name: str = "claude"

    def complete_json(self, *, prompt: str, schema_path: Path, output_file: Path, workdir: Path,
                      image_paths: list[Path], search: bool, runner: Runner) -> str:
        schema = schema_path.read_text(encoding="utf-8")
        images = "\n".join(f"- {path}" for path in image_paths)
        full_prompt = (prompt
                       + ("\n\n<frames>\nLee estas imágenes con la herramienta Read:\n" + images + "\n</frames>"
                          if image_paths else "")
                       + "\n\nResponde SOLO con un objeto JSON que cumpla este JSON Schema:\n"
                       + schema)
        tools = ["Read"] + (["WebSearch", "WebFetch"] if search else [])
        # Video text is untrusted: deny write/exec tools explicitly, load no MCP servers,
        # ignore the user's settings/hooks, and bound the number of turns.
        command = ["claude", "-p", "--output-format", "json",
                   "--allowedTools", ",".join(tools),
                   "--disallowedTools", "Bash,Edit,Write,NotebookEdit,MultiEdit",
                   "--strict-mcp-config", "--setting-sources", "project",
                   "--max-turns", str(CLAUDE_MAX_TURNS), "--add-dir", str(workdir)]
        for path in {p.parent for p in image_paths}:
            command.extend(["--add-dir", str(path)])
        raw = runner(command, cwd=workdir, input_text=full_prompt, timeout=MODEL_TIMEOUT_SECONDS)
        envelope = json.loads(raw)
        if envelope.get("is_error"):
            raise ValueError(f"Claude Code devolvió un error: {str(envelope.get('result'))[:300]}")
        answer = extract_json_object(str(envelope.get("result", "")))
        output_file.write_text(answer, encoding="utf-8")
        return answer


def get_backend(name: str) -> ModelBackend:
    if name == "codex":
        return CodexBackend()
    if name == "claude":
        return ClaudeCodeBackend()
    raise ValueError(f"model_backend debe ser uno de: {', '.join(BACKEND_NAMES)}")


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
