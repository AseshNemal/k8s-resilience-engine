/*
 * Connect page: where the user selects the one cluster and the one namespace that every page works on, and sees
 * that application on its workers.
 *
 * The backend's connection run is drawn as it is: what was not read is "—" or "unknown", never 0. One message
 * is shown at a time, the most serious first, with one way out; everything else is under Details.
 */
(function () {
  "use strict";
  const POLL_MS = 1000;
  const SHOWN_WORKERS = 12, SHOWN_SERVICES = 30;
  const RENEW_HOURS = 48;
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
  const icon = (name) => `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const plural = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;
  const capital = (text) => text ? text.charAt(0).toUpperCase() + text.slice(1) : "";
  const inOrder = (a, b) => a.localeCompare(b, undefined, { numeric: true }); // worker2 before worker10
  const button = (act, text, cls = "", value = "") => `<button type="button" class="button ${cls}" data-act="${act}" data-value="${esc(value)}">${text}</button>`;
  const link = (href, text, cls = "") => `<a class="button ${cls}" href="${href}">${text}</a>`;
  const brief = (name) => name.split("/").pop(); // a cloud ARN is told apart by its end
  const named = (name, tag = "span") => `<${tag} class="cx-clip" title="${esc(name)}">${esc(brief(name))}</${tag}>`;

  let run = null;     // the latest run, finished or not
  let shown = null;   // the last finished run; it stays on screen while the next one checks
  let offline = null; // why the backend did not answer
  let ask = null;     // { name, plugin }: the cluster the user is asked to give access to, and the login program that would run
  let note = null;    // why the selection could not change
  let every = false;
  let counts = { key: null };
  let pollTimer = null;

  const picker = () => window.clusterPicker;
  const clusters = () => picker()?.state() ?? { contexts: [], error: null, busy: null };
  const selected = () => (shown ?? run)?.context ?? null; // the selected cluster
  const last = () => { const saved = picker()?.stored(); return saved && saved.context === selected() ? saved : null; };
  const check = (id) => shown?.checks.find((c) => c.id === id) ?? { status: "skipped", facts: {}, items: [] };
  const broken = (id) => ["failed", "missing"].includes(check(id).status);
  const clusterName = () => brief(selected() ?? "Your cluster");

  // ---- The chosen application, shared by every page ----

  let storageKey = "", active = "", used = false;

  // Page controllers retain scans, drafts and polling timers for one cluster and namespace.
  window.applicationScope = {
    get namespace() { return run && !run.running ? active : ""; },
    get cluster() { return clusterName(); },
    enter() { used = true; },
  };
  const announce = () => window.dispatchEvent(new Event("scopechange"));

  function scopeFrom(finished) {
    const uid = check("access").facts.clusterUid;
    // Partial read access can reveal applications without identifying the cluster.
    const key = uid ? `resilience-v2.namespace.${uid}` : `resilience-v2.run.${finished.id}`;
    const names = finished.applications.map((a) => a.namespace), saved = localStorage.getItem(key);
    const next = names.includes(saved) ? saved : saved === null && names.length === 1 ? names[0] : ""; // "" was unselected by the user
    if (used && (key !== storageKey || next !== active)) { location.reload(); return; }
    storageKey = key;
    active = next;
    if (active) localStorage.setItem(key, active);
  }

  // Whether the selection may change: work in progress belongs to the cluster and namespace it was started on.
  async function free() {
    if (window.workflowBuilder.isOpen() || window.liveBusy()) note = "Close the workflow builder and stop live discovery first.";
    else if (shown && !broken("access") && check("access").facts.clusterUid) { // a cluster that is gone must stay easy to leave
      const answer = await window.api.get(`/api/connect/in-use?cluster=${encodeURIComponent(check("access").facts.clusterUid)}`);
      note = !answer.ok ? `The engine did not answer (${answer.error}).` : answer.data.reason ? `${answer.data.reason}.` : null;
    }
    render();
    return !note;
  }

  async function choose(name) {
    if (run.running || !await free()) return;
    localStorage.setItem(storageKey, name);
    if (used) { location.reload(); return; }
    active = name;
    announce();
    render();
    loadCounts();
  }

  async function loadCounts() {
    const key = `${shown?.id}/${active}`;
    if (!active || counts.key === key) return;
    counts = { key };
    const [saved, results] = await Promise.all([window.api.get("/api/workflows"), window.api.get(`/api/validation/results?namespace=${encodeURIComponent(active)}`)]);
    if (counts.key !== key) return;
    if (saved.ok && saved.data.ok) counts.workflows = saved.data.workflows.filter((w) => w.namespace === active).length;
    if (results.ok && results.data.ok) counts.trials = results.data.results.trials.length;
    render();
  }

  // ---- What needs the user ----

  const message = (tone, title, text, actions = "") => `<div class="cx-msg ${tone}" ${tone === "bad" ? 'role="alert"' : ""}><span class="cx-msg-icon">${icon(tone === "ask" ? "key" : "warning")}</span>
    <div><strong>${title}</strong>${text ? `<p>${text}</p>` : ""}</div><div class="cx-msg-actions">${actions}</div></div>`;
  const recheck = () => button("check", "Check again", "button-primary");
  const renewable = () => clusters().contexts?.some((c) => c.name === last()?.context && picker().answers(c));
  const renew = () => renewable() ? button("ask", "Renew access", "button-primary", last().context) : recheck();

  // Without `usable` nothing of the cluster can be shown; `minor`: a badly placed application matters more.
  function trouble() {
    const c = check("cluster"), access = check("access"), apps = shown.applications;
    if (c.status === "failed") {
      if (c.facts.code === "CLUSTER_UNAUTHORIZED") return { tone: "bad", title: "Access has ended", text: "Renew it to continue. Your saved work is kept.", action: renew() };
      if (c.facts.code === "CLUSTER_UNREACHABLE") return { tone: "bad", title: `${esc(clusterName())} is not answering`, text: "Start the cluster, then check again.", action: recheck() };
      return { tone: "bad", title: "The cluster could not be read", text: `${esc(capital(c.detail))}.`, action: recheck() };
    }
    if (broken("access")) return { tone: "bad", title: "Access is not complete", text: `${esc(capital(access.detail))}.`, action: renew(), usable: apps.length > 0 };
    if (!apps.length) return { tone: "warn", title: "No application found", text: `${esc(capital(check("applications").detail))}.`, action: recheck() };
    const down = shown.workers.filter((w) => w.ready === false).map((w) => w.name);
    if (down.length) return { tone: "warn", title: `${down.length > 2 ? plural(down.length, "worker") : esc(down.join(" and "))} ${down.length > 1 ? "are" : "is"} not ready`, text: "", action: recheck(), usable: true };
    const hours = last()?.expiresAt ? (new Date(last().expiresAt) - Date.now()) / 3600e3 : Infinity;
    const lifetime = last()?.connectedAt ? (new Date(last().expiresAt) - new Date(last().connectedAt)) / 3600e3 : Infinity;
    if (hours < Math.min(RENEW_HOURS, lifetime / 3)) return { tone: "warn", title: hours <= 0 ? "Access is ending" : `Access ends in ${hours < 1 ? "less than an hour" : plural(Math.floor(hours), "hour")}`, text: "", action: renew(), usable: true, minor: true };
    if (broken("tracing")) return { tone: "warn", title: "Tracing is not answering", text: "Workflows cannot be discovered from traffic. You can still build them by hand.", action: link("#workflows", "Build a workflow"), usable: true, minor: true };
    return { usable: true };
  }

  function placement() {
    const services = shown.applications.find((a) => a.namespace === active).services;
    const rows = services.map((s) => { const nodes = new Set(s.pods.filter((p) => p.ready && p.node).map((p) => p.node)); return { name: s.service, pods: s.pods, nodes, only: nodes.size === 1 }; });
    return { rows, up: rows.filter((r) => r.nodes.size), only: rows.filter((r) => r.only).length, on: new Set(rows.flatMap((r) => [...r.nodes])) };
  }

  function placementMessage(p) {
    if (!p.up.length) return message("warn", `Nothing is running in ${esc(active)}`, "No service has a ready pod. Start the application, then check again.", recheck());
    if (p.on.size === 1 && shown.workers.length > 1) return message("warn", `All of ${esc(active)} runs on ${esc([...p.on][0])}`, "If this worker fails, every service goes down.", link("#impact", "See failure impact"));
    return "";
  }

  // ---- Connected: the application, worker by worker ----

  function traceTag() {
    const t = check("traces"), minutes = t.facts.lookbackMinutes;
    const text = broken("tracing") ? "Tracing not answering" : typeof t.facts.traces !== "number" ? "Traces unknown" : t.facts.traces ? plural(t.facts.traces, "trace") : "No recent traces";
    return `<span class="cx-tag ${broken("tracing") ? "warn" : ""}" ${minutes ? `title="In the last ${minutes} minutes"` : ""}>${icon("traces")}${text}</span>`;
  }

  const tools = () => `<div class="cx-tools"><span class="muted small">${run.running ? "Checking…" : `Checked ${new Date(shown.finishedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`}</span>
    <button type="button" class="icon-button ${run.running ? "cx-spin" : ""}" data-act="check" data-value="" aria-label="Check again" title="Check again" ${run.running ? "disabled" : ""}>${icon("refresh")}</button>${button("details", "Details")}</div>`;

  function worker(w, p) {
    const bad = w.ready === false;
    const here = p.rows.map((r) => ({ ...r, here: r.pods.filter((x) => x.node === w.name) })).filter((r) => r.here.length);
    const chip = (r) => { const ready = r.here.some((x) => x.ready), tone = !ready ? "off" : r.only ? "one" : "", words = !ready ? "not ready here" : r.only ? "runs only here" : "also runs on another worker";
      return `<li class="${tone}" title="${esc(r.name)}: ${words}">${esc(r.name)}${r.here.length > 1 ? ` <small>×${r.here.length}</small>` : ""}<span class="visually-hidden">, ${words}</span></li>`; };
    const list = every ? here : here.slice(0, SHOWN_SERVICES);
    return `<li class="cx-node ${bad ? "bad" : ""}"><div class="cx-node-head"><i class="cx-dot ${bad ? "bad" : w.ready ? "ok" : ""}"></i>${named(w.name, "h3")}<span class="muted small">${bad ? "Not ready" : w.ready === null ? "State unknown" : here.length}</span></div>
      ${here.length ? `<ul class="cx-services">${list.map(chip).join("")}${list.length < here.length ? `<li class="more">+${here.length - list.length}</li>` : ""}</ul>` : `<p class="muted small cx-none">Nothing from ${esc(active)}</p>`}</li>`;
  }

  function overview(t) {
    const p = placement(), waiting = p.rows.filter((r) => !r.nodes.size);
    const load = (w) => p.rows.filter((r) => r.pods.some((x) => x.node === w.name)).length;
    const order = [...shown.workers].sort((a, b) => inOrder(a.name, b.name));
    // On a big cluster the workers in trouble and the busiest come first.
    const workers = every || order.length <= SHOWN_WORKERS ? order : order.sort((a, b) => (b.ready === false) - (a.ready === false) || load(b) - load(a)).slice(0, SHOWN_WORKERS);
    const hidden = !every && (workers.length < order.length || workers.some((w) => load(w) > SHOWN_SERVICES));
    const card = (href, n, noun, tone = "") => `<a class="cx-card ${tone}" href="${href}"><b>${n ?? "—"}</b><span>${noun}</span>${icon("next")}</a>`;
    const discover = counts.workflows === 0;
    return `${(!t.title || t.minor) && placementMessage(p) || (t.title ? message(t.tone, t.title, t.text, t.action) : "")}
      <section class="cx-map" aria-labelledby="cx-map-t"><div class="cx-map-head"><h2 id="cx-map-t">${p.up.length < p.rows.length ? `${p.up.length} of ${plural(p.rows.length, "service")} running` : `${plural(p.rows.length, "service")} on ${plural(p.on.size, "worker")}`}</h2>
        ${traceTag()}<ul class="cx-legend"><li class="one">Only on this worker</li><li>Also on another</li></ul></div>
        <ul class="cx-nodes">${workers.map((w) => worker(w, p)).join("")}</ul>
        ${waiting.length && p.up.length ? `<p class="cx-waiting"><b>Not running</b> ${waiting.map((r) => esc(r.name)).join(", ")}</p>` : ""}
        ${hidden || every ? button("every", every ? "Show less" : `Show all ${plural(order.length, "worker")}`) : ""}</section>
      <nav class="cx-next" aria-label="Continue">${card("#recommend", p.up.length ? p.only : null, p.only === 1 ? "service on one worker only" : "services on one worker only", p.only ? "risk" : "")}
        ${card("#workflows", counts.workflows, counts.workflows === 1 ? "workflow" : "workflows")}${card("#validate", counts.trials, counts.trials === 1 ? "trial" : "trials")}
        <a class="cx-card main" href="${discover ? "#discover" : "#impact"}"><span>${discover ? "Discover workflows" : "See failure impact"}</span>${icon("next")}</a></nav>`;
  }

  // ---- Selecting: one list of clusters, one of namespaces ----

  // `state`: on (selected), off (can be selected) or no (cannot).
  const row = (pic, name, words, state, controls, more = "") => `<li class="cx-row ${state}"><span class="cx-row-icon">${icon(pic)}</span><div class="cx-row-name">${named(name, "strong")}<small class="muted">${words}</small></div>
    ${state === "on" ? `<span class="cx-selected">${icon("ok")}Selected</span>` : ""}${controls}${more}</li>`;
  const pick = (act, value, off) => `<button type="button" class="button" data-act="${act}" data-value="${esc(value)}" aria-label="${act.startsWith("un") ? "Unselect" : "Select"} ${esc(brief(value))}" ${off ? "disabled" : ""}>${act.startsWith("un") ? "Unselect" : "Select"}</button>`;
  const panel = (id, pic, title, body) => `<section class="cx-panel" aria-labelledby="${id}"><h2 id="${id}">${icon(pic)}${title}</h2>${body}</section>`;
  const empty = (text, action = "") => `<div class="cx-empty"><p class="muted">${text}</p>${action}</div>`;

  const consent = () => message("ask", `Give full access to ${esc(brief(ask.name))}?`,
    `${ask.plugin ? `Signs you in by running this program from your kubeconfig on this computer: <code class="cx-command">${esc(ask.plugin.command)}</code>Then creates` : "Creates"} the account <code>resilience-v2-reader</code> in the namespace <code>resilience-v2</code>. It can read and change everything in this cluster, Secrets included.`,
    button("connect", ask.plugin ? "Run it and connect" : "Create account and connect", "button-primary") + button("cancel", "Cancel"));

  function clusterPanel() {
    const { contexts, busy } = clusters(), here = selected();
    if (picker() && !contexts) return panel("cx-c", "cluster", "Cluster", empty("Finding your clusters…"));
    const known = contexts ?? [];
    const all = here && !known.some((c) => c.name === here) ? [{ name: here, usable: true }, ...known] : known; // its kubeconfig entry may be gone
    if (!all.length) return panel("cx-c", "cluster", "Cluster", picker() ? empty("No cluster found. Turn on Kubernetes in Docker Desktop, or add a cluster to your kubeconfig.", button("clusters", "Look again"))
      : empty("Open the extension in Docker Desktop to select one."));
    return panel("cx-c", "cluster", "Cluster", `<ul class="cx-rows" data-list="cluster">${all.map((c) => {
      const on = c.name === here, ok = Boolean(picker()?.answers(c)), locked = Boolean(busy) || Boolean(run?.running);
      const down = on && shown && broken("cluster");
      const words = busy === c.name ? c.plugin ? "Signing in and connecting…" : "Creating the account and connecting…" : on ? !shown ? "Checking…" : down ? "Not read" : `${shown.workers.filter((w) => w.ready).length} of ${plural(shown.workers.length, "worker")} ready`
        : ok ? "Ready to select" : c.usable ? "Not answering" : esc(capital(c.reason) || "Cannot be used");
      const asked = ask?.name === c.name;
      return row("cluster", c.name, words, on ? "on" : ok ? "off" : "no", asked || !picker() || busy === c.name ? "" : on ? pick("uncluster", c.name, locked) : ok ? pick("ask", c.name, locked) : "", asked ? consent() : "");
    }).join("")}</ul>`);
  }

  function namespacePanel() {
    const say = (text) => panel("cx-n", "apps", "Namespace", empty(text));
    if (!selected()) return say("Select a cluster first.");
    if (!shown) return say("Checking…");
    if (!shown.applications.length) return say(broken("cluster") || broken("access") ? "Not read, because the cluster was not read." : "No application runs in this cluster.");
    return panel("cx-n", "apps", "Namespace", `<ul class="cx-rows" data-list="namespace">${shown.applications.map((a) => { const on = a.namespace === active;
      const up = a.services.filter((s) => s.pods.some((p) => p.ready)).length;
      return row("apps", a.namespace, `${plural(a.services.length, "service")}${up === a.services.length ? "" : up ? `, ${up} running` : ", none running"}`, on ? "on" : "off", pick(on ? "unapp" : "app", a.namespace, run.running)); }).join("")}</ul>`);
  }

  const PAGES = { "#discover": "Discover", "#workflows": "Workflows", "#tracing": "Workflows", "#impact": "Failure impact", "#recommend": "Recommendations", "#validate": "Validate" };
  function heading() {
    const here = selected(), wanted = !active && !run?.running && PAGES[location.hash];
    const unread = here && shown && !shown.applications.length;
    const missing = here ? "a namespace" : "a cluster and a namespace";
    return `<header class="cx-head"><div><h1>Connect</h1><p>${here && active ? `Every page works on <b>${esc(brief(here))} / ${esc(active)}</b>` : unread ? `<b>${esc(brief(here))}</b> is selected, but there is no namespace to select.` : `Select ${missing}${wanted ? ` to open ${wanted}` : ". Every page works on what you select"}.`}</p></div>${shown ? tools() : ""}</header>`;
  }

  function view() {
    const { error } = clusters();
    const top = (offline ? message("bad", "The engine did not answer", `${esc(capital(offline))}. Trying again every few seconds.`, button("reload", "Try now", "button-primary")) : "")
      + (error ? message("bad", "The cluster could not be changed", esc(error), button("clusters", "Look again")) : "") + (note ? message("warn", esc(note), "") : "");
    const t = shown && selected() ? trouble() : {};
    const below = !t.usable ? t.title ? message(t.tone, t.title, t.text, t.action) : "" : active ? overview(t) : t.title ? message(t.tone, t.title, t.text, t.action) : "";
    return `${heading()}${top}<div class="cx-select">${clusterPanel()}${namespacePanel()}</div>${below}`;
  }

  // ---- Details: every check and fact, on demand ----

  const MARK = { ok: "ok", warning: "warn", missing: "bad", failed: "bad", skipped: "", pending: "", running: "" };
  const TRACES = { producing: "Traced", stale: "No recent traces", not_seen: "Not seen", unknown: "Unknown" };
  function details() {
    const facts = check("cluster").facts, context = clusters().contexts?.find((c) => c.name === last()?.context), dash = "—";
    const known = [["Nodes", typeof facts.nodes === "number" ? `${facts.nodes}, ${facts.notReady ? `${facts.notReady} not ready` : "all ready"}` : dash], ["Server", esc(context?.server) || dash], ["Signs in with", esc(context?.auth) || dash],
      ["Access ends", last()?.expiresAt ? new Date(last().expiresAt).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : dash], ["Cluster ID", esc(check("access").facts.clusterUid) || dash], ["Full name", esc(last()?.context) || dash]];
    const app = shown?.applications.find((a) => a.namespace === active);
    return `<div class="cx-drawer-head"><h2 id="cx-details-t">Details</h2><button type="button" class="icon-button" data-act="close" data-value="" aria-label="Close details">${icon("close")}</button></div>
      <div class="cx-drawer-body" tabindex="0" role="region" aria-label="Connection details"><section><h3>Checks</h3><ul class="cx-checks">${shown.checks.map((c) => `<li><span class="cx-check ${MARK[c.status] ?? ""}">${icon({ ok: "ok", warning: "warning", missing: "failed", failed: "failed" }[c.status] ?? "skipped")}</span>
          <div><strong>${esc(c.title)}</strong>${c.detail ? `<p class="muted small">${esc(capital(c.detail))}</p>` : ""}${c.items.length ? `<ul class="muted small">${c.items.map((i) => `<li>${esc(i)}</li>`).join("")}</ul>` : ""}</div></li>`).join("")}</ul></section>
      <section><h3>Cluster</h3><dl class="cx-facts">${known.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("")}</dl></section>
      ${app ? `<section><h3>${esc(active)}</h3><p class="muted small">${check("traces").status === "skipped" || broken("traces") ? "—" : app.producing} of ${plural(app.services.length, "service")} producing traces</p><ul class="cx-traced">${app.services.map((s) => `<li><span>${esc(s.service)}</span><small class="muted">${TRACES[s.state] ?? esc(s.state)}</small></li>`).join("")}</ul></section>` : ""}</div>
      <div class="cx-drawer-foot">${renewable() ? button("ask", `${icon("key")}Renew access`, "", last().context) : ""}${button("check", `${icon("refresh")}Check again`)}${link("#workflows", "Build a workflow")}</div>`;
  }

  // ---- Drawing ----

  // Replaces markup only when it changed, and keeps the keyboard position when it does.
  function put(node, html) {
    if (node._html === html) return;
    const at = document.activeElement, held = node.contains(at) && at.dataset.act ? { ...at.dataset } : null;
    const lists = () => [...node.querySelectorAll(".cx-rows")], tops = Object.fromEntries(lists().map((l) => [l.dataset.list, l.scrollTop]));
    node.innerHTML = node._html = html;
    lists().forEach((l) => { // a long list keeps its place, and first opens on the selected row
      const on = l.querySelector(".on");
      l.scrollTop = tops[l.dataset.list] ?? (on ? on.getBoundingClientRect().bottom - l.getBoundingClientRect().bottom : 0);
    });
    if (held) ([...node.querySelectorAll("[data-act]")].find((b) => b.dataset.act === held.act && b.dataset.value === held.value && !b.disabled) ?? node.querySelector("[data-act=cancel]") ?? node.querySelector("button:not(:disabled)"))?.focus();
  }
  function render() {
    put($("cx-stage"), view());
    if ($("cx-details").open && shown) put($("cx-details"), details());
  }

  // ---- Talking to the backend ----

  function take(next) {
    const finished = !next.running && shown?.id !== next.id;
    run = next;
    offline = null;
    if (finished) {
      shown = next;
      scopeFrom(next);
      $("cx-say").textContent = !next.context ? "No cluster is selected" : trouble().title?.replace(/<[^>]*>/g, "") ?? "Connected";
    }
    announce();
    render();
    if (!next.running) loadCounts();
    clearTimeout(pollTimer);
    if (next.running) pollTimer = setTimeout(() => request(() => window.api.get(`/api/connect/${encodeURIComponent(next.id)}`)), POLL_MS);
  }
  async function request(send) {
    clearTimeout(pollTimer);
    const result = await send();
    if (!result.ok) {
      offline = result.error;
      render();
      pollTimer = setTimeout(load, POLL_MS * 3); // a restarted backend no longer knows the run that was polled
      return;
    }
    take(result.data);
  }
  const start = () => request(() => window.api.post("/api/connect"));
  const load = () => request(async () => {
    const result = await window.api.get("/api/connect/latest");
    if (!result.ok) return result;
    return result.data.run ? { ok: true, data: result.data.run } : window.api.post("/api/connect"); // first open: check without being asked
  });

  // `other`: another cluster may have been connected, so nothing of the last one stays on screen.
  window.showRun = (next, other = false) => { if (other) shown = null; take(next); };
  window.addEventListener("clusterschange", render);
  window.addEventListener("hashchange", render); // a page opened without a selection is named here

  const ACTIONS = {
    ask: async (v) => {
      if (v !== selected() && !await free()) return;
      ask = { name: v, plugin: clusters().contexts.find((c) => c.name === v)?.plugin };
      $("cx-details").close();
      render();
    },
    uncluster: async () => { if (await free()) await picker().forget(); },
    unapp: () => choose(""),
    cancel: () => { ask = null; },
    connect: () => { const { name, plugin } = ask; ask = null; picker().connect(name, plugin?.id); },
    clusters: () => picker().load(),
    app: choose,
    every: () => { every = !every; },
    check: () => { picker()?.load(); start(); },
    reload: load,
    details: () => { const box = $("cx-details"); put(box, details()); box.showModal(); },
    close: () => $("cx-details").close(),
  };
  document.addEventListener("click", (event) => {
    const control = event.target.closest("#view-connect [data-act]");
    if (event.target === $("cx-details") || event.target.closest("#cx-details a")) $("cx-details").close(); // the backdrop, or leaving the page
    if (control) { note = null; ACTIONS[control.dataset.act](control.dataset.value); render(); }
  });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !$("cx-details").open && ask) { ask = null; render(); } });
  render();
  load();
})();
