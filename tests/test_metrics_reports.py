from __future__ import annotations

from datetime import datetime, timezone

from loadlab.analytics import describe_analytics_request, is_analytics_host
from loadlab.interpret import interpret
from loadlab.metrics import MetricAccumulator, overlay_k6_summary, threshold_results
from loadlab.reports import render_html


def test_ndjson_separates_iterations_from_http_requests():
    acc = MetricAccumulator()
    start = datetime(2026, 10, 17, 1, 0, tzinfo=timezone.utc)
    lines = []
    for index in range(4):
        when = start.isoformat().replace("+00:00", "Z")
        lines.append(
            '{"type":"Point","metric":"http_reqs","data":{"time":"%s","value":1,"tags":{"status":"200"}}}' % when
        )
        lines.append(
            '{"type":"Point","metric":"http_req_duration","data":{"time":"%s","value":%s,"tags":{"status":"200"}}}'
            % (when, 10 + index)
        )
        lines.append(
            '{"type":"Point","metric":"http_req_failed","data":{"time":"%s","value":0,"tags":{}}}' % when
        )
        lines.append(
            '{"type":"Point","metric":"iterations","data":{"time":"%s","value":1,"tags":{}}}' % when
        )
    lines.append(
        '{"type":"Point","metric":"http_reqs","data":{"time":"%s","value":1,"tags":{"status":"500","error_code":"1500"}}}'
        % start.isoformat().replace("+00:00", "Z")
    )
    lines.append(
        '{"type":"Point","metric":"http_req_failed","data":{"time":"%s","value":1,"tags":{"error_code":"1050"}}}'
        % start.isoformat().replace("+00:00", "Z")
    )
    lines.append(
        '{"type":"Point","metric":"dropped_iterations","data":{"time":"%s","value":2,"tags":{}}}'
        % start.isoformat().replace("+00:00", "Z")
    )
    acc.consume_ndjson("\n".join(lines) + "\n")
    snap = acc.snapshot(elapsed=2)
    assert snap["http_requests"] == 5
    assert snap["iterations"] == 4
    assert snap["http_failures"] == 1
    assert snap["timeouts"] == 1
    assert snap["dropped_iterations"] == 2
    assert snap["status_codes"]["200"] == 4
    assert snap["latency_ms"]["p95"] is not None
    assert snap["http_rps"] == 2.5


def test_summary_overlay_and_thresholds():
    summary = {
        "metrics": {
            "http_reqs": {"values": {"count": 40, "rate": 8.5}},
            "http_req_duration": {"values": {"avg": 12, "med": 10, "p(90)": 20, "p(95)": 30, "p(99)": 40, "min": 1, "max": 50}, "thresholds": {"p(95)<800": {"ok": False}}},
            "http_req_failed": {"values": {"rate": 0.1, "passes": 4, "fails": 36}},
            "dropped_iterations": {"values": {"count": 3}},
        }
    }
    snap = overlay_k6_summary({"http_requests": 0, "latency_ms": {}}, summary)
    assert snap["http_requests"] == 40
    assert snap["http_rps"] == 8.5
    assert snap["http_failures"] == 4
    assert snap["latency_ms"]["p95"] == 30
    breached = [item for item in threshold_results(summary) if item["ok"] is False]
    assert breached[0]["metric"] == "http_req_duration"


def test_report_marks_demo_and_does_not_invent_a_bottleneck():
    run = {
        "id": "20261017-120000-abc123",
        "status": "passed",
        "engine": "builtin",
        "demo": True,
        "config": {"target_url": "http://127.0.0.1:8766/", "mode": "concurrency", "workload": "single_request", "virtual_users": 2, "max_error_rate": 0.05, "p95_ms": 800, "execution": "http"},
        "summary": {
            "http_requests": 20,
            "http_failures": 0,
            "http_rps": 5,
            "iteration_rps": 5,
            "iterations": 20,
            "timeouts": 0,
            "connection_errors": 0,
            "dropped_iterations": 0,
            "vus_max": 2,
            "latency_ms": {"med": 4, "p95": 8, "p99": 9},
            "journeys_passed": 0,
            "journeys_failed": 0,
            "resources": {"cpu_percent": 12, "memory_percent": 40, "engine_cpu_percent_of_machine": 8, "engine_memory_mb": 80},
            "generator_saturated": False,
            "series": [{"t": 0, "rps": 5, "p95": 8, "errors": 0, "vus": 2, "cpu": 12, "memory": 40, "iterations": 10}],
        },
        "server_side": {"available": True, "requests_during_run": 20},
        "thresholds": [],
        "started_at": "2026-10-17T12:00:00",
        "ended_at": "2026-10-17T12:00:04",
    }
    run["interpretation"] = interpret(run)
    text = " ".join(run["interpretation"])
    assert "Demo data" in text
    assert "not a universal capacity" in text
    assert "were not collected" not in text or "direct measurement" in text
    document = render_html(run)
    assert "DEMO DATA" in document
    assert "s3cret" not in document
    assert "Observed HTTP requests/s" in document


def test_analytics_description_redacts_client_identity():
    assert is_analytics_host("www.google-analytics.com")
    assert is_analytics_host("region1.analytics.google.com")
    assert not is_analytics_host("google.com")
    described = describe_analytics_request("https://www.google-analytics.com/g/collect?en=page_view&tid=G-TEST&cid=secret-client&dl=https://example.com/private")
    assert described["event"] == "page_view"
    assert described["measurement_id"] == "G-TEST"
    assert "secret-client" not in str(described)
    assert "private" not in str(described)
