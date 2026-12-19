/*
 * Workflow builder: compose a declared workflow from the application's services and its other saved
 * workflows (sub-workflows), on a canvas.
 *
 * Parts come from the palette (click, or drag onto the canvas); a part's role pill switches it between
 * required and optional; services ticked on the canvas can be turned into a new sub-workflow in place.
 * "What if" judges the workflow, level by level, with the service under the pointer down: the same rule
 * the backend uses (a required part that fails fails the workflow, any other failed part reduces it).
 * Only the backend's checks count: it reads the cluster again and refuses loops and unknown parts.
 */
(function () {
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  const DRAFT = "__draft";
  let data = null;      // the last GET /api/workflows answer
  let opts = {};        // { onClose, reload }
  let draft = null;     // { id, name, namespace, items: [{kind, ref, role, picked}], open: Set, entry }
  let saving = false;
  let focusService = null;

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
  const message = (answer) => (answer.ok
    ? (answer.data.error && answer.data.error.message) || "unknown error"
    : `the backend did not answer (${answer.error})`);
  const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

  // ---- Model ----

  const app = () => data.applications.find((a) => a.namespace === draft.namespace);
  const saved = () => data.workflows.filter((w) => w.namespace === draft.namespace && w.id !== draft.id);
  const byId = () => {
    const map = Object.fromEntries(data.workflows.map((w) => [w.id, w]));
    map[draft.id || DRAFT] = asWorkflow();
    return map;
  };
  function asWorkflow() {
    return {
      id: draft.id || DRAFT, name: draft.name.trim() || "This workflow",
      services: draft.items.filter((i) => i.kind === "service").map((i) => ({ service: i.ref, role: i.role })),
      parts: draft.items.filter((i) => i.kind === "part").map((i) => ({ workflow: i.ref, role: i.role })),
    };
  }

  /** Whether workflow `id` contains `target` at any depth (adding it would loop). */
  function contains(id, target, map, seen = new Set()) {
    if (seen.has(id)) return false;
    seen.add(id);
    const w = map[id];
    return Boolean(w && (w.parts || []).some((p) => p.workflow === target || contains(p.workflow, target, map, seen)));
  }

  /** "fails", "reduced" or "works", with `down` services down, and the sub-workflows that did not work. */
  function judge(w, map, down, depth = 0, trail = []) {
    const states = (w.services || []).map((s) => [down.has(s.service) ? "fails" : "works", s.role]);
    (w.parts || []).forEach((p) => {
      const child = map[p.workflow];
      if (!child || depth > 6) return;
      const r = judge(child, map, down, depth + 1, trail);
      if (r !== "works") trail.push({ name: child.name, state: r, role: p.role, depth: depth + 1 });
      states.push([r, p.role]);
    });
    if (states.some(([s, role]) => s === "fails" && role === "required")) return "fails";
    return states.some(([s]) => s !== "works") ? "reduced" : "works";
  }

  /** Every service the draft needs, through its sub-workflows: service → "required" | "optional". */
  function needs() {
    const map = byId();
    const out = {};
    const walk = (w, required, depth) => {
      (w.services || []).forEach((s) => {
        const r = required && s.role === "required";
        out[s.service] = out[s.service] === "required" || r ? "required" : "optional";
      });
      (w.parts || []).forEach((p) => { if (map[p.workflow] && depth < 6) walk(map[p.workflow], required && p.role === "required", depth + 1); });
    };
    walk(asWorkflow(), true, 0);
    return out;
  }

  function add(kind, ref) {
    if (draft.items.some((i) => i.kind === kind && i.ref === ref)) return;
    draft.items.push({ kind, ref, role: "required", picked: false });
    render();
  }

  // ---- Rendering ----

  function renderPalette() {
    const a = app();
    const used = new Set(draft.items.map((i) => `${i.kind}:${i.ref}`));
    const item = (kind, ref, label, sub, iconId) => {
      const li = el("li");
      const b = el("button", `wb-pal${used.has(`${kind}:${ref}`) ? " wb-pal-used" : ""}`);
      b.type = "button";
      b.draggable = true;
      b.append(icon(iconId), el("span", "wb-pal-name", label));
      if (sub) b.append(el("span", "wb-pal-sub", sub));
      b.title = used.has(`${kind}:${ref}`) ? "Already on the canvas" : "Click or drag onto the canvas";
      b.addEventListener("click", () => add(kind, ref));
      b.addEventListener("dragstart", (e) => { e.dataTransfer.setData("text/plain", JSON.stringify({ kind, ref })); e.dataTransfer.effectAllowed = "copy"; });
      li.append(b);
      return li;
    };
    $("wb-services").replaceChildren(...(a ? a.services.map((s) => item("service", s, s, null, "i-service")) : []));
    const map = byId();
    const self = draft.id || DRAFT;
    const options = saved().filter((w) => !contains(w.id, self, map));
    $("wb-workflows").replaceChildren(...(options.length
      ? options.map((w) => item("part", w.id, w.name, `${w.expanded.length} svc`, "i-flow"))
      : [el("li", "muted small wb-none", "None saved yet")]));
  }

  function roleButton(target, label) {
    const b = el("button", `wb-role wb-role-${target.role}`, target.role === "required" ? "Required" : "Optional");
    b.type = "button";
    b.setAttribute("aria-label", `${label}: ${target.role}. Switch`);
    b.addEventListener("click", () => { target.role = target.role === "required" ? "optional" : "required"; render(); });
    return b;
  }

  function hoverable(node, service) {
    const on = () => { focusService = service; renderWhatIf(); };
    const off = () => { if (focusService === service) { focusService = null; renderWhatIf(); } };
    node.addEventListener("mouseenter", on);
    node.addEventListener("mouseleave", off);
    node.addEventListener("focusin", on);
    node.addEventListener("focusout", off);
  }

  function renderCanvas() {
    const root = $("wb-root");
    root.replaceChildren(icon("i-flow"), el("span", null, draft.name.trim() || "Untitled"));
    const map = byId();
    const items = draft.items.map((it, index) => {
      const li = el("li", `wb-item wb-item-${it.kind} wb-${it.role}`);
      const row = el("div", "wb-item-row");
      if (it.kind === "service") {
        const pick = el("input");
        pick.type = "checkbox";
        pick.checked = it.picked;
        pick.setAttribute("aria-label", `Select ${it.ref} to group`);
        pick.addEventListener("change", () => { it.picked = pick.checked; renderGroupBar(); });
        row.append(pick, icon("i-service"), el("span", "wb-item-name", it.ref));
        hoverable(li, it.ref);
      } else {
        const w = map[it.ref];
        const open = draft.open.has(it.ref);
        const caret = el("button", `wb-caret${open ? " wb-caret-open" : ""}`);
        caret.type = "button";
        caret.setAttribute("aria-expanded", String(open));
        caret.setAttribute("aria-label", `${open ? "Collapse" : "Expand"} ${w ? w.name : "sub-workflow"}`);
        caret.addEventListener("click", () => { open ? draft.open.delete(it.ref) : draft.open.add(it.ref); render(); });
        row.append(caret, icon("i-flow"), el("span", "wb-item-name", w ? w.name : "Removed workflow"),
          el("span", "wb-item-count", w ? `${w.expanded.length}` : ""));
        if (w) row.lastChild.title = `${w.expanded.length} services`;
      }
      row.append(roleButton(it, it.ref));
      const remove = el("button", "icon-button wb-remove");
      remove.type = "button";
      remove.setAttribute("aria-label", "Remove from the workflow");
      remove.append(icon("i-close"));
      remove.addEventListener("click", () => { draft.items.splice(index, 1); render(); });
      row.append(remove);
      li.append(row);
      if (it.kind === "part" && draft.open.has(it.ref) && map[it.ref]) {
        const inner = el("ul", "wb-inner");
        map[it.ref].expanded.forEach((e) => {
          const c = el("li", `wb-chip wb-${e.role}`, e.service);
          c.tabIndex = 0;
          c.title = e.via.length ? `Inside ${e.via.join(" › ")}` : "";
          hoverable(c, e.service);
          inner.append(c);
        });
        li.append(inner);
      }
      return li;
    });
    $("wb-items").replaceChildren(...items);
    $("wb-drop").textContent = draft.items.length ? "Drop to add" : "Drag services or workflows here";
    $("wb-canvas").classList.toggle("wb-empty", !draft.items.length);
    requestAnimationFrame(drawWires);
  }

  function drawWires() {
    const canvas = $("wb-canvas"), wires = $("wb-wires");
    if (!draft || canvas.offsetParent === null) return;
    const box = canvas.getBoundingClientRect();
    const r = $("wb-root").getBoundingClientRect();
    const x0 = r.right - box.left, y0 = r.top + r.height / 2 - box.top;
    wires.setAttribute("width", box.width);
    wires.setAttribute("height", box.height);
    wires.replaceChildren(...[...$("wb-items").children].map((li, i) => {
      const t = li.querySelector(".wb-item-row").getBoundingClientRect();
      const x1 = t.left - box.left, y1 = t.top + t.height / 2 - box.top, mid = (x0 + x1) / 2;
      const path = document.createElementNS(SVG, "path");
      path.setAttribute("d", `M${x0},${y0} C${mid},${y0} ${mid},${y1} ${x1},${y1}`);
      path.setAttribute("class", `wb-wire wb-wire-${draft.items[i].role}`);
      return path;
    }));
  }

  function renderWhatIf() {
    const box = $("wb-whatif");
    const need = needs();
    const names = Object.keys(need);
    if (!focusService) {
      const required = names.filter((n) => need[n] === "required").length;
      const stats = el("div", "wb-stats");
      [[names.length, "services"], [required, "required"], [draft.items.filter((i) => i.kind === "part").length, "sub-workflows"]]
        .forEach(([n, label]) => { const s = el("div"); s.append(el("b", null, String(n)), el("span", "muted small", label)); stats.append(s); });
      box.replaceChildren(stats, el("p", "muted small", names.length ? "Point at a service to see what breaks." : "Add a part to begin."));
      return;
    }
    const map = byId();
    const trail = [];
    const result = judge(asWorkflow(), map, new Set([focusService]), 0, trail);
    const chain = el("ol", "wb-chain");
    const step = (text, state, depth) => {
      const li = el("li", `wb-step wb-step-${state}`);
      li.style.setProperty("--depth", depth);
      li.append(el("span", "wb-dot"), el("span", null, text));
      chain.append(li);
    };
    step(`${focusService} down`, "fails", 0);
    trail.reverse().forEach((t) => step(`${t.name} ${t.state === "fails" ? "fails" : "works with less"}`, t.state, t.depth));
    const verdict = { fails: "fails", reduced: "works with less", works: "keeps working" }[result];
    step(`${draft.name.trim() || "This workflow"} ${verdict}`, result, 0);
    box.replaceChildren(chain);
  }

  function renderGroupBar() {
    const picked = draft.items.filter((i) => i.picked);
    $("wb-group-bar").hidden = !picked.length;
    $("wb-group-count").textContent = `${picked.length} selected`;
    $("wb-group-make").disabled = !$("wb-group-name").value.trim();
  }

  function renderEntry() {
    const a = app();
    const svc = $("wb-entry-service"), port = $("wb-entry-port");
    const none = el("option", null, "Not set");
    none.value = "";
    svc.replaceChildren(none, ...(a ? a.services : []).map((s) => { const o = el("option", null, s); o.value = s; return o; }));
    svc.value = draft.entry.service;
    const ports = (a && a.ports && a.ports[draft.entry.service]) || [];
    port.replaceChildren(...ports.map((p) => { const o = el("option", null, String(p)); o.value = String(p); return o; }));
    if (!ports.includes(Number(draft.entry.port))) draft.entry.port = ports[0] || "";
    port.value = String(draft.entry.port);
    port.disabled = !draft.entry.service;
    $("wb-entry-path").disabled = !draft.entry.service;
    if ($("wb-entry-path").value !== draft.entry.path) $("wb-entry-path").value = draft.entry.path;
    $("wb-entry-summary").textContent = draft.entry.service
      ? `${draft.entry.service}:${draft.entry.port}${draft.entry.path || "/"}` : "needed to test it";
  }

  function render() {
    if (!draft) return;
    const focused = document.activeElement && document.activeElement.id;
    if ($("workflow-name").value !== draft.name) $("workflow-name").value = draft.name;
    const select = $("workflow-namespace");
    select.replaceChildren(...data.applications.map((a) => { const o = el("option", null, a.namespace); o.value = a.namespace; return o; }));
    select.value = draft.namespace;
    select.disabled = Boolean(draft.id) || !data.applications.length;
    $("workflow-part-only").checked = draft.partOnly;
    renderPalette();
    renderCanvas();
    renderWhatIf();
    renderGroupBar();
    renderEntry();
    const roles = draft.items.map((i) => i.role);
    const problem = !draft.name.trim() ? "Add a name"
      : !roles.length ? "Add a part"
      : !roles.includes("required") ? "Mark one part required"
      : "";
    $("workflow-hint").textContent = problem;
    $("workflow-save").disabled = saving || Boolean(problem);
    $("workflow-save").textContent = saving ? "Saving…" : draft.id ? "Save changes" : "Save";
    if (focused && $(focused) && document.activeElement !== $(focused)) $(focused).focus();
  }

  // ---- Actions ----

  function showResult(text) {
    const result = $("workflow-result");
    result.hidden = !text;
    result.className = "fix-result status-failed";
    result.textContent = text || "";
  }

  async function makeGroup() {
    const picked = draft.items.filter((i) => i.picked);
    const name = $("wb-group-name").value.trim();
    if (!picked.length || !name) return;
    const answer = await window.api.post("/api/workflows", {
      name, namespace: draft.namespace, services: picked.map((i) => ({ service: i.ref, role: i.role })), partOnly: true,
    });
    if (!answer.ok || !answer.data.ok) { showResult(capital(message(answer))); return; }
    showResult("");
    const made = answer.data.workflow;
    const role = picked.some((i) => i.role === "required") ? "required" : "optional";
    const at = draft.items.indexOf(picked[0]);
    draft.items = draft.items.filter((i) => !i.picked);
    draft.items.splice(Math.min(at, draft.items.length), 0, { kind: "part", ref: made.id, role, picked: false });
    $("wb-group-name").value = "";
    data = (await opts.reload()) || data;
    render();
  }

  async function save(event) {
    event.preventDefault();
    if (saving) return;
    saving = true;
    showResult("");
    render();
    const w = asWorkflow();
    const body = {
      name: draft.name, namespace: draft.namespace, services: w.services, parts: w.parts, partOnly: draft.partOnly,
      entry: draft.entry.service ? { service: draft.entry.service, port: Number(draft.entry.port), path: draft.entry.path.trim() || "/" } : null,
    };
    const path = draft.id ? `/api/workflows/${encodeURIComponent(draft.id)}/update` : "/api/workflows";
    const answer = await window.api.post(path, body);
    saving = false;
    if (answer.ok && answer.data.ok) { close(true); return; }
    showResult(capital(message(answer)));
    render();
  }

  function close(changed) {
    draft = null;
    focusService = null;
    $("workflow-form-panel").hidden = true;
    if (opts.onClose) opts.onClose(changed);
  }

  /** Open the builder for a new workflow, or for `workflow` (a declared one) to revise it. */
  function open(answer, workflow, options) {
    data = answer;
    opts = options || {};
    const namespace = workflow ? workflow.namespace : (data.applications[0] || {}).namespace || "";
    draft = {
      id: workflow ? workflow.id : null,
      name: workflow ? workflow.name : "",
      namespace,
      items: workflow ? [
        ...workflow.services.map((s) => ({ kind: "service", ref: s.service, role: s.role, picked: false })),
        ...(workflow.parts || []).map((p) => ({ kind: "part", ref: p.workflow, role: p.role, picked: false })),
      ] : [],
      open: new Set(),
      partOnly: Boolean(workflow && workflow.partOnly),
      entry: workflow && workflow.entry
        ? { service: workflow.entry.service, port: workflow.entry.port, path: workflow.entry.path }
        : { service: "", port: "", path: "/" },
    };
    showResult("");
    $("wb-entry").open = Boolean(workflow && !workflow.entry && options && options.entry);
    $("workflow-form-panel").hidden = false;
    render();
    $("workflow-form-panel").scrollIntoView({ block: "nearest" });
    (options && options.entry ? $("wb-entry-service") : $("workflow-name")).focus();
  }

  // ---- Wiring ----

  $("workflow-name").addEventListener("input", (e) => { draft.name = e.target.value; render(); });
  $("workflow-namespace").addEventListener("change", (e) => {
    draft.namespace = e.target.value;
    draft.items = [];
    draft.entry = { service: "", port: "", path: "/" };
    render();
  });
  $("workflow-part-only").addEventListener("change", (e) => { draft.partOnly = e.target.checked; render(); });
  $("workflow-form").addEventListener("submit", save);
  $("workflow-close").addEventListener("click", () => close(false));
  $("wb-all").addEventListener("click", () => { (app() ? app().services : []).forEach((s) => { if (!draft.items.some((i) => i.ref === s)) draft.items.push({ kind: "service", ref: s, role: "required", picked: false }); }); render(); });
  $("wb-group-name").addEventListener("input", renderGroupBar);
  $("wb-group-make").addEventListener("click", makeGroup);
  $("wb-entry-service").addEventListener("change", (e) => { draft.entry.service = e.target.value; draft.entry.port = ""; render(); });
  $("wb-entry-port").addEventListener("change", (e) => { draft.entry.port = Number(e.target.value); render(); });
  $("wb-entry-path").addEventListener("input", (e) => { draft.entry.path = e.target.value; renderEntry(); });

  const canvas = $("wb-canvas");
  canvas.addEventListener("dragover", (e) => { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; canvas.classList.add("wb-over"); });
  canvas.addEventListener("dragleave", (e) => { if (!canvas.contains(e.relatedTarget)) canvas.classList.remove("wb-over"); });
  canvas.addEventListener("drop", (e) => {
    e.preventDefault();
    canvas.classList.remove("wb-over");
    try { const { kind, ref } = JSON.parse(e.dataTransfer.getData("text/plain")); if (kind && ref) add(kind, ref); } catch (_) { /* not ours */ }
  });
  new ResizeObserver(() => { if (draft) drawWires(); }).observe(canvas);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && draft && !$("workflow-form-panel").hidden) close(false); });

  window.workflowBuilder = { open, isOpen: () => Boolean(draft) };
})();
