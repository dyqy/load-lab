from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from loadlab.api.app import create_app
from loadlab.settings import Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(root=tmp_path, data_dir=tmp_path / "data", demo_port=0, port=8765)


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


def demo_url(client) -> str:
    response = client.post("/api/demo/start")
    assert response.status_code == 200, response.text
    return response.json()["url"]


def run_config(url: str, **overrides) -> dict:
    payload = {
        "target_url": f"{url}/",
        "allowed_hosts": ["127.0.0.1"],
        "allowed_path_prefixes": ["/"],
        "authorization_acknowledged": True,
        "same_machine_acknowledged": True,
        "health_check": True,
        "engine_preference": "builtin",
        "mode": "concurrency",
        "workload": "single_request",
        "virtual_users": 2,
        "duration_seconds": 3,
        "ramp_up_seconds": 0,
        "ramp_down_seconds": 0,
        "warmup_seconds": 0,
        "think_time_seconds": 0,
        "max_duration_seconds": 20,
        "max_error_rate": 0.5,
        "p95_ms": 2000,
        "p99_ms": 4000,
        "request_timeout_ms": 3000,
        "execution": "http",
        "browser_workers": 0,
        "abort_on_threshold": False,
    }
    payload.update(overrides)
    return payload
