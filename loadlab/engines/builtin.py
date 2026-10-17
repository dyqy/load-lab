from __future__ import annotations

import threading
import time
from queue import Queue

from loadlab.engines.base import EngineResult
from loadlab.metrics import MetricAccumulator
from loadlab.models import RunConfig
from loadlab.netpolicy import parse_allow_entry, parse_http_url
from loadlab.plan import Plan
from loadlab.traffic import make_client, run_iteration


class BuiltinSession:
    """Small in-process HTTP engine used when k6 is not selected."""

    engine_name = "builtin"

    def __init__(self, config: RunConfig, plan: Plan) -> None:
        self.config = config
        self.plan = plan
        self.acc = MetricAccumulator()
        self.stop_event = threading.Event()
        self.done = threading.Event()
        self.error: str | None = None
        self.started = time.monotonic()
        self._threads: list[threading.Thread] = []
        parsed = parse_http_url(config.target_url)
        if parsed is None:
            raise ValueError("Target URL is not valid.")
        self._port = parsed.port
        self._entries = [parse_allow_entry(item) for item in config.allowed_hosts]
        self._prefixes = list(config.allowed_path_prefixes)

    def start(self) -> None:
        self.started = time.monotonic()
        supervisor = threading.Thread(target=self._supervise, name="loadlab-builtin", daemon=True)
        supervisor.start()
        self._threads.append(supervisor)

    def poll(self) -> dict:
        elapsed = time.monotonic() - self.started
        current = _level_at(elapsed, self.plan.stages, self.plan.constant)
        if self.config.mode == "concurrency":
            self.acc.set_vus(current if elapsed < self.plan.total_seconds else 0)
        return self.acc.snapshot(elapsed)

    def stop(self) -> None:
        self.stop_event.set()

    def finished(self) -> bool:
        return self.done.is_set()

    def wait(self, timeout: float) -> None:
        self.done.wait(timeout)

    def result(self) -> EngineResult:
        self.wait(20)
        code = 1 if self.error else 0
        return EngineResult(exit_code=code, engine=self.engine_name, error=self.error)

    def pids(self) -> list[int]:
        return []

    def drain_logs(self) -> list[str]:
        return []

    def _supervise(self) -> None:
        try:
            if self.config.mode == "arrival_rate":
                self._run_arrival()
            else:
                self._run_closed()
        except Exception as exc:  # noqa: BLE001 - keep the run and report the failure
            self.error = f"Built-in engine failed: {exc}"
        finally:
            self.done.set()

    def _run_closed(self) -> None:
        peak = max(1, int(round(self.plan.peak)))
        workers = [
            threading.Thread(target=self._closed_worker, args=(index,), daemon=True) for index in range(peak)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

    def _closed_worker(self, index: int) -> None:
        client = make_client(self.config)
        try:
            while not self.stop_event.is_set():
                elapsed = time.monotonic() - self.started
                if elapsed >= self.plan.total_seconds:
                    return
                if index < _level_at(elapsed, self.plan.stages, self.plan.constant):
                    self._once(client)
                else:
                    time.sleep(0.05)
        finally:
            client.close()

    def _run_arrival(self) -> None:
        workers = max(1, int(self.config.virtual_users))
        pool = _VuPool(workers, self._once, self.stop_event, self.config)
        self.acc.set_vus(workers)
        next_at = time.monotonic()
        try:
            while not self.stop_event.is_set():
                elapsed = time.monotonic() - self.started
                if elapsed >= self.plan.total_seconds:
                    return
                rate = _level_at(elapsed, self.plan.stages, self.plan.constant)
                if rate <= 0:
                    time.sleep(0.05)
                    next_at = time.monotonic()
                    continue
                interval = 1.0 / rate
                now = time.monotonic()
                if now < next_at:
                    time.sleep(min(0.05, next_at - now))
                    continue
                if next_at < now - 0.25:
                    missed = int((now - next_at) / interval)
                    for _ in range(max(0, missed)):
                        self.acc.add_drop(int(elapsed))
                    next_at = now
                if not pool.try_dispatch():
                    self.acc.add_drop(int(elapsed))
                next_at += interval
        finally:
            pool.close()

    def _once(self, client) -> None:
        run_iteration(
            client,
            self.config,
            self.acc,
            self._entries,
            self._prefixes,
            self._port,
            self.started,
            self.stop_event,
        )


class _VuPool:
    def __init__(self, workers: int, fn, stop_event: threading.Event, config: RunConfig) -> None:
        self.fn = fn
        self.stop_event = stop_event
        self.config = config
        self.idle = workers
        self.lock = threading.Lock()
        self.jobs: Queue = Queue()
        self.threads = [threading.Thread(target=self._loop, daemon=True) for _ in range(workers)]
        for thread in self.threads:
            thread.start()

    def _loop(self) -> None:
        client = make_client(self.config)
        try:
            while True:
                job = self.jobs.get()
                if job is None:
                    return
                try:
                    if not self.stop_event.is_set():
                        self.fn(client)
                finally:
                    with self.lock:
                        self.idle += 1
        finally:
            client.close()

    def try_dispatch(self) -> bool:
        with self.lock:
            if self.idle <= 0:
                return False
            self.idle -= 1
        self.jobs.put(True)
        return True

    def close(self) -> None:
        for _ in self.threads:
            self.jobs.put(None)
        for thread in self.threads:
            thread.join(timeout=5)


def _level_at(elapsed: float, stages: tuple[tuple[int, float], ...], constant: bool) -> float:
    if not stages:
        return 0
    if constant:
        return stages[0][1] if elapsed < stages[0][0] else 0
    cursor = 0.0
    previous = 0.0
    for duration, target in stages:
        if elapsed <= cursor + duration:
            fraction = 0 if duration <= 0 else (elapsed - cursor) / duration
            return previous + (target - previous) * fraction
        cursor += duration
        previous = target
    return 0
