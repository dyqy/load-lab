from __future__ import annotations

import re
import time
from dataclasses import dataclass
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

import httpx

from loadlab.metrics import MetricAccumulator
from loadlab.models import USER_AGENT, JourneyStep, RunConfig
from loadlab.netpolicy import host_permitted, parse_http_url, path_permitted

ASSET_RE = re.compile(r"""(?:src|href)\s*=\s*["']([^"']+)["']""", re.I)
ASSET_EXT = re.compile(r"\.(css|js|png|jpe?g|gif|svg|webp|ico|woff2?)($|\?)", re.I)
MAX_READ = 2_000_000
PREFIX = 65_536


@dataclass
class FetchResult:
    status: int = 0
    body: str = ""
    bytes_recv: int = 0
    bytes_sent: int = 0
    duration_ms: float = 0
    location: str | None = None
    error: str | None = None
    url: str = ""

    @property
    def failed(self) -> bool:
        return self.error is not None or self.status >= 400 or self.status == 0


def make_client(config: RunConfig) -> httpx.Client:
    timeout = config.request_timeout_ms / 1000
    kwargs: dict = {
        "timeout": httpx.Timeout(timeout),
        "trust_env": False,
        "follow_redirects": False,
        "headers": {"User-Agent": USER_AGENT},
        "limits": httpx.Limits(max_keepalive_connections=2, max_connections=4),
    }
    if config.proxy_url:
        kwargs["proxy"] = config.proxy_url
    return httpx.Client(**kwargs)


def run_iteration(
    client: httpx.Client,
    config: RunConfig,
    accumulator: MetricAccumulator,
    entries: list[tuple[str, int | None]],
    prefixes: list[str],
    default_port: int,
    started: float,
    stop,
) -> None:
    if config.reset_cookies:
        client.cookies.clear()
    if config.workload != "journey":
        result = fetch(
            client, config.target_url, config, accumulator, entries, prefixes, default_port, started, "single"
        )
        ok = result.error is None and 200 <= result.status < 400
        _check(accumulator, ok, "status below 400", started)
        if config.download_assets and result.body:
            for asset in extract_assets(result.body, result.url or config.target_url, entries, prefixes, default_port):
                if stop.is_set():
                    break
                fetch(client, asset, config, accumulator, entries, prefixes, default_port, started, "asset")
        _sleep(config.think_time_seconds, stop)
        accumulator.add_iteration(_second(started), None)
        return

    failed = False
    for step in config.steps:
        if stop.is_set():
            failed = True
            break
        if step.action == "wait":
            _sleep(step.wait_ms / 1000, stop)
            continue
        if step.action == "fill":
            continue
        url = _step_url(config.target_url, step)
        result = fetch(
            client, url, config, accumulator, entries, prefixes, default_port, started, step.action
        )
        expected = 200 if step.expect_status is None else step.expect_status
        status_ok = result.error is None and result.status == expected
        _check(accumulator, status_ok, f"{step.action} status", started)
        text_ok = True
        if step.expect_text:
            text_ok = step.expect_text in result.body
            _check(accumulator, text_ok, f"{step.action} body", started)
        if step.action == "open" and result.body:
            for asset in extract_assets(result.body, result.url or url, entries, prefixes, default_port):
                fetch(client, asset, config, accumulator, entries, prefixes, default_port, started, "asset")
        if not status_ok or not text_ok:
            failed = True
            break
        _sleep(config.think_time_seconds, stop)
    accumulator.add_iteration(_second(started), failed)


def fetch(
    client: httpx.Client,
    url: str,
    config: RunConfig,
    accumulator: MetricAccumulator,
    entries: list[tuple[str, int | None]],
    prefixes: list[str],
    default_port: int,
    started: float,
    name: str,
) -> FetchResult:
    current = url
    last = FetchResult(url=url, error="blocked")
    for _ in range(6):
        if not host_permitted(current, entries, default_port):
            last = FetchResult(url=current, error="blocked")
            _record(accumulator, last, started, name)
            return last
        parsed = parse_http_url(current)
        if parsed is None or not path_permitted(parsed.path, prefixes):
            last = FetchResult(url=current, error="blocked")
            _record(accumulator, last, started, name)
            return last
        last = _one(client, current)
        _record(accumulator, last, started, name)
        if last.error or last.status not in {301, 302, 303, 307, 308}:
            return last
        if not last.location:
            return last
        current = urljoin(current, last.location)
    return last


def extract_assets(
    body: str,
    base: str,
    entries: list[tuple[str, int | None]],
    prefixes: list[str],
    default_port: int,
) -> list[str]:
    found: list[str] = []
    for match in ASSET_RE.findall(body):
        absolute = urljoin(base, match)
        if not ASSET_EXT.search(absolute):
            continue
        parsed = parse_http_url(absolute)
        if parsed is None or not host_permitted(absolute, entries, default_port):
            continue
        if not path_permitted(parsed.path, prefixes):
            continue
        if absolute not in found:
            found.append(absolute)
        if len(found) >= 15:
            break
    return found


def _one(client: httpx.Client, url: str) -> FetchResult:
    started = time.perf_counter()
    try:
        with client.stream("GET", url) as response:
            received = 0
            prefix = bytearray()
            for chunk in response.iter_bytes():
                received += len(chunk)
                if len(prefix) < PREFIX:
                    prefix.extend(chunk[: PREFIX - len(prefix)])
                if received >= MAX_READ:
                    break
            duration = (time.perf_counter() - started) * 1000
            text = prefix.decode("utf-8", "replace")
            return FetchResult(
                status=response.status_code,
                body=text,
                bytes_recv=received,
                bytes_sent=len(url) + 180,
                duration_ms=duration,
                location=response.headers.get("location"),
                url=str(response.url),
            )
    except httpx.TimeoutException:
        return FetchResult(
            duration_ms=(time.perf_counter() - started) * 1000,
            error="timeout",
            url=url,
            bytes_sent=len(url) + 180,
        )
    except httpx.HTTPError:
        return FetchResult(
            duration_ms=(time.perf_counter() - started) * 1000,
            error="connection",
            url=url,
            bytes_sent=len(url) + 180,
        )


def _record(accumulator: MetricAccumulator, result: FetchResult, started: float, name: str) -> None:
    accumulator.add_http(
        duration_ms=result.duration_ms,
        status=result.status,
        failed=result.failed,
        timeout=result.error == "timeout",
        connection=result.error == "connection",
        bytes_recv=result.bytes_recv,
        bytes_sent=result.bytes_sent,
        second=_second(started),
        check_ok=None,
        check_name=name,
    )


def _check(accumulator: MetricAccumulator, ok: bool, name: str, started: float) -> None:
    accumulator.add_http(
        duration_ms=0,
        status=0,
        failed=False,
        second=_second(started),
        check_ok=ok,
        check_name=name,
    ) if False else _check_only(accumulator, ok, name)


def _check_only(accumulator: MetricAccumulator, ok: bool, name: str) -> None:
    with accumulator._lock:
        if ok:
            accumulator.checks_passed += 1
        else:
            accumulator.checks_failed += 1
            accumulator.failed_checks[name] += 1


def _step_url(target: str, step: JourneyStep) -> str:
    if step.action == "search":
        base = urljoin(target, step.path or "/search")
        parts = urlsplit(base)
        query = urlencode({"q": step.text or ""})
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
    if step.path:
        return urljoin(target, step.path)
    return target


def _second(started: float) -> int:
    return max(0, int(time.monotonic() - started))


def _sleep(seconds: float, stop) -> None:
    if seconds <= 0:
        return
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if stop.is_set():
            return
        time.sleep(min(0.1, deadline - time.monotonic()))
