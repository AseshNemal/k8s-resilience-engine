/*
 * Connect screen: shows the latest connection run, starts one on first open, and polls while it runs.
 * Text from the backend is inserted with textContent only. A count the backend did not send is drawn
 * as unknown ("—"), never as 0.
 */
(function () {
  const POLL_MS = 1000;

  const CHECK_STATES = {
    pending: ["", "Waiting"],
    running: ["i-refresh", "Checking…"],
    ok: ["i-ok", "Found"],
    warning: ["i-warning", "Needs attention"],
    missing: ["i-failed", "Not found"],
    failed: ["i-warning", "Could not check"],
    skipped: ["i-skipped", "Skipped"],
  };
  const CHECK_ICONS = { cluster: "i-cluster", access: "i-key", applications: "i-apps", tracing: "i-tracing", traces: "i-traces" };
  // Trace state → [status colour, label]
  const TRACE_STATES = {
    producing: ["ok", "Producing traces"],
    stale: ["warning", "No recent traces"],
    not_seen: ["pending", "Not seen in traces"],
    unknown: ["skipped", "Unknown"],
  };

  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  let pollTimer = null;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function icon(id) {
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(SVG, "use");
    use.setAttribute("href", `#${id}`);
    svg.append(use);
    return svg;
  }

  const plural = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;
  const known = (value) => typeof value === "number";

  function factsOf(run) {
    const by = Object.fromEntries(run.checks.map((c) => [c.id, c]));
    return { by, facts: (id) => (by[id] && by[id].facts) || {} };
  }

  // ---- Banner ----

  function overall(run) {
    if (run.running) return ["running", "Checking…", "Checking what this computer can reach…"];
    const bad = run.checks.filter((c) => c.status === "failed" || c.status === "missing");
    const warn = run.checks.filter((c) => c.status === "warning");
    const finished = new Date(run.finishedAt).toLocaleTimeString();
    if (bad.length) return ["failed", "Not fully connected", `${plural(bad.length, "check")} ${bad.length === 1 ? "needs" : "need"} you: ${bad.map((c) => c.title).join(", ")}`];
    if (warn.length) return ["warning", "Connected, with something to look at", `Needs attention: ${warn.map((c) => c.title).join(", ")} · checked at ${finished}`];
    return ["ok", "Connected", `Every check passed · checked at ${finished}`];
  }

  function renderBanner(run) {
    const [status, title, text] = overall(run);
    const icons = { running: "i-refresh", failed: "i-failed", warning: "i-warning", ok: "i-ok" };
    $("banner").className = `banner status-${status}`;
    $("banner").querySelector(".banner-icon").replaceChildren(icon(icons[status]));
    $("banner-title").textContent = title;
    $("run-summary").textContent = text;
    $("run-time").textContent = run.running ? "" : `Last checked ${new Date(run.finishedAt).toLocaleTimeString()}`;
  }

  // ---- Connection path ----

  function step(status, iconId, title, state) {
    const item = el("li", `step status-${status}`);
    const node = el("span", "step-node");
    node.append(icon(iconId));
    const mark = CHECK_STATES[status] && CHECK_STATES[status][0];
    if (mark) {
      const badge = el("span", "step-badge");
      badge.append(icon(mark));
      node.append(badge);
    }
    item.append(node, el("span", "step-title", title), el("span", "step-state", state));
    return item;
  }

  function renderPath(run) {
    const origin = step("ok", "i-computer", "This computer", window.ddClient ? "Docker Desktop" : "Browser");
    const steps = run.checks.map((c) => step(c.status, CHECK_ICONS[c.id] || "i-service", c.title, (CHECK_STATES[c.status] || [, c.status])[1]));
    $("path").replaceChildren(origin, ...steps);
  }

  // ---- Stat tiles ----

  function stat(iconId, value, label, note, suffix) {
    const tile = el("div", `stat${known(value) ? "" : " stat-unknown"}`);
    const badge = el("span", "stat-icon");
    badge.append(icon(iconId));
    const number = el("span", "stat-value", known(value) ? String(value) : "—");
    if (known(value) && suffix) number.append(" ", el("small", null, suffix));
    tile.append(badge, number, el("span", "stat-label", label), el("span", "stat-note", known(value) ? note : "not read"));
    return tile;
  }

  function renderStats(run) {
    const { facts } = factsOf(run);
    const cluster = facts("cluster"), apps = facts("applications"), traces = facts("traces"), tracing = facts("tracing");
    const services = run.applications.reduce((n, a) => n + a.services.length, 0);
    const producing = run.applications.reduce((n, a) => n + a.producing, 0);
    const coverageKnown = run.applications.length > 0 && known(traces.traces);

    $("stats").replaceChildren(
      stat("i-cluster", cluster.workers, "Worker nodes",
        known(cluster.nodes) ? `${plural(cluster.nodes, "node")} in total · ${cluster.notReady ? `${cluster.notReady} not ready` : "all ready"}` : ""),
      stat("i-apps", apps.applications, "Applications", known(apps.services) ? `${plural(apps.services, "service")} to model` : ""),
      stat("i-tracing", coverageKnown ? producing : undefined, "Services traced",
        known(tracing.recordedServices) ? `Jaeger knows ${plural(tracing.recordedServices, "service")}` : "", coverageKnown ? `of ${services}` : ""),
      stat("i-traces", traces.traces, "Traces", known(traces.lookbackMinutes) ? `in the last ${traces.lookbackMinutes} minutes` : ""),
    );
  }

  // ---- Checks ----

  function renderCheck(check) {
    const [mark, label] = CHECK_STATES[check.status] || ["", check.status];
    const item = el("li", `check status-${check.status}`);
    const box = el("span", "check-mark");
    box.append(icon(mark || CHECK_ICONS[check.id] || "i-service"));
    item.append(box);

    const head = el("div", "check-head");
    head.append(el("span", "check-title", check.title), el("span", "pill", label));
    item.append(head);

    if (check.detail) item.append(el("p", "check-detail", check.detail.charAt(0).toUpperCase() + check.detail.slice(1)));
    if (check.items.length) {
      const list = el("ul", "check-items");
      check.items.forEach((text) => list.append(el("li", null, text)));
      item.append(list);
    }
    // Without traces the workflow can still be declared by hand, or tracing switched on.
    if (check.id === "traces" && check.status !== "ok" && check.status !== "running" && check.status !== "pending") {
      const next = el("div", "check-next");
      const declare = el("a", "button button-primary", "Declare a workflow");
      declare.href = "#workflows";
      const guide = el("a", "button", "How to switch on tracing");
      guide.href = "#tracing";
      next.append(declare, guide);
      item.append(next);
    }
    return item;
  }

  // ---- Applications ----

  function ring(part, whole) {
    const wrap = el("div", "ring");
    wrap.setAttribute("role", "img");
    wrap.setAttribute("aria-label", `${part} of ${whole} services producing traces`);
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", "0 0 64 64");
    const r = 28, length = 2 * Math.PI * r;
    const track = document.createElementNS(SVG, "circle");
    const fill = document.createElementNS(SVG, "circle");
    [track, fill].forEach((c) => { c.setAttribute("cx", "32"); c.setAttribute("cy", "32"); c.setAttribute("r", String(r)); });
    track.setAttribute("class", "ring-track");
    fill.setAttribute("class", "ring-fill");
    const share = whole ? part / whole : 0;
    fill.setAttribute("stroke-dasharray", `${share * length} ${length}`);
    if (!share) fill.setAttribute("stroke-opacity", "0");
    svg.append(track, fill);
    wrap.append(svg, el("span", "ring-label", whole ? `${Math.round(share * 100)}%` : "—"));
    return wrap;
  }

  function renderApplication(app) {
    const section = el("section", "app");
    const heading = el("div", "app-heading");
    const text = el("div");
    text.append(el("h3", null, app.namespace), el("p", "muted", `${app.producing} of ${plural(app.services.length, "service")} producing traces`));
    heading.append(ring(app.producing, app.services.length), text);
    section.append(heading);

    const list = el("ul", "services");
    app.services.forEach((row) => {
      const [tone, label] = TRACE_STATES[row.state] || ["skipped", row.state];
      const item = el("li", `service status-${tone}`);
      const badge = el("span", "service-icon");
      badge.append(icon("i-service"));
      item.append(badge, el("span", "service-name", row.service), el("span", "pill", label));
      list.append(item);
    });
    section.append(list);
    return section;
  }

  const picker = $("connect-namespace");
  let storageKey = "";
  let active = "";
  let used = false;

  // Page controllers retain scans, drafts and polling timers for one cluster and namespace.
  window.applicationScope = {
    get namespace() { return picker.disabled ? "" : active; },
    enter() { used = true; },
  };

  function renderNamespace(run) {
    picker.disabled = true;
    if (run.running) {
      $("namespace-note").textContent = "Checking application namespaces…";
      window.dispatchEvent(new Event("scopechange"));
      return;
    }
    const uid = factsOf(run).facts("access").clusterUid;
    // Partial read access can reveal applications without identifying the cluster.
    const key = uid ? `resilience-v2.namespace.${uid}` : `resilience-v2.run.${run.id}`;
    const names = run.applications.map((app) => app.namespace);
    const saved = localStorage.getItem(key);
    const next = names.includes(saved) ? saved : !saved && names.length === 1 ? names[0] : "";
    if (used && (key !== storageKey || next !== active)) return location.reload();
    storageKey = key;
    active = next;
    picker.replaceChildren(new Option(names.length ? "Select a namespace" : "No applications", ""),
      ...names.map((name) => new Option(name, name)));
    picker.options[0].disabled = true;
    picker.value = active;
    picker.disabled = !names.length;
    $("namespace-note").textContent = !names.length ? "Check the cluster and application results below."
      : active ? "Used across all pages." : "Choose an application namespace to continue.";
    if (active) localStorage.setItem(key, active);
    window.dispatchEvent(new Event("scopechange"));
  }

  picker.addEventListener("change", () => {
    if (!picker.value || picker.value === active) return;
    if (window.workflowBuilder.isOpen() || window.liveBusy()) {
      picker.value = active;
      $("namespace-note").textContent = "Close the workflow builder and stop live discovery before switching.";
      return;
    }
    localStorage.setItem(storageKey, picker.value);
    if (used) return location.reload();
    active = picker.value;
    $("namespace-note").textContent = "Used across all pages.";
    window.dispatchEvent(new Event("scopechange"));
  });

  function render(run) {
    renderNamespace(run);
    $("backend-error").hidden = true;
    $("run-button").disabled = run.running;
    renderBanner(run);
    renderPath(run);
    renderStats(run);
    $("checks").replaceChildren(...run.checks.map(renderCheck));
    $("apps-section").hidden = run.running || run.applications.length === 0;
    $("apps").replaceChildren(...run.applications.map(renderApplication));
  }

  function showBackendError(error) {
    const box = $("backend-error");
    box.textContent = `The backend did not answer (${error}). It retries every few seconds.`;
    box.hidden = false;
    $("run-button").disabled = false;
  }

  function schedule(run) {
    clearTimeout(pollTimer);
    if (run.running) pollTimer = setTimeout(() => poll(run.id), POLL_MS);
  }

  async function poll(runId) {
    const result = await window.api.get(`/api/connect/${encodeURIComponent(runId)}`);
    if (!result.ok) {
      showBackendError(result.error);
      pollTimer = setTimeout(() => poll(runId), POLL_MS * 3);
      return;
    }
    render(result.data);
    schedule(result.data);
  }

  async function start() {
    $("run-button").disabled = true;
    const result = await window.api.post("/api/connect");
    if (!result.ok) return showBackendError(result.error);
    render(result.data);
    schedule(result.data);
  }

  async function load() {
    const result = await window.api.get("/api/connect/latest");
    if (!result.ok) {
      showBackendError(result.error);
      setTimeout(load, POLL_MS * 3);
      return;
    }
    if (!result.data.run) return start(); // first open: connect without being asked
    render(result.data.run);
    schedule(result.data.run);
  }

  // The cluster picker (clusters.js) hands over the run it started after saving a new credential.
  window.showRun = (run) => { render(run); schedule(run); };

  $("run-button").addEventListener("click", start);
  load();
})();
