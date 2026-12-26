/* Connect page prototype, Stage layout: every situation the page can be in. Sample data only. */
(function () {
  const on = (text) => text.split(" ");
  const CLUSTERS = [
    { name: "docker-desktop", server: "127.0.0.1:6443", auth: "certificate", ok: true, current: true, id: "cf845b90", nodes: 5,
      workers: [
        { name: "desktop-worker", shopflow: on("analytics api audit cart catalog pricing promotions search web wishlist"), bookinfo: on("details productpage ratings reviews") },
        { name: "desktop-worker2", shopflow: on("admin api catalog email fraud pricing recommendations reports tax users warehouse web"), bookinfo: [] },
        { name: "desktop-worker3", shopflow: on("auth invoice ledger notification orders payment search sms"), bookinfo: [] },
        { name: "desktop-worker4", shopflow: on("inventory promotions reviews shipping tax"), bookinfo: [] },
      ],
      apps: [{ name: "shopflow", workflows: 7, trials: 3 }, { name: "bookinfo", workflows: 0, trials: 0 }] },
    { name: "arn:aws:eks:ap-south-1:000000000000:cluster/research-staging-long-name", server: "sample.eks.amazonaws.com", auth: "exec plugin", ok: true, id: "0a1b2c3d", nodes: 2,
      workers: [{ name: "ip-10-0-1-12.ap-south-1.compute.internal", payments: on("api gateway ledger") }, { name: "ip-10-0-2-40.ap-south-1.compute.internal", payments: on("api worker") }],
      apps: [{ name: "payments", workflows: 0, trials: 0 }] },
    { name: "kind-bookinfo-demo", server: "127.0.0.1:52144", auth: "certificate", ok: false, workers: [], apps: [] },
  ];
  // at: the part of the picture that is coloured. Only one message is shown, with one way out.
  const FAULTS = {
    ending: { at: "access", tone: "warn", title: "Access ends in 2 days", text: "", action: ["fix", "Renew access"], usable: true },
    worker: { at: "cluster", tone: "warn", title: "desktop-worker3 is not ready", text: "Its pods are shown in red.", action: ["fix", "Check again"], usable: true, worker: "desktop-worker3" },
    tracing: { at: "tracing", tone: "warn", title: "Tracing is not answering", text: "Workflows cannot be discovered from traffic. You can still build them by hand.", action: ["go", "Build a workflow"], usable: true },
    access: { at: "access", tone: "bad", title: "Access has ended", text: "Renew it to continue. Your saved work is kept.", action: ["fix", "Renew access"] },
    cluster: { at: "cluster", tone: "bad", title: "docker-desktop is not answering", text: "Start the cluster, then check again.", action: ["fix", "Check again"] },
    engine: { at: "computer", tone: "bad", title: "The engine did not answer", text: "Retrying every few seconds.", action: ["fix", "Try again"] },
  };
  const STATES = { new: "First time", ready: "Connected", ending: "Access ending", worker: "Worker down", tracing: "Tracing failed", access: "Access ended", cluster: "Cluster down", engine: "Engine down" };

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const PATHS = {
    computer: '<rect x="3" y="4.5" width="18" height="12" rx="1.5"/><path d="M8 20h8M12 16.5V20"/>',
    cluster: '<path d="M12 2.5 20.5 7v10L12 21.5 3.5 17V7z"/><circle cx="12" cy="12" r="2.5"/>',
    key: '<circle cx="8" cy="14" r="4"/><path d="m11 11 8.5-8.5M16 6l2.5 2.5"/>', tracing: '<path d="M3 12h4l2.5-6 4 12 2.5-6h5"/>',
    ok: '<path d="m5 12.5 4.5 4.5L19 7.5"/>', bad: '<path d="M12 6v8M12 18v.01"/>', next: '<path d="M5 12h14M13 6l6 6-6 6"/>', down: '<path d="m6 9 6 6 6-6"/>',
    close: '<path d="m6 6 12 12M18 6 6 18"/>', refresh: '<path d="M20 11a8 8 0 0 0-14.5-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.5 4.5L20 16M20 20v-4h-4"/>',
    lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  };
  const icon = (n) => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${PATHS[n]}</svg>`;
  const plural = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;
  const short = (name) => name.split("/").pop(); // a cloud ARN is told apart by its end; the full name is the tooltip
  const named = (name, tag = "span") => `<${tag} class="clip" title="${esc(name)}">${esc(short(name))}</${tag}>`;
  const btn = (act, value, text, cls = "") => `<button type="button" class="button ${cls}" data-act="${act}" data-value="${esc(value)}">${text}</button>`;
  const find = (name) => CLUSTERS.find((c) => c.name === name);
  const podsOf = (c, app) => c.workers.flatMap((w) => w[app] || []);
  const servicesOf = (c, app) => [...new Set(podsOf(c, app))].sort();

  const S = { cluster: null, ask: null, busy: null, app: null, fault: null, menu: false, time: "12:04" };
  const fault = () => FAULTS[S.fault] || null;
  const readable = () => S.cluster && (!fault() || fault().usable);
  // Everything on one worker: losing it takes the whole application down.
  const alone = (c, app) => { const used = c.workers.filter((w) => (w[app] || []).length); return used.length === 1 && c.workers.length > 1 ? used[0].name : null; };

  // ---- Parts ----
  const message = (tone, title, text, action) => `<div class="msg ${tone}" ${tone === "bad" ? 'role="alert"' : ""}><span class="msg-icon">${icon(tone === "ask" ? "lock" : "bad")}</span><div><strong>${title}</strong>${text ? `<p class="muted">${text}</p>` : ""}</div><div class="msg-actions">${action}</div></div>`;

  function notice(c) {
    if (S.ask) return message("ask", `Give full access to ${esc(short(S.ask))}?`, "Creates the account <code>resilience-v2-reader</code>. It can read and change everything, Secrets included.", btn("connect", S.ask, "Create account and connect", "button-primary") + btn("cancel", "", "Cancel"));
    const f = fault();
    if (f) return message(f.tone, f.title, f.text, btn(f.action[0], "fault", f.action[1], "button-primary"));
    const w = readable() && S.app && alone(c, S.app);
    return w ? message("warn", `All of ${esc(S.app)} runs on ${esc(w)}`, "If this worker fails, every service goes down.", btn("go", "impact", "See the impact", "")) : "";
  }

  const tools = () => `<div class="tools"><span class="muted small">Checked ${S.time}</span><button type="button" class="icon-button" data-act="check" data-value="" aria-label="Check again" title="Check again">${icon("refresh")}</button>${btn("details", "", "Details")}</div>`;

  const copies = (c, app, service) => podsOf(c, app).filter((s) => s === service).length;
  const clusterMenu = (c) => S.menu ? `<div class="menu">${CLUSTERS.map((k) => `<button type="button" data-act="ask" data-value="${esc(k.name)}" ${k.ok ? "" : "disabled"} aria-current="${k === c}"><i class="dot ${k.ok ? "ok" : ""}"></i>${named(k.name)}<small class="muted">${k.ok ? "" : "Not answering"}</small></button>`).join("")}</div>` : "";
  const clusterPick = (c) => `<button type="button" class="cluster-pick" data-act="menu" data-value="" aria-expanded="${S.menu}">${named(c.name)}${icon("down")}</button>`;
  const tracing = (live) => { const f = fault(); return `<span class="tag ${f?.at === "tracing" ? f.tone : ""}">${icon("tracing")}${!live ? "Tracing —" : f?.at === "tracing" ? "Tracing failed" : "Tracing off"}</span>`; };

  // Connected: the application as it runs now, worker by worker.
  function overview(c) {
    const a = c.apps.find((x) => x.name === S.app), all = servicesOf(c, S.app), alone = all.filter((s) => copies(c, S.app, s) === 1).length, f = fault();
    const status = f ? f.tone : "ok", waiting = f?.worker ? 1 : 0;
    const card = (value, n, noun, tone = "") => `<button type="button" class="next-card ${tone}" data-act="go" data-value="${value}"><b>${n}</b><span>${noun}</span>${icon("next")}</button>`;
    const box = (w, i) => {
      const list = w[S.app] || [], bad = f?.worker === w.name;
      return `<li class="node ${bad ? "bad" : ""}" style="--i:${i}"><div class="node-head"><i class="dot ${bad ? "" : "ok"}"></i>${named(w.name, "h3")}<span class="small muted">${bad ? "Not ready" : list.length}</span></div>
        ${list.length ? `<ul class="pods">${list.map((s) => { const one = copies(c, S.app, s) === 1; return `<li class="${one ? "one" : ""}" title="${esc(s)}: ${one ? "only copy" : "another copy runs elsewhere"}">${esc(s)}${one ? '<span class="visually-hidden">, only copy</span>' : ""}</li>`; }).join("")}</ul>` : '<p class="muted small node-empty">Nothing from this application</p>'}</li>`;
    };
    return `<header class="head-bar"><span class="summary-mark ${status}">${icon(f ? "bad" : "ok")}</span>
        <div class="bar-text"><div class="picker">${clusterPick(c)}${clusterMenu(c)}</div><p class="muted">${plural(c.workers.length - waiting, "worker")} ready${waiting ? `, ${waiting} not` : ""}</p></div>
        <div class="app-seg" role="group" aria-label="Application">${c.apps.map((x) => `<button type="button" data-act="app" data-value="${esc(x.name)}" aria-pressed="${x.name === S.app}">${esc(x.name)}</button>`).join("")}</div>
        ${tracing(true)}${tools()}</header>
      ${notice(c)}
      <section class="map" aria-labelledby="map-title"><div class="map-head"><h2 id="map-title">${plural(all.length, "service")} on ${plural(c.workers.filter((w) => (w[S.app] || []).length).length, "worker")}</h2>
        <ul class="legend"><li class="one">Only copy</li><li>Has another copy</li></ul></div>
        <ul class="nodes">${c.workers.map(box).join("")}</ul></section>
      <div class="next">${card("recommend", alone, alone === 1 ? "service with one copy" : "services with one copy", alone ? "risk" : "")}${a.workflows ? card("workflows", a.workflows, a.workflows === 1 ? "workflow" : "workflows") : ""}${a.trials ? card("validate", a.trials, a.trials === 1 ? "trial" : "trials") : ""}
        <button type="button" class="next-card main" data-act="go" data-value="${a.workflows ? "impact" : "discover"}"><span>${a.workflows ? "See failure impact" : "Discover workflows"}</span>${icon("next")}</button></div>`;
  }

  function worker(w, i) {
    const bad = fault()?.worker === w.name, pods = S.app ? w[S.app] || [] : null;
    const total = Object.values(w).filter(Array.isArray).flat().length;
    return `<li class="worker ${bad ? "bad" : ""}" style="--i:${i}"><span class="worker-head"><i class="dot ${bad ? "" : "ok"}"></i>${named(w.name)}</span>
      <span class="hexes" aria-hidden="true">${(pods || []).map((p) => `<i title="${esc(p)}"></i>`).join("")}</span>
      <span class="muted small">${bad ? "Not ready · " : ""}${plural(pods ? pods.length : total, "pod")}</span></li>`;
  }

  function picture(c) {
    const f = fault(), live = readable();
    const tone = (part) => (S.busy ? "busy" : S.ask ? "" : f && f.at === part ? f.tone : !S.cluster ? "" : live || (part === "computer" && f.at !== "computer") || (part === "access" && f.at === "cluster") ? "ok" : "");
    const mark = (part, name, text) => `<div class="end ${tone(part)}"><span class="end-icon">${icon(name)}${tone(part) === "ok" ? `<em>${icon("ok")}</em>` : ["warn", "bad"].includes(tone(part)) ? `<em>${icon("bad")}</em>` : ""}</span><span>${text}</span></div>`;
    return `<div class="chain">
      ${mark("computer", "computer", "This computer")}<span class="wire ${tone("access")}" aria-hidden="true"></span>
      ${mark("access", "key", S.fault === "ending" ? "2 days left" : S.fault === "access" ? "Ended" : "Access")}<span class="wire ${tone("cluster")}" aria-hidden="true"></span>
      <div class="platform ${tone("cluster")}">
        <div class="platform-head">${clusterPick(c)}${tracing(live)}${clusterMenu(c)}</div>
        ${live ? `<ul class="workers">${c.workers.map(worker).join("")}</ul>` : `<p class="unknown">${S.busy ? "Connecting…" : S.ask ? "Not connected" : "Workers not read"}</p>`}
      </div></div>`;
  }

  const apps = (c) => `<h2 class="apps-title">Which application?</h2><div class="islands">${c.apps.map((a) => { const list = servicesOf(c, a.name); return `<button type="button" class="island" data-act="app" data-value="${esc(a.name)}" aria-pressed="${S.app === a.name}">
      <span class="island-head">${named(a.name, "strong")}<span class="tick">${icon("ok")}</span></span><span class="hexes" aria-hidden="true">${list.map((s) => `<i title="${esc(s)}"></i>`).join("")}</span><span class="muted">${plural(list.length, "service")}</span></button>`; }).join("")}</div>`;

  function view() {
    const c = find(S.ask || S.busy || S.cluster);
    if (!c) return `<div class="scene"><div class="scene-title"><h2>Choose a cluster</h2></div><div class="orbs">${CLUSTERS.map((k) => `<button type="button" class="orb" data-act="ask" data-value="${esc(k.name)}" ${k.ok ? "" : "disabled"}><span class="orb-hex">${icon("cluster")}</span>${named(k.name).replace('"clip"', '"orb-name"')}<span class="orb-note">${k.ok ? (k.current ? "Current" : "Ready") : "Not answering"}</span></button>`).join("")}</div></div>`;
    if (readable() && S.app && !S.ask && !S.busy) return overview(c);
    const settled = S.cluster && !S.ask && !S.busy;
    return `<div class="scene">${settled ? `<div class="scene-tools">${tools()}</div>` : ""}${picture(c)}${notice(c)}</div>
      ${settled && readable() ? apps(c) : ""}`;
  }

  // ---- Details: everything the page knows, on demand ----
  function details() {
    const c = find(S.cluster), f = fault(), live = readable(), dash = "—";
    const engine = S.fault !== "engine", access = engine && S.fault !== "access" && S.fault !== "cluster";
    const row = (tone, title, text) => `<li><span class="mark ${tone}">${icon(tone === "ok" ? "ok" : tone === "skip" ? "down" : "bad")}</span><div><strong>${title}</strong><p class="muted small">${text}</p></div></li>`;
    const skipped = (title) => row("skip", title, "Not checked");
    const checks = [
      !engine ? skipped("Cluster") : S.fault === "cluster" ? row("bad", "Cluster", "The API server did not answer. Is the cluster running?") : S.fault === "access" ? skipped("Cluster") : row(S.fault === "worker" ? "warn" : "ok", "Cluster", `${plural(c.nodes, "node")}, ${plural(c.workers.length, "worker")}${S.fault === "worker" ? ", 1 not ready" : ""}`),
      S.fault === "access" ? row("bad", "Access", "The account's token has ended") : access ? row(S.fault === "ending" ? "warn" : "ok", "Access", "Full access confirmed") : skipped("Access"),
      live ? row("ok", "Applications", c.apps.map((a) => `${esc(a.name)}, ${plural(servicesOf(c, a.name).length, "service")}`).join(" · ")) : skipped("Applications"),
      live ? (S.fault === "tracing" ? row("bad", "Tracing service", "Jaeger did not answer") : row("off", "Tracing service", "Off. Discover switches it on when needed")) : skipped("Tracing service"),
      live && S.fault !== "tracing" ? row("off", "Traces", "None in the last 60 minutes") : skipped("Traces"),
    ];
    const facts = [["Nodes", live ? `${c.nodes}, ${S.fault === "worker" ? "1 not ready" : "all ready"}` : dash], ["Server", esc(c.server)], ["Signs in with", esc(c.auth)], ["Access ends", S.fault === "access" ? "Ended" : S.fault === "ending" ? "28 Dec 2026, 12:04" : "2 Jan 2027, 12:04"], ["Cluster ID", live ? c.id : dash], ["Full name", esc(c.name)]];
    const list = live && S.app ? servicesOf(c, S.app) : [];
    return `<div class="drawer-head"><h2 id="details-title">Details</h2><button type="button" class="icon-button" data-act="close" data-value="" aria-label="Close details">${icon("close")}</button></div>
      <div class="drawer-body" tabindex="0" role="region" aria-label="Connection details"><section><div class="drawer-row"><h3>Checks</h3><span class="muted small">${S.time}</span></div><ul class="marks">${checks.join("")}</ul></section>
      <section><h3>${named(c.name)}</h3><dl class="plain">${facts.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("")}</dl></section>
      ${list.length ? `<section><div class="drawer-row"><h3>${esc(S.app)}</h3><span class="muted small">${plural(list.length, "service")}</span></div><ul class="svc">${list.map((s) => `<li><span>${esc(s)}</span><small class="muted">${S.fault === "tracing" ? "Unknown" : "Not traced"}</small></li>`).join("")}</ul></section>` : ""}</div>
      <div class="drawer-foot">${btn("check", "", `${icon("refresh")} Check again`)}${btn("go", "workflows", "Build a workflow")}</div>`;
  }

  // ---- State ----
  const say = (text) => { $("say").textContent = text; };
  function render() {
    const at = document.activeElement, held = $("stage").contains(at) ? { ...at.dataset } : null;
    $("stage").innerHTML = view();
    if ($("details").open) $("details").innerHTML = details();
    if (held) { // redrawing must not lose the keyboard position
      const same = [...$("stage").querySelectorAll("[data-act]")].find((b) => b.dataset.act === held.act && b.dataset.value === held.value && !b.disabled);
      (same || $("stage").querySelector(".msg .button, .island, .next-card, button:not(:disabled)"))?.focus();
    }
    const now = S.fault || (S.cluster ? "ready" : "new");
    $("states").innerHTML = Object.entries(STATES).map(([k, l]) => `<button type="button" data-state="${k}" aria-pressed="${k === now}">${l}</button>`).join("");
  }
  function show(state) {
    const known = state !== "new";
    Object.assign(S, { cluster: known ? "docker-desktop" : null, app: known ? "shopflow" : null, fault: FAULTS[state] ? state : null, ask: null, busy: null, menu: false });
    render();
  }
  const ACTIONS = {
    menu: () => { S.menu = !S.menu; },
    ask: (v) => { S.menu = false; if (v !== S.cluster) S.ask = v; },
    cancel: () => { S.ask = null; },
    connect: (v) => {
      Object.assign(S, { ask: null, busy: v, cluster: null, app: null, fault: null });
      say(`Connecting to ${short(v)}`);
      setTimeout(() => { if (S.busy !== v) return; const c = find(v); Object.assign(S, { busy: null, cluster: v, app: c.apps.length === 1 ? c.apps[0].name : null }); say(`Connected to ${short(v)}`); render(); }, 1400);
    },
    app: (v) => { S.app = v; say(`${v} chosen`); },
    fix: () => { S.fault = null; say("Everything answers"); },
    check: () => { S.time = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); say("Checked again"); },
    details: () => { $("details").innerHTML = details(); $("details").showModal(); },
    close: () => $("details").close(),
    go: (v) => say(`Opens ${v} in the real page`),
  };
  document.addEventListener("click", (e) => {
    const st = e.target.closest("[data-state]");
    if (st) { show(st.dataset.state); document.querySelector(`[data-state="${st.dataset.state}"]`).focus(); return; }
    if (e.target === $("details")) return $("details").close(); // the backdrop
    const b = e.target.closest("[data-act]");
    if (b) { const inDrawer = $("details").contains(b), act = b.dataset.act; ACTIONS[act](b.dataset.value); render(); if (inDrawer && $("details").open) $("details").querySelector(`[data-act="${act}"]`)?.focus(); }
    else if (S.menu) { S.menu = false; render(); }
  });
  $("details").addEventListener("close", () => $("stage").querySelector('[data-act="details"]')?.focus());
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("details").open && (S.menu || S.ask)) { S.menu = false; S.ask = null; render(); } });

  const params = new URLSearchParams(location.search);
  const setTheme = (t) => { document.documentElement.dataset.theme = t; $("theme").textContent = t === "dark" ? "Light" : "Dark"; };
  $("theme").addEventListener("click", () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
  setTheme(params.get("theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
  show(STATES[params.get("state")] ? params.get("state") : "ready");
})();
