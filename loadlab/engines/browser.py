from __future__ import annotations

import asyncio
import random
import re
import threading
import time
from urllib.parse import urljoin, urlsplit

from loadlab.analytics import (
    HOLD_SECONDS,
    UNTIL_STOP_SECONDS,
    describe_analytics_request,
    is_analytics_host,
    is_registered_hit,
    is_visitor_run,
    visitor_deadline_seconds,
    visitor_worker_cap,
    visitor_worker_count,
)
from loadlab.engines.base import EngineResult
from loadlab.metrics import MetricAccumulator, percentile
from loadlab.models import RunConfig
from loadlab.netpolicy import host_permitted, parse_allow_entry, parse_http_url, path_permitted
from loadlab.plan import Plan

# A normal desktop Chrome identity. HeadlessChrome is skipped by some analytics tags.
VISITOR_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
CONSENT_NAME = re.compile(
    r"^(accept all|allow all|accept cookies|allow cookies|i agree|agree|got it|accept)$",
    re.IGNORECASE,
)

# Pictures, video, and stylesheets are skipped. The tag is a script, and links
# can be clicked from the document without painting the full page.
LEAN_ABORT = {"image", "media", "font", "stylesheet", "texttrack", "manifest"}
ENGAGEMENT_SECONDS = 0.5
VISITOR_CLICKS = 3
# Full Chromium (not the headless shell) plus these flags. The shell turns on
# SwiftShader and never reaches the discrete GPU. --headless=new is passed
# separately so the window stays off-screen while ANGLE paints on the RTX.
GPU_ARGS = [
    "--headless=new",
    "--enable-gpu",
    "--ignore-gpu-blocklist",
    "--enable-gpu-rasterization",
    "--enable-zero-copy",
    "--use-gl=angle",
    "--use-angle=d3d11",
    "--force_high_performance_gpu",
]
SKIP_SUFFIXES = (
    ".css", ".js", ".mjs", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp",
    ".woff", ".woff2", ".map", ".webmanifest", ".json", ".xml", ".txt", ".pdf",
)

RECORDER_SCRIPT = r"""
(() => {
  function cssPath(el) {
    if (!el || !el.tagName) return "";
    if (el.id) return "#" + CSS.escape(el.id);
    const name = el.getAttribute && el.getAttribute("name");
    if (name) return el.tagName.toLowerCase() + "[name='" + name.replace(/'/g, "") + "']";
    return el.tagName.toLowerCase();
  }
  document.addEventListener("click", (event) => {
    if (typeof recordStep !== "function") return;
    const target = event.target;
    if (!target || !target.closest) return;
    const password = target.closest("input[type='password']");
    if (password) return;
    const link = target.closest("a[href]");
    if (link) {
      let path = "";
      try { path = new URL(link.href, location.href).pathname; } catch (error) { return; }
      recordStep({ action: "click_link", path, selector: cssPath(link) });
      return;
    }
    const button = target.closest("button, input[type='submit']");
    if (!button) return;
    const form = button.form || button.closest("form");
    if (form) {
      const input = form.querySelector("input[type='search'], input[name='q'], input[type='text'], textarea");
      if (input && input.type === "password") return;
      let path = "/";
      try { path = new URL(form.action || location.href, location.href).pathname; } catch (error) { path = "/"; }
      recordStep({
        action: "search",
        path,
        selector: input ? cssPath(input) : "",
        submit_selector: cssPath(button),
        text: input ? String(input.value || "").slice(0, 200) : ""
      });
      return;
    }
    recordStep({ action: "click", selector: cssPath(button) });
  }, true);
})();
"""


def worker_count(config: RunConfig) -> int:
    if config.execution not in {"browser", "hybrid", "analytics"}:
        return 0
    if is_visitor_run(config.execution, config.workload, len(config.steps)):
        wanted = visitor_worker_count(config.virtual_users, config.browser_workers)
        return min(wanted, hardware_visitor_limit())
    if config.browser_workers > 0:
        return config.browser_workers
    return 1 if config.execution == "analytics" else 0


_HARDWARE_LIMIT: int | None = None


def hardware_visitor_limit() -> int:
    """Cap browsers from the CPU, RAM, and whether a discrete GPU can paint."""
    global _HARDWARE_LIMIT
    if _HARDWARE_LIMIT is not None:
        return _HARDWARE_LIMIT
    import psutil

    cores = psutil.cpu_count(logical=True) or 1
    memory_gb = psutil.virtual_memory().total / (1024 ** 3)
    _HARDWARE_LIMIT = visitor_worker_cap(cores, memory_gb, _discrete_gpu())
    return _HARDWARE_LIMIT


def _discrete_gpu() -> bool:
    import subprocess

    try:
        completed = subprocess.run(
            ["nvidia-smi", "-L"],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "GPU" in (completed.stdout or "")


class BrowserSession:
    engine_name = "browser"

    def __init__(self, config: RunConfig, plan: Plan) -> None:
        self.config = config
        self.plan = plan
        self.acc = MetricAccumulator()
        self.stop_event = threading.Event()
        self.done = threading.Event()
        self.error: str | None = None
        self.started = time.monotonic()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.browser = None
        self.logs: list[str] = []
        self._lock = threading.Lock()
        self._page_times: list[float] = []
        self._analytics: list[dict] = []
        self._hosts: set[str] = set()
        self._failures: list[str] = []
        self._passed = 0
        self._failed = 0
        self._blocked = 0
        self._active = 0
        self._analytics_hits = 0
        self._analytics_users = 0
        self._reserved = 0
        self.visitor_target = (
            config.virtual_users
            if is_visitor_run(config.execution, config.workload, len(config.steps))
            else 0
        )
        self.hold_until = 0.0
        parsed = parse_http_url(config.target_url)
        if parsed is None:
            raise ValueError("Target URL is not valid.")
        self._port = parsed.port
        self._entries = [parse_allow_entry(item) for item in config.allowed_hosts]
        self._prefixes = list(config.allowed_path_prefixes)
        self.capture_analytics = config.execution == "analytics"

    def start(self) -> None:
        self.started = time.monotonic()
        threading.Thread(target=self._thread_main, name="loadlab-browser", daemon=True).start()

    def poll(self) -> dict:
        snap = self.acc.snapshot(time.monotonic() - self.started)
        metrics = self.browser_metrics()
        snap["browser"] = metrics
        snap["journeys_passed"] = metrics["journeys_passed"]
        snap["journeys_failed"] = metrics["journeys_failed"]
        if self.visitor_target:
            snap["vus"] = metrics["analytics_users"]
            snap["vus_max"] = self.visitor_target
            snap["planned_seconds"] = self._deadline_seconds()
        else:
            snap["vus"] = metrics["active_workers"]
            snap["vus_max"] = metrics["workers"]
        return snap

    def browser_metrics(self) -> dict:
        with self._lock:
            times = list(self._page_times)
            return {
                "workers": worker_count(self.config),
                "active_workers": self._active,
                "journeys_passed": self._passed,
                "journeys_failed": self._failed,
                "visitor_target": self.visitor_target,
                "analytics_users": self._analytics_users,
                "hold_seconds_left": max(0, int(self.hold_until - time.monotonic())) if self.hold_until else 0,
                "run_until_stopped": self.config.run_until_stopped,
                "pages": len(times),
                "page_avg_ms": round(sum(times) / len(times), 1) if times else None,
                "page_p95_ms": round(percentile(times, 95) or 0, 1) if times else None,
                "analytics_requests": list(self._analytics[-40:]),
                "analytics_hosts": sorted(self._hosts),
                "blocked_third_party": self._blocked,
                "recent_failures": list(self._failures[-8:]),
                "capture_analytics": self.capture_analytics,
            }

    def stop(self) -> None:
        self.stop_event.set()
        loop = self.loop
        browser = self.browser
        if loop is None or browser is None:
            return

        async def _close() -> None:
            try:
                await browser.close()
            except Exception:
                pass

        try:
            asyncio.run_coroutine_threadsafe(_close(), loop).result(timeout=8)
        except Exception:
            pass

    def finished(self) -> bool:
        return self.done.is_set()

    def wait(self, timeout: float) -> None:
        self.done.wait(timeout)

    def result(self) -> EngineResult:
        self.wait(20)
        return EngineResult(exit_code=1 if self.error else 0, engine=self.engine_name, error=self.error)

    def pids(self) -> list[int]:
        return []

    def drain_logs(self) -> list[str]:
        with self._lock:
            lines = self.logs[:]
            self.logs.clear()
        return lines

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as exc:  # noqa: BLE001
            self.error = f"Browser engine failed: {exc}"
        finally:
            self.done.set()

    async def _main(self) -> None:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            self.error = "Playwright is not installed."
            return
        self.loop = asyncio.get_running_loop()
        async with async_playwright() as playwright:
            # headless=True selects Playwright's headless shell, which paints in
            # SwiftShader on the CPU. Visitor runs use the full Chromium binary
            # (headless=False) and --headless=new so Direct3D can bind the RTX.
            kwargs = {"headless": not bool(self.visitor_target)}
            if self.visitor_target:
                kwargs["args"] = [
                    "--disable-dev-shm-usage",
                    "--mute-audio",
                    "--disable-extensions",
                    "--disable-sync",
                    "--no-first-run",
                    "--disable-background-timer-throttling",
                    "--disable-renderer-backgrounding",
                    *GPU_ARGS,
                ]
            if self.config.proxy_url:
                kwargs["proxy"] = {"server": self.config.proxy_url}
            self.browser = await playwright.chromium.launch(**kwargs)
            tasks = []
            try:
                count = worker_count(self.config)
                opened = 0
                for index in range(count):
                    if self.stop_event.is_set():
                        break
                    if index:
                        await asyncio.sleep(0.2)
                    if index >= 4:
                        cpu, memory = self._machine_pressure()
                        if cpu >= 86 or memory >= 84:
                            self._log(
                                f"Holding at {opened} browsers. CPU {cpu:.0f}% and memory {memory:.0f}% "
                                "are high enough that more would stall the machine."
                            )
                            break
                    tasks.append(asyncio.create_task(self._worker()))
                    opened += 1
                if self.visitor_target:
                    self._log(
                        f"Opened {opened} browsers. Page script stays on the CPU. "
                        "Painting goes to the GPU through Direct3D."
                    )
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                await self.browser.close()
                self.browser = None

    def _deadline_seconds(self) -> int:
        if not self.visitor_target:
            return self.plan.total_seconds
        budget = max(self.plan.total_seconds, visitor_deadline_seconds(self.visitor_target, worker_count(self.config)))
        if self.config.run_until_stopped:
            return max(budget, UNTIL_STOP_SECONDS)
        return budget + HOLD_SECONDS

    async def _worker(self) -> None:
        with self._lock:
            self._active += 1
        deadline = self.started + self._deadline_seconds()
        try:
            while not self.stop_event.is_set() and time.monotonic() < deadline:
                claimed = False
                if self.visitor_target and not self.config.run_until_stopped:
                    if not self._claim_visitor():
                        return
                    claimed = True
                if self.visitor_target:
                    await self._wait_if_cpu_hot()
                context_kwargs = {
                    "user_agent": VISITOR_USER_AGENT,
                    "locale": "en-US",
                    "viewport": {"width": 1100, "height": 700},
                }
                if self.visitor_target:
                    context_kwargs["service_workers"] = "block"
                context = await self.browser.new_context(**context_kwargs)
                page = await context.new_page()
                await context.route("**/*", self._route)
                started = time.perf_counter()
                try:
                    if self.visitor_target:
                        paths = await self._counted_visit(page)
                        with self._lock:
                            self._analytics_users += 1
                            self._passed += 1
                            count = self._analytics_users
                        claimed = False
                        pages = ", ".join(paths) if paths else "/"
                        goal = self.visitor_target
                        extra = ""
                        if self.config.run_until_stopped and count >= goal:
                            extra = " Keeping this pace until you press Stop."
                        self._log(f"Google Analytics visitor {count} of {goal}. Pages: {pages}.{extra}")
                        if not self.config.run_until_stopped and count >= goal:
                            self._arm_hold()
                            await self._hold_session(page, max(self.config.request_timeout_ms, 15_000))
                            return
                    else:
                        await self._journey(page)
                        with self._lock:
                            self._passed += 1
                except Exception as exc:  # noqa: BLE001
                    if claimed:
                        self._release_visitor()
                        claimed = False
                    message = str(exc).splitlines()[0][:240]
                    with self._lock:
                        self._failed += 1
                        self._failures.append(message)
                        missed = self.visitor_target and self._analytics_users == 0 and self._failed >= 4
                    self._log(f"Browser visit failed: {message}")
                    if missed:
                        self.error = (
                            "Stopped after 4 visits because none of them called Google Analytics. "
                            "The site may be waiting on a cookie banner this test could not accept, "
                            "or its tag is blocked."
                        )
                        self.stop_event.set()
                finally:
                    with self._lock:
                        self._page_times.append((time.perf_counter() - started) * 1000)
                    await context.close()
                await self._sleep(0.05 if self.visitor_target else self.config.think_time_seconds)
        finally:
            with self._lock:
                self._active = max(0, self._active - 1)

    def _machine_pressure(self) -> tuple[float, float]:
        import psutil

        return psutil.cpu_percent(interval=0.15), psutil.virtual_memory().percent

    async def _wait_if_cpu_hot(self) -> None:
        """Leave headroom so extra browsers do not freeze the machine and drop analytics hits."""
        for _ in range(10):
            if self.stop_event.is_set():
                return
            cpu, memory = self._machine_pressure()
            if cpu < 88 and memory < 86:
                return
            await asyncio.sleep(0.35)

    def _claim_visitor(self) -> bool:
        with self._lock:
            if self._reserved >= self.visitor_target:
                return False
            self._reserved += 1
            return True

    def _release_visitor(self) -> None:
        with self._lock:
            self._reserved = max(0, self._reserved - 1)

    def _log(self, message: str) -> None:
        with self._lock:
            self.logs.append(message)

    async def _counted_visit(self, page) -> list[str]:
        """One fresh profile. Count it only after Google Analytics accepts a page view."""
        confirmed = {"ok": False}

        def on_response(response) -> None:
            if confirmed["ok"]:
                return
            try:
                if response.status >= 400 or not is_registered_hit(response.url):
                    return
            except Exception:  # noqa: BLE001
                return
            confirmed["ok"] = True

        page.on("response", on_response)
        timeout = max(self.config.request_timeout_ms, 15_000)
        response = await page.goto(self.config.target_url, wait_until="domcontentloaded", timeout=timeout)
        if response is None or response.status >= 400:
            status = None if response is None else response.status
            raise AssertionError(f"Opening the target returned status {status}.")
        if not await self._wait_for_analytics(lambda: confirmed["ok"], 8):
            await self._accept_consent(page)
        if not await self._wait_for_analytics(lambda: confirmed["ok"], 12):
            raise AssertionError(
                "This visit loaded the analytics script, but Google Analytics never accepted a page view. "
                "The tag may be waiting on consent, or the page was still loading."
            )
        clicked = await self._click_around(page, timeout, limit=1)
        await self._sleep(ENGAGEMENT_SECONDS)
        await self._flush_analytics(page)
        if not confirmed["ok"]:
            raise AssertionError("Google Analytics did not accept a page view for this visit.")
        return ["/", *clicked]

    def _arm_hold(self) -> None:
        announce = False
        with self._lock:
            if self.hold_until <= 0:
                self.hold_until = time.monotonic() + HOLD_SECONDS
                announce = True
        if announce:
            self._log("Goal reached. Open browsers keep clicking through different pages for 5 minutes.")

    async def _hold_session(self, page, timeout: int) -> None:
        while not self.stop_event.is_set() and self.hold_until and time.monotonic() < self.hold_until:
            await self._click_around(page, timeout, cycle=True)
            remaining = self.hold_until - time.monotonic()
            if remaining <= 0:
                return
            await self._sleep(min(6, remaining))

    async def _wait_for_analytics(self, seen, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.stop_event.is_set():
                return False
            if seen():
                return True
            await asyncio.sleep(0.25)
        return bool(seen())

    async def _accept_consent(self, page) -> None:
        if self.stop_event.is_set():
            return
        try:
            button = page.get_by_role("button", name=CONSENT_NAME)
            if await button.count():
                await button.first.click(timeout=800)
                await self._sleep(0.25)
        except Exception:  # noqa: BLE001 - a missing or odd banner should not fail the visit
            return

    async def _flush_analytics(self, page) -> None:
        try:
            await page.evaluate(
                """() => {
                  try {
                    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
                    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
                    document.dispatchEvent(new Event('visibilitychange'));
                  } catch (error) {}
                  try { window.dispatchEvent(new Event('pagehide')); } catch (error) {}
                }"""
            )
        except Exception:  # noqa: BLE001
            pass
        await self._sleep(0.35)

    async def _click_around(self, page, timeout: int, *, cycle: bool = False, limit: int | None = None) -> list[str]:
        """Click real links to other pages on the same site so each one sends its own event."""
        visited: set[str] = {self._visit_key(page.url)}
        clicks = limit if limit is not None else max(VISITOR_CLICKS, self.config.explore_pages)
        opened: list[str] = []
        stalls = 0
        while len(opened) < clicks and stalls < 3:
            if self.stop_event.is_set():
                raise AssertionError("The run was stopped during a browser step.")
            href = await self._pick_internal_link(page, visited)
            if not href and cycle:
                visited = {self._visit_key(page.url)}
                href = await self._pick_internal_link(page, visited)
            if not href:
                return opened
            visited.add(self._visit_key(href))
            if not await self._follow_link(page, href, timeout):
                stalls += 1
                continue
            stalls = 0
            opened.append(urlsplit(page.url).path or urlsplit(href).path or "/")
            try:
                await page.mouse.wheel(0, 700)
            except Exception:  # noqa: BLE001
                pass
            await self._sleep(0.3)
        return opened

    async def _follow_link(self, page, href: str, timeout: int) -> bool:
        """Click the matching anchor. Fall back to opening the URL if the click does not navigate."""
        before = self._visit_key(page.url)
        clicked = False
        try:
            clicked = bool(await page.evaluate(
                """(target) => {
                  const links = Array.from(document.querySelectorAll('a[href]'));
                  const link = links.find((anchor) => {
                    try { return new URL(anchor.href, location.href).href.split('#')[0] === target.split('#')[0]; }
                    catch (error) { return false; }
                  });
                  if (!link) return false;
                  link.scrollIntoView({ block: 'center' });
                  link.click();
                  return true;
                }""",
                href,
            ))
        except Exception:  # noqa: BLE001
            clicked = False
        if clicked:
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=min(timeout, 12_000))
            except Exception:  # noqa: BLE001
                pass
            await self._sleep(0.4)
            if self._visit_key(page.url) != before:
                return True
        try:
            response = await page.goto(href, wait_until="domcontentloaded", timeout=timeout)
        except Exception:  # noqa: BLE001
            return False
        if response is not None and response.status >= 400:
            return False
        return self._visit_key(page.url) != before or self._visit_key(href) == self._visit_key(page.url)

    async def _journey(self, page) -> None:
        if self.config.workload == "journey" and self.config.steps:
            for step in self.config.steps:
                if self.stop_event.is_set():
                    raise AssertionError("The run was stopped during a browser step.")
                await self._step(page, step)
            await self._settle(page)
            return
        response = await page.goto(
            self.config.target_url,
            wait_until="domcontentloaded",
            timeout=self.config.request_timeout_ms,
        )
        if response is None or response.status >= 400:
            status = None if response is None else response.status
            raise AssertionError(f"Opening the target returned status {status}.")
        await self._settle(page)
        if self.config.explore_pages > 0:
            await self._explore(page)

    async def _settle(self, page) -> None:
        """Let client-side scripts, including analytics tags, send their beacons before we move on."""
        try:
            await page.wait_for_load_state("networkidle", timeout=4000)
        except Exception:  # noqa: BLE001 - a busy page that never idles is fine
            pass
        if self.capture_analytics:
            await self._sleep(1.5)

    async def _explore(self, page) -> None:
        """Walk a few internal links like a real visitor so each page view reaches analytics."""
        deadline = self.started + self.plan.total_seconds
        visited: set[str] = {self._visit_key(page.url)}
        for _ in range(self.config.explore_pages):
            if self.stop_event.is_set() or time.monotonic() >= deadline:
                return
            href = await self._pick_internal_link(page, visited)
            if not href:
                return
            visited.add(self._visit_key(href))
            try:
                await page.goto(href, wait_until="domcontentloaded", timeout=self.config.request_timeout_ms)
            except Exception:  # noqa: BLE001 - a dead link should not fail the whole visit
                return
            try:
                await page.mouse.wheel(0, 700)
            except Exception:  # noqa: BLE001
                pass
            await self._settle(page)
            await self._sleep(self.config.think_time_seconds)

    async def _pick_internal_link(self, page, visited: set[str]) -> str | None:
        try:
            hrefs = await page.eval_on_selector_all("a[href]", "els => els.map((el) => el.href)")
        except Exception:  # noqa: BLE001
            return None
        candidates = []
        for href in hrefs or []:
            if not isinstance(href, str) or not href:
                continue
            base = href.split("#", 1)[0]
            path = urlsplit(base).path.lower()
            if any(path.endswith(suffix) for suffix in SKIP_SUFFIXES):
                continue
            if not self._request_allowed(base):
                continue
            if self._visit_key(base) in visited:
                continue
            candidates.append(base)
        if not candidates:
            return None
        return random.choice(candidates)

    @staticmethod
    def _visit_key(url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}{parts.path}?{parts.query}".rstrip("?")

    async def _step(self, page, step) -> None:
        timeout = self.config.request_timeout_ms
        if step.action == "wait":
            await self._sleep(step.wait_ms / 1000)
            return
        if step.action == "open":
            response = await page.goto(urljoin(self.config.target_url, step.path or "/"), wait_until="domcontentloaded", timeout=timeout)
            self._expect_status(response, step)
            await self._expect_text(page, step)
            return
        if step.action == "click_link":
            locator = page.locator(step.selector) if step.selector else page.locator(f"a[href='{step.path}']")
            await locator.first.wait_for(state="visible", timeout=5000)
            async with page.expect_navigation(timeout=timeout, wait_until="domcontentloaded"):
                await locator.first.click()
            if step.path and step.path not in page.url:
                raise AssertionError(f"Click landed on {page.url} instead of {step.path}.")
            await self._expect_text(page, step)
            return
        if step.action == "click":
            locator = page.locator(step.selector or "button")
            await locator.first.wait_for(state="visible", timeout=5000)
            await locator.first.click()
            await self._expect_text(page, step)
            return
        if step.action == "search":
            field = page.locator(step.selector or "input[name='q']")
            await field.first.fill(step.text or "")
            submit = page.locator(step.submit_selector or "button[type=submit]")
            async with page.expect_navigation(timeout=timeout, wait_until="domcontentloaded"):
                await submit.first.click()
            await self._expect_text(page, step)
            return
        if step.action == "fill":
            value = ""
            if step.secret == "password" and self.config.test_password is not None:
                value = self.config.test_password.get_secret_value()
            elif not step.secret:
                value = step.text or ""
            await page.locator(step.selector or "input").first.fill(value)
            return
        raise AssertionError(f"Unknown browser action {step.action}.")

    async def _expect_text(self, page, step) -> None:
        if not step.expect_text:
            return
        try:
            await page.get_by_text(step.expect_text).first.wait_for(state="visible", timeout=5000)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"Expected visible text '{step.expect_text}' was not shown.") from exc

    def _expect_status(self, response, step) -> None:
        expected = 200 if step.expect_status is None else step.expect_status
        status = None if response is None else response.status
        if status != expected:
            raise AssertionError(f"Expected HTTP {expected} and got {status}.")

    async def _route(self, route) -> None:
        request = route.request
        parts = urlsplit(request.url)
        host = parts.hostname or ""
        try:
            if is_analytics_host(host):
                self._remember_analytics(request.url)
                if self.capture_analytics:
                    await route.continue_()
                else:
                    await route.abort()
                return
            if self.visitor_target and request.resource_type in LEAN_ABORT:
                await route.abort()
                return
            allowed = self._request_allowed(request.url)
            if not allowed:
                with self._lock:
                    self._blocked += 1
                await route.abort()
                return
            await route.continue_()
        except Exception:
            try:
                await route.abort()
            except Exception:
                pass

    def _request_allowed(self, url: str) -> bool:
        if url.startswith("data:") or url.startswith("about:"):
            return True
        parsed = parse_http_url(url)
        if parsed is None:
            return False
        return host_permitted(url, self._entries, self._port) and path_permitted(parsed.path, self._prefixes)

    def _remember_analytics(self, url: str) -> None:
        described = describe_analytics_request(url)
        with self._lock:
            self._analytics_hits += 1
            self._hosts.add(described["host"])
            if len(self._analytics) < 40:
                self._analytics.append(described)

    async def _sleep(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0, seconds)
        while time.monotonic() < deadline:
            if self.stop_event.is_set():
                return
            await asyncio.sleep(min(0.1, deadline - time.monotonic()))


class JourneyRecorder:
    """Headed browser recorder. It stores selectors and paths, never password values."""

    def __init__(self) -> None:
        self.steps: list[dict] = []
        self.error: str | None = None
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.done = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and not self.done.is_set()

    def start(self, config: RunConfig) -> None:
        if self.running:
            raise RuntimeError("A recording is already open.")
        self.steps = []
        self.error = None
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.done = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(config,), daemon=True)
        self._thread.start()
        self.ready.wait(25)
        if self.error:
            raise RuntimeError(self.error)

    def finish(self) -> list[dict]:
        self.stop_event.set()
        if self._thread:
            self._thread.join(20)
        return list(self.steps)

    def _run(self, config: RunConfig) -> None:
        parsed = parse_http_url(config.target_url)
        entries = [parse_allow_entry(item) for item in config.allowed_hosts]
        port = parsed.port if parsed else 80
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.error = "Playwright is not installed, so a journey cannot be recorded."
            self.ready.set()
            self.done.set()
            return
        try:
            with sync_playwright() as playwright:
                kwargs = {"headless": False}
                if config.proxy_url:
                    kwargs["proxy"] = {"server": config.proxy_url}
                browser = playwright.chromium.launch(**kwargs)
                context = browser.new_context()
                context.expose_binding("recordStep", lambda _source, step: self._accept(step, entries, port, config.allowed_path_prefixes))
                page = context.new_page()
                page.add_init_script(RECORDER_SCRIPT)

                def on_navigate(frame) -> None:
                    if frame != page.main_frame or self.stop_event.is_set():
                        return
                    url = frame.url
                    if not url or url.startswith("about:"):
                        return
                    if not host_permitted(url, entries, port):
                        self.error = "Recording stopped because the page left the allowlist."
                        self.stop_event.set()

                page.on("framenavigated", on_navigate)
                page.goto(config.target_url, wait_until="domcontentloaded", timeout=config.request_timeout_ms)
                self.steps.append({"action": "open", "path": parsed.path if parsed else "/", "expect_status": 200})
                self.ready.set()
                while not self.stop_event.is_set():
                    if page.is_closed():
                        break
                    page.wait_for_timeout(250)
                browser.close()
        except Exception as exc:  # noqa: BLE001
            self.error = f"Could not open the recording window: {exc}"
            self.ready.set()
        finally:
            self.done.set()

    def _accept(self, step: object, entries, port: int, prefixes: list[str]) -> None:
        if not isinstance(step, dict) or len(self.steps) >= 30:
            return
        action = step.get("action")
        if action not in {"click_link", "search", "click"}:
            return
        path = step.get("path") or None
        if isinstance(path, str) and (path.startswith("javascript:") or ".." in path):
            return
        if isinstance(path, str) and path.startswith("http"):
            if not host_permitted(path, entries, port):
                return
            path = urlsplit(path).path or "/"
        if path and not path_permitted(path, prefixes):
            return
        text = step.get("text") if isinstance(step.get("text"), str) else None
        if text and len(text) > 200:
            text = text[:200]
        self.steps.append(
            {
                "action": action,
                "path": path,
                "selector": step.get("selector") or None,
                "submit_selector": step.get("submit_selector") or None,
                "text": text,
                "expect_status": 200,
            }
        )
