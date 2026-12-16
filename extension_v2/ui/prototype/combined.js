/*
 * Prototype: every workflow of one application and its deployment map in one view, with a live activity
 * panel.
 *
 * The panel follows the real requests: saved workflows, workflows observed in traces, then the cluster's
 * topology for the application. Their counts and durations are measured. The topology arrives in one
 * answer; the four mapping steps after it reveal that answer in order (with a short pause so the eye can
 * follow), and each step's count is read from the answer, never invented.
 */
(function () {
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const TOTAL = 7;
  const PLACED = 3; // reveal step from which pods are drawn on their nodes
  const L = { pad: 32, svcW: 150, svcH: 50, svcY: 64, nodeY: 236, nodeW: 176, podH: 28, podGap: 8, nodeGap: 28 };

  const state = { workflows: [], traces: null, apps: [], app: null, map: null, topo: null, reveal: 0,
                  done: false, focus: null, selected: null, log: [], progress: 0, run: 0 };

  const wait = (ms) => new Promise((done) => setTimeout(done, reduceMotion ? 0 : ms));
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function svg(tag, attrs, parent) {
    const node = document.createElementNS(SVG, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, v));
    if (parent) parent.append(node);
    return node;
  }

  function text(parent, x, y, value, className) {
    const t = svg("text", { x, y, class: className }, parent);
    t.textContent = value;
    return t;
  }

  const short = (value, max) => (value.length > max ? `${value.slice(0, max - 1)}…` : value);

  // ---- Activity panel ----

  /** ``timed``: a real request, whose duration is shown; a reveal step has none to show. */
  function begin(title, timed = true) {
    const entry = { title, detail: "", status: "run", started: performance.now(), ms: null, timed };
    state.log.push(entry);
    renderPanel();
    return entry;
  }

  function finish(entry, detail, status = "done") {
    Object.assign(entry, { detail, status, ms: entry.timed ? Math.round(performance.now() - entry.started) : null });
    state.progress += 1;
    renderPanel();
  }

  function renderPanel() {
    const percent = Math.round((state.progress / TOTAL) * 100);
    $("cm-percent").textContent = `${percent}%`;
    $("cm-bar").setAttribute("aria-valuenow", String(percent));
    $("cm-bar-fill").style.width = `${percent}%`;
    $("cm-bar").classList.toggle("complete", percent === 100);
    const running = state.log.find((e) => e.status === "run");
    $("cm-now").textContent = running ? `${running.title}…` : state.done ? "Scan complete" : $("cm-now").textContent;
    $("cm-log").replaceChildren(...state.log.map((e) => {
      const li = el("li", `log-item log-${e.status}`);
      const mark = el("span", "log-mark");
      const body = el("div", "log-body");
      body.append(el("span", "log-title", e.title));
      if (e.detail) body.append(el("span", "log-detail", e.detail));
      li.append(mark, body, el("span", "log-ms", e.ms === null ? "" : e.ms < 1000 ? `${e.ms} ms` : `${(e.ms / 1000).toFixed(1)} s`));
      return li;
    }));
    renderSummary();
  }

  function renderSummary() {
    const box = $("cm-summary");
    if (!state.done || !state.map || !state.topo) { box.hidden = true; return; }
    const placements = state.map.services.map((s) => placement(s.service)).filter(Boolean);
    const pods = placements.reduce((n, p) => n + p.pods.length, 0);
    const risk = placements.filter((p) => p.concentration !== "spread").length;
    const rows = [
      ["Workflows", state.map.workflows.length], ["Services", state.map.services.length], ["Pods", pods],
      ["Worker nodes", workerNodes().length], ["At risk", risk],
    ];
    box.replaceChildren(...rows.flatMap(([k, v]) => {
      const dd = el("dd", k === "At risk" && v ? "risk" : "", String(v));
      return [el("dt", null, k), dd];
    }));
    box.hidden = false;
  }

  // ---- Data ----

  async function scan() {
    const run = ++state.run;
    Object.assign(state, { workflows: [], traces: null, apps: [], app: null, map: null, topo: null, reveal: 0,
                           done: false, focus: null, selected: null, log: [], progress: 0 });
    $("cm-rescan").disabled = true;
    render();

    let entry = begin("Reading saved workflows");
    const saved = await window.api.get("/api/workflows");
    if (run !== state.run) return;
    if (saved.ok && saved.data.ok) {
      saved.data.workflows.forEach((w) => state.workflows.push({
        key: `saved:${w.id}`, name: w.name, namespace: w.namespace, source: w.source, services: w.services,
        calls: (w.evidence && w.evidence.calls) || [], entry: w.evidence ? w.evidence.entryService : null,
      }));
      finish(entry, `${plural(saved.data.workflows.length, "workflow")} saved for this cluster`);
    } else {
      finish(entry, failure(saved), "fail");
    }

    entry = begin("Reading traces");
    const observed = await window.api.get("/api/workflows/observed");
    if (run !== state.run) return;
    if (observed.ok && observed.data.ok) {
      const found = observed.data.workflows.filter((w) => w.enough && !w.saved);
      found.forEach((w) => state.workflows.push({
        key: `observed:${w.namespace}/${w.entryService}/${w.operation}`, name: w.operation, namespace: w.namespace,
        source: "observed", services: w.services.map((s) => ({ service: s.service, role: s.role })),
        calls: w.calls, entry: w.entryService,
      }));
      state.traces = observed.data.traces;
      finish(entry, `${plural(observed.data.traces, "trace")} received from the last ${observed.data.lookbackMinutes} min · ${plural(observed.data.workflows.length, "request type")}`,
        observed.data.traces ? "done" : "warn");
    } else {
      finish(entry, failure(observed), "warn");
    }

    state.apps = [...new Set(state.workflows.map((w) => w.namespace))].sort();
    if (!state.apps.length) {
      state.done = true;
      $("cm-now").textContent = "No workflow to map yet";
      $("cm-rescan").disabled = false;
      render();
      return;
    }
    await mapApplication(run, state.apps[0]);
  }

  async function mapApplication(run, app) {
    Object.assign(state, { app, map: combine(app), topo: null, reveal: 0, done: false, focus: null, selected: null });
    state.progress = Math.min(state.progress, 2);
    state.log = state.log.slice(0, 2);
    render();

    let entry = begin(`Reading pods, Deployments and nodes in ${app}`);
    const answer = await window.api.get(`/api/topology?namespace=${encodeURIComponent(app)}`);
    if (run !== state.run) return;
    if (!answer.ok || !answer.data.ok) {
      finish(entry, failure(answer), "fail");
      state.done = true;
      $("cm-rescan").disabled = false;
      render();
      return;
    }
    state.topo = answer.data;
    const ours = state.map.services.map((s) => placement(s.service)).filter(Boolean);
    const pods = ours.flatMap((p) => p.pods);
    finish(entry, `${plural(answer.data.services.reduce((n, s) => n + s.pods.length, 0), "pod")} · ${plural(answer.data.nodes.length, "node")} received`);

    const steps = [
      ["Matching pods to Services by selector", () => {
        const missing = state.map.services.filter((s) => !placement(s.service)).length;
        return [`${plural(pods.length, "pod")} behind ${plural(ours.length, "workflow service")}${missing ? ` · ${missing} not in the cluster` : ""}`, missing ? "warn" : "done"];
      }],
      ["Following owners to Deployments", () => {
        const workloads = new Set(pods.map((p) => p.workload).filter(Boolean));
        const orphans = pods.filter((p) => !p.workload).length;
        return [`${plural(workloads.size, "workload")}${orphans ? ` · ${orphans} pods without an owner` : ""}`, orphans ? "warn" : "done"];
      }],
      ["Placing pods on worker nodes", () => {
        const used = new Set(pods.map((p) => p.node).filter(Boolean));
        return [`on ${plural(used.size, "node")} of ${workerNodes().length}`, "done"];
      }],
      ["Checking replica spread", () => {
        const risk = ours.filter((p) => p.concentration !== "spread");
        return risk.length
          ? [`${plural(risk.length, "service")} would go down with one node: ${risk.map((p) => p.service).join(", ")}`, "warn"]
          : ["every workflow service survives one node failure", "done"];
      }],
    ];
    for (const [title, detail] of steps) {
      entry = begin(title, false);
      await wait(550);
      if (run !== state.run) return;
      state.reveal += 1;
      const [message, status] = detail();
      finish(entry, message, status);
      render();
    }
    state.done = true;
    $("cm-rescan").disabled = false;
    render();
  }

  function failure(answer) {
    return answer.ok ? answer.data.error.message : `the backend did not answer (${answer.error})`;
  }

  /** Every workflow of one application merged: a service is required if any workflow requires it. */
  function combine(app) {
    const workflows = state.workflows.filter((w) => w.namespace === app);
    const services = new Map();
    const calls = new Map();
    workflows.forEach((w) => {
      w.services.forEach((s) => {
        const known = services.get(s.service) || { service: s.service, role: "optional", workflows: [] };
        if (s.role === "required") known.role = "required";
        known.workflows.push(w.key);
        services.set(s.service, known);
      });
      w.calls.forEach((c) => {
        const key = `${c.caller}>${c.callee}`;
        const known = calls.get(key) || { caller: c.caller, callee: c.callee, workflows: [] };
        known.workflows.push(w.key);
        calls.set(key, known);
      });
    });
    return { workflows, services: [...services.values()], calls: [...calls.values()],
             entries: [...new Set(workflows.map((w) => w.entry).filter(Boolean))] };
  }

  const placement = (name) => (state.topo ? state.topo.services.find((s) => s.service === name) : null);
  const workerNodes = () => (state.topo ? state.topo.nodes.filter((n) => !n.controlPlane) : []);
  const service = (name) => state.map.services.find((s) => s.service === name);
  const colour = (name) => `c${state.map.services.findIndex((s) => s.service === name) % 8}`;

  /** Call depth from the nearest entry service; services no call reaches sit one step after the entries. */
  function depths() {
    const names = state.map.services.map((s) => s.service);
    const depth = {};
    const queue = state.map.entries.filter((e) => names.includes(e));
    queue.forEach((e) => { depth[e] = 0; });
    while (queue.length) {
      const from = queue.shift();
      state.map.calls.filter((c) => c.caller === from && depth[c.callee] === undefined && names.includes(c.callee)).forEach((c) => {
        depth[c.callee] = depth[from] + 1;
        queue.push(c.callee);
      });
    }
    names.forEach((n) => { if (depth[n] === undefined) depth[n] = state.map.entries.length ? 1 : 0; });
    return depth;
  }

  function verdict(p) {
    const ready = p.pods.filter((x) => x.ready).length;
    return {
      spread: `${ready} pods · ${Object.keys(p.readyPerNode).length} nodes`, concentrated: `${ready} pods · all on 1 node`,
      single: "Only 1 pod", none: "No ready pod",
    }[p.concentration];
  }

  function focusSet() {
    if (!state.focus) return null;
    const w = state.map.workflows.find((x) => x.key === state.focus);
    return { services: new Set(w.services.map((s) => s.service)), calls: new Set(w.calls.map((c) => `${c.caller}>${c.callee}`)) };
  }

  function select(name) {
    state.selected = state.selected === name ? null : name;
    render();
  }

  // ---- Pickers ----

  function renderPickers() {
    $("cm-apps").replaceChildren(...(state.apps.length > 1 ? state.apps : []).map((app) => {
      const b = el("button", "pick-chip", app);
      b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("aria-checked", String(app === state.app));
      b.addEventListener("click", () => { if (app !== state.app) mapApplication(++state.run, app); });
      return b;
    }));
    const box = $("cm-workflows");
    if (!state.map) { box.replaceChildren(); return; }
    const chip = (key, name, source) => {
      const b = el("button", "pick-chip");
      b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("aria-checked", String(state.focus === key));
      if (source) b.append(el("span", `chip ${source === "observed" ? "chip-observed" : ""}`, source === "observed" ? "Observed" : "Declared"));
      b.append(el("span", "pick-name", name));
      b.addEventListener("click", () => { state.focus = key; state.selected = null; render(); });
      return b;
    };
    box.replaceChildren(chip(null, `All ${plural(state.map.workflows.length, "workflow")}`),
      ...state.map.workflows.map((w) => chip(w.key, w.name, w.source)));
  }

  // ---- Canvas ----

  function renderCanvas() {
    const canvas = $("cm-canvas");
    canvas.replaceChildren();
    if (!state.map) {
      canvas.setAttribute("viewBox", "0 0 720 200");
      text(canvas, 360, 104, state.done ? "No workflow yet: declare one, or send traffic so one appears in traces." : "Reading workflows…", "placeholder-text");
      return;
    }
    const depth = depths();
    const order = [...state.map.services].sort((a, b) => depth[a.service] - depth[b.service]).map((s) => s.service);
    const index = Object.fromEntries(order.map((n, i) => [n, i]));
    const showNodes = state.topo && state.reveal >= PLACED;
    const focus = focusSet();
    const faded = (name) => (state.selected && state.selected !== name) || (focus && !focus.services.has(name));

    const hosted = (n) => order.flatMap((name) => (placement(name) || { pods: [] }).pods
      .filter((x) => x.node === n.name).map((x) => ({ ...x, service: name })));
    const used = new Set(order.flatMap((name) => (placement(name) || { pods: [] }).pods.map((p) => p.node)));
    const nodeList = showNodes
      ? state.topo.nodes.filter((n) => !n.controlPlane || used.has(n.name)).map((n) => ({ ...n, pods: hosted(n) }))
      : [];
    const centre = (n) => (n.pods.length ? n.pods.reduce((s, x) => s + index[x.service], 0) / n.pods.length : order.length);
    nodeList.sort((a, b) => centre(a) - centre(b));

    const nodesWidth = nodeList.length * L.nodeW + Math.max(0, nodeList.length - 1) * L.nodeGap;
    const step = L.svcW + 56;
    const svcWidth = order.length * step - 56;
    const width = Math.max(720, nodesWidth, svcWidth) + L.pad * 2;
    const tallest = Math.max(2, ...nodeList.map((n) => n.pods.length));
    const height = L.nodeY + 52 + tallest * (L.podH + L.podGap) + L.pad;
    canvas.setAttribute("viewBox", `0 0 ${width} ${height}`);
    canvas.style.maxWidth = `${width}px`;

    const defs = svg("defs", {}, canvas);
    ["req", "opt"].forEach((kind) => {
      const m = svg("marker", { id: `cm-arrow-${kind}`, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 8, markerHeight: 8, orient: "auto" }, defs);
      svg("path", { d: "M0 0 10 5 0 10z", class: kind === "req" ? "arrow-head" : "arrow-head-opt" }, m);
    });
    text(canvas, L.pad, 22, "WORKFLOWS", "band-label");
    text(canvas, L.pad, L.nodeY - 18, "WORKER NODES", "band-label");

    const left = (width - svcWidth) / 2;
    const sx = (name) => left + index[name] * step;

    state.map.calls.forEach((c) => {
      if (index[c.caller] === undefined || index[c.callee] === undefined) return;
      const optional = service(c.callee).role === "optional";
      const off = (focus && !focus.calls.has(`${c.caller}>${c.callee}`)) || (state.selected && state.selected !== c.caller && state.selected !== c.callee);
      const attrs = { class: `call${optional ? " call-optional" : ""}${off ? " dim" : ""}`, "marker-end": `url(#cm-arrow-${optional ? "opt" : "req"})` };
      const a = sx(c.caller), b = sx(c.callee), y = L.svcY + L.svcH / 2;
      if (Math.abs(index[c.callee] - index[c.caller]) === 1) {
        const [x1, x2] = b > a ? [a + L.svcW, b - 3] : [a, b + L.svcW + 3];
        svg("line", { x1, y1: y, x2, y2: y, ...attrs }, canvas);
      } else {
        const x1 = a + L.svcW / 2, x2 = b + L.svcW / 2, top = L.svcY - 10 - Math.abs(x2 - x1) / 8;
        svg("path", { d: `M${x1} ${L.svcY} C${x1} ${top} ${x2} ${top} ${x2} ${L.svcY - 3}`, ...attrs }, canvas);
      }
    });

    const podAt = {};
    let x = (width - nodesWidth) / 2;
    nodeList.forEach((n) => {
      n.x = x;
      n.pods.forEach((p, i) => { podAt[p.name] = { x: x + 14, y: L.nodeY + 44 + i * (L.podH + L.podGap) }; });
      x += L.nodeW + L.nodeGap;
    });
    nodeList.forEach((n) => n.pods.forEach((p) => {
      const from = { x: sx(p.service) + L.svcW / 2, y: L.svcY + L.svcH + 26 };
      const to = { x: podAt[p.name].x + (L.nodeW - 28) / 2, y: podAt[p.name].y };
      const mid = (from.y + to.y) / 2;
      svg("path", { d: `M${from.x} ${from.y} C${from.x} ${mid} ${to.x} ${mid} ${to.x} ${to.y}`,
        class: `link ${colour(p.service)}${faded(p.service) ? " dim" : ""}`, pathLength: 1 }, canvas);
    }));

    order.forEach((name) => {
      const s = service(name);
      const p = placement(name);
      const g = svg("g", { class: `svc-pill ${colour(name)} ${s.role}${state.selected === name ? " selected" : ""}${faded(name) ? " dim" : ""}`,
        transform: `translate(${sx(name)} ${L.svcY})`, tabindex: 0, role: "button", "aria-label": `${name}, ${s.role}` }, canvas);
      svg("rect", { width: L.svcW, height: L.svcH, rx: 12 }, g);
      svg("circle", { cx: 18, cy: L.svcH / 2, r: 5, class: "pill-dot" }, g);
      text(g, 32, 22, short(name, 14), "pill-name");
      const entry = state.map.entries.includes(name);
      text(g, 32, 38, `${s.role}${entry ? " · entry" : ""}`, "pill-role");
      if (s.workflows.length > 1) {
        const flows = svg("g", { class: "flow-count", transform: `translate(${L.svcW - 4} 4)` }, g);
        svg("circle", { r: 10 }, flows);
        text(flows, 0, 4, String(s.workflows.length), "flow-count-text");
        svg("title", {}, flows).textContent = `In ${plural(s.workflows.length, "workflow")}`;
      }
      if (state.topo && state.reveal >= 1) {
        const label = !p ? "Not in the cluster" : state.reveal >= 4 ? verdict(p) : plural(p.pods.length, "pod");
        text(g, L.svcW / 2, L.svcH + 18, label, `verdict${!p ? " f-none" : state.reveal >= 4 ? ` f-${p.concentration}` : ""}`);
      }
      g.addEventListener("click", () => select(name));
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(name); } });
    });

    if (!showNodes) {
      const box = svg("g", { class: "node-placeholder" }, canvas);
      svg("rect", { x: L.pad, y: L.nodeY, width: width - L.pad * 2, height: height - L.nodeY - L.pad, rx: 14 }, box);
      const running = state.log.find((e) => e.status === "run");
      text(box, width / 2, L.nodeY + (height - L.nodeY - L.pad) / 2 + 5, running ? `${running.title}…` : "Worker nodes appear here", "placeholder-text");
      return;
    }
    nodeList.forEach((n) => {
      const g = svg("g", { class: `node-lane${n.ready === false ? " node-down" : ""}`, transform: `translate(${n.x} ${L.nodeY})` }, canvas);
      svg("rect", { width: L.nodeW, height: 52 + Math.max(1, n.pods.length) * (L.podH + L.podGap) - L.podGap + 8, rx: 14, class: "lane-box" }, g);
      svg("circle", { cx: 18, cy: 22, r: 4, class: n.ready ? "lane-dot ok" : "lane-dot" }, g);
      text(g, 30, 26, short(n.name, 17), "lane-name");
      svg("title", {}, g).textContent = `${n.name}${n.controlPlane ? " · control plane" : ""}${n.ready === false ? " · not ready" : ""}`;
      if (!n.pods.length) text(g, L.nodeW / 2, 66, "no workflow pod", "lane-empty");
      n.pods.forEach((p, i) => {
        const pod = svg("g", { class: `pod-box ${colour(p.service)}${p.ready ? "" : " not-ready"}${faded(p.service) ? " dim" : ""}`,
          transform: `translate(14 ${44 + i * (L.podH + L.podGap)})` }, g);
        svg("rect", { width: L.nodeW - 28, height: L.podH, rx: 7 }, pod);
        text(pod, 12, 18, short(p.service, 15), "pod-name");
        svg("title", {}, pod).textContent = `${p.name}${p.workload ? ` · ${p.workload}` : ""}${p.ready ? "" : " · not ready"}`;
        pod.addEventListener("click", () => select(p.service));
      });
    });
  }

  function renderDetail() {
    const box = $("cm-detail");
    if (!state.map || !state.selected) { box.textContent = state.done && state.map ? "Select a service or a workflow to follow it." : ""; return; }
    const s = service(state.selected);
    const p = placement(state.selected);
    const flows = state.map.workflows.filter((w) => s.workflows.includes(w.key)).map((w) => w.name);
    box.textContent = [s.service, `in ${flows.join(", ")}`, p ? verdict(p) : "not in the cluster"].join(" · ");
  }

  function render() {
    $("cm-title").textContent = state.app || "Application map";
    $("cm-kicker").textContent = state.map
      ? `${plural(state.map.workflows.length, "workflow")} · ${plural(state.map.services.length, "service")} · ${state.map.calls.length ? plural(state.map.calls.length, "call") + " from traces" : "calls not recorded"}`
      : "Workflows and deployment map";
    renderPickers();
    renderCanvas();
    renderDetail();
    renderPanel();
  }

  $("cm-rescan").addEventListener("click", scan);
  scan();
})();
