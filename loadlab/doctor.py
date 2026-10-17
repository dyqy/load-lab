from __future__ import annotations

import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000


def find_k6(explicit: str | None, bundled: Path) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.append(bundled)
    found = shutil.which("k6")
    if found:
        candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


@lru_cache(maxsize=4)
def k6_version(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        completed = subprocess.run(
            [str(path), "version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (completed.stdout or completed.stderr or "").strip()
    return text.splitlines()[0] if text else None


def choose_http_engine(preference: str, k6_available: bool) -> str:
    if preference == "k6":
        if not k6_available:
            raise RuntimeError(
                "k6 was requested but k6.exe is not on PATH or in .tools\\k6. "
                "Install it with: winget install k6 --source winget. "
                "Or run scripts\\install-k6.ps1. You can also choose the built-in engine for a small smoke test."
            )
        return "k6"
    if preference == "builtin":
        return "builtin"
    return "k6" if k6_available else "builtin"


@lru_cache(maxsize=1)
def playwright_status() -> dict:
    hint = (
        "Browser runs need Playwright and Chromium. From the project folder run: "
        ".\\.venv\\Scripts\\python -m pip install -r requirements-browser.txt; "
        ".\\.venv\\Scripts\\python -m playwright install chromium"
    )
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"installed": False, "browser": False, "path": None, "hint": hint}
    try:
        with sync_playwright() as playwright:
            executable = Path(playwright.chromium.executable_path)
    except Exception as exc:  # noqa: BLE001 - surface the installer error to the dashboard
        return {"installed": True, "browser": False, "path": None, "hint": hint, "error": str(exc)}
    return {
        "installed": True,
        "browser": executable.is_file(),
        "path": str(executable) if executable.is_file() else None,
        "hint": hint,
    }


def clear_playwright_cache() -> None:
    playwright_status.cache_clear()
