from __future__ import annotations

import time

import psutil


class ResourceSampler:
    """Samples CPU without sharing psutil's global cpu_percent baseline."""

    def __init__(self) -> None:
        self._last_cpu = psutil.cpu_times()
        self._last_at = time.monotonic()
        self._proc_cpu: dict[int, tuple[float, float]] = {}
        self.cores = psutil.cpu_count(logical=True) or 1

    def sample(self, pids: list[int] | None = None) -> dict:
        now = time.monotonic()
        current = psutil.cpu_times()
        elapsed = max(0.001, now - self._last_at)
        total_delta = _total(current) - _total(self._last_cpu)
        idle_delta = float(current.idle) - float(self._last_cpu.idle)
        cpu = 0.0 if total_delta <= 0 else max(0.0, min(100.0, 100.0 * (1 - idle_delta / total_delta)))
        self._last_cpu = current
        self._last_at = now
        memory = psutil.virtual_memory()
        engine_cpu = 0.0
        engine_rss = 0
        seen: set[int] = set()
        for pid in pids or []:
            try:
                parent = psutil.Process(pid)
                processes = [parent, *parent.children(recursive=True)]
            except psutil.Error:
                continue
            for process in processes:
                if process.pid in seen:
                    continue
                seen.add(process.pid)
                try:
                    times = process.cpu_times()
                    used = float(times.user) + float(times.system)
                    rss = process.memory_info().rss
                except psutil.Error:
                    continue
                previous, _ = self._proc_cpu.get(process.pid, (used, now))
                engine_cpu += max(0.0, used - previous) / elapsed
                self._proc_cpu[process.pid] = (used, now)
                engine_rss += rss
        engine_percent = max(0.0, min(100.0, 100.0 * engine_cpu / self.cores))
        return {
            "cpu_percent": round(cpu, 1),
            "memory_percent": round(memory.percent, 1),
            "memory_used_mb": round(memory.used / 1048576),
            "memory_total_mb": round(memory.total / 1048576),
            "engine_cpu_percent_of_machine": round(engine_percent, 1),
            "engine_memory_mb": round(engine_rss / 1048576, 1),
            "cpu_count": self.cores,
        }


def _total(times: psutil._common.scputimes) -> float:
    return float(sum(times))
