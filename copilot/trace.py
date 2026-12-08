"""JSON trace lines for node transitions and policy blocks (FR16).

One line per event in settings.trace_path. Lines carry ids, counts and short
reasons only; prompt text and row data are never written here.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class Tracer:
    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self.lines: list[dict[str, Any]] = []  # in-memory copy, for tests and demo scripts

    def emit(self, event: str, **fields: Any) -> dict[str, Any]:
        line = {"ts": datetime.now(UTC).isoformat(timespec="milliseconds"), "event": event, **fields}
        self.lines.append(line)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as f:
                f.write(json.dumps(line, default=str) + "\n")
        return line
