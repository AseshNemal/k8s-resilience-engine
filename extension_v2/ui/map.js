/*
 * Workflow map: plays the steps of /api/mapping in the order the algorithms ran. Each step adds or updates
 * items, links and labels by id; this page draws them and decides nothing about the cluster. Grouping
 * replicas and summing CPU/RAM are display only. The measurement comes after the algorithms, labelled so.
 */
(function () {
  const FORMAT = 1;
  const COMPACT_ABOVE = 8; // above this many services, ones no workflow uses start hidden behind "Show all"
  const STALE_MS = 120000; // opening the page again rescans only when the last scan is older than this
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
  const count = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  const paths = {
    cpu: "M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3",
    ram: "M2 6h20v12H2zM6 10v4m4-4v4m4-4v4m4-4v4M6 18v3m6-3v3m6-3v3",
    host: "M3 3h18v7H3zM3 14h18v7H3zM7 6.5h1M7 17.5h1",
    cube: "M12 2 2 7v10l10 5 10-5V7zM2 7l10 5 10-5M12 12v10",
  };
  const svgIcon = (n, s = 15) => `<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" aria-hidden="true"><path d="${paths[n]}"/></svg>`;

  let items, links, labels, pinned, showAll, response, unplaced, scanning = false, lastScan = 0, saving = false, saveNote = "";
  const reset = () => {
    items = new Map(); links = new Map(); labels = new Map(); pinned = null; showAll = false;
    unplaced = { id: "node:?", kind: "node", name: "Not on a known node", attrs: {} };
  };
  const of = (kind) => [...items.values()].filter((i) => i.kind === kind);
  const linksOf = (kind, end, id) => [...links.values()].filter((l) => l.kind === kind && l[end] === id);
  const label = (target, key) => labels.get(target)?.[key];

  function progress(pct, title, sub, tone = "var(--nexa-accent)") {
    $("map-pct").textContent = `${pct}%`;
    $("map-dial").style.setProperty("--pct", `${pct}%`);
    $("map-dial").style.setProperty("--tone", tone);
    $("map-state").textContent = title;
    $("map-summary").textContent = sub;
  }

  function samples(list) {
    const sum = (k) => (list.length && list.every((u) => Number.isFinite(u?.[k])) ? list.reduce((t, u) => t + u[k], 0) : null);
    const cpu = sum("nano"), ram = sum("bytes");
    const milli = cpu === null ? "—" : cpu > 0 && cpu < 1e5 ? "<0.1m" : `${(cpu / 1e6).toFixed(1)}m`;
    return `<div class="sample"><span title="CPU">${svgIcon("cpu")}${esc(milli)}</span><span title="Memory working set">${svgIcon("ram")}${ram === null ? "—" : `${(ram / 1048576).toFixed(1)} MiB`}</span></div>`;
  }

  // ---- applying a step: data only ----
  function apply(step) {
    for (const it of step.items) {
      const known = items.get(it.id);
      // The first name stays: a saved workflow keeps the name a person gave it.
      if (known) { Object.assign(known.attrs, it.attrs || {}); known.name = known.name || it.name; }
      else items.set(it.id, { ...it, attrs: { ...(it.attrs || {}) } });
    }
    for (const l of step.links) links.set(l.id, { ...l, attrs: { ...(links.get(l.id)?.attrs || {}), ...(l.attrs || {}) } });
    for (const lb of step.labels) labels.set(lb.target, { ...(labels.get(lb.target) || {}), [lb.key]: lb });
  }

  // ---- drawing: reconcile the DOM with the data ----
  function tile(it, parent, cls) {
    if (!it.el) {
      it.el = document.createElement("button");
      it.el.type = "button";
      it.el.className = `tile ${cls}`;
      it.el.onmouseenter = () => focusMap(it);
      it.el.onmouseleave = () => focusMap(pinned);
      it.el.onclick = () => select(pinned === it ? null : it);
      it.fresh = true;
    }
    if (it.el.parentElement !== parent) parent.append(it.el);
    return it.el;
  }
  const badge = (w) => `<span class="badge" style="--c:var(--wf-${w.n % 6})">W${w.n}</span>`;

  function sourceText(a) {
    const parts = [];
    if (a.savedAt) parts.push("Saved");
    if (a.source === "declared") parts.push("Declared");
    if (a.requests != null) parts.push(`${a.enough === false ? "Low evidence" : "Trace candidate"} · ${count(a.requests, "request")}`);
    return parts.join(" · ") || "Saved";
  }

  function render() {
    const flows = of("workflow");
    flows.forEach((w, i) => { w.n = i + 1; w.color = `var(--wf-${w.n % 6})`; });
    for (const w of flows) {
      const el = tile(w, $("map-flows"), "flow");
      el.style.setProperty("--c", w.color);
      const uses = linksOf("uses", "from", w.id);
      el.innerHTML = `<div class="row">${badge(w)}<small>${esc(sourceText(w.attrs))}</small></div><strong>${esc(w.name)}</strong>
        <div class="routes">${uses.map((u) => `<span>${esc(items.get(u.to)?.name || u.to)}</span>`).join("")}</div>
        <small>Linked pod usage</small><div class="usage">${samples(w.usage || [])}</div>`;
    }
    $("map-flows").querySelector(".empty")?.remove();
    if (!flows.length) $("map-flows").insertAdjacentHTML("beforeend", `<p class="empty">${esc(response?.emptyWorkflows || "No workflows yet")}</p>`);

    for (const s of of("service")) {
      const el = tile(s, $("map-services"), "svc");
      const users = linksOf("uses", "to", s.id).map((l) => items.get(l.from)).filter(Boolean);
      const place = label(s.id, "placement"), conc = label(s.id, "concentration");
      const text = place ? place.value + (conc && conc.value !== "spread" ? ` · ${conc.value}` : "") : "Placement not resolved";
      el.innerHTML = `<div class="row">${svgIcon("cube", 19)}<strong>${esc(s.name)}</strong></div>
        <small class="${conc ? (conc.tone === "good" ? "good" : "warn") : ""}" title="${esc(conc?.why || "")}">${esc(text)}</small>
        <span class="badges">${users.map(badge).join("")}</span>`;
      s.users = users;
    }

    const nodes = of("node");
    for (const n of [...nodes, unplaced]) {
      n.box = n.box || document.createElement("section");
      n.box.className = "host";
      const ready = n.attrs.ready;
      if (!n.box.firstChild) n.box.innerHTML = `<div class="row">${svgIcon("host", 17)}<span class="nm"></span><small></small></div><div class="usage"></div>`;
      n.box.querySelector(".nm").textContent = n.name + (n.attrs.controlPlane ? " (control plane)" : "");
      const st = n.box.querySelector(".row small");
      st.textContent = n === unplaced ? "" : ready ? "Ready" : ready === false ? "Not ready" : "Unknown";
      st.className = ready ? "good" : "warn";
      if (n.usage !== undefined) n.box.querySelector(".usage").innerHTML = samples([n.usage]).replace('<div class="sample">', '<div class="sample" title="Whole node, including system pods"><small class="scope">Node total</small>');
      if (!n.box.parentElement) $("map-nodes").append(n.box);
    }
    const rows = new Map(); // display grouping: replicas of one workload on one node share a row
    for (const p of of("pod")) {
      const on = linksOf("runs-on", "from", p.id)[0]?.to;
      const key = `${on || "?"}|${p.attrs.workload || p.id}`;
      rows.set(key, [...(rows.get(key) || []), p]);
      p.node = on;
    }
    for (const group of rows.values()) {
      const [lead, ...rest] = group;
      const el = tile(lead, (items.get(lead.node) || unplaced).box, "pod");
      lead.replicas = group;
      rest.forEach((p) => { p.leader = lead; p.el?.remove(); });
      const ready = group.filter((p) => p.attrs.ready).length;
      const name = (lead.attrs.workload || lead.name).replace(/^Deployment\//, "")
        + (group.length > 1 ? ` ×${group.length}` : "") + (group.length > 1 && ready < group.length ? ` · ${ready} ready` : "");
      const all = ready === group.length;
      el.innerHTML = `<div class="row"><span><b class="${all ? "good" : "warn"}">${all ? "✓" : "!"}</b> <span class="name">${esc(name)}</span></span></div>${group.some((p) => p.usage !== undefined) ? `<div class="usage">${samples(group.map((p) => p.usage))}</div>` : ""}`;
    }
    unplaced.box.hidden = !unplaced.box.querySelector(".pod");
    for (const n of nodes) {
      n.box.querySelector(".none")?.remove();
      if (!n.box.querySelector(".pod")) n.box.insertAdjacentHTML("beforeend", '<small class="none">No pods of this application</small>');
    }
    compact();
    requestAnimationFrame(draw);
  }

  function compact() {
    const services = of("service"), outside = services.filter((s) => !s.users?.length);
    const on = services.length > COMPACT_ABOVE && outside.length > 0 && of("workflow").length > 0 && !showAll;
    for (const s of outside) s.el.hidden = on;
    const hidden = new Set(on ? outside.map((s) => s.id) : []);
    for (const pod of of("pod")) if (pod.el && !pod.leader) {
      const by = (pod.replicas || [pod]).flatMap((r) => linksOf("selects", "to", r.id)).map((l) => l.from);
      pod.el.hidden = by.length > 0 && by.every((id) => hidden.has(id));
    }
    $("map-services").querySelector(".more")?.remove();
    if (on) $("map-services").insertAdjacentHTML("beforeend", `<small class="more">+${count(outside.length, "service")} outside workflows</small>`);
    const can = services.length > COMPACT_ABOVE && outside.length > 0;
    $("map-all").hidden = !can;
    $("map-all").textContent = showAll ? "Workflows only" : "Show all";
  }

  const visibleEl = (it) => { const t = it?.leader || it; return t?.el && !t.el.hidden && t.el.isConnected ? t.el : null; };
  function draw() {
    const svg = $("map-wires"), map = $("map").getBoundingClientRect();
    svg.replaceChildren();
    const drawn = new Set();
    for (const l of links.values()) {
      if (l.kind !== "uses" && l.kind !== "selects") continue;
      const from = items.get(l.from), to = items.get(l.to);
      const a = visibleEl(from), b = visibleEl(to);
      const key = `${(from?.leader || from)?.id}>${(to?.leader || to)?.id}`;
      l.paths = [];
      if (!a || !b || drawn.has(key)) continue;
      drawn.add(key);
      const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
      const x = ra.right - map.left, y = ra.top - map.top + ra.height / 2;
      const end = rb.left - map.left - (l.kind === "selects" ? 12 : 0), ty = rb.top - map.top + rb.height / 2;
      const bend = (end - x) * 0.48, color = l.kind === "uses" ? from.color : "var(--wire)";
      const path = document.createElementNS(svg.namespaceURI, "path");
      path.setAttribute("d", `M${x} ${y} C${x + bend} ${y} ${end - bend} ${ty} ${end} ${ty}`);
      path.style.stroke = color;
      if (l.fresh) { path.setAttribute("pathLength", "1"); path.classList.add("trace"); l.fresh = false; }
      svg.append(path); l.paths.push(path); l.color = color;
    }
    focusMap(pinned);
  }

  // ---- focus and details ----
  function related(it) {
    const set = new Set([it]);
    const add = (id) => { const x = items.get(id); if (x) set.add(x.leader || x); };
    if (it.kind === "workflow") for (const u of linksOf("uses", "from", it.id)) { add(u.to); for (const s of linksOf("selects", "from", u.to)) add(s.to); }
    if (it.kind === "service") { linksOf("uses", "to", it.id).forEach((l) => add(l.from)); linksOf("selects", "from", it.id).forEach((l) => add(l.to)); }
    if (it.kind === "pod") for (const p of it.replicas || [it]) for (const s of linksOf("selects", "to", p.id)) { add(s.from); linksOf("uses", "to", s.from).forEach((l) => add(l.from)); }
    return set;
  }
  function focusMap(it) {
    const on = it ? related(it) : null;
    for (const x of items.values()) {
      if (!x.el) continue;
      x.el.classList.toggle("dim", !!on && !on.has(x));
      x.el.classList.toggle("chosen", x === pinned);
      x.el.setAttribute("aria-pressed", x === pinned);
    }
    for (const l of links.values()) for (const p of l.paths || []) {
      const end = (id) => items.get(id)?.leader || items.get(id);
      const lit = !on || (on.has(end(l.from)) && on.has(end(l.to)));
      p.classList.toggle("dim", !lit);
      p.classList.toggle("active", !!it && lit);
      p.style.stroke = it?.color && lit ? it.color : l.color;
    }
  }

  // An observed workflow can be saved so it stays on the map after its traces leave the window.
  const canSave = (it) => it.kind === "workflow" && it.attrs.source === "observed" && it.attrs.entryService
    && !it.attrs.savedAt && it.attrs.enough !== false && window.workflowsPage?.canWrite();

  function details(it) {
    const info = $("map-info");
    if (!it) {
      info.innerHTML = "<h2>Reading this map</h2><p>Each step above is one algorithm; the map shows only what it returned. Choose a workflow, service or pod to follow it.</p><p>— means not available.</p>";
      return;
    }
    const lines = [];
    if (it.kind === "workflow") {
      for (const u of linksOf("uses", "from", it.id)) {
        const r = label(u.id, "role");
        lines.push(`${items.get(u.to)?.name || u.to} · ${r ? r.value : "role unknown"}`);
        if (r?.why) lines.push(`  ${r.why}`);
      }
      const used = new Set(linksOf("uses", "from", it.id).map((u) => u.to));
      for (const c of [...links.values()].filter((l) => l.kind === "calls" && used.has(l.from)))
        lines.push(`${items.get(c.from).name} → ${items.get(c.to).name}${c.attrs.requests != null ? ` · ${count(c.attrs.requests, "request")}` : ""}`);
    } else if (it.kind === "service") {
      for (const lb of Object.values(labels.get(it.id) || {})) lines.push(lb.value + (lb.why ? ` · ${lb.why}` : ""));
      lines.push(...(it.users || []).map((w) => `W${w.n} · ${w.name}`),
        ...linksOf("selects", "from", it.id).map((l) => `${items.get(l.to)?.name} · ${items.get(linksOf("runs-on", "from", l.to)[0]?.to)?.name || "no node"}`));
    } else {
      for (const p of it.replicas || [it]) lines.push(`${p.name}${p.attrs.ready ? "" : " · not ready"} · ${p.attrs.phase || "phase unknown"}`);
      lines.push(it.attrs.workload || "Owner unknown");
      if (it.usage?.time) lines.push(`Measured ${new Date(it.usage.time).toLocaleTimeString()}`);
    }
    info.innerHTML = `<h2>${esc(it.name)}</h2>${lines.map((s) => `<p>${esc(s)}</p>`).join("")}`;
    if (canSave(it)) {
      const b = document.createElement("button");
      b.type = "button"; b.className = "button button-primary"; b.id = "map-save";
      b.textContent = saving ? "Saving…" : "Save workflow"; b.disabled = saving;
      b.onclick = () => save(it);
      info.querySelector("h2").after(b);
    }
    if (saveNote) info.querySelector("h2").insertAdjacentHTML("afterend", `<p class="warn" role="status">${esc(saveNote)}</p>`);
  }
  function select(it) { pinned = it; saveNote = ""; focusMap(it); details(it); }

  async function save(it) {
    saving = true; details(it);
    const answer = await window.api.post("/api/workflows/observed",
      { namespace: response.namespace, entryService: it.attrs.entryService, operation: it.name });
    saving = false;
    if (!answer.ok || !answer.data.ok) {
      saveNote = `Not saved: ${answer.ok ? answer.data.error?.message || "unknown error" : answer.error}`;
      details(it);
      return;
    }
    const id = it.id;
    window.workflowsPage?.reload();
    await scan();
    const again = items.get(id);
    if (again) select(again);
  }

  // ---- activity: one row per algorithm, in the order it ran ----
  function row(step) {
    const el = document.createElement("li");
    el.className = step.status === "done" ? "received" : step.status === "running" ? "running" : "warn";
    const tag = step.kind === "algorithm" ? "" : step.kind === "measurement" ? " <em>measurement</em>" : " <em>record</em>";
    const io = step.status === "done" ? [step.input, step.output].filter(Boolean).join(" → ")
      : step.status === "blocked" ? `Blocked: needs ${step.needs}` : step.error?.message || "";
    el.innerHTML = `<strong>${esc(step.algorithm)}</strong>${tag}<small>${esc(io)}</small>`;
    if (step.explain?.length) {
      el.tabIndex = 0; el.title = "Show what it decided";
      const show = () => { $("map-info").innerHTML = `<h2>${esc(step.algorithm)}</h2>${step.explain.map((s) => `<p>${esc(s)}</p>`).join("")}`; };
      el.onclick = show;
      el.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); show(); } };
    }
    return el;
  }
  async function settle() {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const fresh = [...items.values()].filter((i) => i.fresh && i.el);
    await Promise.allSettled(fresh.map((x, i) => x.el.animate([{ opacity: 0 }, { opacity: 1 }],
      { duration: 380, delay: (i * 200) / Math.max(1, fresh.length), fill: "backwards", easing: "ease-out" }).finished));
    fresh.forEach((x) => { x.fresh = false; });
    await Promise.allSettled([...$("map-wires").getAnimations({ subtree: true })].map((a) => a.finished));
  }

  async function measure() {
    const nodes = of("node");
    const step = { algorithm: "Pod and node usage", kind: "measurement", status: "running", input: count(nodes.length, "node") };
    const el = row(step); $("map-log").append(el);
    const q = new URLSearchParams({ namespace: response.namespace, cluster: response.clusterUid });
    const r = await window.api.get(`/api/mapping/usage?${q}`);
    const got = r.ok && r.data.ok ? r.data : null;
    let measured = 0, failed = 0;
    for (const n of nodes) {
      n.usage = got?.nodes[n.name] || null; // not measured: unknown
      failed += !n.usage;
    }
    for (const p of of("pod")) {
      p.usage = got?.pods[p.name];
      measured += Boolean(p.usage);
    }
    for (const w of of("workflow")) {
      const pods = new Set();
      for (const u of linksOf("uses", "from", w.id)) for (const s of linksOf("selects", "from", u.to)) pods.add(items.get(s.to));
      w.usage = [...pods].filter(Boolean).map((p) => p.usage);
    }
    const why = got ? "No node measured yet" : r.ok ? r.data.error?.message : `The backend did not answer (${r.error})`;
    Object.assign(step, !got || (nodes.length && failed === nodes.length)
      ? { status: "failed", error: { message: why } }
      : { status: "done", output: `${count(measured, "pod")} measured${failed ? ` · ${failed} nodes unknown` : ""}` });
    el.replaceWith(row(step));
    render();
    return step.status === "done";
  }

  async function scan() {
    if (scanning) return;
    scanning = true;
    $("map-scan").disabled = $("map-app").disabled = true;
    const namespace = $("map-app").value;
    reset();
    for (const id of ["map-flows", "map-services", "map-nodes", "map-wires", "map-log"]) $(id).replaceChildren();
    details(null);
    progress(0, "Scanning", "Reading the cluster and traces");
    try {
      const r = await window.api.get(`/api/mapping${namespace ? `?namespace=${encodeURIComponent(namespace)}` : ""}`);
      if (!r.ok || !r.data?.ok) throw new Error(r.ok ? r.data?.error?.message || "Mapping unavailable" : `The backend did not answer (${r.error})`);
      response = r.data;
      if (response.format !== FORMAT) throw new Error(`The server sends mapping format ${response.format}; this page draws format ${FORMAT}`);
      $("map-app").replaceChildren(...response.applications.map((a) => new Option(a, a)));
      $("map-app").value = response.namespace;
      response.emptyWorkflows = `No workflows in the last ${response.lookbackMinutes} min of traces`;
      const total = response.steps.length + 1;
      for (const [i, step] of response.steps.entries()) {
        progress(Math.round((100 * i) / total), step.algorithm, "Applying its output");
        const el = row({ ...step, status: "running" }); $("map-log").append(el);
        if (step.status === "done") {
          apply(step);
          for (const l of step.links) links.get(l.id).fresh = true;
          render();
          await new Promise(requestAnimationFrame);
          await settle();
        }
        el.replaceWith(row(step));
        $("map-log").scrollTop = $("map-log").scrollHeight;
      }
      progress(Math.round((100 * (total - 1)) / total), "Measuring", "CPU and memory, not an algorithm");
      const measured = await measure();
      const flows = of("workflow");
      if (flows.length > 1) select(flows.reduce((a, b) => ((b.attrs.requests ?? -1) > (a.attrs.requests ?? -1) ? b : a)));
      const partial = response.steps.some((s) => s.status !== "done") || !measured;
      progress(100, partial ? "Partial results" : "Map updated", `${count(flows.length, "workflow")} · ${count(of("pod").length, "pod")}`,
        partial ? "var(--nexa-warning)" : "var(--nexa-success)");
    } catch (error) {
      progress(0, "Scan incomplete", error.message, "var(--nexa-warning)");
    } finally {
      lastScan = Date.now();
      $("map-stamp").textContent = `Last scan ${new Date().toLocaleTimeString()}`;
      $("map-scan").disabled = false;
      $("map-app").disabled = !$("map-app").options.length;
      scanning = false;
    }
  }

  $("map-scan").onclick = scan;
  $("map-app").onchange = scan;
  $("map-all").onclick = () => { showAll = !showAll; select(null); compact(); draw(); };
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("view-workflows").hidden) select(null); });
  new ResizeObserver(() => draw()).observe($("map"));
  reset();

  window.mapPage = {
    show() { if (Date.now() - lastScan > STALE_MS) scan(); else requestAnimationFrame(draw); },
    markStale() { lastScan = 0; }, // the next visit scans again
  };
})();
