# Research notes

Checked against current Grafana k6 docs, Playwright's browser-context docs, and Google's GA4 user-metrics page on 17 October 2026. k6 **v2.3.0** (`k6.exe`, windows/amd64) was run on this PC. The Windows zip SHA256 is `112276d495e5741c968e2bc09ea6196099c1275bd6db9ee0875d173c7148ce43`.

## Decision

Local Load Lab is one Python process and a static page.

- FastAPI serves the dashboard on `127.0.0.1:8765` only. Settings reject any other bind address.
- Grafana k6 is the HTTP engine. It schedules closed-model virtual users and open-model arrival rate, and it emits `http_reqs`, `http_req_duration`, and `http_req_failed`.
- A built-in `httpx` engine remains for a small smoke test when k6 is not installed. It uses `trust_env=False`, so a machine-wide proxy is not in the path unless a manual proxy URL is set and acknowledged.
- Playwright Chromium runs the few real browser journeys, the hybrid browser slice, and the optional GA4 observation. Each worker gets its own browser context.
- Runs, reports, and the baseline live as files under `data/runs/`. There is no database server and no reverse proxy in the measurement path.

## Why k6 is the HTTP engine

k6's scenario executors are the control this project needs: `constant-vus`, `ramping-vus`, `constant-arrival-rate`, and `ramping-arrival-rate`. Arrival-rate executors start iterations on a schedule instead of waiting for the previous response, which is the open model. The rate is iterations per `timeUnit`, and k6 requires an integer rate. Observed `http_reqs` is the HTTP request rate, which is higher when a journey has several steps.

Official references:

- [Load testing websites](https://grafana.com/docs/k6/latest/testing-guides/load-testing-websites/), including the hybrid recommendation to generate most traffic at protocol level
- [Scenarios and executors](https://grafana.com/docs/k6/latest/using-k6/scenarios)
- [Ramping arrival rate](https://grafana.com/docs/k6/latest/using-k6/scenarios/executors/ramping-arrival-rate/)
- [Thresholds](https://grafana.com/docs/k6/latest/using-k6/thresholds/), including `abortOnFail` and `delayAbortEval`
- [Built-in metrics](https://grafana.com/docs/k6/latest/using-k6/metrics/reference/)
- [JSON output](https://grafana.com/docs/k6/latest/results-output/real-time/json/), still one NDJSON object per line with `type` of `Metric` or `Point`
- [Install k6](https://grafana.com/docs/k6/latest/get-started/installation/): `winget install k6 --source winget` is the documented Windows Package Manager command. Chocolatey is documented as unofficial. The GitHub release zip is the standalone binary.

Locust was considered and not used as the primary engine. It is a capable Python runner, but its own web UI would be a second dashboard, and its scheduling is a less direct match for k6's arrival-rate executors. One dashboard plus k6 keeps the controls and the report in the same place.

## Why Playwright runs the browsers

Grafana's browser guidance says a hybrid test should keep browser virtual users small, around a tenth of the traffic or less, because a browser VU is much heavier than a protocol VU:

- [Hybrid approach to performance](https://grafana.com/docs/k6/latest/using-k6-browser/recommended-practices/hybrid-approach-to-performance/)
- [k6 browser recommended practices](https://grafana.com/docs/k6/latest/using-k6-browser/recommended-practices/)

On a 16 GB Windows PC, embedding that Chromium inside the same k6 process that is also generating HTTP load competes with the site whenever the target is local. Playwright is the browser path instead. Isolated contexts are the same idea as incognito profiles: separate cookies and storage, cheap to create, still one browser.

- [Playwright browser contexts](https://playwright.dev/docs/browser-contexts)

The lab caps browser workers at 6, and it asks for an extra acknowledgement above 2. HTTP mode does not pretend to click. A click step re-requests its path and checks the response body. A visible click is a browser or hybrid run. Recording a journey needs the same Playwright install and opens a headed window.

## Findings from k6 2.3.0 on this machine

`URL` is not defined in the k6 JavaScript runtime. A one-iteration script that called `new URL(...)` exited with `ReferenceError: URL is not defined`. Grafana documents `URL` as an import from `https://jslib.k6.io/url/1.0.0/index.js` ([URLs with query parameters](https://grafana.com/docs/k6/latest/examples/url-query-parameters/)). That import downloads code when the test starts. The generated script parses and joins URLs itself so an offline run cannot fetch a third-party library, and so a thrown `URL` error cannot be mistaken for a blocked host.

The first generated script did use `new URL`. The exception was caught and treated as "not on the allowlist," so k6 exited 0 with zero HTTP requests and a passing threshold. A run that finishes an HTTP execution with zero requests is now marked failed.

k6's Rate summary does not use `fails` as the HTTP failure count. On a local run of 4136 responses, every one status 200, `http_req_failed` was:

```json
{ "rate": 0, "passes": 0, "fails": 4136 }
```

Each NDJSON point had `"value": 0`. For a Rate, `rate` is the share of non-zero samples, `passes` counts those samples, and `fails` counts the zeros. A non-zero `http_req_failed` sample is a failed request, so the failure count is `passes`. The end-of-test threshold `rate<0.5` was met. The lab reads `passes`.

`handleSummary` still receives `metrics.<name>.values` and `thresholds.<expression>.ok`. Default trend stats omit p99, so the generated options set `summaryTrendStats` to include `p(99)`. `gracefulStop` is set to 5 seconds. The k6 default of 30 seconds would make Stop feel stuck. `--summary-mode=compact` works on this build. Progress lines that start with `running (` are dropped from the dashboard log so the log stays readable.

k6 error codes used by the runner: 1050 and 1211 count as timeouts. Other codes from 1000 through 1399 count as connection or transport errors. Status-class HTTP failures are not also counted as timeouts. The code list is [k6 error codes](https://grafana.com/docs/k6/latest/javascript-api/error-codes/).

`K6_NO_USAGE_REPORT=true` is set so a test does not phone home.

## GA4

Active users, sessions, and page views are different counts. Google's current definition of an engaged session, from the user-metrics article, is a session of at least 10 seconds, a conversion event, or at least two page or screen views. An active user is tied to an engaged session or to specific engagement events. A short automated page view can be a request without becoming an active user.

- [Understand user metrics](https://support.google.com/analytics/answer/12253918)
- [DebugView](https://support.google.com/analytics/answer/7201382)
- [Filter out developer traffic](https://support.google.com/analytics/answer/13296662)
- [GA4 events](https://developers.google.com/analytics/devguides/collection/ga4/events)

The lab does not call the Measurement Protocol and does not invent client ids. It watches the browser's own requests to `google-analytics.com`, `analytics.google.com`, `googletagmanager.com`, and `g.doubleclick.net`, then redacts client, session, and user identifiers and the page location. Consent, filters, and a fresh context all change what GA4 will show. The performance report does not depend on this check.

## What a single PC can measure

The generator, a reverse proxy, a load balancer, and a VPN are different machines in the path. This project is only the generator. It does not terminate TLS for the site, balance traffic, or change the public address. One residential connection has one public IP, a NAT table, a limited ephemeral-port range, and a bandwidth cap. Any of those can clip the test while the origin still has spare capacity. CPU and memory of this PC are recorded so that case is visible. A same-machine target shares those resources with the generator, and the form says so before the run starts.

A result is the behavior of one workload from this computer: the configured schedule, the iterations actually started, the HTTP responses, and the generator's resources. It is not a universal capacity number and it is not a diagnosis of the origin's bottleneck unless the origin itself reports one. The demo's `/health` counter is the only server-side figure the lab collects.
