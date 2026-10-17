from __future__ import annotations

import json

from loadlab.models import USER_AGENT, RunConfig
from loadlab.netpolicy import parse_allow_entry, parse_http_url
from loadlab.plan import Plan

TEMPLATE = r"""
import http from "k6/http";
import { check, sleep, group } from "k6";
import { Counter } from "k6/metrics";

const CONFIG = JSON.parse(__CONFIG__);
export const options = __OPTIONS__;

const journeyPasses = new Counter("journey_passes");
const journeyFailures = new Counter("journey_failures");

// k6's JavaScript runtime does not provide the WHATWG URL constructor.
function parseAbsolute(raw) {
  if (typeof raw !== "string") return null;
  const text = raw.trim();
  const match = /^(https?):\/\/([^\/?#]+)([^?#]*)(\?[^#]*)?(#.*)?$/i.exec(text);
  if (!match) return null;
  const protocol = match[1].toLowerCase();
  const authority = match[2];
  if (authority.indexOf("@") !== -1) return null;
  let host = "";
  let portText = "";
  if (authority.charAt(0) === "[") {
    const end = authority.indexOf("]");
    if (end < 1) return null;
    host = authority.slice(1, end).toLowerCase();
    const rest = authority.slice(end + 1);
    if (rest) {
      if (rest.charAt(0) !== ":") return null;
      portText = rest.slice(1);
    }
  } else {
    const colon = authority.lastIndexOf(":");
    if (colon >= 0) {
      host = authority.slice(0, colon).toLowerCase();
      portText = authority.slice(colon + 1);
    } else {
      host = authority.toLowerCase();
    }
  }
  if (host.charAt(host.length - 1) === ".") host = host.slice(0, -1);
  if (!host) return null;
  let port;
  if (portText) {
    if (!/^\d+$/.test(portText)) return null;
    port = Number(portText);
    if (port < 1 || port > 65535) return null;
  } else {
    port = protocol === "https" ? 443 : 80;
  }
  const path = normalizePath(match[3] || "/");
  if (path == null) return null;
  return {
    protocol: protocol,
    host: host,
    port: port,
    path: path,
    search: match[4] || "",
    hash: match[5] || "",
  };
}

function hrefOf(parsed) {
  const def = parsed.protocol === "https" ? 443 : 80;
  const host = parsed.host.indexOf(":") >= 0 ? "[" + parsed.host + "]" : parsed.host;
  const port = parsed.port === def ? "" : ":" + String(parsed.port);
  return parsed.protocol + "://" + host + port + parsed.path + (parsed.search || "") + (parsed.hash || "");
}

function normalizePath(path) {
  let value = path || "/";
  if (value.indexOf("\\") !== -1) return null;
  if (value.charAt(0) !== "/") value = "/" + value;
  const pieces = value.split("/");
  const kept = [];
  for (let i = 0; i < pieces.length; i += 1) {
    const part = pieces[i];
    if (part === "" || part === ".") continue;
    if (part === "..") return null;
    kept.push(part);
  }
  return kept.length ? "/" + kept.join("/") : "/";
}

function splitRef(raw) {
  let hash = "";
  let body = raw;
  const hashAt = raw.indexOf("#");
  if (hashAt >= 0) {
    hash = raw.slice(hashAt);
    body = raw.slice(0, hashAt);
  }
  let search = "";
  const queryAt = body.indexOf("?");
  if (queryAt >= 0) {
    search = body.slice(queryAt);
    body = body.slice(0, queryAt);
  }
  return { path: body, search: search, hash: hash };
}

function resolveUrl(relative, baseRaw) {
  if (typeof relative !== "string" || !relative) return null;
  const text = relative.trim();
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(text) && !/^https?:/i.test(text)) return null;
  if (/^https?:\/\//i.test(text)) return parseAbsolute(text);
  const base = parseAbsolute(baseRaw);
  if (!base) return null;
  if (text.indexOf("//") === 0) return parseAbsolute(base.protocol + ":" + text);
  if (text.charAt(0) === "#") {
    return {
      protocol: base.protocol,
      host: base.host,
      port: base.port,
      path: base.path,
      search: base.search,
      hash: text,
    };
  }
  const ref = splitRef(text);
  let path = base.path;
  let search = ref.search;
  let hash = ref.hash;
  if (text.charAt(0) === "?") {
    path = base.path;
  } else if (text.charAt(0) === "/") {
    path = normalizePath(ref.path);
    if (path == null) return null;
  } else {
    const slash = base.path.lastIndexOf("/");
    const dir = slash >= 0 ? base.path.slice(0, slash + 1) : "/";
    path = normalizePath(dir + ref.path);
    if (path == null) return null;
  }
  return {
    protocol: base.protocol,
    host: base.host,
    port: base.port,
    path: path,
    search: search,
    hash: hash,
  };
}

function withQuery(parsed, key, value) {
  if (!parsed) return null;
  const encodedKey = encodeURIComponent(key);
  const encodedValue = encodeURIComponent(value == null ? "" : String(value));
  const pairs = parsed.search ? parsed.search.slice(1).split("&") : [];
  const next = [];
  let replaced = false;
  for (let i = 0; i < pairs.length; i += 1) {
    if (!pairs[i]) continue;
    const eq = pairs[i].indexOf("=");
    const name = eq >= 0 ? pairs[i].slice(0, eq) : pairs[i];
    if (name === encodedKey) {
      if (!replaced) {
        next.push(encodedKey + "=" + encodedValue);
        replaced = true;
      }
      continue;
    }
    next.push(pairs[i]);
  }
  if (!replaced) next.push(encodedKey + "=" + encodedValue);
  return {
    protocol: parsed.protocol,
    host: parsed.host,
    port: parsed.port,
    path: parsed.path,
    search: next.length ? "?" + next.join("&") : "",
    hash: "",
  };
}

function isAllowed(raw) {
  const parsed = parseAbsolute(raw);
  if (!parsed) return false;
  for (let i = 0; i < CONFIG.allowed.length; i += 1) {
    const entry = CONFIG.allowed[i];
    if (entry.host !== parsed.host) continue;
    const expected = entry.port == null ? CONFIG.targetPort : entry.port;
    if (parsed.port === expected) return true;
  }
  return false;
}

function assertAllowed(raw) {
  if (!isAllowed(raw)) {
    throw new Error("blocked url outside allowlist");
  }
}

function requestAllowed(raw, tags) {
  assertAllowed(raw);
  let current = raw;
  let response = null;
  for (let hop = 0; hop < 6; hop += 1) {
    response = http.get(current, {
      redirects: 0,
      timeout: CONFIG.timeout,
      headers: { "User-Agent": CONFIG.userAgent },
      tags: tags || {},
    });
    if (!response || response.status < 300 || response.status >= 400) {
      return response;
    }
    const headers = response.headers || {};
    const location = headers.Location || headers.location || "";
    if (!location) return response;
    const resolved = resolveUrl(location, current);
    if (!resolved) return response;
    const next = hrefOf(resolved);
    assertAllowed(next);
    current = next;
  }
  return response;
}

function bodyText(response) {
  if (!response || response.body == null) return "";
  return String(response.body);
}

function collectAssets(html, base) {
  if (!CONFIG.downloadAssets || !html) return;
  const pattern = /(?:src|href)\s*=\s*["']([^"']+)["']/gi;
  const batch = [];
  let match;
  while ((match = pattern.exec(html)) && batch.length < 15) {
    const resolved = resolveUrl(match[1], base);
    if (!resolved) continue;
    const absolute = hrefOf(resolved);
    if (!isAllowed(absolute)) continue;
    if (!/\.(css|js|png|jpe?g|gif|svg|webp|ico|woff2?)($|\?)/i.test(absolute)) continue;
    batch.push({
      method: "GET",
      url: absolute,
      params: {
        redirects: 0,
        timeout: CONFIG.timeout,
        headers: { "User-Agent": CONFIG.userAgent },
        tags: { asset: "1", name: "asset" },
      },
    });
  }
  if (batch.length) http.batch(batch);
}

function clearCookies() {
  if (!CONFIG.resetCookies) return;
  try {
    http.cookieJar().clear(CONFIG.target);
  } catch (error) {
    // A VU with no cookies yet is fine.
  }
}

function statusMatches(response, step) {
  const expected = step.expect_status == null ? 200 : step.expect_status;
  return check(response, {
    [`${step.name} status`]: (item) => !!(item && item.status === expected),
  });
}

function textMatches(response, step) {
  if (!step.expect_text) return true;
  return check(response, {
    [`${step.name} body`]: (item) => bodyText(item).indexOf(step.expect_text) !== -1,
  });
}

export default function () {
  clearCookies();
  if (CONFIG.workload !== "journey") {
    const response = requestAllowed(CONFIG.target, { name: "single" });
    const ok = check(response, {
      "status below 400": (item) => !!(item && item.status >= 200 && item.status < 400),
    });
    collectAssets(bodyText(response), CONFIG.target);
    if (CONFIG.think > 0) sleep(CONFIG.think);
    return ok;
  }

  let failed = false;
  for (let index = 0; index < CONFIG.steps.length; index += 1) {
    const step = CONFIG.steps[index];
    const name = `${step.action} ${step.path || ""}`.trim();
    group(name, function () {
      if (step.action === "wait") {
        sleep((step.wait_ms || 0) / 1000);
        return;
      }
      let url = CONFIG.target;
      if (step.action === "search") {
        const next = withQuery(resolveUrl(step.path || "/search", CONFIG.target), "q", step.text || "");
        if (!next) throw new Error("blocked url outside allowlist");
        url = hrefOf(next);
      } else if (step.path) {
        const next = resolveUrl(step.path, CONFIG.target);
        if (!next) throw new Error("blocked url outside allowlist");
        url = hrefOf(next);
      }
      const response = requestAllowed(url, { name: name });
      if (step.action === "open") collectAssets(bodyText(response), url);
      const named = Object.assign({ name: name }, step);
      if (!statusMatches(response, named) || !textMatches(response, named)) failed = true;
    });
    if (failed) break;
    if (CONFIG.think > 0) sleep(CONFIG.think);
  }
  if (failed) journeyFailures.add(1);
  else journeyPasses.add(1);
}

export function handleSummary(data) {
  let text;
  try {
    text = JSON.stringify(data);
  } catch (error) {
    text = JSON.stringify({ error: String(error) });
  }
  return { "k6-summary.json": text };
}
"""


def render_k6_script(config: RunConfig, plan: Plan, run_id: str) -> str:
    parsed = parse_http_url(config.target_url)
    if parsed is None:
        raise ValueError("Target URL is not valid.")
    allowed = []
    for entry in config.allowed_hosts:
        host, port = parse_allow_entry(entry)
        allowed.append({"host": host, "port": port})
    steps = []
    for step in config.steps:
        steps.append(
            {
                "action": step.action,
                "path": step.path,
                "text": None if step.secret else step.text,
                "expect_text": step.expect_text,
                "expect_status": step.expect_status,
                "wait_ms": step.wait_ms,
            }
        )
    payload = {
        "target": config.target_url,
        "targetPort": parsed.port,
        "allowed": allowed,
        "steps": steps,
        "think": config.think_time_seconds,
        "workload": config.workload,
        "downloadAssets": config.download_assets,
        "resetCookies": config.reset_cookies,
        "timeout": f"{config.request_timeout_ms}ms",
        "userAgent": USER_AGENT,
    }
    options = _options(config, plan, run_id)
    script = TEMPLATE.replace("__CONFIG__", json.dumps(json.dumps(payload)))
    return script.replace("__OPTIONS__", json.dumps(options))


def _options(config: RunConfig, plan: Plan, run_id: str) -> dict:
    thresholds = {
        "http_req_failed": [
            {
                "threshold": f"rate<{config.max_error_rate}",
                "abortOnFail": bool(config.abort_on_threshold),
                "delayAbortEval": "10s",
            }
        ],
        "http_req_duration": [
            f"p(95)<{config.p95_ms}",
            f"p(99)<{config.p99_ms}",
        ],
    }
    return {
        "discardResponseBodies": config.workload == "single_request" and not config.download_assets,
        "scenarios": {"load": _scenario(config, plan)},
        "thresholds": thresholds,
        "summaryTrendStats": ["avg", "min", "med", "max", "p(90)", "p(95)", "p(99)"],
        "tags": {"testid": run_id},
        "insecureSkipTLSVerify": False,
    }


def _scenario(config: RunConfig, plan: Plan) -> dict:
    vus = max(1, int(config.virtual_users))
    if config.mode == "arrival_rate":
        if plan.constant:
            rate = max(1, int(round(plan.stages[0][1])))
            return {
                "executor": "constant-arrival-rate",
                "rate": rate,
                "timeUnit": "1s",
                "duration": f"{plan.total_seconds}s",
                "preAllocatedVUs": vus,
                "maxVUs": vus,
                "gracefulStop": "5s",
            }
        return {
            "executor": "ramping-arrival-rate",
            "startRate": 0,
            "timeUnit": "1s",
            "preAllocatedVUs": vus,
            "maxVUs": vus,
            "stages": [
                {"duration": f"{duration}s", "target": max(0, int(round(target)))} for duration, target in plan.stages
            ],
            "gracefulStop": "5s",
        }
    if plan.constant:
        return {
            "executor": "constant-vus",
            "vus": max(1, int(round(plan.stages[0][1]))),
            "duration": f"{plan.total_seconds}s",
            "gracefulStop": "5s",
        }
    return {
        "executor": "ramping-vus",
        "startVUs": 0,
        "stages": [
            {"duration": f"{duration}s", "target": max(0, int(round(target)))} for duration, target in plan.stages
        ],
        "gracefulRampDown": "5s",
    }
