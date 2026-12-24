/*
 * Saved workflows of the connected cluster. Workflows found in traces are on the map (map.js), which saves
 * them through the same API; a workflow is declared or revised in the builder (builder.js).
 *
 * A declared workflow is a person's statement and is always labelled so. "Test" sends a few requests to the
 * workflow's entry and ticks a service only when the traces of those requests show it.
 */
(function () {
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  let data = null;        // last GET /api/workflows answer
  let loading = false;
  let loadAgain = false;
  let removing = null;    // workflow id being confirmed for removal
  const tests = {};       // workflow id → last GET .../test answer
  let testTimer = null;
  const TEST_POLL_MS = 1500;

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

  function button(label, className, onClick) {
    const b = el("button", `button ${className || ""}`.trim(), label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  function showError(text) {
    $("workflows-error").textContent = text || "";
    $("workflows-error").hidden = !text;
  }

  const message = (answer) => (answer.ok
    ? (answer.data.error && answer.data.error.message) || "unknown error"
    : `the backend did not answer (${answer.error})`);
  const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

  async function load() {
    if (loading) { loadAgain = true; return; } // a change during a read is read again afterwards
    loading = true;
    $("workflow-list").setAttribute("aria-busy", "true");
    const answer = await window.api.get("/api/workflows");
    loading = false;
    $("workflow-list").removeAttribute("aria-busy");
    if (!answer.ok || !answer.data.ok) {
      data = null;
      showError(`${capital(message(answer))}. Connect a cluster first.`);
    } else {
      const selected = (item) => item.namespace === window.applicationScope.namespace;
      const applications = answer.data.applications.filter(selected);
      data = applications.length ? { ...answer.data, applications, workflows: answer.data.workflows.filter(selected) } : null;
      showError(data ? "" : "Namespace unavailable. Check the cluster on Connect.");
    }
    render();
    if (loadAgain) { loadAgain = false; await load(); }
    return data;
  }

  // One builder panel serves both pages: it is moved to wherever it is opened.
  const placeBuilder = (host) => {
    const panel = $("workflow-form-panel");
    if (host) host.append(panel); else $("workflow-builder-home").after(panel);
  };

  function openBuilder(workflow, entry) {
    if (!data) return;
    placeBuilder(null);
    window.workflowBuilder.open(data, workflow || null, {
      entry,
      reload: load,
      onClose: async (changed) => { if (changed) await load(); else render(); $("workflow-new").focus(); },
    });
    render();
  }

  // ---- Discover page: build manually ----

  const discoverMode = () => document.querySelector('input[name="discover-mode"]:checked').value;

  function renderDiscover() {
    const build = discoverMode() === "build";
    $("live").hidden = build;
    $("discover-build").hidden = !build;
    $("discover-lead").textContent = build
      ? "Put services on a canvas, mark what each step needs, and save."
      : "Watch requests arrive, see them grouped into workflows, then name, check and save each one.";
    if (!build) return;
    const here = window.workflowBuilder.isOpen() && $("discover-build-host").contains($("workflow-form-panel"));
    const error = !data ? "Connect a cluster first." : !data.writesAllowed ? "Saving is switched off for this backend." : "";
    $("discover-build-error").textContent = error;
    $("discover-build-error").hidden = !error;
    $("discover-build-idle").hidden = here || Boolean(error);
  }

  function buildHere() {
    if (!data || !data.writesAllowed) return renderDiscover();
    placeBuilder($("discover-build-host"));
    if (!window.workflowBuilder.isOpen()) {
      window.workflowBuilder.open(data, null, {
        reload: load,
        onClose: async (changed) => {
          const name = $("workflow-name").value.trim();
          if (changed) await load(); else render();
          $("discover-build-saved").textContent = changed && name
            ? `Saved “${name}”. Build another, or open it in Workflows to test it.`
            : "Drag services onto a canvas, group them into sub-workflows and see what breaks.";
          renderDiscover();
          $("discover-build-new").focus();
        },
      });
    }
    render();
    renderDiscover();
  }

  document.querySelectorAll('input[name="discover-mode"]').forEach((radio) => radio.addEventListener("change", async () => {
    if (discoverMode() === "build") { if (!data) await load(); buildHere(); } else renderDiscover();
  }));
  $("discover-build-new").addEventListener("click", buildHere);

  // ---- Declared workflows ----

  function workflowCard(workflow) {
    const item = el("li", "workflow");
    const head = el("div", "workflow-head");
    const badge = el("span", "workflow-icon");
    badge.append(icon("i-flow"));
    const title = el("div", "workflow-title");
    const when = new Date(workflow.savedAt).toLocaleDateString(undefined, { month: "short", day: "numeric" });
    const fromTraces = workflow.source === "observed";
    const source = el("span", fromTraces ? "chip chip-observed" : "chip", fromTraces ? "Observed" : "Declared");
    source.title = fromTraces
      ? `Found in ${workflow.evidence.requests} traced requests; roles are candidates`
      : "Stated by you, not observed in traces";
    const meta = el("p", "workflow-meta");
    meta.append(source);
    if (workflow.counted === false) {
      const part = el("span", "chip chip-muted", "Part only");
      part.title = "Counted only inside the workflows that contain it";
      meta.append(part);
    }
    meta.append(el("span", "muted small", `${workflow.namespace} · ${when}`));
    title.append(el("h3", "workflow-name", workflow.name), meta);
    head.append(badge, title);
    if (data.writesAllowed) {
      const actions = el("div", "workflow-actions");
      if (workflow.source === "declared") actions.append(button("Edit", "button-small", () => openBuilder(workflow)));
      const trash = el("button", "icon-button");
      trash.type = "button";
      trash.setAttribute("aria-label", `Remove ${workflow.name}`);
      trash.append(icon("i-trash"));
      trash.addEventListener("click", () => { removing = workflow.id; render(); });
      actions.append(trash);
      head.append(actions);
    }
    item.append(head);

    const deps = el("ul", "deps");
    workflow.services.forEach((s) => {
      const gone = workflow.missing.includes(s.service);
      const dep = el("li", `dep${s.role === "optional" ? " dep-optional" : ""}${gone ? " dep-missing" : ""}`, s.service);
      dep.title = gone ? "No longer in the cluster" : s.role === "required" ? "Required" : "Optional";
      deps.append(dep);
    });
    (workflow.parts || []).forEach((p) => {
      const dep = el("li", `dep dep-sub${p.role === "optional" ? " dep-optional" : ""}`);
      dep.append(icon("i-flow"), document.createTextNode(workflow.partNames[p.workflow] || "Removed workflow"));
      dep.title = `Sub-workflow, ${p.role}`;
      deps.append(dep);
    });
    item.append(deps);
    if (workflow.problem) item.append(el("p", "notice notice-danger small", workflow.problem));
    if (workflow.usedBy && workflow.usedBy.length) {
      item.append(el("p", "muted small workflow-used", `Inside ${workflow.usedBy.map((u) => u.name).join(", ")}`));
    } else if (workflow.counted === false) {
      item.append(el("p", "notice notice-warning small", "Not counted: no workflow contains it."));
    }
    item.append(testBlock(workflow));

    if (removing === workflow.id) {
      const confirm = el("div", "confirm-row");
      confirm.append(el("span", null, "Remove this workflow?"),
        button("Remove", "button-danger", () => remove(workflow.id)),
        button("Cancel", "", () => { removing = null; render(); }));
      item.append(confirm);
    }
    return item;
  }

  async function remove(id) {
    removing = null;
    const answer = await window.api.post(`/api/workflows/${encodeURIComponent(id)}/delete`);
    if (!answer.ok || !answer.data.ok) showError(`Not removed: ${message(answer)}.`);
    await load();
  }

  function renderList() {
    const list = $("workflow-list");
    if (!data) { list.replaceChildren(); return; }
    if (!data.workflows.length) {
      const empty = el("li", "workflow-empty");
      const badge = el("span", "empty-icon");
      badge.append(icon("i-flow"));
      empty.append(badge, el("p", "empty-title", "No workflows yet"), el("p", "muted small", "Pick the services one user action needs."));
      list.replaceChildren(empty);
    } else {
      list.replaceChildren(...data.workflows.map(workflowCard));
    }
    const others = data.otherClusters;
    $("workflow-other").hidden = !others;
    $("workflow-other").textContent = others ? `+${others} on other clusters` : "";
  }

  // ---- Testing a workflow ----

  function testBlock(workflow) {
    const box = el("div", "wtest");
    const t = tests[workflow.id];
    const running = t && t.state === "running";
    const bar = el("div", "wtest-bar");
    if (data.writesAllowed) {
      const label = running ? "Testing…" : t ? "Test again" : "Test";
      const b = button(label, "button-small", () => (workflow.entry ? runTest(workflow) : openBuilder(workflow, true)));
      b.disabled = running || (!workflow.entry && workflow.source !== "declared");
      b.title = workflow.entry ? `Send 5 requests to ${workflow.entry.service}:${workflow.entry.port}${workflow.entry.path}`
        : workflow.source === "declared" ? "Set where it starts first" : "Observed workflows have no entry to call";
      bar.append(b);
    }
    bar.append(el("span", "muted small", workflow.entry
      ? `${workflow.entry.service}:${workflow.entry.port}${workflow.entry.path}` : "No entry set"));
    box.append(bar);
    if (!t) return box;

    const codes = el("span", "wtest-codes");
    Object.entries(t.statuses || {}).forEach(([code, n]) => codes.append(el("span", `code code-${code[0]}xx`, `${code} ×${n}`)));
    const line = el("p", "small wtest-line");
    line.append(el("span", null, `${t.sent}/${t.count} sent`), codes);
    box.append(line);
    if (t.error) box.append(el("p", "small wtest-warn", capital(t.error)));
    if (t.traceError) box.append(el("p", "small wtest-warn", `Traces unreadable: ${t.traceError.message}`));
    else if (t.sent && !t.traced) {
      box.append(el("p", "small wtest-warn", running ? "Waiting for traces…" : "No trace arrived, so no service was observed. Switch on tracing to check services."));
    }
    if (t.traced) {
      const list = el("ul", "wtest-list");
      t.services.forEach((s) => {
        const seen = s.seenIn > 0;
        const li = el("li", `wtest-svc${seen ? " wtest-seen" : ""}${s.role === "optional" ? " wtest-optional" : ""}`);
        li.append(icon(seen ? "i-ok" : "i-skipped"), el("span", null, s.service));
        li.title = `${seen ? `Seen in ${s.seenIn} of ${t.traced} traces` : "Not seen in these traces"} · ${s.role}${s.via.length ? ` · inside ${s.via.join(" › ")}` : ""}`;
        list.append(li);
      });
      box.append(el("p", "muted small", `${t.traced} of ${t.sent} requests traced`), list);
    }
    return box;
  }

  async function runTest(workflow) {
    const answer = await window.api.post(`/api/workflows/${encodeURIComponent(workflow.id)}/test`, { count: 5 });
    if (!answer.ok || !answer.data.ok) { showError(`Not tested: ${message(answer)}.`); return; }
    showError("");
    tests[workflow.id] = { ...answer.data.test, statuses: {}, services: [], traced: 0 };
    render();
    pollTests();
  }

  async function pollTests() {
    clearTimeout(testTimer);
    const ids = Object.keys(tests).filter((id) => tests[id].state === "running" || tests[id].settling > 0);
    for (const id of ids) {
      const answer = await window.api.get(`/api/workflows/${encodeURIComponent(id)}/test`);
      if (answer.ok && answer.data.ok && answer.data.test) {
        const before = tests[id];
        const next = answer.data.test;
        // Spans arrive late: keep reading a few times after the last request before settling on the answer.
        next.settling = next.state === "running" ? 6 : Math.max(0, (before.settling ?? 6) - 1);
        tests[id] = next;
      }
    }
    render();
    if (Object.values(tests).some((t) => t.state === "running" || t.settling > 0)) testTimer = setTimeout(pollTests, TEST_POLL_MS);
  }

  function render() {
    // Redrawing replaces the controls; put keyboard focus back on the one that had it.
    const focused = document.activeElement && document.activeElement.id;
    renderList();
    $("workflow-new").hidden = !data || !data.writesAllowed || window.workflowBuilder.isOpen();
    renderDiscover();
    if (focused && $(focused) && document.activeElement !== $(focused)) $(focused).focus();
  }

  $("workflow-new").addEventListener("click", () => openBuilder(null));

  window.workflowsPage = {
    canWrite: () => Boolean(data && data.writesAllowed),
    reload: load,
    show(focusTracing) {
      load();
      window.mapPage.show();
      if (focusTracing) {
        $("tracing-guide").open = true;
        $("tracing-guide").scrollIntoView({ block: "start" });
      }
    },
  };
})();
