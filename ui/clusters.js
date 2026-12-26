/*
 * The clusters of this computer, inside Docker Desktop only: the host helper lists the kubeconfig's contexts,
 * and connecting one creates the backend's full-access account there and hands its kubeconfig to the backend.
 * The Connect page (connect.js) draws them and asks the user before connecting, because that writes to the
 * cluster. In a plain browser the backend reads the developer's own kubeconfig, so nothing is offered.
 */
(function () {
  const HELPER = "resilience-v2-helper";
  const STORE = "resilience-v2.cluster"; // { context, connectedAt, expiresAt } of the last connection, for display only
  const host = window.ddClient && window.ddClient.extension && window.ddClient.extension.host;
  if (!host) return;

  let contexts = null; // null until the first list has been read
  let error = null;
  let busy = null; // name of the context being connected
  const changed = () => window.dispatchEvent(new Event("clusterschange"));

  function stored() {
    try { return JSON.parse(localStorage.getItem(STORE)) || null; } catch { return null; }
  }

  async function helper(args) {
    try {
      const result = await host.cli.exec(HELPER, args);
      return JSON.parse(result.stdout);
    } catch (reason) {
      const text = (reason && (reason.stderr || reason.message)) || String(reason);
      return { ok: false, error: `the helper did not run (${text})` };
    }
  }

  const answers = (c) => c.usable && c.reachable !== false;

  async function load() {
    const answer = await helper(["list"]);
    error = answer.ok ? null : `Clusters could not be listed: ${answer.error}`;
    // The ones that answer first. The selected one keeps its place, so rows do not move when the user selects.
    const rank = (c) => (answers(c) ? 0 : c.usable ? 1 : 2);
    contexts = answer.ok ? (answer.contexts || []).slice().sort((a, b) => rank(a) - rank(b) || Boolean(b.current) - Boolean(a.current) || a.name.localeCompare(b.name)) : [];
    changed();
  }

  // Creates the account in `name` and saves its kubeconfig in the backend. Resolves to { ok, error }.
  // `approved`: the ID of the login program the user agreed to run; the helper refuses to run any other.
  async function connect(name, approved) {
    if (busy) return { ok: false, error: "Another cluster is being connected." };
    busy = name;
    error = null;
    changed();
    const answer = await helper(["connect", name, ...(approved ? [approved] : [])]);
    let failure = answer.ok ? null : `${name}: ${answer.error}`;
    let saved = null;
    if (!failure) {
      saved = await window.api.post("/api/connect/credential", { kubeconfig: answer.kubeconfig });
      if (!saved.ok) failure = `The backend did not answer (${saved.error}).`;
      else if (!saved.data.ok) failure = `The backend refused the credential: ${saved.data.error.message}`;
    }
    busy = null;
    if (failure) {
      error = failure;
      changed();
      return { ok: false, error: failure };
    }
    localStorage.setItem(STORE, JSON.stringify({ context: name, connectedAt: new Date().toISOString(), expiresAt: answer.expiresAt }));
    window.showRun(saved.data.run, true);
    return { ok: true, context: name };
  }

  // Deletes the saved credential, so the engine no longer reads the cluster. Resolves to { ok, error }.
  async function forget() {
    const answer = await window.api.post("/api/settings/forget-cluster");
    error = !answer.ok ? `The backend did not answer (${answer.error}).` : !answer.data.ok ? answer.data.error.message : null;
    if (error) { changed(); return { ok: false, error }; }
    localStorage.removeItem(STORE);
    window.showRun(answer.data.run, true);
    return { ok: true };
  }

  // The cluster to reconnect without asking which: the last one connected, else kubectl's current one.
  async function autoTarget() {
    if (!contexts || !contexts.length) await load();
    const usable = contexts.filter(answers);
    const last = stored();
    const pick = usable.find((c) => last && c.name === last.context) || usable.find((c) => c.current);
    return pick ? pick.name : null;
  }

  window.clusterPicker = {
    autoTarget, connect, forget, load, stored, answers,
    state: () => ({ contexts, error, busy }),
    list: () => helper(["list"]),
  };
  load();
})();
