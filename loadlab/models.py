from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

USER_AGENT = "LocalLoadLab/1.0 (authorized-test)"


class JourneyStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["open", "click_link", "click", "search", "fill", "wait"]
    path: str | None = None
    selector: str | None = None
    submit_selector: str | None = None
    text: str | None = None
    secret: Literal["password"] | None = None
    expect_text: str | None = None
    expect_status: int | None = 200
    wait_ms: int = Field(default=0, ge=0, le=60_000)


class Stage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duration_seconds: int = Field(ge=1, le=1800)
    target: float = Field(ge=0, le=500)


class RunConfig(BaseModel):
    """A single authorized test definition. Passwords never leave process memory."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(default="", max_length=120)
    target_url: str
    allowed_hosts: list[str] = Field(default_factory=list)
    allowed_path_prefixes: list[str] = Field(default_factory=lambda: ["/"])
    health_check: bool = True
    authorization_acknowledged: bool = False
    same_machine_acknowledged: bool = False
    acknowledge_high_load: bool = False
    acknowledge_sensitive_paths: bool = False
    analytics_risk_acknowledged: bool = False
    proxy_acknowledged: bool = False
    run_until_stopped: bool = False
    mode: Literal["concurrency", "arrival_rate"] = "concurrency"
    workload: Literal["single_request", "journey"] = "single_request"
    virtual_users: int = Field(default=2, ge=1, le=5000)
    iteration_rate: float | None = Field(default=None, ge=0, le=200)
    duration_seconds: int = Field(default=12, ge=1, le=1800)
    ramp_up_seconds: int = Field(default=0, ge=0, le=1800)
    ramp_down_seconds: int = Field(default=0, ge=0, le=1800)
    warmup_seconds: int = Field(default=0, ge=0, le=1800)
    think_time_seconds: float = Field(default=0.2, ge=0, le=30)
    max_duration_seconds: int = Field(default=60, ge=1, le=1800)
    max_error_rate: float = Field(default=0.05, ge=0, le=1)
    p95_ms: int = Field(default=800, ge=1, le=120_000)
    p99_ms: int = Field(default=1500, ge=1, le=120_000)
    request_timeout_ms: int = Field(default=10_000, ge=100, le=120_000)
    download_assets: bool = False
    reset_cookies: bool = True
    abort_on_threshold: bool = True
    cpu_stop_percent: float | None = Field(default=None, ge=50, le=100)
    memory_stop_percent: float | None = Field(default=None, ge=50, le=100)
    engine_preference: Literal["auto", "k6", "builtin"] = "auto"
    execution: Literal["http", "browser", "hybrid", "analytics"] = "http"
    browser_workers: int = Field(default=0, ge=0, le=6)
    explore_pages: int = Field(default=0, ge=0, le=20)
    proxy_url: str | None = None
    steps: list[JourneyStep] = Field(default_factory=list)
    stages: list[Stage] | None = None
    preset: str | None = None
    notes: str = Field(default="", max_length=2000)
    test_username: str | None = Field(default=None, max_length=200)
    test_password: SecretStr | None = None


def public_config(config: RunConfig) -> dict:
    data = config.model_dump(mode="json", exclude={"test_password"})
    data["has_test_password"] = config.test_password is not None
    return data
