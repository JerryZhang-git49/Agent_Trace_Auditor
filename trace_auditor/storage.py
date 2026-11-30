"""One committed JSON document per trace, stored in SQLite."""

import json
import sqlite3
from pathlib import Path

from .models import Trace


class TraceStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS traces (id TEXT PRIMARY KEY, body TEXT NOT NULL)")

    def save(self, trace: Trace) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute(
                "INSERT INTO traces(id, body) VALUES (?, ?) "
                "ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (trace.trace_id, trace.model_dump_json()),
            )

    def load(self, trace_id: str) -> Trace:
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT body FROM traces WHERE id=?", (trace_id,)).fetchone()
        if row is None:
            raise KeyError(trace_id)
        return Trace.model_validate_json(row[0])

    def export(self, trace_id: str, destination: str | Path) -> None:
        Path(destination).write_text(
            json.dumps(self.load(trace_id).model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
