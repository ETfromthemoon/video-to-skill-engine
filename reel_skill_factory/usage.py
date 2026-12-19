"""Token counters scoped to a single CLI action."""

import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path


def _usage(raw: str, backend: str) -> dict:
    lines = [raw] if backend == "claude" else reversed(raw.splitlines())
    for line in lines:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict) and isinstance(event.get("usage"), dict):
            return event["usage"]
    return {}


@dataclass
class Usage:
    calls: int = 0
    counts: dict[str, int | None] = field(default_factory=lambda: dict(input=None, cached_input=None, output=None))

    def add(self, backend: str, raw: str) -> None:
        usage = _usage(raw, backend) if backend in ("codex", "claude") else {}
        self.calls += 1
        for key, previous in self.counts.items():
            value = usage.get(key + "_tokens")
            if key == "cached_input" and backend == "claude" and value is None:
                value = usage.get("cache_read_input_tokens")
            if type(value) is not int or value < 0 or (self.calls > 1 and previous is None):
                self.counts[key] = None
            else:
                self.counts[key] = (previous or 0) + value

    def summary(self) -> dict:
        incoming, outgoing = self.counts["input"], self.counts["output"]
        total = incoming + outgoing if incoming is not None and outgoing is not None else None
        return dict(calls=self.calls, **self.counts, total=total)


current: ContextVar[Usage | None] = ContextVar("usage", default=None)


@contextmanager
def collect() -> Iterator[Usage]:
    usage = Usage()
    token = current.set(usage)
    try:
        yield usage
    finally:
        current.reset(token)


def record(path: Path, response: dict) -> None:
    entry = {key: response[key] for key in ("item_id", "action", "ok", "usage")}
    entry["at"] = datetime.now(UTC).isoformat()
    line = (json.dumps(entry) + "\n").encode("utf-8")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("ab", buffering=0) as log:
            if log.write(line) != len(line):
                raise OSError("escritura incompleta")
    except OSError as exc:
        print(f"No se pudo registrar el uso en {path}: {exc}", file=sys.stderr)
