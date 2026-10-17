from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx
import psutil

from loadlab.models import USER_AGENT

BLOCKED_HOSTS = {"169.254.169.254", "metadata.google.internal", "0.0.0.0"}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
SENSITIVE_FRAGMENTS = (
    "checkout",
    "payment",
    "purchase",
    "paypal",
    "stripe",
    "delete",
    "unsubscribe",
    "password",
    "/admin",
    "cart",
    "order",
)


@dataclass(frozen=True)
class ParsedUrl:
    scheme: str
    host: str
    port: int
    path: str
    url: str


@dataclass
class ProbeResult:
    ok: bool
    message: str
    status: int | None = None
    final_url: str | None = None
    hops: list[str] = field(default_factory=list)


def canonical_host(hostname: str) -> str:
    host = hostname.strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        host = host.encode("idna").decode("ascii")
    except (UnicodeError, UnicodeDecodeError):
        pass
    return host


def parse_allow_entry(entry: str) -> tuple[str, int | None]:
    raw = entry.strip()
    if not raw:
        raise ValueError("Allowed hostname is empty.")
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            raise ValueError(f"Invalid IPv6 allowlist entry: {entry}")
        host = canonical_host(raw[1:end])
        rest = raw[end + 1 :]
        if not rest:
            return host, None
        if not rest.startswith(":"):
            raise ValueError(f"Invalid allowlist entry: {entry}")
        return host, int(rest[1:])
    if raw.count(":") == 1 and not _is_ip(raw):
        host, port_text = raw.rsplit(":", 1)
        return canonical_host(host), int(port_text)
    if raw.count(":") > 1:
        return canonical_host(raw), None
    return canonical_host(raw), None


def parse_http_url(value: str) -> ParsedUrl | None:
    raw = (value or "").strip()
    if not raw or len(raw) > 2000 or any(ord(ch) < 32 for ch in raw):
        return None
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"}:
        return None
    if parts.username or parts.password:
        return None
    if not parts.hostname:
        return None
    host = canonical_host(parts.hostname)
    if host in BLOCKED_HOSTS:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (ip.is_link_local or ip.is_unspecified or ip.is_multicast):
        return None
    port = parts.port or (443 if parts.scheme == "https" else 80)
    path = parts.path or "/"
    try:
        path = normalize_path(path)
    except ValueError:
        return None
    return ParsedUrl(parts.scheme, host, port, path, raw)


def normalize_path(path: str) -> str:
    if "\\" in path:
        raise ValueError("Paths cannot contain backslashes.")
    if not path.startswith("/"):
        path = "/" + path
    parts: list[str] = []
    for part in path.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            raise ValueError("Path traversal is not allowed.")
        parts.append(part)
    return "/" + "/".join(parts) if parts else "/"


def host_permitted(url: str, entries: list[tuple[str, int | None]], default_port: int) -> bool:
    parsed = parse_http_url(url)
    if parsed is None:
        return False
    for host, port in entries:
        if host != parsed.host:
            continue
        expected = default_port if port is None else port
        if parsed.port == expected:
            return True
    return False


def path_permitted(path: str, prefixes: list[str]) -> bool:
    try:
        normalized = normalize_path(path or "/")
    except ValueError:
        return False
    for prefix in prefixes:
        try:
            allowed = normalize_path(prefix)
        except ValueError:
            return False
        if allowed == "/":
            return True
        if normalized == allowed or normalized.startswith(allowed.rstrip("/") + "/"):
            return True
    return False


def path_is_sensitive(path: str) -> bool:
    lowered = (path or "").lower()
    return any(fragment in lowered for fragment in SENSITIVE_FRAGMENTS)


def is_same_machine(hostname: str) -> bool:
    host = canonical_host(hostname)
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    local_ips = _local_ips()
    if ip is not None:
        return ip.is_loopback or host in local_ips
    try:
        if host == socket.gethostname().lower():
            return True
    except OSError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        address = str(info[4][0]).split("%")[0].lower()
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            continue
        if parsed.is_loopback or address in local_ips:
            return True
    return False


def probe_url(
    url: str,
    entries: list[tuple[str, int | None]],
    prefixes: list[str],
    default_port: int,
    timeout: float = 5.0,
    proxy_url: str | None = None,
) -> ProbeResult:
    current = url
    hops: list[str] = []
    try:
        with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False, proxy=proxy_url) as client:
            for _ in range(6):
                if not host_permitted(current, entries, default_port):
                    return ProbeResult(False, f"Blocked a URL outside the allowlist: {current}", hops=hops)
                parsed = parse_http_url(current)
                if parsed is None or not path_permitted(parsed.path, prefixes):
                    return ProbeResult(False, f"Blocked a path outside the allowlist: {current}", hops=hops)
                try:
                    response = client.get(current, headers={"User-Agent": USER_AGENT})
                except httpx.TimeoutException:
                    return ProbeResult(False, "The health check timed out.", hops=hops)
                except httpx.HTTPError as exc:
                    return ProbeResult(False, f"The health check could not connect ({type(exc).__name__}).", hops=hops)
                hops.append(f"{response.status_code} {current}")
                if response.status_code in REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        return ProbeResult(False, "A redirect had no Location header.", hops=hops)
                    current = urljoin(current, location)
                    continue
                if response.status_code >= 400:
                    return ProbeResult(
                        False,
                        f"Health check returned HTTP {response.status_code}.",
                        response.status_code,
                        current,
                        hops,
                    )
                return ProbeResult(True, f"Health check returned HTTP {response.status_code}.", response.status_code, current, hops)
    except httpx.HTTPError as exc:
        return ProbeResult(False, f"The health check could not connect ({type(exc).__name__}).", hops=hops)
    return ProbeResult(False, "The health check stopped after too many redirects.", hops=hops)


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _local_ips() -> set[str]:
    found = {"127.0.0.1", "::1"}
    try:
        for addresses in psutil.net_if_addrs().values():
            for address in addresses:
                if address.address:
                    found.add(address.address.split("%")[0].lower())
    except (OSError, psutil.Error):
        pass
    return found
