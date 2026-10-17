from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

from loadlab.engines.base import EngineResult
from loadlab.metrics import MetricAccumulator, overlay_k6_summary, threshold_results
from loadlab.models import RunConfig
from loadlab.plan import Plan
from loadlab.process import kill_tree, windows_flags
from loadlab.scriptgen import render_k6_script

PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


class K6Session:
    engine_name = "k6"

    def __init__(self, config: RunConfig, plan: Plan, workdir: Path, k6_path: Path, run_id: str) -> None:
        self.config = config
        self.plan = plan
        self.workdir = workdir
        self.k6_path = k6_path
        self.run_id = run_id
        self.acc = MetricAccumulator()
        self.proc: subprocess.Popen | None = None
        self.logs: list[str] = []
        self._log_lock = threading.Lock()
        self.error: str | None = None
        self.started = time.monotonic()
        self._ndjson = workdir / "metrics.ndjson"
        self._summary = workdir / "k6-summary.json"
        self._offset = 0
        self._remainder = ""

    def start(self) -> None:
        self.workdir.mkdir(parents=True, exist_ok=True)
        script = render_k6_script(self.config, self.plan, self.run_id)
        (self.workdir / "script.js").write_text(script, encoding="utf-8")
        env = os.environ.copy()
        for key in PROXY_KEYS:
            env.pop(key, None)
        env["K6_NO_USAGE_REPORT"] = "true"
        if self.config.proxy_url:
            env["HTTP_PROXY"] = self.config.proxy_url
            env["HTTPS_PROXY"] = self.config.proxy_url
        self.started = time.monotonic()
        try:
            self.proc = subprocess.Popen(
                [
                    str(self.k6_path),
                    "run",
                    "--out",
                    "json=metrics.ndjson",
                    "--summary-mode",
                    "compact",
                    "script.js",
                ],
                cwd=self.workdir,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=windows_flags(),
            )
        except OSError as exc:
            self.error = f"Could not start k6: {exc}"
            raise
        threading.Thread(target=self._read_output, name="loadlab-k6-log", daemon=True).start()

    def poll(self) -> dict:
        self._read_metrics()
        return self.acc.snapshot(time.monotonic() - self.started)

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            kill_tree(self.proc.pid)

    def finished(self) -> bool:
        if self.error and self.proc is None:
            return True
        return self.proc is not None and self.proc.poll() is not None

    def wait(self, timeout: float) -> None:
        if self.proc is not None:
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.stop()

    def result(self) -> EngineResult:
        self.wait(15)
        self._read_metrics()
        summary = self._load_summary()
        code = self.proc.returncode if self.proc is not None else 1
        if code is None:
            code = 1
            if not self.error:
                self.error = "k6 ended without an exit code."
        return EngineResult(
            exit_code=code,
            engine=self.engine_name,
            error=self.error,
            summary=summary,
            thresholds=threshold_results(summary or {}),
        )

    def pids(self) -> list[int]:
        if self.proc is None or self.proc.poll() is not None:
            return []
        return [self.proc.pid]

    def drain_logs(self) -> list[str]:
        with self._log_lock:
            lines = self.logs[:]
            self.logs.clear()
        return lines

    def overlay(self, snapshot: dict) -> dict:
        summary = self._load_summary()
        if summary:
            overlay_k6_summary(snapshot, summary)
        return snapshot

    def _read_output(self) -> None:
        if self.proc is None or self.proc.stdout is None:
            return
        for raw in self.proc.stdout:
            text = raw.decode("utf-8", "replace").strip()
            if not text or text.startswith("running ("):
                continue
            with self._log_lock:
                self.logs.append(text)
                del self.logs[:-200]

    def _read_metrics(self) -> None:
        if not self._ndjson.is_file():
            return
        with self._ndjson.open("r", encoding="utf-8", errors="replace") as handle:
            handle.seek(self._offset)
            chunk = handle.read()
            self._offset = handle.tell()
        if not chunk and not self._remainder:
            return
        text = self._remainder + chunk
        if text and not text.endswith("\n"):
            lines = text.split("\n")
            self._remainder = lines.pop() if lines else text
            payload = "\n".join(lines)
        else:
            self._remainder = ""
            payload = text
        if payload:
            self.acc.consume_ndjson(payload if payload.endswith("\n") else payload + "\n")

    def _load_summary(self) -> dict | None:
        if not self._summary.is_file():
            return None
        try:
            return json.loads(self._summary.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
