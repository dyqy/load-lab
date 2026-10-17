from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

from loadlab.doctor import clear_playwright_cache, playwright_status

CREATE_NO_WINDOW = 0x08000000


class BrowserInstaller:
    """Installs Playwright and the Chromium browser on demand, from inside the dashboard.

    Browser, hybrid, and analytics runs need Playwright plus a Chromium build. Rather than
    asking the user to run two commands by hand, this runs them in a background thread against
    the same virtual environment the dashboard is using, and reports progress to the UI.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.running = False
        self.done = False
        self.ok = False
        self.log: list[str] = []

    def status(self) -> dict:
        with self._lock:
            return self._status_locked()

    def start(self) -> dict:
        with self._lock:
            if self.running:
                return self._status_locked()
            self.running = True
            self.done = False
            self.ok = False
            self.log = []
            self._thread = threading.Thread(target=self._run, name="loadlab-browser-install", daemon=True)
            self._thread.start()
            return self._status_locked()

    def _status_locked(self) -> dict:
        return {
            "running": self.running,
            "done": self.done,
            "ok": self.ok,
            "log": self.log[-120:],
            "playwright": playwright_status(),
        }

    def _append(self, line: str) -> None:
        text = line.rstrip()
        if not text:
            return
        with self._lock:
            self.log.append(text)
            del self.log[:-600]

    def _run(self) -> None:
        requirements = self.root / "requirements-browser.txt"
        steps = [
            (
                [sys.executable, "-m", "pip", "install", "-r", str(requirements)],
                "Installing the Playwright Python package",
            ),
            (
                [sys.executable, "-m", "playwright", "install", "chromium"],
                "Downloading the Chromium browser (about 150 MB, one time)",
            ),
        ]
        ok = True
        for command, label in steps:
            self._append(f"> {label}")
            try:
                completed = subprocess.run(
                    command,
                    cwd=str(self.root),
                    capture_output=True,
                    text=True,
                    timeout=1800,
                    creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
            except Exception as exc:  # noqa: BLE001 - surface any launch error to the UI
                self._append(f"Failed to run the command: {exc}")
                ok = False
                break
            output = (completed.stdout or "") + (completed.stderr or "")
            for line in output.splitlines()[-30:]:
                self._append(line)
            if completed.returncode != 0:
                self._append(f"The command exited with code {completed.returncode}.")
                ok = False
                break

        clear_playwright_cache()
        status = playwright_status()
        if ok and status.get("browser"):
            self._append("Done. Browser support is ready — you can start a browser or analytics test.")
        elif ok:
            ok = False
            self._append("The install finished but Chromium was not detected. Check the log above and try again.")
        with self._lock:
            self.running = False
            self.done = True
            self.ok = ok
