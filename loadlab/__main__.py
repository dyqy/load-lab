from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import webbrowser

import uvicorn

from loadlab import __version__
from loadlab.settings import Settings


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Start the Local Load Lab dashboard on localhost.")
    parser.add_argument("--open", action="store_true", help="Open the dashboard in the default browser.")
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env()
    except Exception as exc:
        raise SystemExit(str(exc)) from exc
    _ensure_free(settings.host, settings.port)
    url = settings.dashboard_url
    print(flush=True)
    print("  Local Load Lab", __version__, flush=True)
    print(f"  Open this dashboard: {url}", flush=True)
    print("  Bound to localhost only. It is not reachable from other machines.", flush=True)
    print("  Press Ctrl+C to stop the dashboard. An active test stops with it.", flush=True)
    print(flush=True)
    if args.open:
        threading.Timer(0.8, lambda: _open_browser(url)).start()
    uvicorn.run(
        "loadlab.api.app:app",
        host=settings.host,
        port=settings.port,
        reload=False,
        workers=1,
        log_level="info",
    )


def _ensure_free(host: str, port: int) -> None:
    bind_host = "127.0.0.1" if host == "localhost" else host
    with socket.socket(socket.AF_INET if ":" not in bind_host else socket.AF_INET6, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((bind_host, port))
        except OSError as exc:
            raise SystemExit(
                f"{bind_host}:{port} is already in use, so the dashboard cannot open there. "
                "Close the other Local Load Lab window, or set LOADLAB_PORT to a free port."
            ) from exc


def _open_browser(url: str) -> None:
    if sys.platform == "win32":
        os.startfile(url)  # noqa: S606 - opens the local dashboard the user just started
        return
    webbrowser.open(url)


if __name__ == "__main__":
    main()
