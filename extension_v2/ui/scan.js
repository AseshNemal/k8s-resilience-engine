/*
 * A scan in progress. The server runs the read and the analysis on a worker thread; this asks for the step
 * it is on until the result is there, and draws those steps as they happen. Nothing here is replayed.
 */
(function () {
  const esc = (v) => String(v ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
  const POLL_MS = 120;
  const HOLD_MS = 700; // a finished scan stays readable this long before the results replace it
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const time = (ms) => (ms == null ? "" : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);
  const count = (s) => (s.count == null ? "" : s.total ? `${s.count} of ${s.total}` : `${s.count}`);

  function draw(panel, title, steps, done, started) {
    const now = Math.round(performance.now() - started);
    const rows = steps.map((s) => `<li class="${s.state}">
      <i aria-hidden="true"></i><b>${esc(s.name)}</b><span>${esc(s.detail)}</span>
      <em>${esc(count(s))}</em><small>${s.state === "done" ? time(s.ms) : ""}</small>
      ${s.total ? `<u style="--p:${Math.min(100, (100 * s.count) / s.total)}%"></u>` : ""}</li>`).join("");
    panel.innerHTML = `<div class="scan-h"><b>${esc(title)}</b><span>${done ? "Done" : "Running"} · ${time(now)}</span></div><ol>${rows}</ol>`;
  }

  // Runs one scan; resolves { ok, data } with the scan's own result, or { ok: false, error }.
  async function run(path, query, panel, title) {
    const started = performance.now();
    panel.hidden = false;
    draw(panel, title, [{ name: "Starting the scan", detail: "", state: "running" }], false, started);
    const start = await window.api.post(`${path}/scan${query ? `?${query}` : ""}`);
    if (!start.ok || !start.data?.ok) return { ok: false, error: start.ok ? start.data?.error?.message : start.error };
    for (;;) {
      const r = await window.api.get(`${path}/scan/${start.data.id}`);
      if (!r.ok || !r.data?.ok) return { ok: false, error: r.ok ? r.data?.error?.message : r.error };
      const done = r.data.state === "done";
      draw(panel, title, r.data.steps, done, started);
      if (done) { await wait(HOLD_MS); return { ok: true, data: r.data.result }; }
      await wait(POLL_MS);
    }
  }

  window.scan = { run };
})();
