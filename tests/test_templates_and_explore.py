from __future__ import annotations

from loadlab.models import RunConfig
from loadlab.presets import TEMPLATES, template_by_id
from loadlab.safety import evaluate


def _template_config(template_id: str, **overrides) -> RunConfig:
    template = template_by_id(template_id)
    assert template is not None
    payload = {
        "target_url": "https://staging.example.com/",
        "allowed_hosts": ["staging.example.com"],
        "authorization_acknowledged": True,
    }
    payload.update(template["config"])
    payload.update(overrides)
    return RunConfig(**payload)


def test_templates_endpoint_returns_three_usable_templates(client):
    response = client.get("/api/templates")
    assert response.status_code == 200
    templates = response.json()
    ids = [item["id"] for item in templates]
    assert ids == ["standard-k6", "ga-clickaround", "spike-ratelimit"]
    for item in templates:
        assert item["name"] and item["goal"] and item["detail"]
        # Every template config must build a valid RunConfig.
        RunConfig(
            target_url="https://staging.example.com/",
            allowed_hosts=["staging.example.com"],
            authorization_acknowledged=True,
            **item["config"],
        )


def test_ga_template_runs_real_browsers_for_analytics():
    config = _template_config("ga-clickaround")
    assert config.execution == "analytics"
    assert config.browser_workers >= 1
    assert config.virtual_users >= 1


def test_ga_template_requires_analytics_acknowledgement():
    result = evaluate(_template_config("ga-clickaround"), k6_available=True, root_k6=True)
    assert result.requires_analytics_ack
    assert any("analytics" in error.lower() for error in result.errors)
    allowed = evaluate(
        _template_config("ga-clickaround", analytics_risk_acknowledged=True),
        k6_available=True,
        root_k6=True,
    )
    assert not any("acknowledge the risk" in error.lower() for error in allowed.errors)


def test_analytics_user_count_is_a_visitor_target():
    from loadlab.analytics import (
        is_registered_hit,
        is_visitor_run,
        visitor_deadline_seconds,
        visitor_eta_seconds,
        visitor_worker_count,
    )

    config = _template_config("ga-clickaround", virtual_users=150, analytics_risk_acknowledged=True)
    assert is_visitor_run(config.execution, config.workload, len(config.steps))
    result = evaluate(config, k6_available=True, root_k6=True)
    assert not any("safety limits" in error for error in result.errors)
    assert not any("120 seconds" in error for error in result.errors)
    assert not result.requires_high_load_ack
    assert any("visitor target" in warning for warning in result.warnings)
    assert any("page view" in warning for warning in result.warnings)
    workers = visitor_worker_count(150, config.browser_workers)
    assert workers == 14
    assert visitor_eta_seconds(5000, workers) < 90 * 60
    assert visitor_deadline_seconds(150, workers) > 120
    # 100 visitors at an 8s pace finish inside the 75s window with 11 browsers.
    # 5000 visitors hit the hard cap.
    assert visitor_worker_count(100, 2) == 11
    assert visitor_worker_count(5000, 4) == 14
    assert is_registered_hit("https://www.google-analytics.com/g/collect?en=page_view&tid=G-TEST")
    assert is_registered_hit("https://region1.google-analytics.com/g/collect?en=page_view")
    assert not is_registered_hit("https://www.googletagmanager.com/gtag/js?id=G-TEST")
    assert not is_registered_hit("https://www.googletagmanager.com/gtm.js?id=GTM-TEST")


def test_worker_cap_follows_cpu_ram_and_gpu():
    from loadlab.analytics import visitor_worker_cap

    assert visitor_worker_cap(8, 31.1, True) == 14
    assert visitor_worker_cap(8, 31.1, False) == 10
    assert visitor_worker_cap(4, 8, False) == 4


def test_spike_template_pushes_above_safety_limits():
    config = _template_config("spike-ratelimit")
    # Simple ramp (no explicit stages) so the "Number of users" control drives the peak.
    assert config.stages is None
    assert config.ramp_up_seconds > 0
    result = evaluate(config, k6_available=True, root_k6=True)
    assert result.requires_high_load_ack


def test_browser_install_status_endpoint(client):
    response = client.get("/api/browser/install")
    assert response.status_code == 200
    body = response.json()
    for key in ("running", "done", "ok", "log", "playwright"):
        assert key in body


def test_explore_pages_is_bounded():
    assert RunConfig.model_fields["explore_pages"].default == 0
    low = _template_config("standard-k6", explore_pages=0)
    assert low.explore_pages == 0


def test_virtual_users_over_limit_reports_field_and_bound(client):
    url = client.post("/api/demo/start").json()["url"]
    payload = {
        "target_url": f"{url}/",
        "allowed_hosts": ["127.0.0.1"],
        "authorization_acknowledged": True,
        "same_machine_acknowledged": True,
        "virtual_users": 20000,
    }
    response = client.post("/api/validate", json=payload)
    assert response.status_code == 422
    detail = response.json()["detail"]
    hit = [item for item in detail if item["loc"][-1] == "virtual_users"]
    assert hit, detail
    assert hit[0]["ctx"]["le"] == 5000


def test_keep_going_lets_a_large_analytics_goal_run_until_stop():
    config = _template_config(
        "ga-clickaround",
        virtual_users=1000,
        analytics_risk_acknowledged=True,
        run_until_stopped=True,
    )
    result = evaluate(config, k6_available=True, root_k6=True)
    assert not any("300 or less" in error for error in result.errors)
    assert not result.requires_high_load_ack
    assert any("press Stop" in warning for warning in result.warnings)
    http = _template_config("standard-k6", virtual_users=1000)
    blocked = evaluate(http, k6_available=True, root_k6=True)
    assert any("300 or less" in error for error in blocked.errors)
