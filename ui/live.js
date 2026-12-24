/*
 * Live discovery: requests arrive on the left, fly into the group Root-Span Grouping put them in, and the
 * selected group is reviewed on the right (Frequency Classification and Call-Graph Extraction, drawn as a
 * flow). Every grouping and share comes from the server's poll; this page only draws it and keeps the
 * person's unsaved review (name, changed roles). Saving and rejecting go to the server, which rebuilds the
 * workflow from the session's traces.
 */
(function () {
  const POLL_MS = 2000;
  const TRAFFIC_POLL_MS = 1000;
  const TICKER_ROWS = 60;
  const DOTS = 48;         // dots drawn per group; more are counted as "+n"
  const FLY_MAX = 14;      // requests animated per poll; the rest of a burst appear at once
  const SVG = "http://www.w3.org/2000/svg";
  const $ = (id) => document.getElementById(id);
  const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  const pct = (x) => `${Math.round(x * 100)}%`;

  let session = null;       // { id, startedAt, running }
  let last = null;          // last poll answer
  let timer = null;
  let polling = false;
  let visible = false;
  let selected = null;      // group key
  let busy = false;         // a save or reject in flight
  let note = null;          // { key, tone, text } after a save or reject
  const drafts = new Map(); // key → { name, roles: { service: role } } — the person's unsaved review
  const colors = new Map(); // key → colour index, stable for the session
  const groupEls = new Map();
  let trafficTimer = null;
  let traffic = null;
  let exploreTimer = null;
  let exploring = null;     // last explore run

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  function svg(tag, attrs) {
    const node = document.createElementNS(SVG, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, v));
    return node;
  }
  function icon(id) {
    const s = svg("svg", { class: "icon", "aria-hidden": "true" });
    s.append(svg("use", { href: `#${id}` }));
    return s;
  }
  const message = (answer) => (answer.ok
    ? (answer.data.error && answer.data.error.message) || "unknown error"
    : `the backend did not answer (${answer.error})`);
  const colorOf = (key) => {
    if (!colors.has(key)) colors.set(key, [1, 3, 2, 4, 5, 0][colors.size % 6]); // neighbours far apart
    return `var(--wf-${colors.get(key)})`;
  };
  function showError(text) {
    $("live-error").textContent = text || "";
    $("live-error").hidden = !text;
  }

  // "GET /product/{id}" → "Product": a starting point the person can change.
  function suggestName(group) {
    const parts = group.operation.replace(/^[A-Z]+\s+/, "").split("/").filter((p) => p && !p.startsWith("{"));
    const verb = { GET: "View", POST: "Submit", PUT: "Update", PATCH: "Update", DELETE: "Delete" }[group.operation.split(" ")[0]];
    const words = parts.join(" ").replace(/[-_.]/g, " ").trim();
    if (!words) return verb ? `${verb} home page` : group.operation;
    return (verb ? `${verb} ${words}` : words).replace(/^./, (c) => c.toUpperCase()).slice(0, 80);
  }

  // ---- session ----

  async function start() {
    showError("");
    const answer = await window.api.post(`/api/workflows/live/start?namespace=${encodeURIComponent(window.applicationScope.namespace)}`);
    if (!answer.ok || !answer.data.ok) { showError(`Not started: ${message(answer)}.`); return; }
    session = answer.data.session;
    last = null; selected = null; note = null;
    drafts.clear(); colors.clear(); groupEls.clear();
    $("live-ticker").replaceChildren(); $("live-groups").replaceChildren();
    renderHead(); renderReview();
    poll();
  }

  async function stop() {
    if (!session) return;
    await window.api.post(`/api/workflows/live/${session.id}/stop`);
    session.running = false;
    clearTimeout(timer);
    await poll(); // one last read so what is shown matches what was kept
  }

  async function poll() {
    if (!session || polling) return;
    polling = true;
    clearTimeout(timer);
    const answer = await window.api.get(`/api/workflows/live/${session.id}`);
    polling = false;
    if (!answer.ok || !answer.data.ok) {
      showError(`${message(answer)}.`);
      if (answer.ok && answer.data.error && answer.data.error.code === "LIVE_SESSION_UNKNOWN") { session = null; renderHead(); return; }
    } else {
      const data = answer.data;
      showError(data.error ? `Traces could not be read just now: ${data.error.message}. Trying again.` : "");
      session.running = data.session.running;
      last = data;
      apply(data);
    }
    if (session && session.running && visible) timer = setTimeout(poll, POLL_MS);
  }

  // ---- drawing ----

  function renderHead() {
    const running = Boolean(session && session.running);
    const button = $("live-start");
    button.querySelector("span").textContent = running ? "Stop watching" : session ? "Start again" : "Start watching";
    button.classList.toggle("button-primary", !running);
    button.querySelector("use").setAttribute("href", running ? "#i-close" : "#i-traces");
    $("live").classList.toggle("is-live", running);
    const s = last && last.session;
    $("live-n-requests").textContent = s ? s.traces : "—";
    $("live-n-workflows").textContent = last ? last.workflows.filter((g) => !g.rejected).length : "—";
    $("live-n-pending").textContent = s ? s.pending : "—";
    let status = "Watch requests arrive and sort themselves into workflows.";
    if (running) {
      const since = new Date(session.startedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      status = s && s.traces ? `Watching since ${since}. Each request is grouped by the call that started it.`
        : `Watching since ${since}. Waiting for the first request — use your app, or send test traffic.`;
    } else if (session) {
      status = s && s.full ? `Stopped at ${s.maxTraces} requests, the most one session keeps.` : "Stopped. What was seen stays until you start again.";
    }
    $("live-status").textContent = status;
  }

  function apply(data) {
    const known = new Set(groupEls.keys());
    renderGroups(data);
    renderHead();
    const fresh = data.events.slice(-TICKER_ROWS);
    fresh.forEach((event, i) => {
      const row = addTickerRow(event);
      const card = event.workflow && groupEls.get(event.workflow);
      if (!card) return;
      const animate = !reduced() && i >= fresh.length - FLY_MAX && known.has(event.workflow);
      if (animate) setTimeout(() => fly(row, card), (i - Math.max(0, fresh.length - FLY_MAX)) * 110);
      else pulse(card);
    });
    if (data.droppedEvents) {
      const more = el("li", "tick tick-more muted small", `+${data.droppedEvents} more in this burst`);
      $("live-ticker").prepend(more);
    }
    if (!selected) {
      const first = data.workflows.find((g) => !g.rejected && !g.saved);
      if (first) selected = first.key;
    }
    if (!$("live-traffic").hidden) fillTraffic();
    renderReview();
  }

  function addTickerRow(event) {
    const list = $("live-ticker");
    const row = el("li", `tick${event.workflow ? "" : " tick-out"}${event.error ? " tick-error" : ""}`);
    const dot = el("span", "tick-dot");
    if (event.workflow) dot.style.background = colorOf(event.workflow);
    const what = el("div", "tick-what");
    const op = event.operation || (event.reason === "unlinked" ? "Not linked to one application" : "Not a workflow request");
    what.append(el("span", "tick-op", op),
      el("span", "tick-sub muted", event.workflow
        ? `${event.entryService} → ${plural(event.services.length, "service")}`
        : event.reason === "unlinked" ? "its service name matches no single application" : "health, metrics, static file or no application span"));
    const when = el("time", "tick-time muted", event.at ? new Date(event.at).toLocaleTimeString([], { hour12: false }) : "");
    row.append(dot, what, when);
    if (event.error) row.title = "A span of this request failed";
    if (event.workflow) row.addEventListener("click", () => { selected = event.workflow; renderGroups(last); renderReview(); });
    list.prepend(row);
    while (list.children.length > TICKER_ROWS) list.lastElementChild.remove();
    return row;
  }

  // A dot leaves the request's row and lands in its group: the grouping, seen happening.
  function fly(row, card) {
    const from = row.querySelector(".tick-dot").getBoundingClientRect();
    const target = (card.querySelector(".dots .dot:last-child") || card).getBoundingClientRect();
    const dot = el("span", "fly-dot");
    dot.style.background = row.querySelector(".tick-dot").style.background;
    dot.style.left = `${from.left}px`;
    dot.style.top = `${from.top}px`;
    document.body.append(dot);
    const dx = target.left - from.left, dy = target.top - from.top;
    const motion = dot.animate([
      { transform: "translate(0, 0) scale(1)", opacity: 1 },
      { transform: `translate(${dx * 0.5}px, ${dy * 0.5 - 28}px) scale(1.5)`, opacity: 1, offset: 0.55 },
      { transform: `translate(${dx}px, ${dy}px) scale(0.9)`, opacity: 0.2 },
    ], { duration: 620, easing: "cubic-bezier(0.3, 0, 0, 1)" });
    motion.onfinish = () => { dot.remove(); pulse(card); };
  }

  function pulse(card) {
    card.classList.remove("is-hit");
    void card.offsetWidth; // restart the animation
    card.classList.add("is-hit");
  }

  function renderGroups(data) {
    if (!data) return;
    const holder = $("live-groups");
    const active = data.workflows.filter((g) => !g.rejected);
    if (!active.length) {
      groupEls.clear();
      const empty = el("div", "groups-empty");
      const radar = el("span", "empty-radar");
      radar.append(icon("i-tracing"));
      empty.append(radar, el("p", null, session && session.running ? "Waiting for requests…" : "No requests grouped yet"),
        el("p", "muted small", "A group appears for each kind of request that starts a call chain."));
      holder.replaceChildren(empty);
    } else {
      const seen = new Set();
      active.forEach((group, index) => {
        seen.add(group.key);
        let card = groupEls.get(group.key);
        if (!card) {
          card = el("button", "group is-new");
          card.type = "button";
          card.addEventListener("click", () => { selected = card.dataset.key; renderGroups(last); renderReview(); });
          groupEls.set(group.key, card);
        }
        card.dataset.key = group.key;
        fillGroup(card, group, data.minRequests);
        if (holder.children[index] !== card) holder.insertBefore(card, holder.children[index] || null);
      });
      [...groupEls.keys()].forEach((key) => { if (!seen.has(key)) { groupEls.get(key).remove(); groupEls.delete(key); } });
      [...holder.children].forEach((child) => { if (!child.classList.contains("group")) child.remove(); });
    }
    renderRejected(data.workflows.filter((g) => g.rejected));
  }

  function fillGroup(card, group, min) {
    const color = colorOf(group.key);
    card.style.setProperty("--c", color);
    card.classList.toggle("is-selected", group.key === selected);
    card.classList.toggle("is-saved", group.saved);
    card.setAttribute("aria-pressed", String(group.key === selected));
    const head = el("div", "group-head");
    const title = el("div", "group-title");
    title.append(el("span", "group-op", group.operation), el("span", "group-entry muted small", `enters at ${group.entryService}`));
    const count = el("span", "group-count", group.requests);
    head.append(title, count);

    const dots = el("div", "dots");
    for (let i = 0; i < Math.min(group.requests, DOTS); i++) dots.append(el("span", "dot"));
    if (group.requests > DOTS) dots.append(el("span", "dots-more muted small", `+${group.requests - DOTS}`));

    // Frequency Classification, small: one bar per service, full width = every request.
    const bars = el("ul", "share-bars");
    group.services.forEach((s) => {
      const bar = el("li", `share share-${s.role}`);
      bar.title = `${s.service}: in ${s.requests} of ${group.requests} requests (${pct(s.share)}), ${s.role} candidate`;
      const fill = el("span", "share-fill");
      fill.style.width = pct(s.share);
      const track = el("span", "share-track");
      track.append(fill);
      bar.append(el("span", "share-name", s.service), track);
      bars.append(bar);
    });

    const foot = el("div", "group-foot small");
    if (group.saved) foot.append(el("span", "chip chip-saved", "Saved"));
    else if (group.enough) foot.append(el("span", "chip chip-ready", "Ready to review"));
    else {
      const meter = el("span", "collect");
      const track = el("span", "collect-track");
      const fill = el("span", "collect-fill");
      fill.style.width = `${Math.min(100, (group.requests / min) * 100)}%`;
      track.append(fill);
      meter.append(track, el("span", "muted", `Collecting ${group.requests}/${min}`));
      foot.append(meter);
    }
    card.replaceChildren(head, dots, bars, foot);
    card.setAttribute("aria-label", `${group.operation}, ${plural(group.requests, "request")}${group.saved ? ", saved" : ""}`);
  }

  function renderRejected(list) {
    const tray = $("live-rejected");
    tray.hidden = !list.length;
    if (!list.length) { tray.replaceChildren(); return; }
    const head = el("p", "tray-head muted small", `Rejected · ${list.length}`);
    const chips = el("div", "tray-chips");
    list.forEach((g) => {
      const chip = el("button", "tray-chip", g.operation);
      chip.type = "button";
      chip.title = "Restore this suggestion";
      chip.prepend(icon("i-refresh"));
      chip.addEventListener("click", () => decide(g, false));
      chips.append(chip);
    });
    tray.replaceChildren(head, chips);
  }

  // ---- review: Frequency Classification and Call-Graph Extraction as a flow ----

  function layout(group) {
    // Depth = shortest call distance from the entry service; services never seen called go last.
    const depth = new Map([[group.entryService, 0]]);
    const queue = [group.entryService];
    while (queue.length) {
      const at = queue.shift();
      group.calls.filter((c) => c.caller === at).forEach((c) => {
        if (!depth.has(c.callee)) { depth.set(c.callee, depth.get(at) + 1); queue.push(c.callee); }
      });
    }
    const deepest = Math.max(0, ...depth.values());
    group.services.forEach((s) => { if (!depth.has(s.service)) depth.set(s.service, deepest + 1); });
    const columns = [];
    group.services.forEach((s) => { (columns[depth.get(s.service)] ||= []).push(s); });
    return columns.filter(Boolean);
  }

  let reviewDrawn = "";

  function renderReview() {
    const holder = $("live-review");
    const group = last && last.workflows.find((g) => g.key === selected && !g.rejected);
    // Redraw only when something shown changed, so typing a name is not interrupted by each poll.
    const signature = JSON.stringify([group, group && drafts.get(group.key), busy, note, window.innerWidth]);
    if (signature === reviewDrawn && holder.firstChild) return;
    reviewDrawn = signature;
    if (!group) {
      const empty = el("div", "review-empty");
      const art = el("span", "empty-radar empty-flow");
      art.append(icon("i-flow"));
      empty.append(art, el("p", null, "Select a group"), el("p", "muted small", "Name it, check each service's role, then save or reject it."));
      holder.replaceChildren(empty);
      return;
    }
    if (!drafts.has(group.key)) drafts.set(group.key, { name: suggestName(group), roles: {} });
    const draft = drafts.get(group.key);
    const roleOf = (s) => draft.roles[s.service] || s.role;
    const focusedId = document.activeElement && document.activeElement.id;
    const caret = focusedId === "live-review-name" ? [document.activeElement.selectionStart, document.activeElement.selectionEnd] : null;

    const card = el("div", "review");
    card.style.setProperty("--c", colorOf(group.key));

    const name = el("input", "review-name");
    name.id = "live-review-name";
    name.type = "text"; name.maxLength = 80; name.value = draft.name;
    name.setAttribute("aria-label", "Workflow name");
    name.disabled = group.saved;
    name.addEventListener("input", () => {
      draft.name = name.value;
      reviewDrawn = JSON.stringify([group, draft, busy, note, window.innerWidth]);
      updateActions();
    });
    const meta = el("p", "review-meta small");
    meta.append(el("span", "chip chip-observed", "Observed"),
      el("span", "muted", `${group.operation} · ${plural(group.requests, "request")}`));

    // The flow diagram.
    const columns = layout(group);
    const stage = el("div", "flow");
    const wires = svg("svg", { class: "flow-wires", "aria-hidden": "true" });
    stage.append(wires);
    const nodes = new Map();
    columns.forEach((column) => {
      const col = el("div", "flow-col");
      column.forEach((s) => {
        const role = roleOf(s);
        const changed = role !== s.role;
        const node = el("button", `flow-node role-${role}${changed ? " is-changed" : ""}`);
        node.type = "button";
        node.disabled = group.saved;
        const ring = svg("svg", { class: "ring", viewBox: "0 0 36 36", "aria-hidden": "true" });
        ring.append(svg("circle", { cx: 18, cy: 18, r: 15.5, class: "ring-track", pathLength: 100 }),
          svg("circle", { cx: 18, cy: 18, r: 15.5, class: "ring-fill", pathLength: 100, "stroke-dasharray": `${s.share * 100} 100` }));
        const share = el("span", "ring-label", pct(s.share));
        const ringBox = el("span", "ring-box");
        ringBox.append(ring, share);
        const text = el("span", "flow-text");
        text.append(el("span", "flow-name", s.service), el("span", "role-pill", role === "required" ? "Required" : "Optional"));
        node.append(ringBox, text);
        node.title = `${s.service}: in ${s.requests} of ${group.requests} requests. Traces suggest ${s.role}.${s.errors ? ` Failed in ${s.errors}.` : ""} Click to change.`;
        node.setAttribute("aria-label", `${s.service}, ${role}, seen in ${pct(s.share)} of requests. Press to switch.`);
        node.addEventListener("click", () => {
          const next = roleOf(s) === "required" ? "optional" : "required";
          if (next === s.role) delete draft.roles[s.service]; else draft.roles[s.service] = next;
          renderReview();
          const again = $("live-review").querySelector(`[data-service="${CSS.escape(s.service)}"]`);
          if (again) again.focus();
        });
        node.dataset.service = s.service;
        nodes.set(s.service, node);
        col.append(node);
      });
      stage.append(col);
    });

    // What the person changed, against what the traces showed.
    const warnings = el("ul", "review-warnings small");
    group.services.forEach((s) => {
      const role = roleOf(s);
      if (role === s.role) return;
      const missing = group.requests - s.requests;
      const text = role === "required"
        ? `You marked ${s.service} required: it was missing from ${pct(missing / group.requests)} of requests.`
        : `You marked ${s.service} optional: it took part in ${s.share >= 1 ? "every request" : pct(s.share) + " of requests"}.`;
      const item = el("li", null, text);
      item.prepend(icon("i-warning"));
      warnings.append(item);
    });
    if (group.unlinked.length) {
      const item = el("li", "muted", `Also called, but matching no Service of ${group.namespace}: ${group.unlinked.join(", ")}.`);
      warnings.append(item);
    }

    const actions = el("div", "review-actions");
    const reject = el("button", "button", "Reject");
    reject.type = "button"; reject.id = "live-reject";
    reject.addEventListener("click", () => decide(group, true));
    const save = el("button", "button button-primary", "Save workflow");
    save.type = "button"; save.id = "live-save";
    save.addEventListener("click", () => saveGroup(group));
    const hint = el("span", "muted small review-hint");
    hint.id = "live-hint";
    actions.append(hint, reject, save);

    const legend = el("p", "flow-legend muted small", last.requiredShare >= 1
      ? "Ring: share of requests the service was in. In every request suggests required; click a service to change it."
      : `Ring: share of requests the service was in. ${pct(last.requiredShare)} or more suggests required; click a service to change it.`);
    card.append(name, meta, stage, legend, warnings, actions);
    if (note && note.key === group.key) card.append(el("p", `review-note tone-${note.tone} small`, note.text));
    holder.replaceChildren(card);
    if (focusedId && $(focusedId)) $(focusedId).focus();
    if (caret) name.setSelectionRange(...caret);

    function updateActions() {
      const reason = group.saved ? "Saved"
        : !group.enough ? `Collecting ${group.requests} of ${last.minRequests} requests`
        : !draft.name.trim() ? "Add a name"
        : !group.services.some((s) => roleOf(s) === "required") ? "Mark one service as required"
        : "";
      const writes = window.workflowsPage && window.workflowsPage.canWrite();
      save.disabled = busy || Boolean(reason) || !writes;
      reject.disabled = busy || group.saved || !writes;
      hint.textContent = !writes ? "Saving works inside Docker Desktop" : reason;
    }
    updateActions();
    requestAnimationFrame(() => drawWires(stage, wires, group, nodes));
  }

  function drawWires(stage, wires, group, nodes) {
    const box = stage.getBoundingClientRect();
    wires.setAttribute("viewBox", `0 0 ${box.width} ${box.height}`);
    wires.replaceChildren();
    group.calls.forEach((c) => {
      const a = nodes.get(c.caller), b = nodes.get(c.callee);
      if (!a || !b) return;
      const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
      const x1 = ra.right - box.left, y1 = ra.top + ra.height / 2 - box.top;
      const x2 = rb.left - box.left, y2 = rb.top + rb.height / 2 - box.top;
      const back = x2 < x1;
      const mid = back ? Math.max(x1, x2) + 40 : (x1 + x2) / 2;
      const d = back ? `M${x1} ${y1} C${mid} ${y1} ${mid} ${y2} ${x2 + (rb.width)} ${y2}`
        : `M${x1} ${y1} C${mid} ${y1} ${mid} ${y2} ${x2} ${y2}`;
      const path = svg("path", { d, class: "wire", "stroke-width": String(1.2 + 2.4 * (c.requests / group.requests)) });
      const title = svg("title");
      title.textContent = `${c.caller} → ${c.callee}: in ${c.requests} of ${group.requests} requests`;
      path.append(title);
      wires.append(path);
    });
  }

  async function saveGroup(group) {
    const draft = drafts.get(group.key);
    busy = true; renderReview();
    const answer = await window.api.post("/api/workflows/observed", {
      namespace: group.namespace, entryService: group.entryService, operation: group.operation,
      session: session && session.id, name: draft.name, roles: draft.roles,
    });
    busy = false;
    if (answer.ok && answer.data.ok) {
      note = { key: group.key, tone: "ok", text: `Saved as "${answer.data.workflow.name}". Failure impact can use it now.` };
      group.saved = true;
      if (window.workflowsPage) window.workflowsPage.reload();
      if (window.mapPage) window.mapPage.markStale();
    } else {
      note = { key: group.key, tone: "failed", text: `Not saved: ${message(answer)}.` };
    }
    renderGroups(last); renderReview();
  }

  async function decide(group, reject) {
    busy = true; renderReview();
    const body = { namespace: group.namespace, entryService: group.entryService, operation: group.operation };
    const answer = await window.api.post(`/api/workflows/observed/${reject ? "reject" : "restore"}`, body);
    busy = false;
    if (answer.ok && answer.data.ok) {
      group.rejected = reject;
      note = null;
      if (reject && selected === group.key) selected = null;
      if (!reject) selected = group.key;
      if (window.mapPage) window.mapPage.markStale();
    } else {
      showError(`${reject ? "Not rejected" : "Not restored"}: ${message(answer)}.`);
    }
    renderGroups(last); renderHead(); renderReview();
  }

  // ---- test traffic ----

  function trafficTargets() {
    return (last && last.applications) || [];
  }

  async function loadTargets() {
    // Services and their ports come with each live poll, so the form starts a session when none runs.
    if (!trafficTargets().length && !(session && session.running)) await start();
    fillTraffic();
  }

  function fillTraffic() {
    const apps = trafficTargets();
    const svcSel = $("traffic-service"), portSel = $("traffic-port");
    const keep = (sel, values) => {
      const current = sel.value;
      sel.replaceChildren(...values.map((v) => { const o = el("option", null, v); o.value = v; return o; }));
      if (values.includes(current)) sel.value = current;
    };
    const app = apps.find((a) => a.namespace === window.applicationScope.namespace);
    const services = app ? app.services.filter((s) => s.ports.length) : [];
    keep(svcSel, services.map((s) => s.name));
    const service = services.find((s) => s.name === svcSel.value);
    keep(portSel, service ? service.ports.map(String) : []);
    renderExplore();
    const running = traffic && traffic.state === "running";
    $("traffic-send").textContent = running ? "Stop sending" : "Send";
    $("traffic-send").disabled = !running && !service;
  }

  function renderTraffic() {
    const box = $("traffic-progress");
    box.hidden = !traffic;
    if (!traffic) return;
    $("traffic-bar").style.width = `${(traffic.sent / traffic.count) * 100}%`;
    const state = { running: "Sending", done: "Sent", stopped: "Stopped after", failed: "Failed after" }[traffic.state];
    $("traffic-text").textContent = `${state} ${traffic.sent} of ${traffic.count} to ${traffic.target}${traffic.error ? ` — ${traffic.error}` : ""}`;
    $("traffic-codes").replaceChildren(...Object.entries(traffic.statuses).map(([code, n]) =>
      el("span", `code code-${code[0]}xx`, `${code} ×${n}`)));
    fillTraffic();
  }

  async function pollTraffic() {
    clearTimeout(trafficTimer);
    const answer = await window.api.get("/api/workflows/traffic");
    if (answer.ok && answer.data.ok) traffic = answer.data.run?.namespace === window.applicationScope.namespace ? answer.data.run : null;
    renderTraffic();
    if (traffic && traffic.state === "running") trafficTimer = setTimeout(pollTraffic, TRAFFIC_POLL_MS);
  }

  async function sendTraffic(event) {
    event.preventDefault();
    if (traffic && traffic.state === "running") {
      await window.api.post("/api/workflows/traffic/stop");
      return pollTraffic();
    }
    const plan = {
      namespace: window.applicationScope.namespace, service: $("traffic-service").value, port: Number($("traffic-port").value),
      path: $("traffic-path").value.trim() || "/", count: Number($("traffic-count").value) || 0,
    };
    const answer = await window.api.post("/api/workflows/traffic", plan);
    if (!answer.ok || !answer.data.ok) { showError(`Traffic not sent: ${message(answer)}.`); return; }
    showError("");
    traffic = answer.data.run;
    if (!session || !session.running) await watch(); // watch what the traffic produces
    pollTraffic();
  }

  // ---- explore ----

  function renderExplore() {
    const run = exploring;
    const running = Boolean(run && ["probe", "crawl", "journeys"].includes(run.phase));
    $("explore-start").textContent = running ? "Stop exploring" : run ? "Explore again" : "Explore";
    $("explore-start").disabled = !running && !trafficTargets().length;
    $("explore-codes").replaceChildren(...Object.entries((run && run.statuses) || {}).map(([code, n]) =>
      el("span", `code code-${code[0]}xx`, `${code} ×${n}`)));
    if (!run) return;
    const entries = run.entries.map((e) => e.service).join(", ");
    const text = {
      probe: "Looking for the pages each Service answers…",
      crawl: `Following links from ${entries}: ${plural(run.pages.length, "page")} so far…`,
      journeys: `Visiting ${plural(run.pages.length, "page")}: ${run.sent} requests sent.`,
      done: run.error ? run.error : `Done: ${plural(run.pages.length, "page")} from ${entries}, ${run.sent} requests.`,
      stopped: `Stopped after ${run.sent} requests.`,
      failed: `Stopped: ${run.error}`,
    }[run.phase];
    $("explore-text").textContent = text;
  }

  async function pollExplore() {
    clearTimeout(exploreTimer);
    const answer = await window.api.get("/api/workflows/explore");
    if (answer.ok && answer.data.ok) exploring = answer.data.run?.namespace === window.applicationScope.namespace ? answer.data.run : null;
    renderExplore();
    if (exploring && ["probe", "crawl", "journeys"].includes(exploring.phase)) exploreTimer = setTimeout(pollExplore, TRAFFIC_POLL_MS);
  }

  async function explore() {
    if (exploring && ["probe", "crawl", "journeys"].includes(exploring.phase)) {
      await window.api.post("/api/workflows/explore/stop");
      return pollExplore();
    }
    if (!session || !session.running) { const ok = await watch(); if (!ok) return; }
    const answer = await window.api.post("/api/workflows/explore", { namespace: window.applicationScope.namespace, rounds: 10 });
    if (!answer.ok || !answer.data.ok) { showError(`Not explored: ${message(answer)}.`); return; }
    showError("");
    exploring = answer.data.run;
    pollExplore();
  }

  // Start watching: tracing is turned on first (asking once), unless the person says the app sends traces.
  async function watch() {
    showError("");
    const result = await window.tracing.ensureOn();
    if (!result.ok) { showError(`Tracing is not on: ${result.error}.`); return false; }
    await start();
    if (result.namespace) {
      const form = $("live-traffic");
      form.hidden = false;
      $("live-traffic-toggle").setAttribute("aria-expanded", "true");
      fillTraffic();
      renderExplore();
    }
    return true;
  }

  async function unwatch() {
    if (exploring && ["probe", "crawl", "journeys"].includes(exploring.phase)) await window.api.post("/api/workflows/explore/stop");
    await stop();
    if (window.tracing.isOn() && window.tracing.namespace() === window.applicationScope.namespace) await window.tracing.turnOff();
  }

  window.liveBusy = () => Boolean(session?.running || traffic?.state === "running"
    || ["probe", "crawl", "journeys"].includes(exploring?.phase));

  $("live-start").addEventListener("click", () => (session && session.running ? unwatch() : watch()));
  $("explore-start").addEventListener("click", explore);
  $("live-traffic-toggle").addEventListener("click", () => {
    const form = $("live-traffic");
    form.hidden = !form.hidden;
    $("live-traffic-toggle").setAttribute("aria-expanded", String(!form.hidden));
    if (!form.hidden) { loadTargets(); pollTraffic(); pollExplore(); }
  });
  $("traffic-service").addEventListener("change", fillTraffic);
  $("live-traffic").addEventListener("submit", sendTraffic);
  window.addEventListener("resize", () => { if (selected) renderReview(); });

  // Polling runs only while the Discover page is open; the server reads traces only when asked.
  const observer = new MutationObserver(() => {
    const now = !$("view-discover").hidden;
    if (now && window.workflowsPage) window.workflowsPage.reload(); // so Save knows whether writes are allowed
    if (now === visible) return;
    visible = now;
    if (visible) window.tracing.refresh();
    if (visible && session && session.running) poll();
    if (!visible) clearTimeout(timer);
  });
  observer.observe($("view-discover"), { attributes: true, attributeFilter: ["hidden"] });
  visible = !$("view-discover").hidden;
  if (visible && window.workflowsPage) window.workflowsPage.reload();

  renderHead();
  renderGroups({ workflows: [], minRequests: 5 });
  renderReview();
})();
