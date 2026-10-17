from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlsplit

import httpx

from loadlab.analytics import is_visitor_run, visitor_deadline_seconds, HOLD_SECONDS, UNTIL_STOP_SECONDS
from loadlab.doctor import find_k6
from loadlab.engines import open_session
from loadlab.engines.browser import worker_count
from loadlab.interpret import interpret
from loadlab.models import RunConfig, public_config
from loadlab.netpolicy import parse_http_url, probe_url
from loadlab.plan import build_plan
from loadlab.reports import write_exports
from loadlab.resources import ResourceSampler
from loadlab.safety import evaluate
from loadlab.settings import Settings
from loadlab.store import Store, brief


class InvalidConfig(Exception):
    def __init__(self, errors: list[str], warnings: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors
        self.warnings = warnings


class Busy(Exception):
    pass


@dataclass
class Active:
    config: RunConfig
    session: object
    started_monotonic: float
    plan_seconds: int
    stop_reason: str | None = None
    over_cpu: int = 0
    over_memory: int = 0
    demo_before: int | None = None
    series_marks: set[int] = field(default_factory=set)


class Orchestrator:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store = Store(settings.data_path)
        self.runs: dict[str, dict] = {}
        self.actives: dict[str, Active] = {}
        self.lock = threading.Lock()
        self.active_id: str | None = None
        self.monitor: threading.Thread | None = None
        self.sampler = ResourceSampler()
        self.k6_path = find_k6(settings.k6_path, settings.bundled_k6)
        self.recover()

    def recover(self) -> None:
        for run in self.store.list_runs():
            if run.get("status") in {"starting", "running", "stopping"}:
                run["status"] = "interrupted"
                run["error"] = "The dashboard stopped while this run was active. Partial results were kept."
                run["ended_at"] = run.get("ended_at") or _now()
                run["interpretation"] = interpret(run)
                self.store.save(run)
            self.runs[run["id"]] = run

    def assess(self, config: RunConfig) -> dict:
        assessment = evaluate(config, k6_available=self.k6_path is not None, root_k6=self.settings.bundled_k6.is_file())
        return assessment.as_dict()

    def start(self, config: RunConfig) -> dict:
        assessment = evaluate(config, k6_available=self.k6_path is not None, root_k6=self.settings.bundled_k6.is_file())
        if assessment.errors:
            raise InvalidConfig(assessment.errors, assessment.warnings)
        with self.lock:
            if self.active_id:
                raise Busy("A test is already running. Stop it before changing the target or starting another one.")
            run_id = _new_id()
            run = _blank_run(run_id, config, assessment)
            self.runs[run_id] = run
            self.active_id = run_id
        self.store.save(run)
        self._log(run_id, config, "Run created. Nothing starts until this call, and nothing starts when the dashboard opens.")
        try:
            if config.health_check:
                self._health(run_id, config, assessment)
            plan = assessment.plan or build_plan(config)
            workdir = self.store.directory(run_id)
            session = open_session(config, plan, workdir, self.k6_path, run_id)
            session.start()
        except Exception as exc:
            self._fail_early(run_id, str(exc))
            return self.get(run_id) or run
        demo_before = _demo_counter(_origin(config.target_url))
        active = Active(
            config=config,
            session=session,
            started_monotonic=time.monotonic(),
            plan_seconds=plan.total_seconds,
            demo_before=demo_before,
        )
        with self.lock:
            self.actives[run_id] = active
            current = self.runs[run_id]
            current["status"] = "running"
            current["started_at"] = _now()
            current["engine"] = session.engine_name
            current["demo"] = demo_before is not None
            current["same_machine"] = assessment.same_machine
        self._log(run_id, config, f"Started with {session.engine_name}. Planned duration {plan.total_seconds}s.")
        self.monitor = threading.Thread(target=self._monitor, args=(run_id, active), name="loadlab-monitor", daemon=True)
        self.monitor.start()
        return self.get(run_id) or run

    def stop(self, run_id: str) -> dict:
        with self.lock:
            if run_id not in self.runs:
                raise KeyError(run_id)
            active = self.active_id == run_id
        if not active:
            return self.get(run_id) or {}
        self._request_stop(run_id, "user")
        if self.monitor and threading.current_thread() is not self.monitor:
            self.monitor.join(20)
        return self.get(run_id) or {}

    def get(self, run_id: str) -> dict | None:
        with self.lock:
            run = self.runs.get(run_id)
            if run is None:
                return None
            return json.loads(json.dumps(run))

    def list_runs(self) -> list[dict]:
        with self.lock:
            runs = list(self.runs.values())
        runs.sort(key=lambda item: item.get("started_at") or item.get("created_at") or "", reverse=True)
        return [brief(run) for run in runs]

    def current(self) -> dict | None:
        with self.lock:
            run_id = self.active_id
        if not run_id:
            return None
        return self.get(run_id)

    def set_baseline(self, run_id: str) -> dict:
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        if run["status"] in {"starting", "running", "stopping"}:
            raise Busy("Wait until the run finishes before marking it as the baseline.")
        self.store.set_baseline(run_id)
        return run

    def shutdown(self) -> None:
        with self.lock:
            run_id = self.active_id
        if run_id:
            self.stop(run_id)

    def _health(self, run_id: str, config: RunConfig, assessment) -> None:
        parsed = parse_http_url(config.target_url)
        assert parsed is not None
        from loadlab.netpolicy import parse_allow_entry

        entries = [parse_allow_entry(item) for item in config.allowed_hosts]
        result = probe_url(
            config.target_url,
            entries,
            config.allowed_path_prefixes,
            parsed.port,
            timeout=min(10, config.request_timeout_ms / 1000),
            proxy_url=config.proxy_url,
        )
        self._log(run_id, config, result.message)
        if not result.ok:
            raise RuntimeError(result.message)

    def _monitor(self, run_id: str, active: Active) -> None:
        last_save = 0.0
        try:
            while not active.session.finished():
                if active.stop_reason:
                    active.session.stop()
                elapsed = time.monotonic() - active.started_monotonic
                if elapsed > _run_deadline(active) + 15:
                    self._request_stop(run_id, "watchdog")
                snapshot = active.session.poll()
                resources = self.sampler.sample([os.getpid(), *active.session.pids()])
                self._apply_limits(run_id, active, snapshot, resources, elapsed)
                self._publish(run_id, active, snapshot, resources, elapsed)
                now = time.monotonic()
                if now - last_save > 2:
                    current = self.get(run_id)
                    if current:
                        self.store.save(current)
                    last_save = now
                time.sleep(0.4)
            self._finalize(run_id, active)
        except Exception as exc:  # noqa: BLE001
            self._fail_early(run_id, f"The monitor lost the run: {exc}")

    def _apply_limits(self, run_id: str, active: Active, snapshot: dict, resources: dict, elapsed: float) -> None:
        config = active.config
        requests = snapshot.get("http_requests") or 0
        if config.abort_on_threshold and elapsed > 10 and requests >= 20:
            error_rate = (snapshot.get("http_failures") or 0) / requests
            p95 = (snapshot.get("latency_ms") or {}).get("p95")
            if error_rate > config.max_error_rate or (p95 is not None and p95 > config.p95_ms):
                self._request_stop(run_id, "threshold")
                return
        if config.cpu_stop_percent is not None and resources["cpu_percent"] >= config.cpu_stop_percent:
            active.over_cpu += 1
        else:
            active.over_cpu = 0
        if config.memory_stop_percent is not None and resources["memory_percent"] >= config.memory_stop_percent:
            active.over_memory += 1
        else:
            active.over_memory = 0
        if active.over_cpu >= 3 or active.over_memory >= 3:
            self._request_stop(run_id, "resource")

    def _publish(self, run_id: str, active: Active, snapshot: dict, resources: dict, elapsed: float) -> None:
        reasons = _saturation(snapshot, resources, active.config)
        second = int(elapsed)
        point = None
        if second not in active.series_marks:
            active.series_marks.add(second)
            point = {
                "t": second,
                "rps": snapshot.get("window_rps") or 0,
                "p95": (snapshot.get("latency_ms") or {}).get("p95"),
                "errors": snapshot.get("http_failures") or 0,
                "vus": snapshot.get("vus") or 0,
                "cpu": resources.get("cpu_percent"),
                "memory": resources.get("memory_percent"),
                "iterations": snapshot.get("iterations") or 0,
            }
        snapshot["resources"] = resources
        snapshot["generator_saturated"] = bool(reasons)
        snapshot["saturation_reason"] = "; ".join(reasons) or None
        snapshot["planned_seconds"] = _run_deadline(active)
        snapshot["configured_iteration_rate"] = active.config.iteration_rate if active.config.mode == "arrival_rate" else None
        logs = active.session.drain_logs()
        if point and second % 2 == 0:
            logs.append(
                f"t={elapsed:.0f}s vus={snapshot.get('vus')} http_rps={snapshot.get('http_rps')} "
                f"p95={ (snapshot.get('latency_ms') or {}).get('p95') } failures={snapshot.get('http_failures')}"
            )
        secret = active.config.test_password.get_secret_value() if active.config.test_password else None
        logs = [_redact(line, secret) for line in logs]
        with self.lock:
            run = self.runs[run_id]
            if point:
                run["series"].append(point)
                del run["series"][:-1800]
            snapshot["series"] = list(run["series"])
            run["live"] = snapshot
            run["logs"].extend(logs)
            del run["logs"][:-200]
            if reasons and not run.get("saturation_noted"):
                run["saturation_noted"] = True
                run["logs"].append("Generator pressure: " + "; ".join(reasons))
        if logs:
            self.store.append_log(run_id, logs)

    def _finalize(self, run_id: str, active: Active) -> None:
        result = active.session.result()
        snapshot = active.session.poll()
        if hasattr(active.session, "overlay"):
            active.session.overlay(snapshot)
        resources = self.sampler.sample([os.getpid(), *active.session.pids()])
        reasons = _saturation(snapshot, resources, active.config)
        snapshot["resources"] = resources
        snapshot["generator_saturated"] = bool(reasons)
        snapshot["saturation_reason"] = "; ".join(reasons) or None
        snapshot["planned_seconds"] = _run_deadline(active)
        snapshot["configured_iteration_rate"] = active.config.iteration_rate if active.config.mode == "arrival_rate" else None
        server = _server_side(_origin(active.config.target_url), active.demo_before)
        with self.lock:
            run = self.runs[run_id]
            snapshot["series"] = list(run.get("series") or [])
            status, error = _outcome(active, result, snapshot)
            run["status"] = status
            run["error"] = error
            run["ended_at"] = _now()
            run["stop_reason"] = active.stop_reason
            run["engine"] = active.session.engine_name
            run["summary"] = snapshot
            run["live"] = snapshot
            run["thresholds"] = result.thresholds
            run["server_side"] = server
            run["demo"] = bool(run.get("demo") or server.get("available"))
            if self.active_id == run_id:
                self.active_id = None
            self.actives.pop(run_id, None)
            public = json.loads(json.dumps(run))
        public["comparison"] = self._comparison(public)
        public["interpretation"] = interpret(public)
        artifacts = write_exports(self.store.directory(run_id), public)
        public["artifacts"] = artifacts
        self.store.save(public)
        with self.lock:
            self.runs[run_id] = public

    def _comparison(self, run: dict) -> dict | None:
        baseline_id = self.store.baseline_id()
        if not baseline_id or baseline_id == run["id"]:
            return None
        baseline = self.get(baseline_id) or self.store.load(baseline_id)
        if not baseline:
            return None
        current = run.get("summary") or {}
        previous = baseline.get("summary") or {}
        return {
            "baseline_id": baseline_id,
            "http_rps_delta": _delta(current.get("http_rps"), previous.get("http_rps")),
            "p95_ms_delta": _delta((current.get("latency_ms") or {}).get("p95"), (previous.get("latency_ms") or {}).get("p95")),
            "error_rate_delta": _delta(_rate(current), _rate(previous)),
        }

    def _request_stop(self, run_id: str, reason: str) -> None:
        session = None
        with self.lock:
            active = self.actives.get(run_id)
            if not active:
                return
            if active.stop_reason is None:
                active.stop_reason = reason
            session = active.session
            run = self.runs[run_id]
            run["status"] = "stopping"
            run["stop_reason"] = active.stop_reason
        if session is not None:
            session.stop()

    def _fail_early(self, run_id: str, message: str) -> None:
        with self.lock:
            run = self.runs.get(run_id)
            if run is None:
                return
            run["status"] = "failed"
            run["error"] = message
            run["ended_at"] = _now()
            if self.active_id == run_id:
                self.active_id = None
            self.actives.pop(run_id, None)
            public = json.loads(json.dumps(run))
        public["interpretation"] = interpret(public)
        public["server_side"] = {"available": False, "reason": "The run failed before a measurement was completed."}
        try:
            public["artifacts"] = write_exports(self.store.directory(run_id), public)
        except OSError:
            pass
        self.store.save(public)
        with self.lock:
            self.runs[run_id] = public

    def _log(self, run_id: str, config: RunConfig, message: str) -> None:
        secret = config.test_password.get_secret_value() if config.test_password else None
        line = _redact(f"{_now()} {message}", secret)
        with self.lock:
            run = self.runs.get(run_id)
            if run is not None:
                run["logs"].append(line)
                del run["logs"][:-200]
        try:
            self.store.append_log(run_id, [line])
        except ValueError:
            pass


def _blank_run(run_id: str, config: RunConfig, assessment) -> dict:
    return {
        "id": run_id,
        "status": "starting",
        "engine": assessment.engine,
        "demo": False,
        "same_machine": assessment.same_machine,
        "warnings": list(assessment.warnings),
        "created_at": _now(),
        "started_at": None,
        "ended_at": None,
        "error": None,
        "stop_reason": None,
        "config": public_config(config),
        "plan": assessment.plan.as_dict() if assessment.plan else None,
        "live": {},
        "summary": None,
        "interpretation": [],
        "thresholds": [],
        "comparison": None,
        "server_side": {"available": False, "reason": "Not collected yet."},
        "logs": [],
        "series": [],
        "artifacts": {},
    }


def _outcome(active: Active, result, snapshot: dict) -> tuple[str, str | None]:
    reason = active.stop_reason
    breached = [item for item in result.thresholds if item.get("ok") is False]
    if reason == "user":
        return "aborted", "Stopped from the dashboard. Partial results were kept."
    if reason == "resource":
        return "resource_stopped", "Stopped because a configured CPU or memory limit was exceeded."
    if reason == "watchdog":
        return "aborted", "Stopped because the run exceeded its maximum duration."
    if reason == "threshold":
        return "threshold_stopped", "Stopped because a response-time or error threshold was breached."
    if result.exit_code not in (0, None) or result.error:
        if result.exit_code == 99 or breached:
            return "thresholds_failed", "A response-time or error threshold was not met."
        return "failed", result.error or f"The engine exited with code {result.exit_code}."
    if breached:
        return "thresholds_failed", "A response-time or error threshold was not met."
    requests = snapshot.get("http_requests") or 0
    if requests:
        error_rate = (snapshot.get("http_failures") or 0) / requests
        severe = requests >= 5 and error_rate >= 0.5
        established = requests >= 20
        if error_rate > active.config.max_error_rate and (severe or established):
            return "thresholds_failed", "The HTTP error rate finished above the configured limit."
    if requests == 0 and active.config.execution == "http":
        return "failed", "The run finished without sending any HTTP requests."
    browser = snapshot.get("browser") or {}
    target = int(browser.get("visitor_target") or 0)
    got = int(browser.get("analytics_users") or 0)
    if target and got < target and not active.config.run_until_stopped:
        return "failed", f"Google Analytics got {got} of {target} visitors before the run ended."
    if target and active.config.run_until_stopped and got == 0:
        return "failed", "The run ended before Google Analytics accepted a page view."
    if active.config.workload == "journey":
        failed, passed = _journey_counts(active.config.execution, snapshot)
        if failed and not passed:
            return "failed", "Every user journey failed at least one check."
    return "passed", None


def _run_deadline(active: Active) -> int:
    config = active.config
    if is_visitor_run(config.execution, config.workload, len(config.steps)):
        budget = max(active.plan_seconds, visitor_deadline_seconds(config.virtual_users, worker_count(config)))
        if config.run_until_stopped:
            return max(budget, UNTIL_STOP_SECONDS)
        return budget + HOLD_SECONDS
    return active.plan_seconds


def _journey_counts(execution: str, snapshot: dict) -> tuple[int, int]:
    browser = snapshot.get("browser") or {}
    if execution in {"browser", "analytics"}:
        return int(browser.get("journeys_failed") or 0), int(browser.get("journeys_passed") or 0)
    if execution == "hybrid":
        return (
            int(snapshot.get("journeys_failed") or 0) + int(browser.get("journeys_failed") or 0),
            int(snapshot.get("journeys_passed") or 0) + int(browser.get("journeys_passed") or 0),
        )
    return int(snapshot.get("journeys_failed") or 0), int(snapshot.get("journeys_passed") or 0)


def _saturation(snapshot: dict, resources: dict, config: RunConfig) -> list[str]:
    reasons = []
    if config.mode == "arrival_rate" and (snapshot.get("dropped_iterations") or 0) > 0:
        reasons.append("iterations were dropped, so the configured arrival rate was not fully delivered")
    if resources.get("cpu_percent", 0) >= 90:
        reasons.append("system CPU is at or above 90 percent")
    if resources.get("memory_percent", 0) >= 90:
        reasons.append("system memory is at or above 90 percent")
    if resources.get("engine_cpu_percent_of_machine", 0) >= 85:
        reasons.append("the load generator is using most of this computer's CPU")
    return reasons


def _server_side(origin: str, before: int | None) -> dict:
    if before is None:
        return {
            "available": False,
            "reason": "The target did not expose the local demo counter. Server-side CPU, database, and application metrics were not collected.",
        }
    after = _demo_counter(origin)
    if after is None:
        return {"available": False, "reason": "The demo counter could not be read at the end of the run."}
    return {
        "available": True,
        "source": "local demo /health counter",
        "requests_at_start": before,
        "requests_at_end": after,
        "requests_during_run": max(0, after - before - 1),
        "note": "The closing counter request is subtracted. This is a direct measurement of the included demo, not of an external server.",
    }


def _demo_counter(origin: str) -> int | None:
    try:
        response = httpx.get(origin.rstrip("/") + "/health", timeout=2.0, trust_env=False, follow_redirects=False)
        if response.status_code != 200:
            return None
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("demo") is not True:
        return None
    try:
        return int(payload.get("requests", 0))
    except (TypeError, ValueError):
        return None


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _rate(metrics: dict) -> float | None:
    requests = metrics.get("http_requests") or 0
    if not requests:
        return None
    return (metrics.get("http_failures") or 0) / requests


def _delta(current, previous):
    if current is None or previous is None:
        return None
    return round(float(current) - float(previous), 4)


def _redact(text: str, secret: str | None) -> str:
    if secret and secret in text:
        return text.replace(secret, "[redacted]")
    return text


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _new_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
