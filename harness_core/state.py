"""Resumable, idempotent run state (persisted as JSON)."""

from __future__ import annotations

import json
from pathlib import Path

from .config import STATE_VERSION
from .tasks import Task


class State:
    def __init__(self, path: Path, data: dict):
        self.path = path
        self.data = data

    @classmethod
    def load(cls, path: Path) -> "State":
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
        else:
            data = {"version": STATE_VERSION, "tasks": {}}
        data.setdefault("tasks", {})
        return cls(path, data)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")

    def record(self, task_id: str) -> dict:
        return self.data["tasks"].setdefault(task_id, {})

    def is_passed(self, task: Task) -> bool:
        rec = self.data["tasks"].get(task.id)
        return bool(
            rec
            and rec.get("status") == "passed"
            and rec.get("content_hash") == task.content_hash
        )

    def status_of(self, task: Task) -> str:
        rec = self.data["tasks"].get(task.id)
        if not rec:
            return "pending"
        if rec.get("content_hash") != task.content_hash:
            return "changed"  # spec edited since last run -> will re-run
        return rec.get("status", "pending")
