/*
 * Prototype: one screen that shows a workflow and then maps it onto the cluster, in three layouts.
 *
 * All three draw the same state from the real API: a saved or observed workflow, then GET /api/topology
 * for its application. The topology arrives in one answer; the mapping steps reveal it in order, so the
 * steps show what was resolved, never invented progress. Calls are drawn only when traces recorded them.
 */
(function () {
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const STEPS = ["Reading pods", "Following owners to Deployments", "Placing pods on nodes", "Checking replica spread"];
  const PLACED = 3; // from this step on, pods are drawn on their nodes
  const FINDING = {
    spread: (n) => `Spread over ${n} nodes`, concentrated: () => "All replicas on one node",
    single: () => "One ready replica", none: () => "No ready replica",
  };
  const state = { choices: [], current: null, topo: null, stage: "workflow", step: 0, selected: null, run: 0 };

  const wait = (ms) => new Promise((done) => setTimeout(done, reduceMotion ? 0 : ms));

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

  function label(parent, x, y, text, className) {
    const t = svg("text", { x, y, class: className }, parent);
    t.textContent = text;
    return t;
  }

  // ---- Data ----

  async function loadChoices() {
    const [saved, observed] = await Promise.all([window.api.get("/api/workflows"), window.api.get("/api/workflows/observed")]);
    const choices = [];
    if (saved.ok && saved.data.ok) {
      saved.data.workflows.forEach((w) => choices.push({
        key: `saved:${w.id}`, name: w.name, namespace: w.namespace, source: w.source, services: w.services,
        calls: (w.evidence && w.evidence.calls) || [], entry: w.evidence ? w.evidence.entryService : null,
      }));
    }
    if (observed.ok && observed.data.ok) {
      observed.data.workflows.filter((w) => w.enough && !w.saved).forEach((w) => choices.push({
        key: `observed:${w.namespace}/${w.entryService}/${w.operation}`, name: w.operation, namespace: w.namespace,
        source: "observed", services: w.services.map((s) => ({ service: s.service, role: s.role })),
        calls: w.calls, entry: w.entryService,
      }));
    }
    state.choices = choices;
    if (!choices.length) {
      showError("No workflow yet. Declare one on the Workflows page, or send traffic so one appears in traces.");
      return;
    }
    renderPicker();
    choose(choices[0]);
  }

  function showError(text) {
    $("map-error").textContent = text || "";
    $("map-error").hidden = !text;
  }

  async function choose(choice) {
    const run = ++state.run;
    Object.assign(state, { current: choice, topo: null, stage: "workflow", step: 0, selected: null });
    showError("");
    render();
    await wait(700);
    if (run !== state.run) return;
    state.stage = "mapping";
    render();
    const answer = await window.api.get(`/api/topology?namespace=${encodeURIComponent(choice.namespace)}`);
    if (run !== state.run) return;
    if (!answer.ok || !answer.data.ok) {
      showError(`Mapping stopped: ${answer.ok ? answer.data.error.message : answer.error}.`);
      state.stage = "workflow";
      render();
      return;
    }
    state.topo = answer.data;
    for (let step = 1; step <= STEPS.length; step += 1) {
      state.step = step;
      render();
      await wait(450);
      if (run !== state.run) return;
    }
    state.stage = "mapped";
    render();
  }

  // ---- Derived views ----

  /** Columns of service names by call depth from the entry service; without calls, one column. */
  function layout(wf) {
    const names = wf.services.map((s) => s.service);
    const depth = {};
    if (wf.entry && names.includes(wf.entry)) {
      depth[wf.entry] = 0;
      const queue = [wf.entry];
      while (queue.length) {
        const from = queue.shift();
        wf.calls.filter((c) => c.caller === from && depth[c.callee] === undefined && names.includes(c.callee)).forEach((c) => {
          depth[c.callee] = depth[from] + 1;
          queue.push(c.callee);
        });
      }
    }
    const fallback = wf.entry ? 1 : 0;
    names.forEach((n) => { if (depth[n] === undefined) depth[n] = fallback; });
    const columns = [];
    names.forEach((n) => { (columns[depth[n]] = columns[depth[n]] || []).push(n); });
    return { depth, columns: columns.filter(Boolean) };
  }

  const role = (name) => (state.current.services.find((s) => s.service === name) || {}).role;
  const colour = (name) => `c${state.current.services.findIndex((s) => s.service === name) % 8}`;
  const placement = (name) => (state.topo ? state.topo.services.find((s) => s.service === name) : null);
  const placed = () => state.topo && state.step >= PLACED;

  function nodes() {
    if (!state.topo) return [];
    const used = new Set(state.current.services.flatMap((s) => (placement(s.service) || { pods: [] }).pods.map((p) => p.node)));
    // Workers first; a control-plane node is shown only when a workflow pod runs on it.
    return state.topo.nodes.filter((n) => !n.controlPlane || used.has(n.name));
  }

  function select(name) {
    state.selected = state.selected === name ? null : name;
    render();
  }

  // ---- Shared pieces ----

  function renderPicker() {
    const picker = $("map-picker");
    picker.replaceChildren(...state.choices.map((choice) => {
      const b = el("button", "pick-chip");
      b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("aria-checked", String(state.current === choice));
      b.append(el("span", `chip ${choice.source === "observed" ? "chip-observed" : ""}`, choice.source === "observed" ? "Observed" : "Declared"),
        el("span", "pick-name", choice.name));
      b.addEventListener("click", () => { choose(choice); renderPicker(); });
      return b;
    }));
  }

  function renderStages() {
    const order = ["workflow", "mapping", "mapped"];
    const at = order.indexOf(state.stage);
    $("stages").querySelectorAll("li").forEach((li, i) => {
      li.className = i < at || state.stage === "mapped" ? "done" : i === at ? "active" : "";
    });
  }

  function renderSteps(id) {
    const box = $(id);
    if (state.stage === "workflow") { box.replaceChildren(); return; }
    box.replaceChildren(...STEPS.map((text, i) => {
      const status = state.step > i ? "done" : state.step === i ? "active" : "";
      const item = el("span", `step ${status}`);
      item.append(el("span", "step-dot"), document.createTextNode(text));
      return item;
    }));
  }

  function renderDetail() {
    const name = state.selected;
    if (!name) { $("map-detail").textContent = state.stage === "mapped" ? "Select a service to see where it runs." : ""; return; }
    const p = placement(name);
    const parts = [name, role(name) === "required" ? "Required" : "Optional"];
    if (!state.topo) parts.push("not mapped yet");
    else if (!p) parts.push("no Service with a selector in the cluster");
    else {
      const ready = p.pods.filter((x) => x.ready).length;
      parts.push(`${ready} of ${p.pods.length} pods ready`, FINDING[p.concentration](Object.keys(p.readyPerNode).length));
    }
    $("map-detail").textContent = parts.join(" · ");
  }

  // ---- Variant A: cascade (graph above, nodes below) ----

  const BOX = { w: 172, h: 64, col: 236, row: 92, pad: 20 };

  function drawGraph(target, wf) {
    const { depth, columns } = layout(wf);
    const at = {};
    columns.forEach((names, c) => names.forEach((n, r) => { at[n] = { x: BOX.pad + c * BOX.col, y: BOX.pad + r * BOX.row }; }));
    const width = BOX.pad * 2 + (columns.length - 1) * BOX.col + BOX.w;
    const height = BOX.pad * 2 + (Math.max(...columns.map((c) => c.length)) - 1) * BOX.row + BOX.h;
    target.setAttribute("viewBox", `0 0 ${width} ${height}`);
    target.style.maxWidth = `${width}px`;
    target.replaceChildren();
    const defs = svg("defs", {}, target);
    const marker = svg("marker", { id: `${target.id}-arrow`, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto" }, defs);
    svg("path", { d: "M0 0 10 5 0 10z", class: "arrow-head" }, marker);
    wf.calls.forEach((c) => {
      if (!at[c.caller] || !at[c.callee]) return;
      const a = at[c.caller], b = at[c.callee];
      const x1 = a.x + BOX.w, y1 = a.y + BOX.h / 2, x2 = b.x - 4, y2 = b.y + BOX.h / 2;
      const bend = Math.max(40, (x2 - x1) / 2);
      const path = svg("path", {
        d: `M${x1} ${y1} C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`,
        class: `call ${role(c.callee) === "optional" ? "call-optional" : ""}`, "marker-end": `url(#${target.id}-arrow)`,
      }, target);
      svg("title", {}, path).textContent = `${c.caller} → ${c.callee} · in ${c.requests} requests`;
    });
    wf.services.forEach((s) => {
      const { x, y } = at[s.service];
      const p = placement(s.service);
      const g = svg("g", {
        class: `svc ${colour(s.service)} ${s.role}${state.selected === s.service ? " selected" : ""}`,
        transform: `translate(${x} ${y})`, tabindex: 0, role: "button", "aria-label": `${s.service}, ${s.role}`,
      }, target);
      svg("rect", { width: BOX.w, height: BOX.h, rx: 10, class: "svc-box" }, g);
      svg("rect", { width: 4, height: BOX.h - 20, x: 0, y: 10, rx: 2, class: "svc-stripe" }, g);
      label(g, 16, 26, s.service.length > 18 ? `${s.service.slice(0, 17)}…` : s.service, "svc-name");
      label(g, 16, 46, depth[s.service] === 0 && wf.entry ? `${s.role} · entry` : s.role, "svc-role");
      if (p && placed()) {
        const ready = p.pods.filter((x) => x.ready).length;
        const badge = svg("g", { class: `badge f-${p.concentration}`, transform: `translate(${BOX.w - 44} 12)` }, g);
        svg("rect", { width: 34, height: 20, rx: 10 }, badge);
        label(badge, 17, 14, String(ready), "badge-text");
        svg("title", {}, badge).textContent = FINDING[p.concentration](Object.keys(p.readyPerNode).length);
      }
      g.addEventListener("click", () => select(s.service));
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(s.service); } });
    });
  }

  function renderNodeRow() {
    const row = $("a-nodes");
    if (state.stage === "workflow") { row.replaceChildren(); return; }
    const list = nodes();
    const cards = (list.length ? list : [{ name: "…", ready: null, skeleton: true }, { name: "…", skeleton: true }, { name: "…", skeleton: true }]).map((n) => {
      const card = el("div", `node-card${n.skeleton ? " skeleton" : ""}${n.ready === false ? " node-down" : ""}`);
      const head = el("div", "node-head");
      head.append(el("span", `node-dot${n.ready ? " ok" : ""}`), el("span", "node-name", n.name));
      if (n.controlPlane) head.append(el("span", "chip chip-muted", "control plane"));
      card.append(head);
      const pods = el("div", "pod-chips");
      if (placed()) {
        state.current.services.forEach((s) => {
          const p = placement(s.service);
          (p ? p.pods : []).filter((x) => x.node === n.name).forEach((x) => {
            const chip = el("button", `pod-chip ${colour(s.service)}${x.ready ? "" : " not-ready"}${state.selected && state.selected !== s.service ? " dim" : ""}`, s.service);
            chip.type = "button";
            chip.title = `${x.name}${x.workload ? ` · ${x.workload}` : ""}${x.ready ? "" : " · not ready"}`;
            chip.addEventListener("click", () => select(s.service));
            pods.append(chip);
          });
        });
        if (!pods.children.length) pods.append(el("span", "muted small", "No workflow pod"));
      }
      card.append(pods);
      return card;
    });
    row.replaceChildren(...cards);
  }

  // ---- Variant B: layers (services in call order above, pods inside their nodes below) ----

  const L = { pad: 32, svcW: 150, svcH: 50, svcY: 64, nodeY: 236, nodeW: 176, podH: 28, podGap: 8, nodeGap: 28 };

  function verdict(p) {
    const ready = p.pods.filter((x) => x.ready).length;
    const spread = Object.keys(p.readyPerNode).length;
    return {
      spread: `${ready} pods · ${spread} nodes`, concentrated: `${ready} pods · all on 1 node`,
      single: "Only 1 pod", none: "No ready pod",
    }[p.concentration];
  }

  function renderLayers() {
    const canvas = $("b-canvas");
    const wf = state.current;
    const { depth } = layout(wf);
    const order = [...wf.services].sort((a, b) => depth[a.service] - depth[b.service]).map((s) => s.service);
    const index = Object.fromEntries(order.map((n, i) => [n, i]));
    const showNodes = state.topo && state.step >= PLACED;
    const finished = state.stage === "mapped";

    // Nodes ordered by the mean position of the services they host, so links cross as little as possible.
    const hosted = (n) => order.flatMap((name) => (placement(name) || { pods: [] }).pods
      .filter((x) => x.node === n.name).map((x) => ({ ...x, service: name })));
    const nodeList = showNodes ? nodes().map((n) => ({ ...n, pods: hosted(n) })) : [];
    const centre = (n) => (n.pods.length ? n.pods.reduce((sum, x) => sum + index[x.service], 0) / n.pods.length : order.length);
    nodeList.sort((a, b) => centre(a) - centre(b));

    const nodesWidth = nodeList.length * L.nodeW + Math.max(0, nodeList.length - 1) * L.nodeGap;
    const svcStep = L.svcW + 56;
    const svcWidth = order.length * svcStep - 56;
    const width = Math.max(720, nodesWidth, svcWidth) + L.pad * 2;
    const tallest = Math.max(1, ...nodeList.map((n) => n.pods.length));
    const height = L.nodeY + 52 + tallest * (L.podH + L.podGap) + L.pad;
    canvas.setAttribute("viewBox", `0 0 ${width} ${height}`);
    canvas.style.maxWidth = `${width}px`;
    canvas.replaceChildren();

    const defs = svg("defs", {}, canvas);
    ["req", "opt"].forEach((kind) => {
      const m = svg("marker", { id: `b-arrow-${kind}`, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 8, markerHeight: 8, orient: "auto" }, defs);
      svg("path", { d: "M0 0 10 5 0 10z", class: kind === "req" ? "arrow-head" : "arrow-head-opt" }, m);
    });

    label(canvas, L.pad, 22, "WORKFLOW", "band-label");
    label(canvas, L.pad, L.nodeY - 18, "WORKER NODES", "band-label");

    const svcLeft = (width - svcWidth) / 2;
    const sx = (name) => svcLeft + index[name] * svcStep;
    const dim = (name) => (state.selected && state.selected !== name ? " dim" : "");

    // Calls: a straight arrow between neighbours, an arc over the row otherwise.
    wf.calls.forEach((c) => {
      if (index[c.caller] === undefined || index[c.callee] === undefined) return;
      const optional = role(c.callee) === "optional";
      const attrs = { class: `call${optional ? " call-optional" : ""}`, "marker-end": `url(#b-arrow-${optional ? "opt" : "req"})` };
      const a = sx(c.caller), b = sx(c.callee), y = L.svcY + L.svcH / 2;
      if (Math.abs(index[c.callee] - index[c.caller]) === 1) {
        const [x1, x2] = b > a ? [a + L.svcW, b - 3] : [a, b + L.svcW + 3];
        svg("line", { x1, y1: y, x2, y2: y, ...attrs }, canvas);
      } else {
        const x1 = a + L.svcW / 2, x2 = b + L.svcW / 2, top = L.svcY - 10 - Math.abs(x2 - x1) / 8;
        svg("path", { d: `M${x1} ${L.svcY} C${x1} ${top} ${x2} ${top} ${x2} ${L.svcY - 3}`, ...attrs }, canvas);
      }
    });

    // Links from each service to its pods, drawn once the pods are on their nodes.
    const podAt = {};
    let x = (width - nodesWidth) / 2;
    nodeList.forEach((n) => {
      n.x = x;
      n.pods.forEach((p, i) => { podAt[p.name] = { x: x + 14, y: L.nodeY + 44 + i * (L.podH + L.podGap) }; });
      x += L.nodeW + L.nodeGap;
    });
    nodeList.forEach((n) => n.pods.forEach((p) => {
      const from = { x: sx(p.service) + L.svcW / 2, y: L.svcY + L.svcH + (finished ? 26 : 8) };
      const to = { x: podAt[p.name].x + (L.nodeW - 28) / 2, y: podAt[p.name].y };
      const mid = (from.y + to.y) / 2;
      svg("path", { d: `M${from.x} ${from.y} C${from.x} ${mid} ${to.x} ${mid} ${to.x} ${to.y}`,
        class: `link ${colour(p.service)}${dim(p.service)}`, pathLength: 1 }, canvas);
    }));

    // Services.
    order.forEach((name) => {
      const p = placement(name);
      const g = svg("g", { class: `svc-pill ${colour(name)} ${role(name)}${state.selected === name ? " selected" : ""}${dim(name)}`,
        transform: `translate(${sx(name)} ${L.svcY})`, tabindex: 0, role: "button", "aria-label": `${name}, ${role(name)}` }, canvas);
      svg("rect", { width: L.svcW, height: L.svcH, rx: 12 }, g);
      svg("circle", { cx: 18, cy: L.svcH / 2, r: 5, class: "pill-dot" }, g);
      label(g, 32, 22, name.length > 14 ? `${name.slice(0, 13)}…` : name, "pill-name");
      label(g, 32, 38, depth[name] === 0 && wf.entry ? `${role(name)} · entry` : role(name), "pill-role");
      if (p && state.step >= 1) {
        const text = finished ? verdict(p) : `${p.pods.length} pod${p.pods.length === 1 ? "" : "s"}`;
        label(g, L.svcW / 2, L.svcH + 18, text, `verdict${finished ? ` f-${p.concentration}` : ""}`);
      } else if (state.topo && !p) {
        label(g, L.svcW / 2, L.svcH + 18, "Not in the cluster", "verdict f-none");
      }
      g.addEventListener("click", () => select(name));
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(name); } });
    });

    // Nodes with their pods inside, or a placeholder while mapping.
    if (!showNodes) {
      const box = svg("g", { class: "node-placeholder" }, canvas);
      svg("rect", { x: L.pad, y: L.nodeY, width: width - L.pad * 2, height: height - L.nodeY - L.pad, rx: 14 }, box);
      label(box, width / 2, L.nodeY + (height - L.nodeY - L.pad) / 2 + 5,
        state.stage === "workflow" ? "Nodes appear when mapping starts" : `${STEPS[Math.min(state.step, STEPS.length - 1)]}…`, "placeholder-text");
      return;
    }
    nodeList.forEach((n) => {
      const g = svg("g", { class: `node-lane${n.ready === false ? " node-down" : ""}`, transform: `translate(${n.x} ${L.nodeY})` }, canvas);
      svg("rect", { width: L.nodeW, height: 52 + Math.max(1, n.pods.length) * (L.podH + L.podGap) - L.podGap + 8, rx: 14, class: "lane-box" }, g);
      svg("circle", { cx: 18, cy: 22, r: 4, class: n.ready ? "lane-dot ok" : "lane-dot" }, g);
      label(g, 30, 26, n.name.length > 17 ? `${n.name.slice(0, 16)}…` : n.name, "lane-name");
      svg("title", {}, g).textContent = `${n.name}${n.controlPlane ? " · control plane" : ""}${n.ready === false ? " · not ready" : ""}`;
      if (!n.pods.length) label(g, L.nodeW / 2, 66, "no workflow pod", "lane-empty");
      n.pods.forEach((p, i) => {
        const pod = svg("g", { class: `pod-box ${colour(p.service)}${p.ready ? "" : " not-ready"}${dim(p.service)}`,
          transform: `translate(14 ${44 + i * (L.podH + L.podGap)})` }, g);
        svg("rect", { width: L.nodeW - 28, height: L.podH, rx: 7 }, pod);
        label(pod, 12, 18, p.service.length > 15 ? `${p.service.slice(0, 14)}…` : p.service, "pod-name");
        svg("title", {}, pod).textContent = `${p.name}${p.workload ? ` · ${p.workload}` : ""}${p.ready ? "" : " · not ready"}`;
        pod.addEventListener("click", () => select(p.service));
      });
    });
  }

  // ---- Variant C: matrix (chain beside a services × nodes grid) ----

  function renderMatrix() {
    const wf = state.current;
    const { depth } = layout(wf);
    const ordered = [...wf.services].sort((a, b) => depth[a.service] - depth[b.service]);
    $("c-chain").replaceChildren(...ordered.map((s) => {
      const li = el("li", `chain-item ${colour(s.service)} ${s.role}${state.selected === s.service ? " selected" : ""}`);
      li.style.setProperty("--depth", depth[s.service]);
      const b = el("button", "chain-button");
      b.type = "button";
      b.append(el("span", "chain-dot"), el("span", "chain-name", s.service), el("span", "chain-role", s.role));
      b.addEventListener("click", () => select(s.service));
      li.append(b);
      return li;
    }));

    const table = $("c-matrix");
    table.replaceChildren();
    if (state.stage === "workflow") return;
    const list = nodes();
    const head = table.createTHead().insertRow();
    head.append(el("th", null, ""));
    (list.length ? list : [{ name: "…" }, { name: "…" }, { name: "…" }]).forEach((n) => {
      const th = el("th", n.ready === false ? "node-down" : "", n.name);
      th.scope = "col";
      head.append(th);
    });
    head.append(el("th", null, ""));
    const body = table.createTBody();
    ordered.forEach((s) => {
      const p = placement(s.service);
      const row = body.insertRow();
      row.className = `${colour(s.service)}${state.selected === s.service ? " selected" : ""}${state.selected && state.selected !== s.service ? " dim" : ""}`;
      const th = el("th", "row-head", s.service);
      th.scope = "row";
      row.append(th);
      (list.length ? list : [{}, {}, {}]).forEach((n) => {
        const td = row.insertCell();
        if (!placed() || !p) { td.className = "cell-wait"; return; }
        p.pods.filter((x) => x.node === n.name).forEach((x) => {
          const sq = el("span", `replica${x.ready ? "" : " not-ready"}`);
          sq.title = x.name;
          td.append(sq);
        });
      });
      const end = row.insertCell();
      end.className = "row-finding";
      if (state.stage === "mapped") {
        end.append(p ? el("span", `finding f-${p.concentration}`, FINDING[p.concentration](Object.keys(p.readyPerNode).length))
          : el("span", "finding f-none", "Not in the cluster"));
      }
      row.addEventListener("click", () => select(s.service));
    });
  }

  function render() {
    if (!state.current) return;
    $("map-title").textContent = state.current.name;
    $("map-app").textContent = `${state.current.namespace} · ${state.current.calls.length ? `${state.current.calls.length} calls from traces` : "calls not recorded"}`;
    renderStages();
    ["a-steps", "b-steps", "c-steps"].forEach(renderSteps);
    drawGraph($("a-graph"), state.current);
    renderNodeRow();
    renderLayers();
    renderMatrix();
    renderDetail();
  }

  loadChoices();
})();
