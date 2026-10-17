from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

ANALYTICS_SUFFIXES = (
    "google-analytics.com",
    "analytics.google.com",
    "googletagmanager.com",
    "g.doubleclick.net",
)

# One visit opens the page, clicks a few internal links, and stays long enough for
# GA4 to accept a page view. The deadline is looser than the estimate.
VISIT_PACE_SECONDS = 8
TARGET_WALL_SECONDS = 75
# Hard ceiling. The live count is also cut by CPU and memory pressure.
MAX_VISITOR_WORKERS = 14
VISITOR_SECONDS = 60
VISITOR_DEADLINE_CAP = 7200
# After the goal, the browsers that are still open keep clicking for five minutes.
HOLD_SECONDS = 300
# "Keep going until I press Stop" is capped so a forgotten run cannot sit there for days.
UNTIL_STOP_SECONDS = 12 * 60 * 60


def is_visitor_run(execution: str, workload: str, step_count: int) -> bool:
    """Analytics mode with no hand-written journey. The user count is a visitor target."""
    return execution == "analytics" and not (workload == "journey" and step_count > 0)


def visitor_worker_cap(logical_cpus: int, memory_gb: float, has_discrete_gpu: bool) -> int:
    """How many lean browsers this machine can open before it starts to choke.

    Page script still runs on the CPU. A discrete GPU takes painting, so a few
    more browsers fit on the same cores.
    """
    logical_cpus = max(1, int(logical_cpus or 1))
    memory_gb = max(1.0, float(memory_gb or 1))
    extra = 6 if has_discrete_gpu else 2
    by_cpu = logical_cpus + extra
    by_ram = max(2, int(memory_gb // 2))
    return max(2, min(MAX_VISITOR_WORKERS, by_cpu, by_ram))


def visitor_worker_count(visitors: int, requested: int) -> int:
    """How many Chromium pages to keep open so more visitors overlap in Google Analytics."""
    visitors = max(1, int(visitors or 1))
    requested = max(0, int(requested or 0))
    needed = (visitors * VISIT_PACE_SECONDS + TARGET_WALL_SECONDS - 1) // TARGET_WALL_SECONDS
    floor = 1 if visitors == 1 else 2
    return max(1, min(MAX_VISITOR_WORKERS, max(floor, requested, needed)))


def visitor_eta_seconds(visitors: int, workers: int) -> int:
    workers = max(1, int(workers or 1))
    visitors = max(1, int(visitors or 1))
    return (visitors * VISIT_PACE_SECONDS + workers - 1) // workers


def visitor_deadline_seconds(visitors: int, workers: int) -> int:
    workers = max(1, min(int(workers or 1), MAX_VISITOR_WORKERS))
    visitors = max(1, int(visitors or 1))
    return min(VISITOR_DEADLINE_CAP, (visitors * VISITOR_SECONDS + workers - 1) // workers + 45)


REDACT_PARAMS = {"cid", "sid", "uid", "_fid", "dl", "dr", "seg", "uidt", "_p", "srand"}


def is_analytics_host(hostname: str | None) -> bool:
    host = (hostname or "").lower().rstrip(".")
    return any(host == suffix or host.endswith("." + suffix) for suffix in ANALYTICS_SUFFIXES)


def is_registered_hit(url: str) -> bool:
    """A completed Google Analytics collect call, not the gtag.js or GTM script download."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if host != "google-analytics.com" and not host.endswith(".google-analytics.com"):
        if host != "analytics.google.com" and not host.endswith(".analytics.google.com"):
            return False
    return "collect" in (parts.path or "")


def describe_analytics_request(url: str) -> dict:
    parts = urlsplit(url)
    query = parse_qs(parts.query, keep_blank_values=False)
    event = (query.get("en") or [""])[0]
    measurement = (query.get("tid") or query.get("measurement_id") or [""])[0]
    return {
        "host": parts.hostname or "",
        "path": parts.path or "/",
        "method": "GET",
        "event": event,
        "measurement_id": measurement,
    }
