from __future__ import annotations

from loadlab.models import RunConfig
from loadlab.plan import build_plan
from loadlab.safety import evaluate
from loadlab.scriptgen import render_k6_script


def _config(**overrides) -> RunConfig:
    payload = {
        "target_url": "http://127.0.0.1:8766/",
        "allowed_hosts": ["127.0.0.1"],
        "authorization_acknowledged": True,
        "same_machine_acknowledged": True,
        "virtual_users": 2,
        "duration_seconds": 5,
        "max_duration_seconds": 30,
    }
    payload.update(overrides)
    return RunConfig(**payload)


def test_missing_authorization_is_rejected():
    result = evaluate(_config(authorization_acknowledged=False), k6_available=False, root_k6=False)
    assert any("authorization" in error.lower() for error in result.errors)


def test_bad_scheme_is_rejected():
    result = evaluate(_config(target_url="ftp://127.0.0.1/"), k6_available=False, root_k6=False)
    assert result.errors


def test_high_load_needs_acknowledgement():
    result = evaluate(_config(virtual_users=40), k6_available=True, root_k6=True)
    assert result.requires_high_load_ack
    assert any("safety limits" in error for error in result.errors)
    allowed = evaluate(_config(virtual_users=40, acknowledge_high_load=True), k6_available=True, root_k6=True)
    assert not any("safety limits" in error for error in allowed.errors)


def test_sensitive_path_is_blocked_until_acknowledged():
    result = evaluate(_config(target_url="http://127.0.0.1:8766/checkout"), k6_available=False, root_k6=False)
    assert result.requires_sensitive_ack
    assert any("sensitive" in error.lower() for error in result.errors)


def test_k6_script_keeps_allowlist_and_omits_password():
    config = _config(
        mode="arrival_rate",
        iteration_rate=5,
        virtual_users=8,
        test_password="s3cret-value",
        steps=[{
            "action": "fill",
            "selector": "#password",
            "secret": "password",
            "expect_status": None,
        }],
        workload="journey",
    )
    script = render_k6_script(config, build_plan(config), "run-1")
    assert "ramping-arrival-rate" not in script or "constant-arrival-rate" in script
    assert "127.0.0.1" in script
    assert "s3cret-value" not in script
    assert "blocked url outside allowlist" in script
    assert "http_req_failed" in script
    assert "new URL(" not in script


def test_constant_plan_does_not_ramp_across_the_whole_run():
    plan = build_plan(_config(duration_seconds=12, ramp_up_seconds=0, ramp_down_seconds=0, warmup_seconds=0))
    assert plan.constant
    assert plan.total_seconds == 12
    assert plan.peak == 2
