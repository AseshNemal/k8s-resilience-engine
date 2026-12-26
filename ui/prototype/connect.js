/* Connect page prototype: one state, drawn by three layouts. Sample data in the shape the real API returns. */
(function () {
  const SHOP = "admin analytics api audit auth cart catalog email fraud inventory invoice ledger notification orders payment pricing promotions recommendations reports reviews search shipping sms tax users warehouse web wishlist".split(" ");
  const CLUSTERS = [
    { name: "docker-desktop", server: "127.0.0.1:6443", auth: "certificate", ok: true, current: true, workers: 4, nodes: 5,
      apps: [{ name: "shopflow", services: SHOP }, { name: "bookinfo", services: ["details", "productpage", "ratings", "reviews"] }] },
    { name: "arn:aws:eks:ap-south-1:000000000000:cluster/research-staging-long-name", server: "sample.eks.amazonaws.com", auth: "exec plugin", ok: true, workers: 3, nodes: 3,
      apps: [{ name: "payments-integration-environment", services: ["api", "gateway", "ledger", "worker"] }] },
    { name: "kind-bookinfo-demo", server: "127.0.0.1:52144", auth: "certificate", ok: false, why: "Not answering. Is it running?" },
  ];
  const STATES = { new: "First time", ready: "Connected", problem: "Problem" };
  const params = new URLSearchParams(location.search);
  const S = { cluster: null, ask: null, busy: null, app: null, down: false, menu: false, details: false, open: null };

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const I = {
    computer: '<rect x="3" y="4.5" width="18" height="12" rx="1.5"/><path d="M8 20h8M12 16.5V20"/>',
    cluster: '<path d="M12 2.5 20.5 7v10L12 21.5 3.5 17V7z"/><circle cx="12" cy="12" r="2.5"/>',
    ok: '<path d="m5 12.5 4.5 4.5L19 7.5"/>', bad: '<path d="M12 6v8M12 18v.01"/>', next: '<path d="M5 12h14M13 6l6 6-6 6"/>',
    down: '<path d="m6 9 6 6 6-6"/>', refresh: '<path d="M20 11a8 8 0 0 0-14.5-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.5 4.5L20 16M20 20v-4h-4"/>',
    lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  };
  const icon = (n) => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${I[n]}</svg>`;
  const find = (name) => CLUSTERS.find((c) => c.name === name);
  const label = (name) => name.split("/").pop(); // a cloud ARN is told apart by its end; the full name is the tooltip
  const count = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;
  const btn = (act, value, label, cls = "") => `<button type="button" class="button ${cls}" data-act="${act}" data-value="${esc(value)}">${label}</button>`;
  const go = () => btn("go", "", `Discover workflows ${icon("next")}`, "button-primary go");

  // Shared: consent before the engine writes to a cluster. The wording is the product's safety text.
  const consent = (c) => `<div class="consent">
    <span class="consent-icon">${icon("lock")}</span>
    <div><strong>Give full access to this cluster?</strong>
    <p class="muted">Creates the account <code>resilience-v2-reader</code>. It can read and change everything, Secrets included.</p>
    <div class="row">${btn("connect", c.name, "Create account and connect", "button-primary")}${btn("cancel", "", "Cancel")}</div></div></div>`;
  const trouble = (c) => `<div class="trouble" role="alert"><span class="trouble-icon">${icon("bad")}</span>
    <div><strong>${esc(label(c.name))} is not answering</strong><p class="muted">Start the cluster, then check again.</p></div>
    ${btn("check", "", `${icon("refresh")} Check again`, "button-primary")}</div>`;
  const facts = (c) => [
    ["Workers", S.down ? "—" : `${c.workers} ready`, S.down ? "" : "ok"], ["Access", S.down ? "—" : "Full, 7 days", S.down ? "" : "ok"], ["Tracing", S.down ? "—" : "Off until Discover", ""],
  ];
  const checks = (c) => `<dl class="facts">${facts(c).map(([k, v, t]) => `<div><dt>${k}</dt><dd class="${t}">${v}</dd></div>`).join("")}</dl>`;
  const hexes = (list, limit) => `<span class="hexes" aria-hidden="true">${list.slice(0, limit).map((s) => `<i title="${esc(s)}"></i>`).join("")}</span>`;

  // ---- 1. Stage: the cluster as a picture; choose by clicking what you see ----
  function stage() {
    const c = find(S.cluster || S.busy || S.ask);
    const live = S.cluster && !S.down;
    const pick = !S.cluster && !S.busy && !S.ask;
    const menu = c && S.menu ? `<div class="menu" role="group" aria-label="Clusters">${CLUSTERS.map((k) => `<button type="button" data-act="ask" data-value="${esc(k.name)}" ${k.ok ? "" : "disabled"} aria-current="${k === c}"><span class="dot ${k.ok ? "ok" : ""}"></span><span class="clip" title="${esc(k.name)}">${esc(label(k.name))}</span></button>`).join("")}</div>` : "";
    const scene = pick
      ? `<div class="scene-title"><h2>Choose a cluster</h2></div><div class="orbs">${CLUSTERS.map((k) => `<button type="button" class="orb" data-act="ask" data-value="${esc(k.name)}" ${k.ok ? "" : "disabled"}><span class="orb-hex">${icon("cluster")}</span><span class="orb-name" title="${esc(k.name)}">${esc(label(k.name))}</span><span class="orb-note">${k.ok ? (k.current ? "Current" : "Ready") : "Not answering"}</span></button>`).join("")}</div>`
      : `<div class="link-row ${live ? "live" : S.busy ? "busy" : S.down ? "down" : ""}">
          <div class="end"><span class="end-icon">${icon("computer")}</span><span>This computer</span></div>
          <div class="wire" aria-hidden="true"><i></i><span class="wire-mark">${live ? icon("ok") : S.down ? icon("bad") : icon("lock")}</span></div>
          <div class="platform"><div class="platform-head"><button type="button" class="cluster-pick" data-act="menu" data-value="" aria-expanded="${S.menu}"><span class="clip" title="${esc(c.name)}">${esc(label(c.name))}</span>${icon("down")}</button>${menu}</div>
            <div class="racks" role="img" aria-label="${live ? count(c.workers, "worker") + " ready" : "Workers not read"}">${live ? Array.from({ length: c.workers }, (_, i) => `<span class="rack" style="--i:${i}"><b></b><b></b><b></b></span>`).join("") : '<span class="rack ghost"></span>'}</div>
            <p class="platform-note">${live ? `<span>${count(c.workers, "worker")} ready</span><span>Full access, 7 days</span><span>Tracing off</span>` : S.busy ? "Connecting…" : S.down ? "Not answering" : "Not connected"}</p></div>
        </div>${S.ask ? consent(c) : ""}${S.down ? trouble(c) : ""}`;
    const apps = live ? `<h2 class="apps-title">Which application?</h2><div class="islands">${c.apps.map((a) => `<button type="button" class="island" data-act="app" data-value="${esc(a.name)}" aria-pressed="${S.app === a.name}">
        <span class="island-head"><strong class="clip" title="${esc(a.name)}">${esc(a.name)}</strong><span class="tick">${icon("ok")}</span></span>${hexes(a.services, 40)}<span class="muted">${count(a.services.length, "service")}</span></button>`).join("")}</div>
        <div class="dock"><span class="muted">${S.app ? "Used on every page" : "Choose one to continue"}</span>${S.app ? go() : ""}</div>` : "";
    return `<div class="scene">${scene}</div>${apps}`;
  }

  // ---- 2. Steps: one question at a time; answers fold into one line ----
  function steps() {
    const c = find(S.cluster || S.busy || S.ask), live = S.cluster && !S.down;
    const now = !live ? 1 : !S.app ? 2 : 3;
    const done = (n, title, value, act) => `<li class="st done"><span class="st-n">${icon("ok")}</span><div class="st-line"><span class="muted">${title}</span><strong class="clip" title="${esc(value)}">${esc(label(value))}</strong><button type="button" class="text-button" data-act="${act}" data-value="" aria-label="Change ${title.toLowerCase()}">Change</button></div></li>`;
    const wait = (n, title) => `<li class="st wait"><span class="st-n">${n}</span><div class="st-line"><strong>${title}</strong></div></li>`;
    const choice = (act, value, note, ok, on) => `<button type="button" class="choice" data-act="${act}" data-value="${esc(value)}" ${ok ? "" : "disabled"} ${on ? 'aria-current="true"' : ""}><span class="dot ${ok ? "ok" : ""}"></span><span class="clip" title="${esc(value)}">${esc(label(value))}</span><span class="muted">${note}</span>${icon("next")}</button>`;
    const first = `<li class="st now"><span class="st-n">1</span><div><h2>${S.busy ? "Connecting…" : "Where does your application run?"}</h2>
      ${S.down ? trouble(c) : S.busy ? '<div class="progress" role="progressbar" aria-label="Connecting"><i></i></div>' : S.ask ? consent(c) : CLUSTERS.map((k) => choice("ask", k.name, k.ok ? (k.current ? "Current" : "Ready") : "Not answering", k.ok)).join("")}</div></li>`;
    const second = () => `<li class="st now"><span class="st-n">2</span><div><h2>Which application?</h2>${c.apps.map((a) => choice("app", a.name, count(a.services.length, "service"), true)).join("")}</div></li>`;
    const third = () => `<li class="st now last"><span class="st-n">${icon("ok")}</span><div><h2>Ready</h2>${checks(c)}${go()}</div></li>`;
    return `<div class="bar" aria-hidden="true"><i style="width:${[0, 8, 50, 100][now]}%"></i></div><ol class="stlist">
      ${now === 1 ? first : done(1, "Cluster", c.name, "reset")}
      ${now === 1 ? wait(2, "Application") : now === 2 ? second() : done(2, "Application", S.app, "unapp")}
      ${now < 3 ? wait(3, "Ready") : third()}</ol>`;
  }

  // ---- 3. Console: every cluster on the left, everything about one on the right ----
  function consoleView() {
    const c = find(S.ask || S.busy || S.cluster), live = c && S.cluster === c.name && !S.down && !S.ask && !S.busy;
    const side = `<nav class="side" aria-label="Clusters"><div class="side-head"><h2>Clusters</h2><button type="button" class="icon-button" data-act="check" data-value="" aria-label="Refresh clusters">${icon("refresh")}</button></div>${CLUSTERS.map((k) => `<button type="button" class="side-item" data-act="ask" data-value="${esc(k.name)}" ${k.ok ? "" : "disabled"} aria-current="${k === c}"><span class="dot ${k.ok && !(S.down && k.name === S.cluster) ? "ok" : ""}"></span><span class="clip" title="${esc(k.name)}">${esc(label(k.name))}</span><small>${S.cluster === k.name ? (S.down ? "Not answering" : "Connected") : k.ok ? "Ready" : "Not answering"}</small></button>`).join("")}</nav>`;
    let body;
    if (!c) body = `<div class="blank">${icon("cluster")}<h2>Choose a cluster</h2></div>`;
    else {
      const rows = live ? `<table class="apps-table"><thead><tr><th>Application</th><th>Services</th><th>Traced</th><th><span class="visually-hidden">Use</span></th></tr></thead><tbody>${c.apps.map((a) => `<tr class="${S.app === a.name ? "on" : ""}"><td><button type="button" class="text-button row-open" data-act="open" data-value="${esc(a.name)}" aria-expanded="${S.open === a.name}">${icon("down")}<span class="clip" title="${esc(a.name)}">${esc(a.name)}</span></button></td><td>${a.services.length}</td><td class="muted">Tracing off</td><td>${S.app === a.name ? `<span class="using">${icon("ok")} In use</span>` : btn("app", a.name, "Use")}</td></tr>${S.open === a.name ? `<tr class="sub"><td colspan="4"><ul>${a.services.map((s) => `<li>${esc(s)}</li>`).join("")}</ul></td></tr>` : ""}`).join("")}</tbody></table>` : "";
      body = `<div class="con-head"><div class="con-name"><h2 class="clip" title="${esc(c.name)}">${esc(label(c.name))}</h2><p class="muted mono">${esc(c.server)} · ${esc(c.auth)}</p></div>${live && S.app ? go() : ""}</div>
        ${S.busy ? '<div class="progress" role="progressbar" aria-label="Connecting"><i></i></div>' : S.ask ? consent(c) : S.down ? trouble(c) + checks(c) : checks(c)}${rows}`;
    }
    return `<div class="split">${side}<div class="con">${body}</div></div>`;
  }

  const draw = { stage, steps, console: consoleView };
  const say = (text) => { document.getElementById("say").textContent = text; };

  function render() {
    const held = document.activeElement && document.activeElement.dataset ? { ...document.activeElement.dataset } : {};
    const home = document.activeElement && document.activeElement.closest ? document.activeElement.closest(".v") : null;
    document.querySelectorAll(".v").forEach((v) => { v.innerHTML = draw[v.dataset.nexaVariant](); });
    if (home && held.act) { // redrawing must not lose the keyboard position
      const same = [...home.querySelectorAll("[data-act]")].find((b) => b.dataset.act === held.act && b.dataset.value === held.value && !b.disabled);
      (same || home.querySelector(".consent button, .choice:not(:disabled), .island, .go, button:not(:disabled)"))?.focus();
    }
    const now = S.down ? "problem" : S.cluster ? "ready" : "new";
    document.getElementById("states").innerHTML = Object.entries(STATES).map(([k, l]) => `<button type="button" data-state="${k}" aria-pressed="${k === now}">${l}</button>`).join("");
  }

  function show(state) {
    Object.assign(S, { cluster: state === "new" ? null : "docker-desktop", app: state === "ready" ? "shopflow" : null, down: state === "problem", ask: null, busy: null, menu: false, open: null });
    render();
  }

  const ACTIONS = {
    menu: () => { S.menu = !S.menu; },
    ask: (v) => { S.menu = false; if (v === S.cluster && !S.down) { S.ask = null; return; } S.ask = v; },
    cancel: () => { S.ask = null; },
    connect: (v) => {
      Object.assign(S, { ask: null, busy: v, cluster: null, app: null, down: false });
      say(`Connecting to ${v}`);
      setTimeout(() => { if (S.busy !== v) return; const c = find(v); Object.assign(S, { busy: null, cluster: v, app: c.apps.length === 1 ? c.apps[0].name : null }); say(`Connected to ${v}`); render(); }, 1400);
    },
    app: (v) => { S.app = v; say(`${v} chosen`); },
    unapp: () => { S.app = null; },
    reset: () => { S.cluster = null; S.app = null; },
    open: (v) => { S.open = S.open === v ? null : v; },
    check: () => { if (S.down) { S.down = false; say("The cluster answers again"); } },
    go: () => say("Opens Discover in the real page"),
  };
  document.addEventListener("click", (e) => {
    const st = e.target.closest("[data-state]");
    if (st) { show(st.dataset.state); document.querySelector(`[data-state="${st.dataset.state}"]`).focus(); return; }
    const b = e.target.closest("[data-act]");
    if (b) { ACTIONS[b.dataset.act](b.dataset.value); render(); } else if (S.menu) { S.menu = false; render(); }
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && (S.menu || S.ask)) { S.menu = false; S.ask = null; render(); } });

  const theme = document.getElementById("theme");
  const setTheme = (t) => { document.documentElement.dataset.theme = t; theme.textContent = t === "dark" ? "Light" : "Dark"; };
  theme.addEventListener("click", () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
  setTheme(params.get("theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
  show(STATES[params.get("state")] ? params.get("state") : "ready");
})();
