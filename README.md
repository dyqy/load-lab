# Local Load Lab

Open the dashboard at **http://127.0.0.1:8765**.

It listens on localhost only. Another computer on the network cannot open it. Tests start when you press **Start test**. Opening the page does not send traffic.

## Start

From this folder, in PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\scripts\install-k6.ps1
.\scripts\start.ps1
```

`start.ps1` creates the virtual environment if it is missing, then runs `python -m loadlab --open`. That opens the dashboard in your browser. The terminal prints the same address.

If k6 is already installed, you can skip `install-k6.ps1`. Without k6, choose **Built-in Python engine** for a small smoke test. The auto setting uses k6 when `.tools\k6\k6.exe` or `k6` on `PATH` is present.

Optional browser journeys and the GA4 check need Chromium:

```powershell
.\.venv\Scripts\python -m pip install -r requirements-browser.txt
.\.venv\Scripts\python -m playwright install chromium
```

## Stop

Press **Stop test** in the dashboard. That kills the k6 or Python worker process tree and keeps the partial report.

Press Ctrl+C in the start window to stop the dashboard. An active test stops with it.

`.\scripts\stop.ps1` is the emergency brake. It kills whatever is listening on port 8765, including the test process. Use Ctrl+C or the Stop button when you want the report to finish writing first.

## First authorized test

1. Start the dashboard and open http://127.0.0.1:8765.
2. Press **Use local demo**. That fills the form with Harbor Notes, a site that exists only on this PC. Press **Start test** once. The smoke preset is two virtual users. The report is marked demo data. A copy of one local demo run is in `samples/demo-smoke/`.
3. For a site you are allowed to test, replace the URL with your own staging address. Put that hostname in **Allowed hostnames**. Tick the authorization box. If the target is this computer, tick the same-machine box too.
4. Press **Smoke**, read the numbers, then press **Start test**.
5. If smoke stays healthy, try **Baseline**, then raise users or the arrival rate in small steps. Watch HTTP errors, timeouts, and the CPU and memory line. If this PC is saturated, the result describes this PC, not the site's capacity.
6. Press **Stop test** if errors climb or you are done. Reports are under the **Reports** tab as JSON, CSV, and HTML.

Do not point a large test at a host you do not operate. The form will not start a test without the authorization checkbox, and it will not follow a redirect to a host outside the allowlist.

## What you can set

Virtual users and arrival rate are separate. Virtual users are the workers. Arrival rate is how many iterations to start per second. Observed HTTP requests per second is what came back, and a journey with several steps sends several HTTP requests per iteration.

Presets fill the form. They do not start a run.

| Preset | Shape |
| --- | --- |
| Smoke | 2 virtual users, short steady run |
| Baseline | 5 virtual users, light and repeatable |
| Load | 12 virtual users with a gentle ramp |
| Stress | Steps from 5 to 20 virtual users |
| Spike | A short jump toward 20 virtual users |
| Soak | 6 virtual users for about 3 minutes |
| Rate | 5 iterations per second |

Above 25 virtual users, 20 iterations per second, 180 seconds, or 2 browser workers, the form asks for an extra acknowledgement. Hard limits are 300 virtual users, 200 iterations per second, 1800 seconds, and 6 browser workers.

## Demo fixture

Harbor Notes is the local target on port 8766 by default. It has a home page, a guide, a search box, `/health`, a 500 on `/error`, an internal redirect, and a redirect to `https://example.com/` that the runner must block. Search only echoes the query.

## Reports

Each finished run is stored in `data/runs/`. The dashboard can export JSON, CSV, and HTML. You can mark one run as the baseline and later runs show the change in observed HTTP rate, p95, and error rate.

The interpretation separates configured load, delivered iterations, HTTP responses, this PC's CPU and memory, and server-side numbers. Server-side numbers exist for the demo's `/health` counter. They are not collected from a normal website, and the report does not invent a server bottleneck.

## GA4

The analytics mode opens a few real browser contexts so the site can run its own tags. It is off unless you choose it, it stays small, and it warns before writing to a production property. A request toward Google Analytics is not proof that GA4 counted an active user. Check a test property or DebugView yourself. The performance report is complete without this check.

## Limits of one PC

Traffic leaves from one home connection and one public address. Bandwidth, NAT, and ephemeral ports can run out before the site does. A target on this same machine shares CPU and memory with the generator. There is no proxy rotation, VPN hopping, or IP spoofing. A manual proxy URL is off unless you set it and acknowledge it. Machine-wide `HTTP_PROXY` is ignored so it does not sit in the measurement path.

## Troubleshooting

**The page does not open.** Confirm the start window is still running and use the address it printed. The default is http://127.0.0.1:8765. If the port is taken, set `LOADLAB_PORT` to a free port and start again.

**Port already in use.** Close the other Local Load Lab window, or run `.\scripts\stop.ps1`, then start again. The demo uses `LOADLAB_DEMO_PORT` (default 8766).

**k6 was requested but not found.** Run `.\scripts\install-k6.ps1`, or `winget install k6 --source winget`, or choose the built-in engine.

**A run says it sent no HTTP requests.** The allowlist blocked the URL before any call. Check the hostname and port. A bare hostname matches only the target's port.

**Browser or record buttons say Playwright is missing.** Install `requirements-browser.txt` and Chromium with the commands above.

**The run folder is large.** k6 writes `metrics.ndjson` for the live charts. A very fast local target can make that file grow quickly. Delete old folders under `data/runs/` when you no longer need them.

**Same-machine results look better or worse than production.** That is expected. Use a separate staging host when you need a number you can compare with production.

## Tests

```powershell
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pytest -q
```

The suite uses the local demo only. It does not send load to an external host.

## Layout

- `loadlab/` dashboard, safety checks, k6 script generator, engines, reports
- `loadlab/web/` the page served at `/`
- `scenarios/demo_browse.json` the Harbor Notes journey
- `scripts/` start, stop, and the k6 installer
- `samples/demo-smoke/` a real export from the local fixture
- `RESEARCH.md` why the tools were chosen, with the official docs
