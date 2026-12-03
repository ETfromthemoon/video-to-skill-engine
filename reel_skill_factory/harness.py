"""Harness profiles: which coding agent the user runs and how to talk to it.

A profile answers four questions for one harness (Codex, Claude Code, OpenCode,
or any other CLI through the ``custom`` profile):

1. which executable runs the model without a UI (see ``backends``),
2. whether it can run the optional ``evaluate`` trial with scoped write access,
3. where approved skills must be copied so the harness discovers them,
4. how a person invokes an installed skill, so the vault shows the right hint.

Every skill is written in the open Agent Skills format (``SKILL.md`` with
``name`` and ``description`` frontmatter), which all these harnesses read.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

HARNESS_NAMES = ("codex", "claude", "opencode", "custom")


def _xdg_config() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


@dataclass(frozen=True)
class HarnessProfile:
    name: str
    label: str
    executable: str | None
    skill_dirs: tuple[Path, ...]
    invocation: str  # format string with {name}
    supports_trial: bool
    install_hint: str


def profiles() -> dict[str, HarnessProfile]:
    """Profiles are built on demand so HOME/XDG overrides (and tests) are honoured."""
    home = Path.home()
    return {
        "codex": HarnessProfile(
            "codex", "Codex", "codex",
            # ~/.agents/skills is the documented location; ~/.codex/skills keeps older installs working.
            (home / ".agents" / "skills", home / ".codex" / "skills"),
            "${name}", True, "Instala Codex CLI e inicia sesión con: codex login"),
        "claude": HarnessProfile(
            "claude", "Claude Code", "claude",
            (home / ".claude" / "skills",),
            "/{name}", True, "Instala Claude Code y ejecuta claude una vez para iniciar sesión"),
        "opencode": HarnessProfile(
            "opencode", "OpenCode", "opencode",
            (_xdg_config() / "opencode" / "skills",),
            "@{name}", False, "Instala OpenCode y configura un proveedor con: opencode auth login"),
        "custom": HarnessProfile(
            "custom", "Harness personalizado", None,
            (home / ".agents" / "skills",),
            "{name}", False, "Define harness_command en config.local.json"),
    }


def get_profile(name: str) -> HarnessProfile:
    try:
        return profiles()[name]
    except KeyError as exc:
        raise ValueError(f"harness debe ser uno de: {', '.join(HARNESS_NAMES)}") from exc


def codex_desktop_cli() -> Path | None:
    """Codex Desktop on Windows keeps its CLI in a versioned folder that is not on PATH."""
    if os.name != "nt":
        return None
    root = Path(os.environ.get("LOCALAPPDATA", "")) / "OpenAI" / "Codex" / "bin"
    candidates = sorted(root.glob("*/codex.exe"), key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0] if candidates else None


def find_executable(name: str) -> str | None:
    """Locate a harness CLI: PATH first, then known per-app install folders."""
    found = shutil.which(name)
    if found:
        return found
    if name == "codex":
        desktop = codex_desktop_cli()
        return str(desktop) if desktop else None
    return None


def detect_harnesses() -> list[str]:
    """Harnesses whose CLI is installed, in a stable preference order."""
    return [name for name, profile in profiles().items()
            if profile.executable and find_executable(profile.executable)]


def skill_dirs(harness: str, override: tuple[Path, ...] = ()) -> list[Path]:
    """Install targets: the user's explicit list, else the harness defaults."""
    return list(override) if override else list(get_profile(harness).skill_dirs)


def invocation(harness: str, skill_name: str, override: str | None = None) -> str:
    template = override or get_profile(harness).invocation
    return template.replace("{name}", skill_name)
