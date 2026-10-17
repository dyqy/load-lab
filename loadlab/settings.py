from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class Settings(BaseModel):
    root: Path = Field(default_factory=lambda: Path.cwd().resolve())
    host: str = "127.0.0.1"
    port: int = 8765
    demo_host: str = "127.0.0.1"
    demo_port: int = 8766
    data_dir: Path | None = None
    k6_path: str | None = None

    @field_validator("host", "demo_host")
    @classmethod
    def localhost_only(cls, value: str) -> str:
        if value.strip().lower() not in LOOPBACK_HOSTS:
            raise ValueError(
                f"Refusing to bind to {value}. Local Load Lab only listens on 127.0.0.1, localhost, or ::1."
            )
        return "127.0.0.1" if value.strip().lower() != "::1" else "::1"

    @field_validator("port", "demo_port")
    @classmethod
    def port_range(cls, value: int) -> int:
        if value != 0 and not 1 <= value <= 65535:
            raise ValueError("Port must be between 1 and 65535.")
        return value

    @classmethod
    def from_env(cls) -> Settings:
        root = Path(os.environ.get("LOADLAB_ROOT", Path.cwd())).resolve()
        data = os.environ.get("LOADLAB_DATA_DIR")
        return cls(
            root=root,
            host=os.environ.get("LOADLAB_HOST", "127.0.0.1"),
            port=int(os.environ.get("LOADLAB_PORT", "8765")),
            demo_host=os.environ.get("LOADLAB_DEMO_HOST", "127.0.0.1"),
            demo_port=int(os.environ.get("LOADLAB_DEMO_PORT", "8766")),
            data_dir=Path(data) if data else None,
            k6_path=os.environ.get("LOADLAB_K6_PATH") or None,
        )

    @property
    def data_path(self) -> Path:
        return self.data_dir if self.data_dir is not None else self.root / "data"

    @property
    def dashboard_url(self) -> str:
        host = "127.0.0.1" if self.host == "localhost" else self.host
        return f"http://{host}:{self.port}"

    @property
    def scenarios_dir(self) -> Path:
        return self.root / "scenarios"

    @property
    def bundled_k6(self) -> Path:
        return self.root / ".tools" / "k6" / "k6.exe"
