"""Shared vault corrections."""

import re
from pathlib import Path

from . import worker
from .core import WorkflowError
from .repair import redact

ITEM_ID = re.compile(r"[A-Za-z0-9_-]+")


class CorrectionError(WorkflowError):
    def __init__(self, record: dict):
        super().__init__(record.get("retry_error") or record.get("error") or "No se pudo corregir")
        self.status = record.get("status")


def correct(config_path: Path, item_id: str, feedback: str | None, intent: str | None = None,
            *, no_wait: bool = False) -> str:
    _, failures = worker.process_inbox(config_path, worker.ProcessOptions(
        target_id=item_id, refresh_draft=True, feedback=feedback,
        task_intent=(intent or "").strip() or None, no_wait=no_wait))
    if failures:
        raise CorrectionError(worker.load_state().get(item_id, {}))
    return "Borrador corregido. Revisa la nueva demostración."


def public_error(exc: Exception) -> str:
    message = redact(exc)
    # Paths can contain spaces. Omit the rest of the line from the first path.
    return re.sub(r"(?:[A-Za-z]:[\\/]|[\\/]|\.{1,2}[\\/]).*", "[ruta omitida]", message)
