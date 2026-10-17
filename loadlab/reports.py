from __future__ import annotations

import csv
import html
from pathlib import Path


def write_exports(folder: Path, run: dict) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    summary_path = folder / "summary.json"
    csv_path = folder / "results.csv"
    html_path = folder / "report.html"
    summary_path.write_text(_json(run.get("summary") or {}), encoding="utf-8")
    _write_csv(csv_path, run)
    html_path.write_text(render_html(run), encoding="utf-8")
    return {
        "json": f"/api/runs/{run['id']}/export/json",
        "csv": f"/api/runs/{run['id']}/export/csv",
        "html": f"/api/runs/{run['id']}/export/html",
    }


def render_html(run: dict) -> str:
    config = run.get("config") or {}
    metrics = run.get("summary") or run.get("live") or {}
    latency = metrics.get("latency_ms") or {}
    resources = metrics.get("resources") or {}
    demo = "DEMO DATA — local Harbor Notes fixture." if run.get("demo") else "Measured run."
    rows = [
        ("Status", run.get("status")),
        ("Engine", run.get("engine")),
        ("Target", config.get("target_url")),
        ("Mode", config.get("mode")),
        ("Workload", config.get("workload")),
        ("Started", run.get("started_at")),
        ("Ended", run.get("ended_at")),
        ("HTTP requests", metrics.get("http_requests")),
        ("Observed HTTP requests/s", metrics.get("http_rps")),
        ("Iterations/s", metrics.get("iteration_rps")),
        ("Configured iteration rate", config.get("iteration_rate")),
        ("Failed HTTP requests", metrics.get("http_failures")),
        ("Timeouts", metrics.get("timeouts")),
        ("Connection errors", metrics.get("connection_errors")),
        ("Dropped iterations", metrics.get("dropped_iterations")),
        ("Peak virtual users", metrics.get("vus_max")),
        ("p50 ms", latency.get("med")),
        ("p90 ms", latency.get("p90")),
        ("p95 ms", latency.get("p95")),
        ("p99 ms", latency.get("p99")),
        ("Checks failed", metrics.get("checks_failed")),
        ("Journeys failed", metrics.get("journeys_failed")),
        ("Bytes received", metrics.get("bytes_received")),
        ("CPU %", resources.get("cpu_percent")),
        ("Memory %", resources.get("memory_percent")),
        ("Generator CPU % of machine", resources.get("engine_cpu_percent_of_machine")),
    ]
    body_rows = "".join(
        f"<tr><th>{html.escape(str(name))}</th><td>{html.escape('—' if value is None else str(value))}</td></tr>"
        for name, value in rows
    )
    interpretation = "".join(f"<li>{html.escape(line)}</li>" for line in run.get("interpretation") or [])
    statuses = metrics.get("status_codes") or {}
    status_rows = "".join(
        f"<li>HTTP {html.escape(str(code))}: {html.escape(str(count))}</li>" for code, count in statuses.items()
    ) or "<li>No status codes recorded.</li>"
    server = run.get("server_side") or {}
    server_text = html.escape(json_compact(server))
    thresholds = run.get("thresholds") or []
    threshold_items = "".join(
        f"<li>{html.escape(str(item.get('metric')))} {html.escape(str(item.get('threshold')))}: "
        f"{'met' if item.get('ok') else 'not met'}</li>"
        for item in thresholds
    ) or "<li>No engine thresholds were recorded.</li>"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Local Load Lab report {html.escape(str(run.get("id")))}</title>
<style>
  body {{ margin: 0; background: #14160f; color: #f3ead6; font-family: Georgia, "Palatino Linotype", serif; }}
  main {{ max-width: 880px; margin: 0 auto; padding: 48px 24px 80px; }}
  p.kicker {{ letter-spacing: 0.16em; text-transform: uppercase; font-family: Consolas, monospace; font-size: 12px; color: #e2a23a; }}
  h1 {{ font-weight: 500; font-size: 48px; margin: 8px 0 0; }}
  h2 {{ font-size: 22px; margin-top: 36px; }}
  .banner {{ border: 1px solid #e2a23a; padding: 10px 14px; color: #e2a23a; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 12px; }}
  th, td {{ text-align: left; padding: 8px 0; border-bottom: 1px solid #34382a; vertical-align: top; }}
  th {{ width: 46%; color: #b4aa92; font-weight: 500; }}
  li {{ margin: 8px 0; line-height: 1.45; }}
  code {{ font-family: Consolas, monospace; }}
</style>
</head>
<body>
<main>
  <p class="kicker">Local Load Lab · {html.escape(demo)}</p>
  <h1>Run {html.escape(str(run.get("id")))}</h1>
  <p class="banner">{html.escape(demo)} Configured load, delivered load, responses, and generator resources are separate sections below.</p>
  <h2>Delivery and responses</h2>
  <table>{body_rows}</table>
  <h2>Status codes</h2>
  <ul>{status_rows}</ul>
  <h2>Thresholds</h2>
  <ul>{threshold_items}</ul>
  <h2>Server-side measurements</h2>
  <p>{server_text}</p>
  <h2>Interpretation</h2>
  <ul>{interpretation}</ul>
</main>
</body>
</html>
"""


def _write_csv(path: Path, run: dict) -> None:
    series = (run.get("summary") or {}).get("series") or run.get("series") or []
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["t", "rps", "p95", "errors", "vus", "cpu", "memory", "iterations"],
        )
        writer.writeheader()
        for point in series:
            writer.writerow({key: point.get(key) for key in writer.fieldnames})


def _json(payload: dict) -> str:
    import json

    return json.dumps(payload, indent=2)


def json_compact(payload: dict) -> str:
    import json

    return json.dumps(payload, indent=2)
