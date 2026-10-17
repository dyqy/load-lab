const state = {
  steps: [],
  stages: null,
  preset: null,
  template: null,
  templates: [],
  autoHost: null,
  runId: null,
  timer: null,
  installTimer: null,
  system: null,
  holdIssues: false,
};

const STORAGE_KEY = "loadlab.form.v1";
const PERSIST_FIELDS = [
  "target-url", "allowed-hosts", "path-prefixes", "label", "engine",
  "mode", "workload", "virtual-users", "iteration-rate", "duration",
  "ramp-up", "ramp-down", "warmup", "think", "max-duration",
  "execution", "browser-workers", "explore-pages", "username",
  "error-rate", "p95", "p99", "timeout", "cpu-stop", "memory-stop",
  "proxy-url", "notes",
];
const PERSIST_CHECKS = [
  "health-check", "auth", "same-machine", "high-load", "sensitive",
  "analytics-ack", "proxy-ack", "abort-threshold", "download-assets", "reset-cookies", "keep-going",
];

const TERMINAL = new Set([
  "passed", "failed", "aborted", "interrupted",
  "threshold_stopped", "thresholds_failed", "resource_stopped",
]);

const $ = (id) => document.getElementById(id);

document.querySelectorAll(".navtab").forEach((button) => {
  button.addEventListener("click", () => showTab(button.dataset.tab));
});

$("install-browser").addEventListener("click", installBrowser);
$("use-demo").addEventListener("click", useDemo);
$("load-journey").addEventListener("click", loadJourney);
$("add-step").addEventListener("click", () => { state.steps.push(blankStep()); renderSteps(); });
$("add-stage").addEventListener("click", () => {
  state.stages = state.stages || [];
  state.stages.push({ duration_seconds: 10, target: 2 });
  renderStages();
});
$("clear-stages").addEventListener("click", () => { state.stages = null; renderStages(); });
$("start").addEventListener("click", startRun);
$("stop").addEventListener("click", stopRun);
$("record-start").addEventListener("click", startRecording);
$("record-stop").addEventListener("click", stopRecording);
$("dash-link").addEventListener("click", (event) => {
  if (event.metaKey || event.ctrlKey || event.shiftKey) return;
});

document.querySelector("#tab-configure").addEventListener("input", (event) => {
  if (event.target && event.target.id === "target-url") updateHostNote();
  renderGaPlan();
  saveForm();
  scheduleValidate();
});
document.querySelector("#tab-configure").addEventListener("change", (event) => {
  if (event.target && event.target.id === "execution") renderBrowserSetup();
  renderGaPlan();
  saveForm();
  scheduleValidate();
});

boot();

async function boot() {
  await Promise.all([loadSystem(), loadTemplates(), loadPresets(), loadRuns()]);
  restoreForm();
  const current = await api("/api/runs/current");
  if (current && current.id) {
    state.runId = current.id;
    showTab("monitor");
    renderRun(current);
    if (!TERMINAL.has(current.status)) poll();
  }
  updateHostNote();
  renderGaPlan();
  scheduleValidate();
}

function showTab(name) {
  document.querySelectorAll(".navtab").forEach((button) => {
    button.classList.toggle("is-on", button.dataset.tab === name);
  });
  ["configure", "monitor", "reports"].forEach((tab) => {
    $(`tab-${tab}`).hidden = tab !== name;
  });
  if (name === "reports") loadRuns();
  if (name === "monitor" && state.runId) refreshRun();
}

async function loadSystem() {
  state.system = await api("/api/system");
  const url = state.system.dashboard_url;
  $("dash-link").href = url;
  $("dash-url").textContent = url.replace("http://", "");
  const k6 = state.system.k6.available ? state.system.k6.version : "not installed — built-in engine";
  const browser = state.system.playwright.browser ? "Chromium ready" : "not installed";
  const demo = state.system.demo.running ? state.system.demo.url : "stopped";
  $("system-bar").innerHTML = [
    item("k6", k6),
    item("Browser", browser),
    item("CPU", `${state.system.cpu_percent}% of ${state.system.cpu_count}`),
    item("Memory", `${state.system.memory_percent}% of ${state.system.memory_total_gb} GB`),
    item("Demo", demo),
  ].join("");
  if ($("side-k6")) $("side-k6").textContent = state.system.k6.available ? "Ready" : "Built-in engine";
  if ($("side-browser")) $("side-browser").textContent = state.system.playwright.browser ? "Chromium ready" : "Not installed";
  if ($("side-machine")) $("side-machine").textContent = `${state.system.cpu_count} CPU · ${state.system.memory_total_gb} GB`;
  renderBrowserSetup();
}

function item(label, value) {
  return `<span>${label} <b>${escapeHtml(value)}</b></span>`;
}

function gaTuning() {
  const template = (state.templates || []).find((item) => item.id === "ga-clickaround");
  return (template && template.visitor_plan) || { pace_seconds: 8, target_wall_seconds: 75, max_workers: 14 };
}

function visitorWorkers(users) {
  const plan = gaTuning();
  const requested = Math.max(0, Number($("browser-workers").value || 0));
  const needed = Math.ceil((users * plan.pace_seconds) / plan.target_wall_seconds);
  const floor = users <= 1 ? 1 : 2;
  return Math.max(1, Math.min(plan.max_workers, Math.max(floor, requested, needed)));
}

function visitorEtaLabel(seconds) {
  if (seconds <= 90) return "about a minute";
  if (seconds <= 150) return "about 2 minutes";
  return `about ${Math.max(2, Math.round(seconds / 60))} min`;
}

function renderGaPlan() {
  const analytics = $("execution").value === "analytics";
  const note = $("ga-plan");
  $("users-label").textContent = analytics ? "Google Analytics users" : "Number of users";
  $("ramp-up").disabled = analytics;
  $("duration").disabled = analytics;
  const keep = $("keep-going");
  const keepOn = !!(keep && keep.checked);
  $("keep-going-wrap").hidden = !analytics;
  if (!analytics) {
    $("users-hint").textContent = "Peak concurrent users (max 300 on one PC)";
    $("ramp-hint").textContent = "Time to reach full users. 0 starts them all at once.";
    $("duration-hint").textContent = "How long to hold the load.";
    note.hidden = true;
    note.textContent = "";
    return;
  }
  const users = Math.max(1, Number($("virtual-users").value || 1));
  const workers = visitorWorkers(users);
  const plan = gaTuning();
  const eta = Math.ceil((users * plan.pace_seconds) / workers);
  $("users-hint").textContent = "Goal for this dashboard. Up to 5000. A few browsers do the visits.";
  $("ramp-hint").textContent = "Not used for this test.";
  $("duration-hint").textContent = keepOn ? "Not used. The test runs until you press Stop." : "Not used. After the goal, clicking continues for 5 minutes.";
  note.hidden = false;
  note.textContent = keepOn
    ? `${users} is the goal. ${workers} browsers keep opening fresh visits and clicking through different pages until you press Stop. A few hours is fine. The live count in Google Analytics follows those browsers.`
    : `${users} visits, ${workers} ${workers === 1 ? "browser" : "browsers"} at a time. Each one opens your site, clicks through different pages, and stays until Google Analytics accepts a page view. Usually ${visitorEtaLabel(eta)}. After the goal, the open browsers keep clicking for 5 minutes.`;
}

function needsBrowser() {
  return ["browser", "hybrid", "analytics"].includes($("execution").value);
}

function browserReady() {
  const pw = state.system && state.system.playwright;
  return !!(pw && pw.installed && pw.browser);
}

function renderBrowserSetup() {
  const show = needsBrowser() && !browserReady() && !(state.system && state.system.playwright && state.system.playwright.installing);
  $("browser-setup").hidden = !show;
}

async function installBrowser() {
  const button = $("install-browser");
  button.disabled = true;
  button.textContent = "Installing…";
  $("install-log").hidden = false;
  $("install-log").textContent = "Starting…";
  await api("/api/browser/install", { method: "POST" });
  clearInterval(state.installTimer);
  state.installTimer = setInterval(async () => {
    const status = await api("/api/browser/install");
    $("install-log").textContent = (status.log || []).join("\n") || "Working…";
    $("install-log").scrollTop = $("install-log").scrollHeight;
    if (status.done) {
      clearInterval(state.installTimer);
      button.disabled = false;
      button.textContent = status.ok ? "Installed" : "Retry install";
      await loadSystem();
      scheduleValidate();
    }
  }, 1500);
}

const TEMPLATE_ICONS = {
  "standard-k6": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M3 13h3l2 5 4-12 2 7h4"/><path d="M3 20h18"/></svg>',
  "ga-clickaround": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4 4l6 16 2-6 6-2z"/><path d="M14 14l5 5"/></svg>',
  "spike-ratelimit": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2L3 14h7l-1 8 11-13h-7z"/></svg>',
};

function templateIcon(id) {
  return TEMPLATE_ICONS[id] || TEMPLATE_ICONS["standard-k6"];
}

async function loadTemplates() {
  const templates = await api("/api/templates");
  state.templates = Array.isArray(templates) ? templates : [];
  const root = $("templates");
  root.innerHTML = "";
  state.templates.forEach((template) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "template";
    button.dataset.id = template.id;
    button.setAttribute("role", "radio");
    button.setAttribute("aria-checked", "false");
    button.innerHTML = `
      <span class="tpl-icon">${templateIcon(template.id)}</span>
      <strong>${escapeHtml(template.name)}</strong>
      <span class="tpl-tagline">${escapeHtml(template.tagline || template.goal || "")}</span>
      <span class="tpl-badge">${escapeHtml(template.engine_label || "")}</span>`;
    button.addEventListener("click", () => applyTemplate(template, button));
    root.appendChild(button);
  });
}

function applyTemplate(template, button) {
  state.template = template.id;
  state.preset = null;
  document.querySelectorAll(".template").forEach((node) => {
    node.classList.remove("is-on");
    node.setAttribute("aria-checked", "false");
  });
  document.querySelectorAll(".preset").forEach((node) => node.classList.remove("is-on"));
  if (button) {
    button.classList.add("is-on");
    button.setAttribute("aria-checked", "true");
  }
  const config = template.config || {};
  setValue("mode", config.mode);
  setValue("workload", config.workload);
  setValue("virtual-users", config.virtual_users);
  setValue("iteration-rate", config.iteration_rate ?? "");
  setValue("duration", config.duration_seconds);
  setValue("ramp-up", config.ramp_up_seconds);
  setValue("ramp-down", config.ramp_down_seconds);
  setValue("warmup", config.warmup_seconds);
  setValue("think", config.think_time_seconds);
  setValue("max-duration", config.max_duration_seconds);
  setValue("error-rate", config.max_error_rate);
  setValue("p95", config.p95_ms);
  setValue("p99", config.p99_ms);
  setValue("execution", config.execution || "http");
  setValue("browser-workers", config.browser_workers ?? 0);
  setValue("explore-pages", config.explore_pages ?? 0);
  if (config.download_assets != null) $("download-assets").checked = !!config.download_assets;
  if (config.abort_on_threshold != null) $("abort-threshold").checked = !!config.abort_on_threshold;
  if (config.reset_cookies != null) $("reset-cookies").checked = !!config.reset_cookies;
  state.steps = (config.steps || []).map((step) => ({ ...step }));
  state.stages = config.stages ? config.stages.map((stage) => ({ ...stage })) : null;
  renderSteps();
  renderStages();
  renderTemplateExplain(template);
  renderBrowserSetup();
  renderGaPlan();
  saveForm();
  scheduleValidate();
}

function renderTemplateExplain(template) {
  const node = $("template-explain");
  if (!template || !template.detail) {
    node.hidden = true;
    node.textContent = "";
    return;
  }
  node.hidden = false;
  node.textContent = template.detail;
}

function hostFromUrl(raw) {
  if (!raw) return "";
  try {
    const url = new URL(raw.includes("://") ? raw : `https://${raw}`);
    return url.hostname;
  } catch {
    return "";
  }
}

function updateHostNote() {
  const host = hostFromUrl($("target-url").value.trim());
  const note = $("host-note");
  if (!host) {
    note.textContent = "The site you want to test. We only allow traffic to this hostname.";
    return;
  }
  const current = $("allowed-hosts").value.trim();
  if (!current || current === state.autoHost) {
    $("allowed-hosts").value = host;
    state.autoHost = host;
  }
  note.textContent = `Traffic is allowed only to ${host}. Edit the allowlist under Advanced settings if you need more hosts.`;
}

async function loadPresets() {
  const presets = await api("/api/presets");
  $("presets").innerHTML = "";
  presets.forEach((preset) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "preset";
    button.dataset.id = preset.id;
    button.innerHTML = `<strong>${escapeHtml(preset.name)}</strong><span>${escapeHtml(preset.summary)}</span>`;
    button.addEventListener("click", () => applyPreset(preset, button));
    $("presets").appendChild(button);
  });
}

function applyPreset(preset, button) {
  state.preset = preset.id;
  state.template = null;
  document.querySelectorAll(".template").forEach((node) => {
    node.classList.remove("is-on");
    node.setAttribute("aria-checked", "false");
  });
  renderTemplateExplain(null);
  document.querySelectorAll(".preset").forEach((node) => node.classList.remove("is-on"));
  button.classList.add("is-on");
  setValue("mode", preset.mode);
  setValue("workload", preset.workload);
  setValue("virtual-users", preset.virtual_users);
  setValue("iteration-rate", preset.iteration_rate ?? "");
  setValue("duration", preset.duration_seconds);
  setValue("ramp-up", preset.ramp_up_seconds);
  setValue("ramp-down", preset.ramp_down_seconds);
  setValue("warmup", preset.warmup_seconds);
  setValue("think", preset.think_time_seconds);
  setValue("max-duration", preset.max_duration_seconds);
  setValue("error-rate", preset.max_error_rate);
  setValue("p95", preset.p95_ms);
  setValue("p99", preset.p99_ms);
  setValue("execution", preset.execution || "http");
  setValue("browser-workers", preset.browser_workers ?? 0);
  state.stages = preset.stages ? preset.stages.map((stage) => ({ ...stage })) : null;
  renderStages();
  saveForm();
  scheduleValidate();
}

async function useDemo() {
  const demo = await api("/api/demo/start", { method: "POST" });
  if (demo.errors) return showIssues(demo.errors, []);
  setValue("target-url", `${demo.url}/`);
  setValue("allowed-hosts", "127.0.0.1");
  setValue("path-prefixes", "/");
  state.autoHost = "127.0.0.1";
  $("same-machine").checked = true;
  setValue("workload", "journey");
  setValue("label", "Harbor Notes demo");
  $("demo-flag").hidden = false;
  await loadJourney();
  await loadSystem();
  updateHostNote();
  saveForm();
  scheduleValidate();
}

async function loadJourney() {
  const scenarios = await api("/api/scenarios");
  const journey = scenarios.find((item) => item.id === "demo_browse") || scenarios[0];
  state.steps = (journey.steps || []).map((step) => ({ ...step }));
  setValue("workload", "journey");
  renderSteps();
  scheduleValidate();
}

function blankStep() {
  return { action: "open", path: "/", selector: "", expect_status: 200, expect_text: "", text: "", wait_ms: 0 };
}

function renderSteps() {
  const root = $("steps");
  root.innerHTML = "";
  if (!state.steps.length) {
    root.innerHTML = "<p class='hint'>No journey steps. Single-request mode does not need them.</p>";
    return;
  }
  state.steps.forEach((step, index) => {
    const card = document.createElement("div");
    card.className = "step";
    card.innerHTML = `
      <label>Action ${selectHtml("action", step.action, ["open", "click_link", "click", "search", "fill", "wait"])}</label>
      <label>Path <input data-field="path" value="${escapeAttr(step.path || "")}"></label>
      <label>Selector <input data-field="selector" value="${escapeAttr(step.selector || "")}"></label>
      <label>Submit selector <input data-field="submit_selector" value="${escapeAttr(step.submit_selector || "")}"></label>
      <label>Text <input data-field="text" value="${escapeAttr(step.text || "")}"></label>
      <label>Expect text <input data-field="expect_text" value="${escapeAttr(step.expect_text || "")}"></label>
      <label>Expect status <input data-field="expect_status" type="number" value="${escapeAttr(step.expect_status ?? 200)}"></label>
      <label>Wait ms <input data-field="wait_ms" type="number" value="${escapeAttr(step.wait_ms || 0)}"></label>
      <label class="check"><input data-field="secret" type="checkbox" ${step.secret ? "checked" : ""}> Password field</label>
      <button type="button" data-remove>Remove</button>`;
    card.querySelector("[data-remove]").addEventListener("click", () => {
      readSteps();
      state.steps.splice(index, 1);
      renderSteps();
    });
    root.appendChild(card);
  });
}

function renderStages() {
  const wrap = $("stage-wrap");
  wrap.hidden = !state.stages;
  const root = $("stages");
  root.innerHTML = "";
  (state.stages || []).forEach((stage, index) => {
    const row = document.createElement("div");
    row.className = "stage";
    row.innerHTML = `
      <label>Duration seconds <input data-field="duration_seconds" type="number" min="1" value="${stage.duration_seconds}"></label>
      <label>Target <input data-field="target" type="number" min="0" step="1" value="${stage.target}"></label>
      <button type="button" data-remove>Remove</button>`;
    row.querySelector("[data-remove]").addEventListener("click", () => {
      readStages();
      state.stages.splice(index, 1);
      if (!state.stages.length) state.stages = null;
      renderStages();
    });
    root.appendChild(row);
  });
}

function readSteps() {
  state.steps = [...$("steps").querySelectorAll(".step")].map((card) => {
    const value = (field) => card.querySelector(`[data-field="${field}"]`)?.value ?? "";
    const secret = card.querySelector('[data-field="secret"]')?.checked;
    return {
      action: value("action"),
      path: value("path") || null,
      selector: value("selector") || null,
      submit_selector: value("submit_selector") || null,
      text: secret ? null : value("text") || null,
      secret: secret ? "password" : null,
      expect_text: value("expect_text") || null,
      expect_status: numberOrNull(value("expect_status")),
      wait_ms: Number(value("wait_ms") || 0),
    };
  });
}

function readStages() {
  if (!$("stage-wrap").hidden) {
    state.stages = [...$("stages").querySelectorAll(".stage")].map((row) => ({
      duration_seconds: Number(row.querySelector('[data-field="duration_seconds"]').value),
      target: Number(row.querySelector('[data-field="target"]').value),
    }));
  }
}

function collectConfig() {
  readSteps();
  readStages();
  return {
    label: $("label").value.trim(),
    target_url: $("target-url").value.trim(),
    allowed_hosts: splitList($("allowed-hosts").value),
    allowed_path_prefixes: splitList($("path-prefixes").value).length ? splitList($("path-prefixes").value) : ["/"],
    health_check: $("health-check").checked,
    authorization_acknowledged: $("auth").checked,
    same_machine_acknowledged: $("same-machine").checked,
    acknowledge_high_load: $("high-load").checked,
    acknowledge_sensitive_paths: $("sensitive").checked,
    analytics_risk_acknowledged: $("analytics-ack").checked,
    proxy_acknowledged: $("proxy-ack").checked,
    mode: $("mode").value,
    workload: $("workload").value,
    virtual_users: Number($("virtual-users").value || 1),
    iteration_rate: numberOrNull($("iteration-rate").value),
    duration_seconds: Number($("duration").value || 1),
    ramp_up_seconds: Number($("ramp-up").value || 0),
    ramp_down_seconds: Number($("ramp-down").value || 0),
    warmup_seconds: Number($("warmup").value || 0),
    think_time_seconds: Number($("think").value || 0),
    max_duration_seconds: Number($("max-duration").value || 1),
    max_error_rate: Number($("error-rate").value || 0),
    p95_ms: Number($("p95").value || 800),
    p99_ms: Number($("p99").value || 1500),
    request_timeout_ms: Number($("timeout").value || 10000),
    download_assets: $("download-assets").checked,
    reset_cookies: $("reset-cookies").checked,
    abort_on_threshold: $("abort-threshold").checked,
    cpu_stop_percent: numberOrNull($("cpu-stop").value),
    memory_stop_percent: numberOrNull($("memory-stop").value),
    engine_preference: $("engine").value,
    execution: $("execution").value,
    browser_workers: Number($("browser-workers").value || 0),
    explore_pages: Number($("explore-pages").value || 0),
    run_until_stopped: $("keep-going").checked,
    proxy_url: $("proxy-url").value.trim() || null,
    steps: state.steps,
    stages: state.stages,
    preset: state.preset,
    notes: $("notes").value,
    test_username: $("username").value.trim() || null,
    test_password: $("password").value || null,
  };
}

function saveForm() {
  try {
    readSteps();
    readStages();
    const data = {
      fields: {},
      checks: {},
      steps: state.steps,
      stages: state.stages,
      preset: state.preset,
      template: state.template,
      autoHost: state.autoHost,
    };
    PERSIST_FIELDS.forEach((id) => { const node = $(id); if (node) data.fields[id] = node.value; });
    PERSIST_CHECKS.forEach((id) => { const node = $(id); if (node) data.checks[id] = node.checked; });
    localStorage.setItem(STORAGE_KEY, JSON.stringify(data));
  } catch {
    // localStorage can be unavailable (private mode, disabled). Persistence is best-effort.
  }
}

function restoreForm() {
  let data;
  try {
    data = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
  } catch {
    data = null;
  }
  if (!data) return;
  Object.entries(data.fields || {}).forEach(([id, value]) => { const node = $(id); if (node && value != null) node.value = value; });
  Object.entries(data.checks || {}).forEach(([id, value]) => { const node = $(id); if (node) node.checked = !!value; });
  state.steps = Array.isArray(data.steps) ? data.steps : [];
  state.stages = Array.isArray(data.stages) ? data.stages : null;
  state.preset = data.preset || null;
  state.template = data.template || null;
  state.autoHost = data.autoHost || null;
  renderSteps();
  renderStages();
  if (state.template) {
    const button = document.querySelector(`.template[data-id="${cssEscape(state.template)}"]`);
    if (button) {
      button.classList.add("is-on");
      button.setAttribute("aria-checked", "true");
    }
    const template = (state.templates || []).find((item) => item.id === state.template);
    if (template) renderTemplateExplain(template);
  }
  if (state.preset) {
    const button = document.querySelector(`.preset[data-id="${cssEscape(state.preset)}"]`);
    if (button) button.classList.add("is-on");
  }
  renderBrowserSetup();
  renderGaPlan();
}

function cssEscape(value) {
  if (window.CSS && CSS.escape) return CSS.escape(value);
  return String(value).replace(/[^a-zA-Z0-9_-]/g, "\\$&");
}

let validateTimer = 0;
function scheduleValidate() {
  state.holdIssues = false;
  clearTimeout(validateTimer);
  validateTimer = setTimeout(runValidate, 350);
}

async function runValidate() {
  const config = collectConfig();
  if (!config.target_url) {
    showIssues([], ["Enter a target URL. The form is checked before anything can start."]);
    return;
  }
  const result = await api("/api/validate", { method: "POST", body: JSON.stringify(config) });
  if (result.detail) {
    showIssues(normalizeDetail(result.detail), []);
    return;
  }
  toggleAck("same-wrap", result.requires?.same_machine);
  toggleAck("high-wrap", result.requires?.high_load);
  toggleAck("sensitive-wrap", result.requires?.sensitive_paths);
  toggleAck("analytics-wrap", result.requires?.analytics || config.execution === "analytics");
  toggleAck("proxy-wrap", result.requires?.proxy || !!config.proxy_url);
  const rate = result.requests_per_iteration;
  $("rate-hint").textContent = config.mode === "arrival_rate"
    ? `Arrival rate schedules ${config.iteration_rate || 0} iterations/s. This workload sends about ${rate} HTTP request(s) per iteration before redirects and assets. Observed HTTP requests/s are measured separately.`
    : `Concurrency keeps ${config.virtual_users} virtual users looping. About ${rate} HTTP request(s) are sent per iteration before redirects and assets. The observed HTTP rate is not the virtual-user count.`;
  if (!state.holdIssues) showIssues(result.errors || [], result.warnings || []);
}

async function startRun() {
  const config = collectConfig();
  $("start").disabled = true;
  $("start").textContent = "Checking…";
  let run;
  try {
    run = await api("/api/runs", { method: "POST", body: JSON.stringify(config) });
  } catch (error) {
    $("start").disabled = false;
    $("start").textContent = "Start test";
    showRefusal(["The dashboard could not be reached. Keep this tab on http://127.0.0.1:8765 and try again."]);
    return;
  }
  $("start").disabled = false;
  $("start").textContent = "Start test";
  const errors = rejectionErrors(run);
  if (errors.length) {
    showRefusal(errors);
    return;
  }
  hideFlash();
  state.holdIssues = false;
  state.runId = run.id;
  showTab("monitor");
  renderRun(run);
  poll();
}

function rejectionErrors(run) {
  if (!run) return ["The dashboard returned an empty response."];
  if (Array.isArray(run.errors) && run.errors.length) return run.errors;
  if (run.detail) return normalizeDetail(run.detail);
  if (!run.id) return ["The dashboard did not start a run."];
  return [];
}

function showRefusal(errors) {
  state.holdIssues = true;
  const lines = errors.map((line) => `<p class="bad">${escapeHtml(line)}</p>`).join("");
  $("issues").innerHTML = `<p class="refusal-title">Not started</p>${lines}`;
  const flash = $("flash");
  flash.hidden = false;
  flash.innerHTML = `<strong>Not started.</strong> ${errors.map((line) => escapeHtml(line)).join(" ")}`;
  flash.scrollIntoView({ block: "center" });
}

function hideFlash() {
  const flash = $("flash");
  flash.hidden = true;
  flash.innerHTML = "";
}

async function stopRun() {
  if (!state.runId) return;
  $("stop").disabled = true;
  const run = await api(`/api/runs/${state.runId}/stop`, { method: "POST" });
  renderRun(run);
  if (TERMINAL.has(run.status)) {
    clearInterval(state.timer);
    loadRuns();
  } else {
    $("stop").disabled = false;
  }
}

function poll() {
  clearInterval(state.timer);
  state.timer = setInterval(refreshRun, 1000);
  refreshRun();
}

async function refreshRun() {
  if (!state.runId) return;
  const run = await api(`/api/runs/${state.runId}`);
  if (!run || run.detail) return;
  renderRun(run);
  if (TERMINAL.has(run.status)) {
    clearInterval(state.timer);
    $("stop").disabled = true;
    loadRuns();
  }
}

function renderRun(run) {
  const live = run.summary || run.live || {};
  const latency = live.latency_ms || {};
  const resources = live.resources || {};
  $("run-kicker").textContent = `${run.engine || "engine"} · ${run.status}`;
  $("run-title").textContent = run.config?.target_url || run.id;
  $("stop").disabled = TERMINAL.has(run.status);
  renderStatusbar(run, live, latency);
  renderStatsTable(run, live, latency);
  const browserLive = live.browser || {};
  const visitorTarget = Number(browserLive.visitor_target || 0);
  const cards = [
    visitorTarget
      ? ["GA users", `${browserLive.analytics_users ?? 0} / ${visitorTarget}`]
      : ["Virtual users", live.vus ?? "—"],
    visitorTarget
      ? ["Browsers at once", `${browserLive.active_workers ?? 0} / ${browserLive.workers ?? 0}`]
      : ["Peak VUs", live.vus_max ?? "—"],
    ["Configured iteration rate", live.configured_iteration_rate ?? "—"],
    ["Observed HTTP req/s", live.http_rps ?? "—"],
    ["Window req/s", live.window_rps ?? "—"],
    ["Iterations/s", live.iteration_rps ?? "—"],
    ["HTTP requests", live.http_requests ?? 0],
    ["Failed", live.http_failures ?? 0],
    ["p50 ms", latency.med ?? "—"],
    ["p95 ms", latency.p95 ?? "—"],
    ["p99 ms", latency.p99 ?? "—"],
    ["Timeouts", live.timeouts ?? 0],
    ["Connection errors", live.connection_errors ?? 0],
    ["Dropped iterations", live.dropped_iterations ?? 0],
    ["Checks failed", live.checks_failed ?? 0],
    ["Journeys failed", live.journeys_failed ?? 0],
    ["Data received", formatBytes(live.bytes_received || 0)],
    ["CPU", resources.cpu_percent != null ? `${resources.cpu_percent}%` : "—"],
    ["Memory", resources.memory_percent != null ? `${resources.memory_percent}%` : "—"],
    ["Generator CPU", resources.engine_cpu_percent_of_machine != null ? `${resources.engine_cpu_percent_of_machine}%` : "—"],
    ["Elapsed", `${live.elapsed_seconds ?? 0}s / ${live.planned_seconds ?? "—"}s`],
    ["Status", run.status],
  ];
  $("metrics").innerHTML = cards.map(([label, value]) => `<div class="metric"><span>${label}</span><strong>${escapeHtml(value)}</strong></div>`).join("");
  if (run.error) {
    $("metrics").insertAdjacentHTML("afterbegin", `<p class="sat">${escapeHtml(run.error)}</p>`);
  }
  if (live.generator_saturated) {
    $("metrics").insertAdjacentHTML("afterbegin", `<p class="sat">Generator pressure: ${escapeHtml(live.saturation_reason || "the load generator is struggling.")}</p>`);
  }
  if (run.demo) {
    $("metrics").insertAdjacentHTML("afterbegin", `<p class="demo-flag">Demo data from the local Harbor Notes fixture.</p>`);
  }
  drawChart($("chart-rps"), live.series || [], "rps", "#21c57d");
  drawChart($("chart-latency"), live.series || [], "p95", "#f0b429");
  drawChart($("chart-users"), live.series || [], "vus", "#4aa8ff");
  renderStatuses(live.status_codes || {});
  renderBrowser(live.browser, run);
  $("log").textContent = (run.logs || []).join("\n");
  $("log").scrollTop = $("log").scrollHeight;
  if (TERMINAL.has(run.status)) renderReport(run);
}

function renderStatusbar(run, live, latency) {
  const requests = Number(live.http_requests || 0);
  const fails = Number(live.http_failures || 0);
  const failPct = requests ? (fails / requests) * 100 : 0;
  const stateClass = TERMINAL.has(run.status) ? (run.status === "passed" ? "ok" : "bad") : "running";
  const browser = live.browser || {};
  const visitorTarget = Number(browser.visitor_target || 0);
  const gaUsers = Number(browser.analytics_users || 0);
  const pills = [
    { label: "State", value: run.status, cls: `state ${stateClass}` },
    {
      label: visitorTarget ? "GA users" : "Users",
      value: visitorTarget
        ? (run.config?.run_until_stopped && gaUsers >= visitorTarget ? `${gaUsers} · until Stop` : `${gaUsers} / ${visitorTarget}`)
        : (live.vus ?? "—"),
      cls: visitorTarget && gaUsers >= visitorTarget ? "ok" : "",
    },
    { label: "Requests", value: requests },
    { label: "Fails", value: fails, cls: fails ? "bad" : "" },
    { label: "Req/s", value: live.http_rps ?? "—" },
    { label: "Fail %", value: `${failPct.toFixed(1)}%`, cls: failPct > 0 ? "bad" : "ok" },
    { label: "p95 ms", value: latency.p95 ?? "—" },
    { label: "Elapsed", value: run.config?.run_until_stopped ? `${live.elapsed_seconds ?? 0}s · until Stop` : (visitorTarget ? `${live.elapsed_seconds ?? 0}s` : `${live.elapsed_seconds ?? 0}s / ${live.planned_seconds ?? "—"}s`) },
  ];
  $("statusbar").innerHTML = pills
    .map((pill) => `<div class="kpi ${pill.cls || ""}"><span>${escapeHtml(pill.label)}</span><strong>${escapeHtml(pill.value)}</strong></div>`)
    .join("");
}

function renderStatsTable(run, live, latency) {
  const requests = Number(live.http_requests || 0);
  const fails = Number(live.http_failures || 0);
  const browser = live.browser || null;
  const columns = ["Type", "# requests", "# fails", "Median ms", "95%ile ms", "99%ile ms", "Average ms", "Min ms", "Max ms", "Current req/s"];
  const rows = [[
    run.config?.execution || "HTTP",
    requests,
    fails ? `<span class="num-bad">${fails}</span>` : "0",
    fmtMs(latency.med),
    fmtMs(latency.p95),
    fmtMs(latency.p99),
    fmtMs(latency.avg),
    fmtMs(latency.min),
    fmtMs(latency.max),
    live.window_rps ?? "—",
  ]];
  if (browser) {
    const bfail = Number(browser.journeys_failed || 0);
    rows.push([
      "Browser visits",
      Number(browser.journeys_passed || 0) + bfail,
      bfail ? `<span class="num-bad">${bfail}</span>` : "0",
      "—", "—", "—",
      fmtMs(browser.page_avg_ms),
      "—",
      fmtMs(browser.page_p95_ms),
      `${browser.active_workers ?? 0}/${browser.workers ?? 0}`,
    ]);
  }
  const head = `<thead><tr>${columns.map((col) => `<th>${escapeHtml(col)}</th>`).join("")}</tr></thead>`;
  const body = `<tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody>`;
  $("stats-table").innerHTML = head + body;
}

function fmtMs(value) {
  if (value == null) return "—";
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  return number >= 100 ? String(Math.round(number)) : number.toFixed(1);
}

function renderStatuses(codes) {
  const entries = Object.entries(codes);
  const total = entries.reduce((sum, [, count]) => sum + Number(count), 0) || 1;
  $("statuses").innerHTML = entries.length ? entries.map(([code, count]) => `
    <div>${escapeHtml(code)} · ${escapeHtml(count)}</div>
    <div class="bar"><span style="width:${Math.max(2, (count / total) * 100)}%"></span></div>`).join("") : "<p class='hint'>No status codes yet.</p>";
}

function renderBrowser(browser, run) {
  const node = $("browser-panel");
  if (!browser) {
    node.innerHTML = "<p class='hint'>No browser workers in this run. HTTP traffic does not execute the site's JavaScript.</p>";
    return;
  }
  const hosts = (browser.analytics_hosts || []).join(", ") || "none observed";
  const holdLeft = Number(browser.hold_seconds_left || 0);
  const progress = browser.visitor_target
    ? `<p>Google Analytics visitors ${browser.analytics_users} of ${browser.visitor_target}. Browsers working: ${browser.active_workers}/${browser.workers}.${holdLeft ? ` Still clicking for ${holdLeft}s.` : ""}</p>`
    : `<p>Workers ${browser.active_workers}/${browser.workers}. Journeys passed ${browser.journeys_passed}, failed ${browser.journeys_failed}. Page p95 ${browser.page_p95_ms ?? "—"} ms.</p>`;
  const keep = browser.run_until_stopped
    ? "<p>This run keeps opening visits and clicking different pages until you press Stop.</p>"
    : "";
  node.innerHTML = `
    ${progress}
    ${keep}
    <p>Analytics hosts: ${escapeHtml(hosts)}. A visitor is counted here only after Google Analytics accepts a page view. Each browser clicks through different pages on the site.</p>
    ${(browser.recent_failures || []).map((line) => `<p class="sat">${escapeHtml(line)}</p>`).join("")}
    ${run.config?.execution === "analytics" ? "<p class='hint'>Match this count in GA4 Realtime (users in the last 30 minutes). It can take a minute to appear, and the standard reports lag longer.</p>" : ""}`;
}

function drawChart(canvas, series, key, color) {
  const context = canvas.getContext("2d");
  const width = canvas.width = canvas.clientWidth * devicePixelRatio;
  const height = canvas.height = 180 * devicePixelRatio;
  context.clearRect(0, 0, width, height);
  context.strokeStyle = "rgba(144,155,171,0.15)";
  context.lineWidth = devicePixelRatio;
  for (let line = 1; line <= 3; line += 1) {
    const y = (height / 4) * line;
    context.beginPath();
    context.moveTo(0, y);
    context.lineTo(width, y);
    context.stroke();
  }
  const values = series.map((point) => Number(point[key]) || 0);
  if (!values.length) return;
  const max = Math.max(...values, 1);
  context.beginPath();
  context.strokeStyle = color;
  context.lineWidth = 2 * devicePixelRatio;
  values.forEach((value, index) => {
    const x = (index / Math.max(values.length - 1, 1)) * (width - 8) + 4;
    const y = height - (value / max) * (height - 16) - 8;
    if (index === 0) context.moveTo(x, y);
    else context.lineTo(x, y);
  });
  context.stroke();
}

async function loadRuns() {
  const runs = await api("/api/runs");
  const root = $("report-list");
  if (!runs.length) {
    root.innerHTML = "<p class='hint'>No runs yet. A finished smoke test will appear here. Sample files from the local demo, once generated, are also in the samples folder.</p>";
    return;
  }
  root.innerHTML = `<table><thead><tr><th>When</th><th>Target</th><th>Status</th><th>HTTP req/s</th><th>p95</th></tr></thead><tbody>
    ${runs.map((run) => `<tr data-open="${escapeAttr(run.id)}"><td>${escapeHtml(run.started_at || "")}</td><td>${escapeHtml(run.target_url || "")}${run.demo ? " · demo data" : ""}</td><td>${escapeHtml(run.status || "")}</td><td>${escapeHtml(run.http_rps ?? "—")}</td><td>${escapeHtml(run.p95_ms ?? "—")}</td></tr>`).join("")}
  </tbody></table>`;
  root.querySelectorAll("[data-open]").forEach((row) => {
    row.addEventListener("click", async () => {
      const full = await api(`/api/runs/${row.dataset.open}`);
      renderReport(full);
      showTab("reports");
    });
  });
}

function renderReport(run) {
  const detail = $("report-detail");
  detail.hidden = false;
  const lines = (run.interpretation || []).map((line) => `<li>${escapeHtml(line)}</li>`).join("");
  const id = run.id;
  detail.innerHTML = `
    <p class="eyebrow">${run.demo ? "Demo data" : "Measured run"} · ${escapeHtml(run.status || "")}</p>
    <h2>${escapeHtml(run.config?.label || id)}</h2>
    <p>${escapeHtml(run.error || "The sections below separate the configured load, the delivered load, the responses, and this computer.")}</p>
    <p>
      <a href="/api/runs/${id}/export/json">JSON</a> ·
      <a href="/api/runs/${id}/export/csv">CSV</a> ·
      <a href="/api/runs/${id}/export/html">HTML report</a>
    </p>
    <button type="button" class="btn btn-sm" id="make-baseline">Mark as baseline</button>
    <ul>${lines || "<li>The interpretation is written when the run finishes.</li>"}</ul>`;
  detail.querySelector("#make-baseline").addEventListener("click", async () => {
    const result = await api(`/api/runs/${id}/baseline`, { method: "POST" });
    if (result.errors) showIssues(result.errors, []);
    else renderReport(await api(`/api/runs/${id}`));
  });
}

async function startRecording() {
  const result = await api("/api/record/start", { method: "POST", body: JSON.stringify(collectConfig()) });
  if (result.errors || result.detail) {
    showIssues(result.errors || normalizeDetail(result.detail), []);
    return;
  }
  $("record-stop").hidden = false;
  showIssues([], ["A browser window is open. Use the site, then press Finish recording. Password fields are ignored."]);
}

async function stopRecording() {
  const result = await api("/api/record/stop", { method: "POST" });
  $("record-stop").hidden = true;
  if (result.steps) {
    state.steps = result.steps;
    setValue("workload", "journey");
    renderSteps();
  }
  showIssues(result.error ? [result.error] : [], ["Recorded steps are in the journey list. Add expected text before you trust a click."]);
}

function showIssues(errors, warnings) {
  const node = $("issues");
  const errorHtml = (errors || []).map((line) => `<p class="bad">${escapeHtml(line)}</p>`).join("");
  const warnHtml = (warnings || []).slice(0, 6).map((line) => `<p class="warn">${escapeHtml(line)}</p>`).join("");
  node.innerHTML = errorHtml + warnHtml;
}

function toggleAck(id, show) {
  $(id).hidden = !show;
}

function splitList(value) {
  return value.split(/[\n,]/).map((item) => item.trim()).filter(Boolean);
}

function numberOrNull(value) {
  if (value === "" || value == null) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function setValue(id, value) {
  if (value == null) return;
  $(id).value = value;
}

function selectHtml(field, current, options) {
  return `<select data-field="${field}">${options.map((option) => `<option ${option === current ? "selected" : ""}>${escapeHtml(option)}</option>`).join("")}</select>`;
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1048576).toFixed(1)} MB`;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
}

function escapeAttr(value) {
  return escapeHtml(value);
}

const FIELD_LABELS = {
  virtual_users: "Virtual users",
  iteration_rate: "Iterations per second",
  duration_seconds: "Steady duration (seconds)",
  ramp_up_seconds: "Ramp up (seconds)",
  ramp_down_seconds: "Ramp down (seconds)",
  warmup_seconds: "Warm-up (seconds)",
  think_time_seconds: "Think time (seconds)",
  max_duration_seconds: "Maximum duration (seconds)",
  max_error_rate: "Max error rate",
  p95_ms: "p95 limit (ms)",
  p99_ms: "p99 limit (ms)",
  request_timeout_ms: "Request timeout (ms)",
  browser_workers: "Browser workers",
  explore_pages: "Auto-browse pages per visit",
  cpu_stop_percent: "Stop above CPU %",
  memory_stop_percent: "Stop above memory %",
  target_url: "Website URL",
  allowed_hosts: "Allowed hostnames",
  allowed_path_prefixes: "Allowed path prefixes",
  label: "Run label",
  notes: "Notes",
  target: "Stage target",
  wait_ms: "Journey wait (ms)",
};

function prettifyField(field) {
  if (!field) return "A value";
  return field.replace(/_/g, " ").replace(/^\w/, (char) => char.toUpperCase());
}

function friendlyDetailItem(item) {
  const loc = Array.isArray(item.loc) ? item.loc : [];
  const field = [...loc].reverse().find((part) => typeof part === "string" && part !== "body");
  const label = FIELD_LABELS[field] || prettifyField(field);
  const ctx = item.ctx || {};
  const entered = item.input != null && typeof item.input !== "object" ? ` You entered ${item.input}.` : "";
  if (ctx.le != null) {
    const extra = field === "virtual_users" ? " HTTP tests on this PC stay at 300 users or fewer. A Google Analytics run can go higher because only a few browsers visit at a time." : "";
    return `${label}: must be ${ctx.le} or less.${entered}${extra}`;
  }
  if (ctx.ge != null) return `${label}: must be ${ctx.ge} or more.${entered}`;
  if (ctx.lt != null) return `${label}: must be less than ${ctx.lt}.${entered}`;
  if (ctx.gt != null) return `${label}: must be greater than ${ctx.gt}.${entered}`;
  if (field === "target_url") return "Website URL: enter a full http:// or https:// address.";
  const message = String(item.msg || "is invalid").replace(/^Input should be/i, "should be");
  return `${label} ${message}.`.replace(/\.\.$/, ".");
}

function normalizeDetail(detail) {
  if (!detail) return ["The request was rejected."];
  if (typeof detail === "string") return [detail];
  if (Array.isArray(detail)) {
    return detail.map((item) => (item && item.loc ? friendlyDetailItem(item) : (item && item.msg) || JSON.stringify(item)));
  }
  if (detail.errors) return detail.errors;
  if (detail.detail) return normalizeDetail(detail.detail);
  return [JSON.stringify(detail)];
}

async function api(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const text = await response.text();
  if (!text) return { ok: response.ok, status: response.status };
  try {
    return JSON.parse(text);
  } catch {
    return { detail: text, status: response.status };
  }
}
