/*
 * Page switching (Connect / Workflows / Settings) and the Settings view: the status of each part of v2 and the
 * actions that fix the usual problems. Actions that write (to the cluster or the backend) ask first.
 * This page is served by Docker Desktop, not by the backend, so it still opens when the backend is down.
 */
(function () {
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  const dd = window.ddClient;
  const inExtension = Boolean(dd && dd.extension && dd.extension.host);
  let confirming = null;
  let running = null;
  const results = {}; // action id → [status, text]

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

  function button(label, className, onClick, disabled) {
    const b = el("button", `button ${className}`, label);
    b.type = "button";
    b.disabled = Boolean(disabled);
    b.addEventListener("click", onClick);
    return b;
  }

  const time = (iso) => (iso ? new Date(iso).toLocaleString() : "unknown");
  const MARKS = { ok: "i-ok", warning: "i-warning", missing: "i-failed", failed: "i-failed", skipped: "i-skipped", running: "i-refresh" };

  // ---- Page switching ----

  function showView() {
    let view = { "#settings": "settings", "#discover": "discover", "#workflows": "workflows", "#tracing": "workflows", "#impact": "impact", "#recommend": "recommend", "#validate": "validate" }[location.hash] || "connect";
    const scope = window.applicationScope;
    if (view !== "connect" && view !== "settings") {
      if (!scope.namespace) view = "connect";
      else scope.enter();
    }
    $("active-namespace").hidden = view === "connect" || !scope.namespace;
    $("active-namespace").textContent = `Namespace · ${scope.namespace}`;
    ["connect", "discover", "workflows", "impact", "recommend", "validate", "settings"].forEach((name) => { $(`view-${name}`).hidden = view !== name; });
    $("connect-actions").hidden = view !== "connect";
    document.querySelectorAll(".tab").forEach((tab) => {
      if (tab.dataset.view === view) tab.setAttribute("aria-current", "page");
      else tab.removeAttribute("aria-current");
    });
    if (view === "settings") refresh();
    if (view === "workflows" && window.workflowsPage) window.workflowsPage.show(location.hash === "#tracing");
    if (view === "impact" && window.impactPage) window.impactPage.show();
    if (view === "recommend" && window.recommendPage) window.recommendPage.show();
    if (view === "validate" && window.validatePage) window.validatePage.show();
  }

  // ---- Status ----

  function row(status, title, detail, label) {
    const item = el("li", `check status-${status}`);
    const box = el("span", "check-mark");
    box.append(icon(MARKS[status] || "i-skipped"));
    const head = el("div", "check-head");
    head.append(el("span", "check-title", title), el("span", "pill", label));
    item.append(box, head, el("p", "check-detail", detail));
    return item;
  }

  async function refresh() {
    $("health").replaceChildren(row("running", "Backend", "Asking the backend…", "Checking…"));
    const [status, latest, helper] = await Promise.all([
      window.api.get("/api/settings/status"),
      window.api.get("/api/connect/latest"),
      inExtension && window.clusterPicker ? window.clusterPicker.list() : Promise.resolve(null),
    ]);
    const rows = [];
    const up = status.ok && status.data.ok;
    $("reinstall").classList.toggle("panel-alert", !up);

    if (up) {
      const b = status.data.backend;
      rows.push(row("ok", "Backend", `Version ${b.version} · running since ${time(b.startedAt)}`, "Answers"));
    } else {
      rows.push(row("failed", "Backend", `It did not answer (${status.ok ? "unexpected answer" : status.error}). Restart it below; if that does not help, reinstall.`, "Not answering"));
    }

    if (up && !status.data.backend.writesAllowed) {
      rows.push(row("skipped", "Cluster access", "Development mode: the backend reads the developer's own kubeconfig.", "Browser"));
    } else if (up) {
      const c = status.data.credential;
      const last = JSON.parse(localStorage.getItem("resilience-v2.cluster") || "null");
      if (!c.saved) rows.push(row("warning", "Cluster access", "No cluster is connected. Use Reconnect automatically below, or choose one on the Connect page.", "Not connected"));
      else if (!c.readable) rows.push(row("failed", "Cluster access", "The saved credential cannot be read. Forget the cluster and connect again.", "Damaged"));
      else {
        const expiry = last && last.context === c.context && last.expiresAt ? ` · access until ${time(last.expiresAt)}` : "";
        rows.push(row("ok", "Cluster access", `${c.context} at ${c.server} · saved ${time(c.savedAt)}${expiry}`, "Saved"));
      }
    }

    if (up) {
      const t = status.data.traces;
      rows.push(t.answers
        ? row("ok", "Trace service", `Jaeger at ${t.url} · ${t.services} application service${t.services === 1 ? "" : "s"} recorded`, "Answers")
        : row("failed", "Trace service", `Jaeger at ${t.url}: ${t.error}. Restart the backend; if it stays, reinstall.`, "Not answering"));
    }

    if (!inExtension) rows.push(row("skipped", "Host helper", "Runs only inside Docker Desktop.", "Browser"));
    else if (helper && helper.ok) rows.push(row("ok", "Host helper", `Runs on this computer · finds ${helper.contexts.length} cluster${helper.contexts.length === 1 ? "" : "s"} in the kubeconfig`, "Runs"));
    else rows.push(row("failed", "Host helper", `It did not run (${helper ? helper.error : "not installed"}). Reinstall the extension.`, "Not running"));

    if (latest.ok && latest.data.run) {
      const run = latest.data.run;
      const bad = run.checks.filter((c) => c.status === "failed" || c.status === "missing").map((c) => c.title);
      rows.push(bad.length
        ? row("failed", "Last connection check", `Failed: ${bad.join(", ")}. See the Connect page.`, "Problems")
        : row("ok", "Last connection check", `Passed at ${time(run.finishedAt)}`, "Passed"));
    }
    $("health").replaceChildren(...rows);
  }

  // ---- Actions ----

  async function waitForBackend(seconds) {
    for (let i = 0; i < seconds; i++) {
      await new Promise((r) => setTimeout(r, 1000));
      const health = await window.api.get("/api/health");
      if (health.ok) return true;
    }
    return false;
  }

  async function restartBackend() {
    const answer = await window.api.post("/api/settings/restart");
    if (!answer.ok) return ["failed", `The backend did not answer (${answer.error}). Reinstall the extension.`];
    if (!answer.data.ok) return ["failed", answer.data.error.message];
    return (await waitForBackend(30)) ? ["ok", "The backend restarted."] : ["failed", "The backend did not come back within 30 seconds. Reinstall the extension."];
  }

  async function forgetCluster() {
    const answer = await window.api.post("/api/settings/forget-cluster");
    if (!answer.ok) return ["failed", `The backend did not answer (${answer.error}).`];
    if (!answer.data.ok) return ["failed", answer.data.error.message];
    if (window.clusterPicker) window.clusterPicker.forget();
    if (window.showRun) window.showRun(answer.data.run);
    return ["ok", "The saved credential was deleted. Connect a cluster again when you want."];
  }

  const ACTIONS = [
    {
      id: "reconnect", title: "Reconnect automatically", needsExtension: true, primary: true,
      text: "Creates the full-access account again in your last cluster (or kubectl's current one) and saves a fresh token. Use it when the token has expired or the Cluster check fails.",
      confirm: "This writes to the cluster: it creates or updates the resilience-v2-reader account.",
      async run() {
        const target = await window.clusterPicker.autoTarget();
        if (!target) return ["failed", "No usable cluster answers. Start your cluster, then try again."];
        const result = await window.clusterPicker.connect(target);
        return result.ok ? ["ok", `Connected to ${target}.`] : ["failed", result.error];
      },
    },
    {
      id: "recheck", title: "Check the connection again", text: "Runs every connection check again and shows the result on the Connect page.",
      async run() {
        const answer = await window.api.post("/api/connect");
        if (!answer.ok) return ["failed", `The backend did not answer (${answer.error}).`];
        if (window.showRun) window.showRun(answer.data);
        location.hash = "#connect";
        return ["ok", "Checking."];
      },
    },
    {
      id: "restart", title: "Restart backend", needsExtension: true,
      text: "Stops the backend process; Docker Desktop starts it again within seconds. Use it when the page shows that the backend does not answer, or checks hang.",
      confirm: "A check that is running now is stopped.",
      run: restartBackend,
    },
    {
      id: "forget", title: "Forget cluster", needsExtension: true,
      text: "Deletes the saved credential, so v2 no longer reads that cluster. The account stays in the cluster and is reused when you connect again.",
      confirm: "v2 stops reading the cluster until you connect again.",
      run: forgetCluster,
    },
    {
      id: "reset", title: "Reset v2", needsExtension: true,
      text: "Forgets the cluster, clears what this page remembers, and restarts the backend: v2 starts as on its first day.",
      confirm: "The saved credential and the remembered cluster are deleted, and the backend restarts.",
      async run() {
        const forgot = await forgetCluster();
        if (forgot[0] !== "ok") return forgot;
        Object.keys(localStorage).filter((k) => k.startsWith("resilience-v2.")).forEach((k) => localStorage.removeItem(k));
        const restarted = await restartBackend();
        return restarted[0] === "ok" ? ["ok", "v2 was reset. Connect a cluster to start again."] : restarted;
      },
    },
  ];

  function drawActions() {
    $("fixes").replaceChildren(...ACTIONS.map((action) => {
      const item = el("li", "fix");
      item.append(el("h3", null, action.title), el("p", "muted", action.text));
      const unavailable = action.needsExtension && !inExtension;
      const controls = el("div", "fix-actions");
      if (unavailable) {
        controls.append(el("span", "muted", "Available inside Docker Desktop."));
      } else if (running === action.id) {
        controls.append(el("span", "muted", "Working…"));
      } else if (confirming === action.id) {
        controls.append(
          el("p", "cluster-confirm", action.confirm),
          button(`Yes, ${action.title.toLowerCase()}`, "button-primary", () => perform(action)),
          button("Cancel", "", () => { confirming = null; drawActions(); }),
        );
      } else {
        controls.append(button(action.title, action.primary ? "button-primary" : "", () => {
          if (action.confirm) { confirming = action.id; drawActions(); } else perform(action);
        }, running !== null));
      }
      item.append(controls);
      if (results[action.id]) {
        const [status, text] = results[action.id];
        item.append(el("p", `fix-result status-${status}`, text));
      }
      return item;
    }));
  }

  async function perform(action) {
    confirming = null;
    running = action.id;
    delete results[action.id];
    drawActions();
    try {
      results[action.id] = await action.run();
    } catch (error) {
      results[action.id] = ["failed", String((error && error.message) || error)];
    }
    running = null;
    drawActions();
    refresh();
  }

  // ---- Start ----

  document.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($(b.dataset.copy).textContent);
      b.textContent = "Copied";
    } catch {
      b.textContent = "Select and copy";
    }
  }));
  $("health-refresh").addEventListener("click", refresh);
  window.addEventListener("scopechange", showView);
  window.addEventListener("hashchange", showView);
  drawActions();
  showView();
})();
