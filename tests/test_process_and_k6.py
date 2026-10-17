from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from loadlab.process import kill_tree
from tests.conftest import demo_url, run_config

K6 = Path(r"D:\Projects\Load Balance\.tools\k6\k6.exe")


def test_stop_kills_a_windows_process_tree():
    child_code = "import time; time.sleep(120)"
    parent_code = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', %r])\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(120)\n"
    ) % child_code
    proc = subprocess.Popen(
        [sys.executable, "-c", parent_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    line = proc.stdout.readline().strip()
    grandchild = int(line)
    kill_tree(proc.pid)
    proc.wait(timeout=10)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        probe = subprocess.run(["tasklist", "/FI", f"PID eq {grandchild}"], capture_output=True, text=True)
        if str(grandchild) not in probe.stdout:
            return
        time.sleep(0.2)
    raise AssertionError(f"grandchild {grandchild} was still running")


@pytest.mark.skipif(not K6.is_file(), reason="k6 binary was not downloaded")
def test_k6_smoke_against_demo(client, settings):
    settings.k6_path = str(K6)
    client.app.state.orchestrator.k6_path = K6
    url = demo_url(client)
    started = client.post(
        "/api/runs",
        json=run_config(url, engine_preference="k6", duration_seconds=4, virtual_users=2, think_time_seconds=0),
    )
    assert started.status_code == 201, started.text
    deadline = time.monotonic() + 40
    last = {}
    while time.monotonic() < deadline:
        last = client.get(f"/api/runs/{started.json()['id']}").json()
        if last["status"] not in {"starting", "running", "stopping"}:
            break
        time.sleep(0.3)
    assert last["status"] == "passed", last.get("error") or last.get("logs")
    assert last["engine"] == "k6"
    assert last["summary"]["http_requests"] >= 4
    assert last["summary"]["http_rps"] > 0
    assert "s3cret" not in str(last)


@pytest.mark.skipif(not K6.is_file(), reason="k6 binary was not downloaded")
def test_k6_journey_against_demo(client, settings):
    settings.k6_path = str(K6)
    client.app.state.orchestrator.k6_path = K6
    url = demo_url(client)
    started = client.post(
        "/api/runs",
        json=run_config(
            url,
            engine_preference="k6",
            duration_seconds=4,
            virtual_users=1,
            workload="journey",
            steps=[
                {"action": "open", "path": "/", "expect_status": 200, "expect_text": "Harbor Notes"},
                {"action": "click_link", "path": "/guide", "expect_status": 200, "expect_text": "Field guide"},
                {"action": "search", "path": "/search", "text": "capacity", "expect_status": 200, "expect_text": "Results for capacity"},
            ],
        ),
    )
    assert started.status_code == 201, started.text
    deadline = time.monotonic() + 40
    last = {}
    while time.monotonic() < deadline:
        last = client.get(f"/api/runs/{started.json()['id']}").json()
        if last["status"] not in {"starting", "running", "stopping"}:
            break
        time.sleep(0.3)
    assert last["status"] == "passed", last.get("error") or last.get("logs")
    assert last["summary"]["http_requests"] >= 3
    assert last["summary"]["journeys_passed"] >= 1
