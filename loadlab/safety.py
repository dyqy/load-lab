from __future__ import annotations

from dataclasses import dataclass, field

from loadlab.doctor import choose_http_engine, playwright_status
from loadlab.models import RunConfig
from loadlab.netpolicy import (
    host_permitted,
    is_same_machine,
    parse_allow_entry,
    parse_http_url,
    path_is_sensitive,
    path_permitted,
)
from loadlab.analytics import (
    MAX_VISITOR_WORKERS,
    is_visitor_run,
    visitor_eta_seconds,
    visitor_worker_count,
)
from loadlab.plan import Plan, build_plan, requests_per_iteration

HIGH_VUS = 25
HIGH_RATE = 20
HIGH_SECONDS = 180
HIGH_BROWSER = 2


@dataclass
class Assessment:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    requires_same_machine_ack: bool = False
    requires_high_load_ack: bool = False
    requires_analytics_ack: bool = False
    requires_proxy_ack: bool = False
    requires_sensitive_ack: bool = False
    plan: Plan | None = None
    engine: str | None = None
    same_machine: bool = False
    requests_per_iteration: int = 1

    def as_dict(self) -> dict:
        return {
            "ok": not self.errors,
            "errors": self.errors,
            "warnings": self.warnings,
            "requires": {
                "authorization": True,
                "same_machine": self.requires_same_machine_ack,
                "high_load": self.requires_high_load_ack,
                "analytics": self.requires_analytics_ack,
                "proxy": self.requires_proxy_ack,
                "sensitive_paths": self.requires_sensitive_ack,
            },
            "plan": self.plan.as_dict() if self.plan else None,
            "engine": self.engine,
            "same_machine": self.same_machine,
            "requests_per_iteration": self.requests_per_iteration,
        }


def evaluate(config: RunConfig, *, k6_available: bool, root_k6: bool) -> Assessment:
    result = Assessment()
    parsed = parse_http_url(config.target_url)
    if parsed is None:
        result.errors.append("Enter an http or https URL with a hostname. Other schemes, credentials, and metadata addresses are rejected.")
        return result
    if not config.authorization_acknowledged:
        result.errors.append("Confirm that you own this target or have explicit authorization to test it.")

    entries: list[tuple[str, int | None]] = []
    for raw in config.allowed_hosts:
        try:
            entries.append(parse_allow_entry(raw))
        except ValueError as exc:
            result.errors.append(f"Allowed hostname '{raw}' is invalid ({exc}).")
    if not entries:
        result.errors.append("Add the target hostname to the allowlist. Requests to any other host are blocked.")
    elif not host_permitted(config.target_url, entries, parsed.port):
        result.errors.append("The target URL is not covered by the allowlist. Add its hostname, and include a port when it differs from the target.")

    if not config.allowed_path_prefixes:
        result.errors.append("Add at least one allowed path prefix. Use / to allow the whole host.")
    elif not path_permitted(parsed.path, config.allowed_path_prefixes):
        result.errors.append("The target path is outside the allowed path prefixes.")

    sensitive = path_is_sensitive(parsed.path)
    for step in config.steps:
        if step.path and path_is_sensitive(step.path):
            sensitive = True
        if step.path and entries and not _step_url_ok(config.target_url, step.path, entries, parsed.port, config.allowed_path_prefixes):
            result.errors.append(f"Journey step '{step.action} {step.path}' is outside the host or path allowlist.")
        if step.secret == "password" and config.test_password is None:
            result.errors.append("A journey step fills the test password, but no test password was provided.")
        if step.text and any(token in step.text.lower() for token in ("password=", "secret=", "api_key")):
            result.errors.append("Remove secrets from journey text. Put a test password in the password field, which is kept out of reports.")
    result.requires_sensitive_ack = sensitive
    if sensitive and not config.acknowledge_sensitive_paths:
        result.errors.append("This configuration touches a sensitive path such as checkout, payment, delete, or password. Change the path, or explicitly acknowledge it. Purchases and destructive actions are off unless you do that.")

    try:
        result.plan = build_plan(config)
    except Exception as exc:  # pragma: no cover - plan inputs are already bounded
        result.errors.append(f"Could not build a load plan: {exc}")
        return result
    plan = result.plan
    if plan.total_seconds <= 0:
        result.errors.append("The plan has no duration.")
    if plan.total_seconds > config.max_duration_seconds:
        result.errors.append(
            f"The planned run is {plan.total_seconds}s, which is longer than the maximum duration of {config.max_duration_seconds}s."
        )
    if config.p99_ms < config.p95_ms:
        result.errors.append("The p99 threshold must be greater than or equal to the p95 threshold.")

    if config.mode == "arrival_rate":
        if not config.iteration_rate or config.iteration_rate <= 0:
            result.errors.append("Arrival-rate mode needs an iteration rate greater than zero. That rate is iterations per second, not automatically HTTP requests per second.")
        elif abs(config.iteration_rate - round(config.iteration_rate)) > 0.001 and config.iteration_rate >= 1:
            result.warnings.append("k6 schedules whole iterations per second. A fractional rate of 1 or above is rounded.")
        if config.virtual_users < (config.iteration_rate or 0):
            result.warnings.append(
                "Virtual users are the maximum pool, not the request rate. If a response takes longer than about a second, this pool cannot sustain the arrival rate and iterations will be dropped."
            )
        if config.think_time_seconds > 0:
            result.warnings.append("Think time holds a virtual user. In arrival-rate mode that can cause dropped iterations. Use zero think time for a precise single-request rate.")
    else:
        if config.iteration_rate:
            result.warnings.append("The iteration rate is ignored in concurrency mode. Throughput will be whatever these virtual users actually achieve.")

    if config.workload == "journey" and not config.steps:
        result.errors.append("Journey mode needs at least one step, or switch to single-request mode.")
    if config.execution == "http" and any(step.action in {"fill", "click"} for step in config.steps):
        result.warnings.append(
            "HTTP mode does not run page scripts. A click step re-requests its path and checks the response body. A fill step sends nothing. Use a browser or hybrid run to verify a visible click."
        )
    per_iteration = requests_per_iteration(config)
    if config.workload == "journey" and per_iteration > 1:
        result.warnings.append(
            f"Each journey iteration issues about {per_iteration} HTTP requests, plus redirects and any static assets. The observed HTTP request rate is reported separately from the iteration rate."
        )
    if config.download_assets:
        result.warnings.append("Downloading static assets adds HTTP requests. Those requests are included in the observed request rate.")

    result.same_machine = is_same_machine(parsed.host)
    result.requires_same_machine_ack = result.same_machine
    if result.same_machine and not config.same_machine_acknowledged:
        result.errors.append("This target resolves to the same computer that generates the load. Acknowledge that shared CPU and memory will affect the result.")
    if result.same_machine:
        result.warnings.append("The target is on this computer. The generator and the site share CPU, memory, and the network stack, so this is not a measurement of a separate server.")
    elif parsed.host not in {"127.0.0.1", "localhost", "::1"}:
        result.warnings.append("All of this traffic comes from one machine and one public address. Bandwidth, latency, connection limits, and source-IP throttling can cap the test before the site does.")

    browser_needed = config.execution in {"browser", "hybrid", "analytics"}
    workers = config.browser_workers
    visitor_run = is_visitor_run(config.execution, config.workload, len(config.steps))
    if config.execution == "analytics":
        result.requires_analytics_ack = True
        if not config.analytics_risk_acknowledged:
            result.errors.append("Analytics verification sends real browser traffic through the site's own tags. Acknowledge the risk of writing to a production Google Analytics property, and prefer a test property or staging site.")
        if workers < 1:
            workers = 1
        if visitor_run:
            workers = visitor_worker_count(config.virtual_users, workers)
            eta = visitor_eta_seconds(config.virtual_users, workers)
            if eta <= 90:
                when = "about a minute"
            elif eta <= 150:
                when = "about 2 minutes"
            else:
                when = f"about {max(2, round(eta / 60))} min"
            browser_word = "browser" if workers == 1 else "browsers"
            result.warnings.append(
                f"The user count is a Google Analytics visitor target. "
                f"{workers} Chromium {browser_word} share the visits. "
                f"Each one opens the site, clicks through different pages, and stays until Google Analytics accepts a page view. "
                + (
                    "The run keeps doing that until you press Stop, for up to 12 hours. "
                    "The live count in GA follows these browsers."
                    if config.run_until_stopped
                    else f"Usually {when}. After the goal, the open browsers keep clicking for 5 minutes. "
                    "It takes longer if the page itself is slow."
                )
                + " Confirm the count in GA4 Realtime; standard reports can lag."
            )
        elif workers > 2 and not config.acknowledge_high_load:
            result.errors.append("Analytics verification is limited to 2 browser workers unless you acknowledge a larger run.")
        elif plan.total_seconds > 120:
            result.errors.append("Keep analytics verification at or under 120 seconds. It is a check of tags, not a capacity test.")
        result.warnings.append("A visit counts only after the browser actually calls Google Analytics. Consent, filters, and blockers on the site can still drop the hit.")
    elif config.execution == "http" and workers:
        result.warnings.append("Browser workers are only launched for browser, hybrid, and analytics runs.")
    if config.explore_pages and config.execution in {"browser", "analytics"} and not (config.workload == "journey" and config.steps):
        result.warnings.append(f"Each browser visit opens the homepage and then clicks through up to {config.explore_pages} internal links on the same host.")
    elif config.explore_pages and config.execution == "http":
        result.warnings.append("Automatic browsing only runs in browser or analytics mode. HTTP mode does not execute page scripts.")
    if browser_needed and workers < 1:
        result.errors.append("Choose at least one browser worker for this execution mode.")
    worker_cap = MAX_VISITOR_WORKERS if visitor_run else 6
    if browser_needed and workers > worker_cap:
        result.errors.append(f"Browser workers are capped at {worker_cap} on this local runner.")

    if config.virtual_users > 300 and not visitor_run:
        result.errors.append("Virtual users must be 300 or less for this test. A Google Analytics run can go higher because those users are visited a few at a time.")
    peak_vus = workers if visitor_run else config.virtual_users
    peak_rate = plan.peak if config.mode == "arrival_rate" else 0
    if config.mode == "concurrency" and not visitor_run:
        peak_vus = max(peak_vus, int(round(plan.peak)))
    browser_pressure = browser_needed and not visitor_run and workers > HIGH_BROWSER
    duration_pressure = plan.total_seconds > HIGH_SECONDS and not visitor_run
    high = peak_vus > HIGH_VUS or peak_rate > HIGH_RATE or duration_pressure or browser_pressure
    result.requires_high_load_ack = high
    if high and not config.acknowledge_high_load:
        result.errors.append(
            "These settings are above the normal safety limits (25 virtual users, 20 iterations/s, 180 seconds, or 2 browser workers). Edit them or acknowledge the higher load before starting."
        )

    if config.proxy_url:
        proxy = parse_http_url(config.proxy_url)
        result.requires_proxy_ack = True
        if proxy is None:
            result.errors.append("The proxy URL must be an http or https URL without embedded credentials.")
        elif not config.proxy_acknowledged:
            result.errors.append("A proxy is set. Acknowledge that it changes the network path and the thing you are measuring.")
        else:
            result.warnings.append("Traffic will go through the configured proxy. That proxy can add latency and become the bottleneck. Proxy rotation and IP spoofing are not available.")
    else:
        result.warnings.append("Machine-wide HTTP_PROXY settings are ignored so they do not silently sit in the measurement path.")

    if config.execution == "http":
        try:
            result.engine = choose_http_engine(config.engine_preference, k6_available)
        except RuntimeError as exc:
            result.errors.append(str(exc))
        if result.engine == "builtin":
            result.warnings.append("k6 is not being used for this run. The built-in Python engine is fine for a small local smoke test and saturates earlier than k6.")
        if config.engine_preference == "auto" and not k6_available and not root_k6:
            result.warnings.append("Install Grafana k6 for arrival-rate scheduling, thresholds, and lower generator overhead. The install command is: winget install k6 --source winget")
    else:
        status = playwright_status()
        if not status["installed"] or not status["browser"]:
            result.errors.append(status["hint"])
        result.engine = "playwright" if config.execution != "hybrid" else "hybrid"
        if config.execution == "hybrid" and config.engine_preference == "k6" and not k6_available:
            result.errors.append("Hybrid mode needs k6 for the HTTP workers, or set the engine to auto or builtin.")
        if workers >= 4:
            result.warnings.append(
                "These browsers use the CPU for page script and the GPU for painting. "
                "New browsers pause when CPU or memory is already high."
            )

    if config.cpu_stop_percent is None and config.memory_stop_percent is None:
        result.warnings.append("CPU and memory limits warn by default. Set a stop percentage if you want the run to end when this PC is saturated.")

    result.requests_per_iteration = per_iteration
    return result


def _step_url_ok(target: str, path: str, entries, default_port: int, prefixes: list[str]) -> bool:
    from urllib.parse import urljoin

    absolute = urljoin(target, path)
    parsed = parse_http_url(absolute)
    if parsed is None:
        return False
    return host_permitted(absolute, entries, default_port) and path_permitted(parsed.path, prefixes)
