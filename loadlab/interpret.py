from __future__ import annotations


def interpret(run: dict) -> list[str]:
    config = run.get("config") or {}
    metrics = run.get("summary") or run.get("live") or {}
    latency = metrics.get("latency_ms") or {}
    resources = metrics.get("resources") or {}
    lines: list[str] = []
    mode = config.get("mode")
    workload = config.get("workload")
    requests = metrics.get("http_requests") or 0
    failures = metrics.get("http_failures") or 0
    error_rate = (failures / requests) if requests else 0
    per_iteration = _requests_per_iteration(config)

    if run.get("demo"):
        lines.append("Demo data: this run targeted the included Harbor Notes fixture on this computer, not an external website.")

    if config.get("execution") in {"browser", "analytics"} and not requests:
        lines.append("This was a browser run. The HTTP request rate was not the measurement. Journey results and page timings are the browser measurements.")
    elif mode == "arrival_rate":
        configured = config.get("iteration_rate")
        lines.append(
            f"The arrival-rate schedule asked for {configured} iterations per second. "
            f"The generator completed {metrics.get('iterations', 0)} iterations "
            f"({metrics.get('iteration_rps', 0)} iterations/s) and observed {metrics.get('http_rps', 0)} HTTP requests/s."
        )
        if workload == "journey" and per_iteration > 1:
            lines.append(
                f"Each journey iteration sends about {per_iteration} HTTP requests before redirects or assets. "
                "The iteration rate is not the HTTP request rate. Use the observed HTTP requests/s for throughput."
            )
        dropped = metrics.get("dropped_iterations") or 0
        if dropped:
            lines.append(
                f"{dropped} scheduled iterations were dropped. The configured rate was not fully delivered. "
                "That can mean too few virtual users for the response time, think time holding workers, or the generator falling behind."
            )
    else:
        lines.append(
            f"Concurrency mode kept up to {config.get('virtual_users')} virtual users in a closed loop. "
            f"The peak observed concurrency was {metrics.get('vus_max', 0)}. "
            f"Observed HTTP throughput was {metrics.get('http_rps', 0)} requests/s across {requests} requests."
        )
        if workload == "journey" and per_iteration > 1:
            lines.append(
                f"Each iteration performed about {per_iteration} HTTP requests. "
                "Do not read the virtual-user count as requests per second."
            )

    if requests:
        p95 = latency.get("p95")
        p99 = latency.get("p99")
        lines.append(
            f"The target returned {requests - failures} responses counted as successful and {failures} failed "
            f"({error_rate:.1%} of HTTP requests). Timeouts: {metrics.get('timeouts', 0)}. "
            f"Connection errors: {metrics.get('connection_errors', 0)}. "
            f"Latency p50 {latency.get('med')} ms, p95 {p95} ms, p99 {p99} ms."
        )
        if p95 is not None and p95 > config.get("p95_ms", 10**9):
            lines.append(f"The p95 latency of {p95} ms is above the configured threshold of {config.get('p95_ms')} ms.")
        if error_rate > float(config.get("max_error_rate") or 0):
            lines.append(f"The error rate is above the configured limit of {float(config.get('max_error_rate')):.1%}.")

    journeys_failed = metrics.get("journeys_failed") or 0
    journeys_passed = metrics.get("journeys_passed") or 0
    browser = metrics.get("browser") or {}
    if browser:
        lines.append(
            f"Browser contexts finished {browser.get('journeys_passed', 0)} journeys and failed {browser.get('journeys_failed', 0)}. "
            f"Median page-journey time is not the HTTP p95. Browser p95 was {browser.get('page_p95_ms')} ms. "
            "Browser traffic is reported separately from the protocol request rate."
        )
        if config.get("execution") == "hybrid" and (journeys_passed or journeys_failed):
            lines.append(
                f"Protocol journeys passed {journeys_passed} and failed {journeys_failed}. "
                "Those checks are separate from the browser journeys above."
            )
        if config.get("execution") == "analytics":
            hosts = browser.get("analytics_hosts") or []
            if hosts:
                lines.append(
                    "Analytics destinations observed from the browser: " + ", ".join(hosts) + ". "
                    "A request leaving the browser is not proof that Google Analytics 4 processed it or that it will appear as an active user."
                )
            else:
                lines.append(
                    "No Google Analytics or Tag Manager requests were observed. The site may not send them, consent may have blocked them, or the page did not load the tag."
                )
            lines.append(
                "Verify events in GA4 DebugView or a test property's Realtime report. Use a data filter for developer traffic before you activate it. "
                "Do not expect one browser context to equal one active user: cookies, consent mode, session timeout, engagement rules, and filters all change that count."
            )
    elif journeys_failed or journeys_passed:
        lines.append(f"HTTP journeys passed {journeys_passed} and failed {journeys_failed}. A failed check is not counted as a successful journey.")

    cpu = resources.get("cpu_percent")
    memory = resources.get("memory_percent")
    if cpu is not None:
        lines.append(
            f"On this computer, CPU was {cpu}% and memory was {memory}% at the last sample. "
            f"The generator process tree was about {resources.get('engine_cpu_percent_of_machine')}% of machine CPU and "
            f"{resources.get('engine_memory_mb')} MB. The generator figure includes the local dashboard process."
        )
    if metrics.get("generator_saturated"):
        lines.append(
            "The load generator looked saturated (" + str(metrics.get("saturation_reason")) + "). "
            "Do not treat the achieved rate as the website's capacity. The limiting factor may be this PC."
        )
    elif requests and error_rate >= 0.05:
        lines.append(
            "The generator was not saturated while the target returned errors or timeouts. "
            "That points at the path being tested, but it does not by itself say whether the cause is the application, a database, a dependency, or the network."
        )
    elif requests and not metrics.get("generator_saturated"):
        lines.append(
            "These samples do not show the generator as the limit. They also do not identify a server-side bottleneck. "
            "CPU, database, and application metrics from the target were not collected unless a figure below says they were measured directly."
        )

    server = run.get("server_side") or {}
    if server.get("available"):
        lines.append(
            f"The local demo counted {server.get('requests_during_run')} requests on its own side. "
            "That counter is a direct measurement of the fixture. It can differ from the client count because of the health check, blocked calls, and requests still in flight."
        )
    else:
        lines.append("Server-side CPU, database, and application metrics were not available from the target. Nothing in this report invents them.")

    if config.get("same_machine_acknowledged") or run.get("same_machine"):
        lines.append("The target and the generator shared this computer, so the numbers mix client load with server load.")

    lines.append(
        "The highest virtual-user count in this run is not a universal capacity. "
        "Capacity depends on the journey, the thresholds you chose, caching, where the generator sits, and the infrastructure under the site."
    )
    comparison = run.get("comparison")
    if comparison:
        lines.append(
            f"Compared with baseline {comparison.get('baseline_id')}: "
            f"HTTP requests/s changed by {comparison.get('http_rps_delta')}, "
            f"p95 changed by {comparison.get('p95_ms_delta')} ms, "
            f"and the error rate changed by {comparison.get('error_rate_delta')}."
        )
    breached = [item for item in run.get("thresholds") or [] if item.get("ok") is False]
    if breached:
        rendered = ", ".join(f"{item.get('metric')} {item.get('threshold')}" for item in breached)
        lines.append("Thresholds that were not met: " + rendered + ".")
    return lines


def _requests_per_iteration(config: dict) -> int:
    if config.get("workload") != "journey":
        return 1
    steps = [step for step in config.get("steps") or [] if step.get("action") != "wait" and step.get("action") != "fill"]
    return max(1, len(steps))
