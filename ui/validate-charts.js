/*
 * Charts of one recorded trial: how many services were up, and what each worker used.
 *
 * Every mark is a sample the server read. A stretch nobody could read is hatched, and a worker that gave no
 * figure is a gap in its line. All charts of a trial share one time axis, whose zero is the stop.
 */
(function () {
  "use strict";
  const esc = (v) => String(v ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
  const clock = (s) => `${s < 0 ? "−" : ""}${Math.floor(Math.abs(s) / 60)}:${String(Math.floor(Math.abs(s) % 60)).padStart(2, "0")}`;
  const ACTIVE = ["watching", "down", "returning"];
  const LIVE_SECONDS = 30;
  const cores = (m) => m >= 1000 ? `${(m / 1000).toFixed(1)} CPU` : `${Math.round(m)}m CPU`;
  const size = (m) => m >= 1024 ? `${(m / 1024).toFixed(1)} GiB` : `${Math.round(m)} MiB`;
  const MEASURES = { cpu: { name: "CPU", show: cores }, memory: { name: "Memory", show: size } };

  const total = (t) => Math.max(t.seconds, ACTIVE.includes(t.state) ? LIVE_SECONDS : 1);
  const zero = (t) => (t.stopAt ?? t.downAt ?? t.startedAt) - t.startedAt;
  // What happened when, in seconds from the start.
  const events = (t) => [["Stopped", t.stopAt], ["Kubernetes noticed", t.downAt], ["Started", t.startAt], ["Ready", t.returnedAt], ["Recovered", t.recoveredAt]]
    .filter(([, at]) => at != null).map(([label, at]) => ({ label, at: at - t.startedAt }));

  // Labels that would collide go one row down, and turn left of their line near the right edge.
  function labels(list, x, width) {
    const rows = [];
    return list.map((e) => {
      const at = x(e.at), wide = e.label.length * 6.4 + 10, left = at + wide > width, from = left ? at - wide : at;
      let row = rows.findIndex((spans) => spans.every(([a, b]) => from >= b || from + wide <= a));
      if (row < 0) row = rows.push([]) - 1;
      rows[row].push([from, from + wide]);
      return { ...e, x: at, left, row };
    });
  }
  function ticks(t, x, width) {
    const span = total(t), start = zero(t);
    const step = [5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400].find((s) => span / s <= Math.max(2, width / 80)) ?? 28800;
    const out = [];
    for (let at = start % step; at <= span; at += step) out.push({ x: x(at), label: clock(Math.round(at - start)) });
    return out;
  }
  const nice = (max) => { const p = 10 ** Math.floor(Math.log10(Math.max(1, max))); return [1, 2, 2.5, 5, 10].map((k) => k * p).find((v) => v >= max); };

  // One entry per change: how many services are down, reduced or up, and which are down.
  function counts(t) {
    const rows = t.comparison.services.filter((r) => r.before);
    return t.segments.map((s, i) => {
      const to = t.segments[i + 1]?.from ?? (ACTIVE.includes(t.state) ? t.seconds : s.to);
      if (s.unknown) return { from: s.from, to, unknown: true };
      const down = rows.filter((r) => s.ready[r.service] === 0).map((r) => r.service);
      const less = rows.filter((r) => s.ready[r.service] > 0 && s.ready[r.service] < r.before).length;
      return { from: s.from, to, down, less, up: rows.length - down.length - less };
    }).filter((s) => s.to > s.from);
  }

  function services(t, width) {
    const parts = counts(t), all = t.comparison.services.filter((r) => r.before).length;
    const L = 34, R = 8, plot = width - L - R, H = 150, x = (at) => L + plot * at / total(t);
    const marks = labels(events(t), x, width), top = 8 + 16 * (Math.max(-1, ...marks.map((m) => m.row)) + 1), y = (n) => top + H * (1 - n / Math.max(1, all));
    const block = (s, from, n, tone) => n ? `<rect class="${tone}" x="${x(s.from).toFixed(1)}" width="${Math.max(0.6, x(s.to) - x(s.from)).toFixed(1)}" y="${y(from + n).toFixed(1)}" height="${Math.max(1, y(from) - y(from + n) - 1.5).toFixed(1)}"/>` : "";
    const bars = parts.map((s) => s.unknown ? `<rect class="unknown" x="${x(s.from)}" width="${x(s.to) - x(s.from)}" y="${top}" height="${H}"/>`
      : block(s, 0, s.down.length, "bad") + block(s, s.down.length, s.less, "warn") + block(s, s.down.length + s.less, s.up, "ok")).join("");
    const predicted = t.comparison.predictedDown.length;
    const grid = [0, Math.round(all / 2), all].filter((n, i, list) => list.indexOf(n) === i).map((n) => `<line class="grid" x1="${L}" x2="${width - R}" y1="${y(n)}" y2="${y(n)}"/><text x="${L - 6}" y="${y(n) + 4}" text-anchor="end">${n}</text>`).join("");
    const axis = ticks(t, x, plot).map((k) => `<text x="${k.x}" y="${top + H + 18}" text-anchor="middle">${k.label}</text>`).join("");
    return `<svg class="vc" data-chart="services" data-trial="${esc(t.id)}" data-l="${L}" data-r="${R}" tabindex="0" role="img" width="${width}" height="${top + H + 24}" aria-label="Services down, with fewer replicas and up over time. Predicted down: ${predicted} of ${all}.">
      <defs><pattern id="vc-hatch" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="3" height="7" class="hatch"/></pattern></defs>
      ${grid}<g>${bars}</g>
      ${marks.map((m) => `<line class="event" x1="${m.x}" x2="${m.x}" y1="${8 + 16 * m.row}" y2="${top + H}"/><text class="event-t" x="${m.x + (m.left ? -5 : 5)}" y="${18 + 16 * m.row}" text-anchor="${m.left ? "end" : "start"}">${m.label}</text>`).join("")}
      <line class="predicted" x1="${L}" x2="${width - R}" y1="${y(predicted)}" y2="${y(predicted)}"/><text class="predicted-t" x="${L + 6}" y="${y(predicted) - 5}">Predicted ${predicted} down</text>
      ${axis}<line class="cross" y1="${top}" y2="${top + H}" hidden/></svg>`;
  }

  function line(t, name, measure, width, max) {
    const L = 0, R = 0, T = 4, H = 46, x = (at) => width * at / total(t), y = (v) => T + H * (1 - v / max);
    const runs = [], gap = 2.5 * t.usageEvery;
    let last = null;
    for (const u of t.usage) {
      const v = u[measure][name];
      if (v == null) { last = null; continue; }
      if (last == null || u.at - last > gap) runs.push([]);
      runs.at(-1).push([x(u.at), y(v)]);
      last = u.at;
    }
    const path = (run) => run.map(([a, b], i) => `${i ? "L" : "M"}${a.toFixed(1)} ${b.toFixed(1)}`).join("");
    const off = t.workers.includes(name) && (t.stopAt ?? t.downAt) != null;
    const from = x((t.stopAt ?? t.downAt) - t.startedAt), to = (t.startAt ?? t.returnedAt) != null ? x((t.startAt ?? t.returnedAt) - t.startedAt) : x(t.seconds);
    return `<svg class="vc" data-chart="${measure}" data-worker-name="${esc(name)}" data-trial="${esc(t.id)}" data-l="${L}" data-r="${R}" tabindex="0" role="img" width="${width}" height="${T + H + 2}" aria-label="${MEASURES[measure].name} of ${esc(name)} over time">
      ${off ? `<rect class="off" x="${from}" y="0" width="${Math.max(0, to - from)}" height="${T + H}"/>` : ""}<line class="grid" x1="0" x2="${width}" y1="${T + H}" y2="${T + H}"/>
      ${runs.map((run) => run.length > 1 ? `<path class="area" d="${path(run)}L${run.at(-1)[0].toFixed(1)} ${T + H}L${run[0][0].toFixed(1)} ${T + H}Z"/><path class="line" d="${path(run)}"/>` : `<circle class="dot" cx="${run[0][0]}" cy="${run[0][1]}" r="2"/>`).join("")}
      <line class="cross" y1="0" y2="${T + H}" hidden/></svg>`;
  }

  // The stopped workers first, then the busiest: whatever is cut off by `limit` matters least.
  function workers(t, width, limit) {
    const peak = (n) => Math.max(0, ...t.usage.map((u) => u.cpu[n] ?? 0));
    const names = [...t.measured].sort((a, b) => t.workers.includes(b) - t.workers.includes(a) || peak(b) - peak(a));
    const max = Object.fromEntries(Object.keys(MEASURES).map((m) => [m, nice(Math.max(1, ...t.usage.flatMap((u) => Object.values(u[m]))))]));
    const columns = Math.max(1, Math.min(names.length, Math.floor((width + 12) / 232))), each = Math.floor((width - 12 * (columns - 1)) / columns) - 26;
    const cards = names.slice(0, limit).map((n) => {
      const latest = t.usage.at(-1), off = t.workers.includes(n) && latest && latest.memory[n] == null;
      const charts = Object.entries(MEASURES).map(([m, { name, show }]) => `<div class="vc-row"><span>${name}</span><b>${latest?.[m][n] != null ? show(latest[m][n]) : "—"}</b></div>${line(t, n, m, each, max[m])}`).join("");
      return `<li class="${t.workers.includes(n) ? "sel" : ""}"><header><b title="${esc(n)}">${esc(n)}</b><span>${off ? "Stopped" : t.workers.includes(n) ? "Was stopped" : ""}</span></header>${charts}</li>`;
    });
    return { count: names.length, html: cards.join(""), columns, scale: `Same scale for every worker: up to ${cores(max.cpu)} and ${size(max.memory)}` };
  }

  // Normal operation against the time the workers were stopped: what the others took over.
  function table(t) {
    const stop = zero(t), back = (t.startAt ?? t.returnedAt ?? Infinity) - t.startedAt;
    const mean = (list) => list.length ? list.reduce((a, b) => a + b, 0) / list.length : null, top = (list) => list.length ? Math.max(...list) : null;
    const cell = (v, show) => `<td>${v == null ? "—" : show(v)}</td>`;
    return t.measured.map((n) => {
      const pick = (m, from, to) => t.usage.filter((u) => u.at > from && u.at <= to && u[m][n] != null).map((u) => u[m][n]);
      return `<tr><th scope="row">${esc(n)}</th>${Object.entries(MEASURES).map(([m, { show }]) => cell(mean(pick(m, -1, stop)), show) + cell(top(pick(m, stop, back)), show)).join("")}</tr>`;
    }).join("");
  }

  // ---- reading a moment: one line through every chart of the trial, and one readout ----
  function readout(t, chart, name, at) {
    const head = `${clock(at - zero(t))} after the stop`.replace(/^−(.*) after/, "$1 before");
    if (chart === "services") {
      const s = counts(t).find((p) => at >= p.from && at <= p.to);
      if (!s) return null;
      if (s.unknown) return [head, ["Not read", ""]];
      const which = s.down.slice(0, 6).join(", ") + (s.down.length > 6 ? ` and ${s.down.length - 6} more` : "");
      return [head, [String(s.down.length), "down", "bad"], [String(s.less), "fewer replicas", "warn"], [String(s.up), "up", "ok"], ...(which ? [["", which]] : [])];
    }
    const near = t.usage.reduce((best, u) => !best || Math.abs(u.at - at) < Math.abs(best.at - at) ? u : best, null);
    if (!near || Math.abs(near.at - at) > 2 * t.usageEvery || near.memory[name] == null) return [head, ["No figure", name]];
    return [head, ...Object.entries(MEASURES).filter(([m]) => near[m][name] != null).map(([m, { name: word, show }]) => [show(near[m][name]), word]), ["", name]];
  }
  function attach(root, trialOf) {
    const tip = document.createElement("div");
    tip.className = "vc-tip"; tip.hidden = true; document.body.append(tip);
    let held = null;
    const hide = () => { tip.hidden = true; held = null; root.querySelectorAll(".cross").forEach((l) => l.setAttribute("hidden", "")); };
    function show(svg, share, below) {
      const t = trialOf(svg.dataset.trial);
      if (!t) return hide();
      held = Math.min(1, Math.max(0, share));
      const lines = readout(t, svg.dataset.chart, svg.dataset.workerName, held * total(t));
      if (!lines) return hide();
      root.querySelectorAll(`svg[data-trial="${CSS.escape(t.id)}"]`).forEach((s) => {
        const l = Number(s.dataset.l), at = l + held * (s.width.baseVal.value - l - Number(s.dataset.r)), cross = s.querySelector(".cross");
        cross.setAttribute("x1", at); cross.setAttribute("x2", at); cross.removeAttribute("hidden");
      });
      tip.replaceChildren(...lines.map((row, i) => {
        const div = document.createElement("div");
        if (!i) { div.className = "vc-tip-h"; div.textContent = row; return div; }
        const [value, label, tone] = row, b = document.createElement("b"), span = document.createElement("span");
        if (tone) { const key = document.createElement("i"); key.className = tone; div.append(key); }
        b.textContent = value; span.textContent = label;
        div.append(...(value ? [b, span] : [span]));
        return div;
      }));
      tip.hidden = false;
      const box = svg.getBoundingClientRect(), l = Number(svg.dataset.l), px = box.left + l + held * (box.width - l - Number(svg.dataset.r));
      const right = px + 14 + tip.offsetWidth < innerWidth - 8;
      tip.style.left = `${Math.max(8, right ? px + 14 : px - 14 - tip.offsetWidth)}px`;
      tip.style.top = `${Math.min(innerHeight - tip.offsetHeight - 8, Math.max(8, below ?? box.top + 12))}px`;
    }
    root.addEventListener("pointermove", (e) => {
      const svg = e.target.closest?.("svg.vc");
      if (!svg) return hide();
      const box = svg.getBoundingClientRect(), l = Number(svg.dataset.l);
      show(svg, (e.clientX - box.left - l) / (box.width - l - Number(svg.dataset.r)), e.clientY + 14);
    });
    root.addEventListener("pointerleave", hide);
    root.addEventListener("focusin", (e) => { if (e.target.matches("svg.vc:focus-visible")) show(e.target, held ?? 0.5); });
    root.addEventListener("focusout", hide);
    root.addEventListener("keydown", (e) => {
      const move = { ArrowLeft: -0.02, ArrowRight: 0.02 }[e.key];
      if (e.key === "Escape") hide();
      if (!move || !e.target.matches("svg.vc")) return;
      e.preventDefault(); show(e.target, (held ?? 0.5) + move);
    });
    addEventListener("scroll", hide, { passive: true });
  }

  window.validateCharts = { services, workers, table, events, labels, ticks, zero, total, clock, attach };
})();
