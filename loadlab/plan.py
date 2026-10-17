from __future__ import annotations

from dataclasses import dataclass

from loadlab.models import RunConfig


@dataclass(frozen=True)
class Plan:
    stages: tuple[tuple[int, float], ...]
    total_seconds: int
    peak: float
    constant: bool
    explicit_stages: bool

    def as_dict(self) -> dict:
        return {
            "stages": [{"duration_seconds": duration, "target": target} for duration, target in self.stages],
            "total_seconds": self.total_seconds,
            "peak": self.peak,
            "constant": self.constant,
            "explicit_stages": self.explicit_stages,
        }


def build_plan(config: RunConfig) -> Plan:
    explicit = bool(config.stages)
    if explicit:
        stages = tuple((stage.duration_seconds, float(stage.target)) for stage in config.stages or [])
        constant = False
    else:
        peak = float(config.iteration_rate if config.mode == "arrival_rate" else config.virtual_users)
        if config.ramp_up_seconds == 0 and config.ramp_down_seconds == 0 and config.warmup_seconds == 0:
            stages = ((config.duration_seconds, peak),)
            constant = True
        else:
            built: list[tuple[int, float]] = []
            if config.warmup_seconds:
                warm = peak if peak < 1 else float(max(1, round(peak * 0.15)))
                built.append((config.warmup_seconds, warm))
            if config.ramp_up_seconds:
                built.append((config.ramp_up_seconds, peak))
            elif built and built[-1][1] != peak:
                built.append((1, peak))
            built.append((config.duration_seconds, peak))
            if config.ramp_down_seconds:
                built.append((config.ramp_down_seconds, 0))
            stages = tuple(built)
            constant = False
    total = sum(duration for duration, _ in stages)
    peak_value = max((target for _, target in stages), default=0)
    return Plan(stages, total, peak_value, constant, explicit)


def requests_per_iteration(config: RunConfig) -> int:
    if config.workload == "single_request":
        return 1
    produced = [step for step in config.steps if step.action != "wait"]
    return max(1, len(produced))
