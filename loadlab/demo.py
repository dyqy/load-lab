from __future__ import annotations

import json
import threading
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from loadlab.settings import Settings


class DemoState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests = 0

    def hit(self) -> int:
        with self._lock:
            self.requests += 1
            return self.requests


class DemoManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.httpd: ThreadingHTTPServer | None = None
        self.base_url: str | None = None

    def start(self) -> str:
        if self.httpd is not None and self.base_url:
            return self.base_url
        host = "127.0.0.1"
        try:
            server = ThreadingHTTPServer((host, self.settings.demo_port), DemoHandler)
        except OSError as exc:
            raise RuntimeError(
                f"Could not start the demo target on {host}:{self.settings.demo_port}. "
                "Another program is using that port. Set LOADLAB_DEMO_PORT to a free port and start again."
            ) from exc
        server.state = DemoState()  # type: ignore[attr-defined]
        bound_port = server.server_address[1]
        self.httpd = server
        self.base_url = f"http://127.0.0.1:{bound_port}"
        threading.Thread(target=server.serve_forever, name="loadlab-demo", daemon=True).start()
        return self.base_url

    def stop(self) -> None:
        if self.httpd is None:
            return
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd = None
        self.base_url = None

    def status(self) -> dict:
        return {"running": self.base_url is not None, "url": self.base_url}


class DemoHandler(BaseHTTPRequestHandler):
    server: ThreadingHTTPServer

    def do_GET(self) -> None:  # noqa: N802
        self.server.state.hit()  # type: ignore[attr-defined]
        path = urlsplit(self.path).path or "/"
        query = parse_qs(urlsplit(self.path).query)
        if path == "/health":
            body = json.dumps({"ok": True, "demo": True, "requests": self.server.state.requests}).encode()  # type: ignore[attr-defined]
            self._bytes(200, body, "application/json; charset=utf-8")
            return
        if path == "/error":
            self._bytes(500, b"demo error", "text/plain; charset=utf-8")
            return
        if path == "/redirect-in":
            self.send_response(302)
            self.send_header("Location", "/guide")
            self.end_headers()
            return
        if path == "/redirect-out":
            self.send_response(302)
            self.send_header("Location", "https://example.com/")
            self.end_headers()
            return
        if path == "/search":
            term = (query.get("q") or [""])[0]
            self._html(200, search_page(term))
            return
        pages = {"/": home_page, "/guide": guide_page, "/about": about_page}
        builder = pages.get(path)
        if builder is None:
            self._html(404, missing_page())
            return
        self._html(200, builder())

    def log_message(self, fmt: str, *args) -> None:
        return

    def _html(self, status: int, document: str) -> None:
        self._bytes(status, document.encode("utf-8"), "text/html; charset=utf-8")

    def _bytes(self, status: int, payload: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)


def shell(title: str, active: str, body: str) -> str:
    def current(name: str) -> str:
        return ' aria-current="page"' if name == active else ""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ margin: 0; background: #f4efe4; color: #221c14; font-family: Georgia, "Palatino Linotype", serif; }}
  .banner {{ background: #6e2f22; color: #f8efe2; padding: 8px 20px; font-family: Consolas, monospace; font-size: 13px; }}
  header {{ display: flex; justify-content: space-between; gap: 24px; align-items: end; padding: 28px 20px 10px; }}
  .mark {{ margin: 0; font-size: 28px; }}
  nav {{ display: flex; gap: 16px; }}
  a {{ color: #6e2f22; }}
  main {{ max-width: 720px; padding: 10px 20px 64px; }}
  button, input {{ font: inherit; }}
  input {{ padding: 8px 10px; border: 1px solid #221c14; background: white; }}
  button {{ background: #221c14; color: #f4efe4; border: 0; padding: 8px 14px; cursor: pointer; }}
  #capacity-notes {{ border-left: 3px solid #6e2f22; padding-left: 12px; }}
</style>
</head>
<body>
<p class="banner">Local Load Lab demo fixture. Demo data. Not a production site.</p>
<header>
  <p class="mark">Harbor Notes</p>
  <nav>
    <a id="nav-home" href="/"{current("home")}>Home</a>
    <a id="nav-guide" href="/guide"{current("guide")}>Guide</a>
    <a id="nav-about" href="/about"{current("about")}>About</a>
  </nav>
</header>
<main>{body}</main>
</body>
</html>"""


def home_page() -> str:
    return shell(
        "Harbor Notes",
        "home",
        """
        <h1>Harbor Notes</h1>
        <p>A small reading-room fixture used to try Local Load Lab without leaving this computer.</p>
        <p>Open the field guide, expand the notes, and run the harmless search.</p>
        """,
    )


def guide_page() -> str:
    return shell(
        "Field guide",
        "guide",
        """
        <h1>Field guide</h1>
        <p>The guide lists ordinary visits: arrive, look around, ask a short question, and leave.</p>
        <p><button id="expand" type="button">Show capacity notes</button></p>
        <p id="capacity-notes" hidden>Capacity notes stay on this page and do not change anything.</p>
        <form id="search-form" action="/search" method="get">
          <label for="q">Search the notes</label>
          <input id="q" name="q" type="search" value="">
          <button id="search-submit" type="submit">Search</button>
        </form>
        <script>
          document.getElementById("expand").addEventListener("click", function () {
            document.getElementById("capacity-notes").hidden = false;
          });
        </script>
        """,
    )


def about_page() -> str:
    return shell(
        "About Harbor Notes",
        "about",
        """
        <h1>About Harbor Notes</h1>
        <p>This site exists so the load lab can rehearse navigation, search, and reports on localhost.</p>
        """,
    )


def search_page(term: str) -> str:
    safe = escape(term)
    return shell(
        "Search",
        "home",
        f"""
        <h1>Search</h1>
        <p>Results for {safe}</p>
        <p>The search only echoes the query. It does not store it or contact another service.</p>
        <p><a href="/">Back to Harbor Notes</a></p>
        """,
    )


def missing_page() -> str:
    return shell("Missing", "home", "<h1>Not found</h1><p>That path is not part of the demo.</p>")


def main() -> None:
    settings = Settings.from_env()
    manager = DemoManager(settings)
    url = manager.start()
    print(f"Harbor Notes demo: {url}")
    print("Press Ctrl+C to stop the demo.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        manager.stop()


if __name__ == "__main__":
    main()
