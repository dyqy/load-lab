from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class EngineResult:
    exit_code: int
    engine: str
    error: str | None = None
    summary: dict | None = None
    thresholds: list[dict] = field(default_factory=list)
