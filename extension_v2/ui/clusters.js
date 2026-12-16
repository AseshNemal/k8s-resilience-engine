/*
 * Cluster picker, inside Docker Desktop only: the host helper lists the user's kubeconfig contexts, and
 * connecting one creates the backend's read-only account there (after the user confirms, because that
 * writes to the cluster) and hands its kubeconfig to the backend. In a plain browser the backend reads
 * the developer's own kubeconfig, so the picker stays hidden.
 */
(function () {
  const HELPER = "resilience-v2-helper";
  const STORE = "resilience-v2.cluster"; // { context, expiresAt } of the last connection, for display only
  const host = window.ddClient && window.ddClient.extension && window.ddClient.extension.host;
  if (!host) return;

  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  let confirming = null; // name of the context whose confirmation is open
  let busy = null; // name of the context being connected
  let contexts = [];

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
    const b = el("button", `button ${className}`, label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  function stored() {
    try { return JSON.parse(localStorage.getItem(STORE)) || null; } catch { return null; }
  }

  async function helper(args) {
    try {
      const result = await host.cli.exec(HELPER, args);
      return JSON.parse(result.stdout);
    } catch (error) {
      const text = (error && (error.stderr || error.message)) || String(error);
      return { ok: false, error: `the helper did not run (${text})` };
    }
  }

  function state(c) {
    if (!c.usable) return ["skipped", "Cannot be used", c.reason && c.reason.charAt(0).toUpperCase() + c.reason.slice(1)];
    if (c.reachable === false) return ["missing", "Not answering", "Its API server did not answer. Is the cluster running?"];
    return ["ok", "Answers", null];
  }

  function card(c) {
    const [status, label, note] = state(c);
    const last = stored();
    const connected = last && last.context === c.name;
    const item = el("li", `cluster status-${status}${connected ? " cluster-connected" : ""}`);

    const mark = el("span", "cluster-icon");
    mark.append(icon("i-cluster"));
    const name = el("div", "cluster-name");
    name.append(el("span", "cluster-title", c.name));
    if (connected) name.append(el("span", "chip", "Connected"));
    if (c.current) name.append(el("span", "chip chip-muted", "kubectl current"));
    item.append(mark, name);

    const meta = el("p", "cluster-meta muted", `${c.server || "no server"} · signs in with ${c.auth || "nothing"}`);
    item.append(meta, el("span", "pill", label));
    if (note) item.append(el("p", "cluster-note", note));
    if (connected && last.expiresAt) item.append(el("p", "cluster-note", `Access lasts until ${new Date(last.expiresAt).toLocaleString()}; connect again after that.`));

    if (c.usable && c.reachable !== false) {
      const actions = el("div", "cluster-actions");
      if (busy === c.name) {
        actions.append(el("span", "muted", "Creating the account and connecting…"));
      } else if (confirming === c.name) {
        actions.append(
          el("p", "cluster-confirm", `This creates a read-only account (resilience-v2-reader in namespace resilience-v2) in ${c.name}. It can read nodes, pods, services, Deployments, ReplicaSets and their CPU and memory, and nothing else.`),
          button("Create account and connect", "button-primary", () => connect(c.name)),
          button("Cancel", "", () => { confirming = null; draw(); }),
        );
      } else {
        actions.append(button(connected ? "Connect again" : "Connect", connected ? "" : "button-primary", () => { confirming = c.name; draw(); }));
      }
      item.append(actions);
    }
    return item;
  }

  function draw(error) {
    $("clusters-error").hidden = !error;
    $("clusters-error").textContent = error || "";
    $("clusters").replaceChildren(...contexts.map(card));
  }

  async function load() {
    $("clusters").replaceChildren(el("li", "muted", "Reading the clusters on this computer…"));
    const answer = await helper(["list"]);
    if (!answer.ok) {
      contexts = [];
      return draw(`Clusters could not be listed: ${answer.error}`);
    }
    // The connected one first, then the ones that answer.
    const last = stored();
    const rank = (c) => (last && c.name === last.context ? 0 : c.usable && c.reachable ? 1 : c.usable ? 2 : 3);
    contexts = answer.contexts.slice().sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
    draw();
  }

  // Creates the account in `name` and saves its kubeconfig in the backend. Resolves to { ok, error }.
  async function connect(name) {
    confirming = null;
    busy = name;
    draw();
    const answer = await helper(["connect", name]);
    let error = null;
    if (!answer.ok) error = `${name}: ${answer.error}`;
    let saved = null;
    if (!error) {
      saved = await window.api.post("/api/connect/credential", { kubeconfig: answer.kubeconfig });
      if (!saved.ok) error = `The backend did not answer (${saved.error}).`;
      else if (!saved.data.ok) error = `The backend refused the credential: ${saved.data.error.message}`;
    }
    busy = null;
    if (error) {
      draw(error);
      return { ok: false, error };
    }
    localStorage.setItem(STORE, JSON.stringify({ context: name, expiresAt: answer.expiresAt }));
    draw();
    if (window.showRun) window.showRun(saved.data.run);
    return { ok: true, context: name };
  }

  // The cluster to reconnect without asking which: the last one connected, else kubectl's current one.
  async function autoTarget() {
    if (!contexts.length) await load();
    const usable = contexts.filter((c) => c.usable && c.reachable !== false);
    const last = stored();
    const pick = usable.find((c) => last && c.name === last.context) || usable.find((c) => c.current);
    return pick ? pick.name : null;
  }

  window.clusterPicker = {
    autoTarget,
    connect,
    forget: () => { localStorage.removeItem(STORE); load(); },
    list: () => helper(["list"]),
  };

  $("clusters-section").hidden = false;
  $("clusters-refresh").addEventListener("click", load);
  load();
})();
