/*
 * Saved workflows of the connected cluster and the form to declare one. Workflows found in traces are on
 * the map (map.js), which saves them through the same API.
 *
 * The form offers only the applications and services the backend has just read from the cluster; the
 * backend checks the declaration again before saving it. A declared workflow is a person's statement and
 * is always labelled so.
 */
(function () {
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  let data = null;        // last GET /api/workflows answer
  let loading = false;
  let loadAgain = false;
  let saving = false;
  let formOpen = false;
  let removing = null;    // workflow id being confirmed for removal
  const draft = { name: "", namespace: "", roles: {} }; // roles: service → "required" | "optional"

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
      data = answer.data;
      showError("");
      const namespaces = data.applications.map((a) => a.namespace);
      if (!namespaces.includes(draft.namespace)) { draft.namespace = namespaces[0] || ""; draft.roles = {}; }
    }
    render();
    if (loadAgain) { loadAgain = false; await load(); }
  }

  function openForm(open) {
    formOpen = open;
    $("workflow-result").hidden = true;
    render();
    if (open) $("workflow-name").focus();
    else $("workflow-new").focus();
  }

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
    meta.append(source, el("span", "muted small", `${workflow.namespace} · ${when}`));
    title.append(el("h3", "workflow-name", workflow.name), meta);
    head.append(badge, title);
    if (data.writesAllowed) {
      const trash = el("button", "icon-button");
      trash.type = "button";
      trash.setAttribute("aria-label", `Remove ${workflow.name}`);
      trash.append(icon("i-trash"));
      trash.addEventListener("click", () => { removing = workflow.id; render(); });
      head.append(trash);
    }
    item.append(head);

    const deps = el("ul", "deps");
    workflow.services.forEach((s) => {
      const gone = workflow.missing.includes(s.service);
      const dep = el("li", `dep${s.role === "optional" ? " dep-optional" : ""}${gone ? " dep-missing" : ""}`, s.service);
      dep.title = gone ? "No longer in the cluster" : s.role === "required" ? "Required" : "Optional";
      deps.append(dep);
    });
    item.append(deps);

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

  // ---- Declare form ----

  function renderForm() {
    $("workflow-new").hidden = !data || !data.writesAllowed || formOpen;
    $("workflow-form-panel").hidden = !data || !formOpen;
    if (!data || !formOpen) return;

    const apps = data.applications;
    if ($("workflow-name").value !== draft.name) $("workflow-name").value = draft.name;
    const select = $("workflow-namespace");
    select.replaceChildren(...apps.map((a) => {
      const option = el("option", null, a.namespace);
      option.value = a.namespace;
      return option;
    }));
    select.value = draft.namespace;
    select.disabled = !apps.length;

    const app = apps.find((a) => a.namespace === draft.namespace);
    const rows = $("workflow-services");
    if (!app) {
      rows.replaceChildren(el("li", "muted", "No application found."));
    } else {
      rows.replaceChildren(...app.services.map((service) => {
        const role = draft.roles[service];
        const row = el("li", `pick${role ? " pick-on" : ""}`);
        const id = `pick-${service}`;
        const box = el("input");
        box.type = "checkbox"; box.id = id; box.checked = Boolean(role);
        box.addEventListener("change", () => {
          if (box.checked) draft.roles[service] = "required"; else delete draft.roles[service];
          render();
        });
        const label = el("label", "service-name pick-name", service);
        label.htmlFor = id;
        label.title = service;
        const roles = el("div", "segmented");
        roles.setAttribute("role", "radiogroup");
        roles.setAttribute("aria-label", `Role of ${service}`);
        ["required", "optional"].forEach((value) => {
          const choice = el("label", "segment");
          const radio = el("input");
          radio.type = "radio"; radio.name = `role-${service}`; radio.value = value; radio.id = `role-${service}-${value}`;
          radio.checked = role === value; radio.disabled = !role;
          radio.addEventListener("change", () => { draft.roles[service] = value; render(); });
          choice.append(radio, document.createTextNode(value === "required" ? "Required" : "Optional"));
          roles.append(choice);
        });
        row.append(box, label, roles);
        return row;
      }));
    }

    const roles = Object.values(draft.roles);
    const problem = !draft.name.trim() ? "Add a name"
      : !roles.length ? "Pick services"
      : !roles.includes("required") ? "Mark one as required"
      : "";
    $("workflow-hint").textContent = problem;
    const save = $("workflow-save");
    save.disabled = saving || Boolean(problem);
    save.textContent = saving ? "Saving…" : "Save";
  }

  async function save(event) {
    event.preventDefault();
    if (saving) return;
    saving = true;
    $("workflow-result").hidden = true;
    render();
    const body = {
      name: draft.name,
      namespace: draft.namespace,
      services: Object.entries(draft.roles).map(([service, role]) => ({ service, role })),
    };
    const answer = await window.api.post("/api/workflows", body);
    saving = false;
    if (answer.ok && answer.data.ok) {
      draft.name = ""; draft.roles = {};
      formOpen = false;
      render();
      await load();
      $("workflow-new").focus();
    } else {
      const result = $("workflow-result");
      result.hidden = false;
      result.className = "fix-result status-failed";
      result.textContent = capital(message(answer));
      render();
    }
  }

  function render() {
    // Redrawing replaces the controls; put keyboard focus back on the one that had it.
    const focused = document.activeElement && document.activeElement.id;
    renderList();
    renderForm();
    if (focused && $(focused) && document.activeElement !== $(focused)) $(focused).focus();
  }

  $("workflow-name").addEventListener("input", (event) => { draft.name = event.target.value; renderForm(); });
  $("workflow-namespace").addEventListener("change", (event) => { draft.namespace = event.target.value; draft.roles = {}; render(); });
  $("workflow-form").addEventListener("submit", save);
  $("workflow-new").addEventListener("click", () => openForm(true));
  $("workflow-close").addEventListener("click", () => openForm(false));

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
