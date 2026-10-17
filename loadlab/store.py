from __future__ import annotations

import json
import os
import re
from pathlib import Path

RUN_ID = re.compile(r"^\d{8}-\d{6}-[a-f0-9]{6}$")


class Store:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.runs = self.root / "runs"
        self.runs.mkdir(parents=True, exist_ok=True)

    def directory(self, run_id: str) -> Path:
        if not RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid run id.")
        return self.runs / run_id

    def save(self, run: dict) -> None:
        folder = self.directory(run["id"])
        folder.mkdir(parents=True, exist_ok=True)
        _atomic(folder / "run.json", run)

    def load(self, run_id: str) -> dict | None:
        path = self.directory(run_id) / "run.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def list_runs(self) -> list[dict]:
        found: list[dict] = []
        if not self.runs.is_dir():
            return found
        for folder in self.runs.iterdir():
            path = folder / "run.json"
            if not path.is_file():
                continue
            try:
                found.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
        found.sort(key=lambda item: item.get("started_at") or item.get("created_at") or "", reverse=True)
        return found

    def baseline_id(self) -> str | None:
        path = self.root / "baseline.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8")).get("run_id")
        except (OSError, json.JSONDecodeError):
            return None

    def set_baseline(self, run_id: str) -> None:
        self.directory(run_id)
        _atomic(self.root / "baseline.json", {"run_id": run_id})

    def append_log(self, run_id: str, lines: list[str]) -> None:
        if not lines:
            return
        folder = self.directory(run_id)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "log.txt").open("a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(line.rstrip() + "\n")


def brief(run: dict) -> dict:
    metrics = run.get("summary") or run.get("live") or {}
    latency = metrics.get("latency_ms") or {}
    config = run.get("config") or {}
    return {
        "id": run.get("id"),
        "label": config.get("label") or "",
        "status": run.get("status"),
        "engine": run.get("engine"),
        "target_url": config.get("target_url"),
        "preset": config.get("preset"),
        "started_at": run.get("started_at"),
        "ended_at": run.get("ended_at"),
        "demo": bool(run.get("demo")),
        "http_rps": metrics.get("http_rps"),
        "p95_ms": latency.get("p95"),
        "error_rate": _error_rate(metrics),
    }


def _error_rate(metrics: dict) -> float | None:
    requests = metrics.get("http_requests") or 0
    if not requests:
        return None
    return round((metrics.get("http_failures") or 0) / requests, 4)


def _atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(temporary, path)
