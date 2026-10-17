from __future__ import annotations

import time

from tests.conftest import demo_url, run_config


def _wait_until(client, run_id: str, timeout: float = 20):
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200
        last = response.json()
        if last["status"] in {"passed", "failed", "aborted", "interrupted", "threshold_stopped", "thresholds_failed", "resource_stopped"}:
            return last
        time.sleep(0.2)
    raise AssertionError(f"run did not finish: {last}")


def test_dashboard_is_local_and_starts_nothing(client):
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["dashboard_url"].startswith("http://127.0.0.1:")
    page = client.get("/")
    assert page.status_code == 200
    assert "127.0.0.1:8765" in page.text
    assert "Start test" in page.text
    assert client.get("/api/runs").json() == []
    script = client.get("/assets/app.js")
    assert script.status_code == 200
    assert "startRun" in script.text


def test_invalid_target_is_rejected(client):
    url = demo_url(client)
    response = client.post("/api/runs", json=run_config(url, target_url="ftp://127.0.0.1/", authorization_acknowledged=False))
    assert response.status_code == 400
    assert response.json()["errors"]


def test_run_lifecycle_stop_and_second_target_locked(client):
    url = demo_url(client)
    started = client.post("/api/runs", json=run_config(url, duration_seconds=15, max_duration_seconds=30))
    assert started.status_code == 201, started.text
    run = started.json()
    assert run["status"] in {"starting", "running"}
    seen = 0
    for _ in range(50):
        live = client.get(f"/api/runs/{run['id']}").json()
        seen = (live.get("live") or {}).get("http_requests") or 0
        if seen >= 1:
            break
        time.sleep(0.1)
    assert seen >= 1
    blocked = client.post("/api/runs", json=run_config(url, target_url=f"{url}/about", label="should-not-start"))
    assert blocked.status_code == 409
    current = client.get("/api/runs/current").json()
    assert current["config"]["target_url"].rstrip("/") == f"{url}"
    assert current["config"]["label"] != "should-not-start"
    stopped = client.post(f"/api/runs/{run['id']}/stop")
    assert stopped.status_code == 200
    finished = _wait_until(client, run["id"])
    assert finished["status"] == "aborted"
    assert finished["summary"]["http_requests"] >= 1
    assert "test_password" not in finished["config"]


def test_smoke_journey_exports_and_baseline(client):
    url = demo_url(client)
    payload = run_config(
        url,
        workload="journey",
        virtual_users=2,
        duration_seconds=4,
        think_time_seconds=0,
        steps=[
            {"action": "open", "path": "/", "expect_status": 200, "expect_text": "Harbor Notes"},
            {"action": "click_link", "path": "/guide", "expect_status": 200, "expect_text": "Field guide"},
            {"action": "search", "path": "/search", "text": "capacity", "expect_status": 200, "expect_text": "Results for capacity"},
        ],
        test_password="s3cret-value",
    )
    started = client.post("/api/runs", json=payload)
    assert started.status_code == 201, started.text
    finished = _wait_until(client, started.json()["id"], timeout=25)
    assert finished["status"] == "passed", finished.get("error")
    assert finished["summary"]["http_requests"] > finished["summary"]["iterations"]
    assert finished["summary"]["journeys_failed"] == 0
    assert finished["demo"] is True
    assert finished["server_side"]["available"] is True
    blob = str(finished)
    assert "s3cret-value" not in blob
    html = client.get(f"/api/runs/{finished['id']}/export/html")
    csv = client.get(f"/api/runs/{finished['id']}/export/csv")
    exported = client.get(f"/api/runs/{finished['id']}/export/json")
    assert html.status_code == 200
    assert "DEMO DATA" in html.text
    assert "s3cret-value" not in html.text
    assert csv.status_code == 200
    assert "rps" in csv.text.splitlines()[0]
    assert exported.status_code == 200
    assert "s3cret-value" not in exported.text
    marked = client.post(f"/api/runs/{finished['id']}/baseline")
    assert marked.status_code == 200


def test_redirect_and_error_target_do_not_look_successful(client):
    url = demo_url(client)
    leaked = client.post("/api/runs", json=run_config(url, target_url=f"{url}/redirect-out", duration_seconds=2))
    assert leaked.status_code == 201
    failed = _wait_until(client, leaked.json()["id"])
    assert failed["status"] == "failed"
    assert failed["summary"] is None or failed["summary"].get("http_requests", 0) == 0

    errors = client.post(
        "/api/runs",
        json=run_config(url, target_url=f"{url}/error", duration_seconds=3, max_error_rate=0.01, abort_on_threshold=False, health_check=False),
    )
    assert errors.status_code == 201, errors.text
    done = _wait_until(client, errors.json()["id"])
    assert done["summary"]["http_failures"] == done["summary"]["http_requests"]
    assert done["status"] == "thresholds_failed"


def test_resource_limit_stops_after_repeated_samples(settings):
    from loadlab.models import RunConfig
    from loadlab.orchestrator import Active, Orchestrator

    orchestrator = Orchestrator(settings)
    config = RunConfig(
        target_url="http://127.0.0.1/",
        allowed_hosts=["127.0.0.1"],
        authorization_acknowledged=True,
        same_machine_acknowledged=True,
        cpu_stop_percent=90,
        duration_seconds=30,
        max_duration_seconds=60,
    )

    class Session:
        stopped = False

        def stop(self):
            self.stopped = True

    session = Session()
    active = Active(config=config, session=session, started_monotonic=0, plan_seconds=30)
    run_id = "20261017-120000-abc123"
    orchestrator.runs[run_id] = {"id": run_id, "status": "running", "logs": [], "series": []}
    orchestrator.actives[run_id] = active
    snapshot = {"http_requests": 0, "http_failures": 0, "latency_ms": {}}
    resources = {"cpu_percent": 95, "memory_percent": 10, "engine_cpu_percent_of_machine": 10}
    orchestrator._apply_limits(run_id, active, snapshot, resources, 12)
    orchestrator._apply_limits(run_id, active, snapshot, resources, 12)
    assert active.stop_reason is None
    orchestrator._apply_limits(run_id, active, snapshot, resources, 12)
    assert active.stop_reason == "resource"
    assert session.stopped
