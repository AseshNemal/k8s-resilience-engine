/*
 * The trace switch on the Discover page: asks once before tracing changes the cluster, shows each step while
 * it turns on or off, and says when it is on. Every state comes from GET /api/tracing; this page only draws it.
 * live.js calls window.tracing.ensureOn() before watching and window.tracing.turnOff() after.
 */
(function () {
  const POLL_MS = 1500;
  const $ = (id) => document.getElementById(id);
  const STEP_ICON = { waiting: "i-skipped", running: "i-refresh", done: "i-ok", failed: "i-failed", skipped: "i-skipped" };
  let info = null;        // last GET /api/tracing answer
  let waiters = [];       // resolve functions waiting for "on" or "off"

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  function icon(id) {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("class", "icon"); s.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", `#${id}`);
    s.append(use);
    return s;
  }
  const failure = (answer) => (answer.ok
    ? (answer.data.error && answer.data.error.message) || "unknown error"
    : `the backend did not answer (${answer.error})`);

  function show(part) {
    $("live-tracing").hidden = !part;
    ["tracing-ask", "tracing-steps", "tracing-state"].forEach((id) => { $(id).hidden = id !== part; });
  }

  async function read() {
    const answer = await window.api.get("/api/tracing");
    if (!answer.ok || !answer.data.ok) throw new Error(failure(answer));
    info = answer.data;
    return info;
  }

  function render() {
    if (!info) return show(null);
    const t = info.tracing;
    if (["turning-on", "turning-off", "removing", "failed"].includes(t.state) && t.operation) {
      const op = t.operation;
      const title = { "turning-on": `Turning tracing on for ${t.namespace || "your application"}…`,
        "turning-off": op.reason === "idle" ? "Nobody watched for a while — turning tracing off…" : "Turning tracing off…",
        removing: "Removing tracing from the cluster…" }[t.state]
        || `Tracing could not be ${op.kind === "on" ? "turned on" : "turned off"}: ${op.error}`;
      $("tracing-steps-title").textContent = title;
      $("tracing-step-list").replaceChildren(...op.steps.map((step) => {
        const li = el("li"); li.dataset.state = step.state;
        li.append(icon(STEP_ICON[step.state] || "i-skipped"), el("span", null, step.label));
        if (step.detail) li.append(el("span", "detail", `· ${step.detail}`));
        return li;
      }));
      if (t.state === "failed") {
        const row = el("li");
        const off = el("button", "button", "Turn off and clean up");
        off.type = "button";
        off.addEventListener("click", () => turnOff());
        row.append(off);
        $("tracing-step-list").append(row);
      }
      return show("tracing-steps");
    }
    if (t.state === "on") {
      const minutes = Math.round((t.idleLimitSeconds || 0) / 60);
      $("tracing-state-text").textContent = `Tracing on · ${t.namespace} · turns off when you stop watching, or after ${minutes} quiet minutes`;
      return show("tracing-state");
    }
    return show(null);
  }

  async function follow() {
    // Poll until no operation runs, then hand the final state to whoever waits.
    for (;;) {
      try { await read(); } catch (error) { render(); break; }
      render();
      const state = info.tracing.state;
      if (!["turning-on", "turning-off", "removing"].includes(state)) break;
      await new Promise((r) => setTimeout(r, POLL_MS));
    }
    const done = waiters; waiters = [];
    done.forEach((resolve) => resolve(info && info.tracing.state));
  }

  function ask() {
    // First time on this cluster, or tracing is off: say what turning it on does, and let the person choose.
    $("tracing-what").replaceChildren(...(info.whatOnDoes || []).map((line) => el("li", null, line)));
    const select = $("tracing-app");
    select.replaceChildren(...info.applications.map((name) => { const o = el("option", null, name); o.value = name; return o; }));
    if (info.tracing.namespace && info.applications.includes(info.tracing.namespace)) select.value = info.tracing.namespace;
    $("tracing-app-field").hidden = info.applications.length < 2;
    $("tracing-on").disabled = !info.canChange || !info.applications.length;
    show("tracing-ask");
    return new Promise((resolve) => {
      const cleanup = () => { $("tracing-on").onclick = null; $("tracing-skip").onclick = null; };
      $("tracing-on").onclick = async () => {
        cleanup();
        const answer = await window.api.post("/api/tracing/on", { namespace: select.value, consent: true });
        if (!answer.ok || !answer.data.ok) { show(null); resolve({ ok: false, error: failure(answer) }); return; }
        waiters.push((state) => resolve(state === "on" ? { ok: true, namespace: select.value }
          : { ok: false, error: (info.tracing.operation && info.tracing.operation.error) || "tracing did not turn on" }));
        follow();
      };
      $("tracing-skip").onclick = () => { cleanup(); show(null); resolve({ ok: true, skipped: true }); };
    });
  }

  // Before watching: tracing on (asking first when needed), or the person says their app already sends traces.
  async function ensureOn() {
    try { await read(); } catch (error) { return { ok: true, skipped: true, error: error.message }; }
    const t = info.tracing;
    if (t.state === "on") { render(); return { ok: true, namespace: t.namespace }; }
    if (["turning-on", "turning-off", "removing"].includes(t.state)) {
      const state = await new Promise((resolve) => { waiters.push(resolve); follow(); });
      if (state === "on") return { ok: true, namespace: info.tracing.namespace };
    }
    if (!info.canChange) return { ok: true, skipped: true };
    return ask();
  }

  async function turnOff() {
    if (!info || !["on", "failed"].includes(info.tracing.state)) { show(null); return; }
    const answer = await window.api.post("/api/tracing/off");
    if (!answer.ok || !answer.data.ok) return;
    await new Promise((resolve) => { waiters.push(resolve); follow(); });
  }

  $("tracing-off").addEventListener("click", () => turnOff());

  window.tracing = {
    ensureOn,
    turnOff,
    isOn: () => Boolean(info && info.tracing.state === "on"),
    namespace: () => info && info.tracing.namespace,
    refresh: async () => { try { await read(); render(); if (info.tracing.operation && info.tracing.operation.state === "running") follow(); } catch (e) { /* shown when used */ } },
  };
})();
