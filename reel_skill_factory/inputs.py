"""Read stable files from a synced Drive inbox without trusting their names."""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .core import WorkflowError, find_reel_url


VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
MAX_VIDEO_BYTES = 500 * 1024 * 1024
MIN_INTENT_CHARS = 3
MAX_INTENT_CHARS = 500
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_task_intent(value: str | None) -> str | None:
    """Normalize what the user wants the skill for; None when absent or unusable."""
    if not value:
        return None
    text = re.sub(r"\s+", " ", _CONTROL.sub(" ", value)).strip()
    if len(text) < MIN_INTENT_CHARS:
        return None
    if len(text) > MAX_INTENT_CHARS:
        raise WorkflowError(f"La intención admite hasta {MAX_INTENT_CHARS} caracteres")
    return text


def task_intent_from_text(text: str, source_url: str) -> str | None:
    """The lines after the one holding the video link describe what the skill is for.

    Example ``.txt``::

        https://www.instagram.com/reel/ABC123/
        Quiero una skill para rediseñar paneles de administración existentes
    """
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if _URL_IN_LINE.search(line) and (source_url in line or _same_link(line, source_url)):
            rest = [value for value in lines[index + 1:] if value.strip() and not _URL_IN_LINE.search(value)]
            return clean_task_intent(" ".join(rest))
    return None


_URL_IN_LINE = re.compile(r"https?://", re.IGNORECASE)


def _same_link(line: str, source_url: str) -> bool:
    try:
        return find_reel_url(line)[0] == source_url
    except WorkflowError:
        return False


def rename_input(path: Path, title: str, item_id: str) -> Path:
    """Use the analyzed title while retaining the extension and stable identity."""
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', ' ', title)
    title = re.sub(r'\s+', ' ', title).strip(' .')[:90].rstrip(' .')
    if not title or not path.is_file() or path.is_symlink():
        return path
    # The stable ID keeps different videos with the same title distinguishable.
    suffix = hashlib.sha256(item_id.encode('utf-8')).hexdigest()[:8]
    target = path.with_name(f'{title} - {suffix}{path.suffix}')
    if target == path or target.exists():
        return path
    path.rename(target)
    return target


@dataclass(frozen=True)
class InboxItem:
    item_id: str
    filename: str
    media: str
    source: str
    source_type: str
    task_intent: str | None = None


def inbox_files(folder: Path) -> list[Path]:
    return sorted(item for item in folder.iterdir()
                  if item.is_file() and not item.is_symlink()
                  and item.suffix.lower() in VIDEO_EXTENSIONS | {".txt"})


def read_inbox_item(item: Path, *, now: float | None = None) -> InboxItem | None:
    """Return None while Drive may still be writing a new file."""
    metadata = item.stat()
    age = (time.time() if now is None else now) - metadata.st_mtime
    if age < (10 if item.suffix.lower() == ".txt" else 30) or metadata.st_size == 0:
        return None
    if item.suffix.lower() == ".txt":
        if metadata.st_size > 16_384:
            raise WorkflowError("El archivo de entrada supera 16 KB")
        text = item.read_text(encoding="utf-8")
        source, item_id = find_reel_url(text)
        return InboxItem(item_id, item.name, source, source, "reel_url", task_intent_from_text(text, source))

    if metadata.st_size > MAX_VIDEO_BYTES:
        raise WorkflowError("El video supera 500 MB")
    digest = hashlib.sha256()
    with item.open("rb") as video:
        for chunk in iter(lambda: video.read(1024 * 1024), b""):
            digest.update(chunk)
    current = item.stat()
    if current.st_size != metadata.st_size or current.st_mtime_ns != metadata.st_mtime_ns:
        return None
    source = ("Video local aportado por el usuario "
              f"(SHA-256: {digest.hexdigest()}; archivo no incluido en el repositorio)")
    return InboxItem(f"video-{digest.hexdigest()[:16]}", item.name, str(item), source, "local_video")
