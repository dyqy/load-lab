from __future__ import annotations

import json
import math
import random
import threading
from collections import Counter
from datetime import datetime

TIMEOUT_CODES = {1050, 1211}
CONNECTION_CODES = set(range(1000, 1400)) - TIMEOUT_CODES


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (pct / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def _bucket() -> dict:
    return {"requests": 0, "failures": 0, "durations": [], "iterations": 0, "dropped": 0}


class MetricAccumulator:
    """Aggregates HTTP observations from k6's NDJSON stream or the built-in engine."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.durations: list[float] = []
        self._seen = 0
        self.http_requests = 0.0
        self.http_failures = 0.0
        self.timeouts = 0
        self.connection_errors = 0
        self.status_codes: Counter[str] = Counter()
        self.iterations = 0.0
        self.dropped = 0.0
        self.bytes_sent = 0.0
        self.bytes_recv = 0.0
        self.checks_passed = 0
        self.checks_failed = 0
        self.failed_checks: Counter[str] = Counter()
        self.journey_pass = 0.0
        self.journey_fail = 0.0
        self.vus = 0.0
        self.vus_max = 0.0
        self.buckets: dict[int, dict] = {}
        self.t0: datetime | None = None
        self._buffer = ""
        self._offset = 0

    def add_http(
        self,
        *,
        duration_ms: float,
        status: int,
        failed: bool,
        timeout: bool = False,
        connection: bool = False,
        bytes_recv: int = 0,
        bytes_sent: int = 0,
        second: int = 0,
        check_ok: bool | None = None,
        check_name: str | None = None,
    ) -> None:
        with self._lock:
            self.http_requests += 1
            self.bytes_recv += bytes_recv
            self.bytes_sent += bytes_sent
            self._remember_duration(duration_ms)
            if status:
                self.status_codes[str(status)] += 1
            if failed:
                self.http_failures += 1
            if timeout:
                self.timeouts += 1
            if connection:
                self.connection_errors += 1
            if check_ok is True:
                self.checks_passed += 1
            elif check_ok is False:
                self.checks_failed += 1
                self.failed_checks[check_name or "check"] += 1
            bucket = self.buckets.setdefault(max(0, second), _bucket())
            bucket["requests"] += 1
            bucket["durations"].append(duration_ms)
            if failed:
                bucket["failures"] += 1

    def add_iteration(self, second: int, failed_journey: bool | None = None) -> None:
        with self._lock:
            self.iterations += 1
            bucket = self.buckets.setdefault(max(0, second), _bucket())
            bucket["iterations"] += 1
            if failed_journey is True:
                self.journey_fail += 1
            elif failed_journey is False:
                self.journey_pass += 1

    def add_drop(self, second: int) -> None:
        with self._lock:
            self.dropped += 1
            bucket = self.buckets.setdefault(max(0, second), _bucket())
            bucket["dropped"] += 1

    def set_vus(self, value: float) -> None:
        with self._lock:
            self.vus = value
            self.vus_max = max(self.vus_max, value)

    def add_k6_point(self, metric: str, when: datetime, value: float, tags: dict | None) -> None:
        if "{" in metric:
            return
        tags = tags or {}
        with self._lock:
            if self.t0 is None:
                self.t0 = when
            second = max(0, int((when - self.t0).total_seconds()))
            bucket = self.buckets.setdefault(second, _bucket())
            if metric == "http_reqs":
                self.http_requests += value
                bucket["requests"] += value
                status = tags.get("status")
                if status:
                    self.status_codes[str(status)] += 1
            elif metric == "http_req_failed":
                self.http_failures += value
                bucket["failures"] += value
                self._count_error_code(tags.get("error_code"))
            elif metric == "http_req_duration":
                self._remember_duration(value)
                bucket["durations"].append(value)
            elif metric == "iterations":
                self.iterations += value
                bucket["iterations"] += value
            elif metric == "dropped_iterations":
                self.dropped += value
                bucket["dropped"] += value
            elif metric == "data_received":
                self.bytes_recv += value
            elif metric == "data_sent":
                self.bytes_sent += value
            elif metric == "checks":
                if value:
                    self.checks_passed += 1
                else:
                    self.checks_failed += 1
                    self.failed_checks[str(tags.get("check") or "check")] += 1
            elif metric == "vus":
                self.vus = value
                self.vus_max = max(self.vus_max, value)
            elif metric == "journey_passes":
                self.journey_pass += value
            elif metric == "journey_failures":
                self.journey_fail += value

    def consume_ndjson(self, text_chunk: str) -> None:
        self._buffer += text_chunk
        lines = self._buffer.split("\n")
        self._buffer = lines.pop() if lines else ""
        for line in lines:
            self._consume_line(line)

    def finish_ndjson(self) -> None:
        if self._buffer.strip():
            self._consume_line(self._buffer)
            self._buffer = ""

    def snapshot(self, elapsed: float | None = None) -> dict:
        with self._lock:
            elapsed_value = elapsed if elapsed is not None else (max(self.buckets) + 1 if self.buckets else 0)
            latency = {
                "avg": (sum(self.durations) / len(self.durations)) if self.durations else None,
                "med": percentile(self.durations, 50),
                "min": min(self.durations) if self.durations else None,
                "max": max(self.durations) if self.durations else None,
                "p90": percentile(self.durations, 90),
                "p95": percentile(self.durations, 95),
                "p99": percentile(self.durations, 99),
            }
            latest_second = max(self.buckets) if self.buckets else 0
            latest = self.buckets.get(latest_second) or _bucket()
            safe_elapsed = max(elapsed_value, 0.001)
            return {
                "elapsed_seconds": round(elapsed_value, 2),
                "http_requests": int(round(self.http_requests)),
                "http_failures": int(round(self.http_failures)),
                "http_rps": round(self.http_requests / safe_elapsed, 3),
                "window_rps": round(float(latest["requests"]), 3),
                "iterations": int(round(self.iterations)),
                "iteration_rps": round(self.iterations / safe_elapsed, 3),
                "dropped_iterations": int(round(self.dropped)),
                "timeouts": self.timeouts,
                "connection_errors": self.connection_errors,
                "status_codes": dict(sorted(self.status_codes.items())),
                "latency_ms": {key: _round(value) for key, value in latency.items()},
                "checks_passed": self.checks_passed,
                "checks_failed": self.checks_failed,
                "failed_checks": dict(self.failed_checks),
                "journeys_passed": int(round(self.journey_pass)),
                "journeys_failed": int(round(self.journey_fail)),
                "bytes_sent": int(round(self.bytes_sent)),
                "bytes_received": int(round(self.bytes_recv)),
                "vus": int(round(self.vus)),
                "vus_max": int(round(self.vus_max)),
            }

    def _remember_duration(self, value: float) -> None:
        self._seen += 1
        if len(self.durations) < 250_000:
            self.durations.append(value)
            return
        slot = random.randrange(self._seen)
        if slot < len(self.durations):
            self.durations[slot] = value

    def _count_error_code(self, raw: object) -> None:
        try:
            code = int(raw or 0)
        except (TypeError, ValueError):
            return
        if code in TIMEOUT_CODES:
            self.timeouts += 1
        elif code in CONNECTION_CODES:
            self.connection_errors += 1

    def _consume_line(self, line: str) -> None:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        if event.get("type") != "Point":
            return
        data = event.get("data") or {}
        metric = event.get("metric") or ""
        try:
            when = datetime.fromisoformat(str(data.get("time")).replace("Z", "+00:00"))
            value = float(data.get("value") or 0)
        except (TypeError, ValueError):
            return
        self.add_k6_point(metric, when, value, data.get("tags") or {})


def overlay_k6_summary(snapshot: dict, summary: dict) -> dict:
    metrics = summary.get("metrics") or {}
    if not isinstance(metrics, dict):
        return snapshot

    def values(name: str) -> dict:
        metric = metrics.get(name)
        if isinstance(metric, dict) and isinstance(metric.get("values"), dict):
            return metric["values"]
        return {}

    requests = values("http_reqs")
    if requests.get("count") is not None:
        snapshot["http_requests"] = int(round(float(requests["count"])))
    if requests.get("rate") is not None:
        snapshot["http_rps"] = round(float(requests["rate"]), 3)
    durations = values("http_req_duration")
    if durations:
        snapshot["latency_ms"] = {
            "avg": _round(durations.get("avg")),
            "med": _round(durations.get("med")),
            "min": _round(durations.get("min")),
            "max": _round(durations.get("max")),
            "p90": _round(durations.get("p(90)")),
            "p95": _round(durations.get("p(95)")),
            "p99": _round(durations.get("p(99)")),
        }
    failed = values("http_req_failed")
    # k6 Rate summary: `rate` is the share of non-zero samples, `passes` counts those
    # samples, and `fails` counts the zeros. For http_req_failed a non-zero sample is a
    # failed request, so the failure count is `passes`, not `fails`.
    if failed.get("passes") is not None:
        snapshot["http_failures"] = int(round(float(failed["passes"])))
    elif failed.get("rate") is not None and snapshot.get("http_requests"):
        snapshot["http_failures"] = int(round(float(failed["rate"]) * snapshot["http_requests"]))
    iterations = values("iterations")
    if iterations.get("count") is not None:
        snapshot["iterations"] = int(round(float(iterations["count"])))
    if iterations.get("rate") is not None:
        snapshot["iteration_rps"] = round(float(iterations["rate"]), 3)
    dropped = values("dropped_iterations")
    if dropped.get("count") is not None:
        snapshot["dropped_iterations"] = int(round(float(dropped["count"])))
    received = values("data_received")
    if received.get("count") is not None:
        snapshot["bytes_received"] = int(round(float(received["count"])))
    sent = values("data_sent")
    if sent.get("count") is not None:
        snapshot["bytes_sent"] = int(round(float(sent["count"])))
    vus = values("vus")
    if vus.get("max") is not None:
        snapshot["vus_max"] = int(round(float(vus["max"])))
    if vus.get("value") is not None:
        snapshot["vus"] = int(round(float(vus["value"])))
    return snapshot


def threshold_results(summary: dict) -> list[dict]:
    results: list[dict] = []
    metrics = summary.get("metrics") or {}
    if not isinstance(metrics, dict):
        return results
    for name, metric in metrics.items():
        if not isinstance(metric, dict):
            continue
        thresholds = metric.get("thresholds")
        if isinstance(thresholds, dict):
            for expression, info in thresholds.items():
                ok = info.get("ok") if isinstance(info, dict) else None
                results.append({"metric": name, "threshold": expression, "ok": ok})
        elif isinstance(thresholds, list):
            for item in thresholds:
                if isinstance(item, str):
                    results.append({"metric": name, "threshold": item, "ok": None})
                elif isinstance(item, dict):
                    results.append(
                        {
                            "metric": name,
                            "threshold": item.get("threshold") or item.get("source") or "",
                            "ok": item.get("ok"),
                        }
                    )
    return results


def _round(value: object) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return None
