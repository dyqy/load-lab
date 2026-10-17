from __future__ import annotations

from pathlib import Path

from loadlab.doctor import choose_http_engine
from loadlab.engines.base import EngineResult
from loadlab.engines.browser import BrowserSession
from loadlab.engines.builtin import BuiltinSession
from loadlab.engines.k6 import K6Session
from loadlab.models import RunConfig
from loadlab.plan import Plan


class HybridSession:
    def __init__(self, http_session, browser_session: BrowserSession) -> None:
        self.http = http_session
        self.browser = browser_session
        self.engine_name = f"hybrid:{http_session.engine_name}+browser"

    def start(self) -> None:
        self.http.start()
        self.browser.start()

    def poll(self) -> dict:
        snapshot = self.http.poll()
        snapshot["browser"] = self.browser.browser_metrics()
        return snapshot

    def stop(self) -> None:
        self.http.stop()
        self.browser.stop()

    def finished(self) -> bool:
        return self.http.finished() and self.browser.finished()

    def wait(self, timeout: float) -> None:
        self.http.wait(timeout)
        self.browser.wait(timeout)

    def result(self) -> EngineResult:
        http_result = self.http.result()
        browser_result = self.browser.result()
        code = http_result.exit_code or 0
        if code == 0 and browser_result.exit_code:
            code = browser_result.exit_code
        return EngineResult(
            exit_code=code,
            engine=self.engine_name,
            error=http_result.error or browser_result.error,
            summary=http_result.summary,
            thresholds=http_result.thresholds,
        )

    def pids(self) -> list[int]:
        return self.http.pids()

    def drain_logs(self) -> list[str]:
        return self.http.drain_logs() + self.browser.drain_logs()

    def overlay(self, snapshot: dict) -> dict:
        if hasattr(self.http, "overlay"):
            self.http.overlay(snapshot)
        snapshot["browser"] = self.browser.browser_metrics()
        return snapshot


def open_session(config: RunConfig, plan: Plan, workdir: Path, k6_path: Path | None, run_id: str):
    def http_session():
        engine = choose_http_engine(config.engine_preference, k6_path is not None)
        if engine == "k6":
            if k6_path is None:
                raise RuntimeError("k6 is not available.")
            return K6Session(config, plan, workdir, k6_path, run_id)
        return BuiltinSession(config, plan)

    if config.execution == "http":
        return http_session()
    browser = BrowserSession(config, plan)
    if config.execution in {"browser", "analytics"}:
        return browser
    return HybridSession(http_session(), browser)
