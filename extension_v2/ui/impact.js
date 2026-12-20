/*
 * Failure impact: scans with /api/prediction. The server reads the cluster once and runs the four algorithms
 * for every planned worker failure; while it runs, scan.js shows the step it is on, then this page shows the
 * results, one scenario at a time, and decides nothing about the cluster. Counting lost pods per Service and choosing what to highlight
 * are display only. A column switches from cards to rows to shapes as it grows, so large clusters stay readable.
 */
(function () {
  const FORMAT = 1;
  const STALE_MS = 120000;
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
  const fmt = (x) => Number(x).toLocaleString("en-US");
  const plural = (n, w) => `${fmt(n)} ${w}${n === 1 ? "" : "s"}`;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;

  const STEPS = ["Node-Failure Simulation", "Service Survival", "Workflow Survival", "Blast Radius"];
  const TYPE = ["Workflow", "Service", "Worker"];
  const ICON = ["M4 7h11m0 0-3-3m3 3-3 3M20 17H9m0 0 3-3m-3 3 3 3", "M12 3 20 7.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9", "M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01"];
  const icon = (c) => `<svg class="ticon" viewBox="0 0 24 24" aria-hidden="true"><path d="${ICON[c]}"/></svg>`;
  const chip = (c, name) => `<span class="tchip t${c}">${icon(c)}${TYPE[c]}</span>${esc(name)}`;
  const HEAD = [["Workflows", "What users do"], ["Services", "What workflows need"], ["Workers and pods", "Where pods run"]];
  const COL = [{ left: 0, width: 0.29 }, { left: 0.345, width: 0.25 }, { left: 0.65, width: 0.35 }];

  // ---- the answer, indexed for drawing ----
  let D = null, results = [], acc, playing = false, raf, selected = null, loading = false, lastRead = 0;
  let cur = -1, phase = -1, phaseAt = 0, revealed = 0;

  function index(r) {
    const d = { r, W: r.workflows.length, S: r.services.length, N: r.workers.length };
    d.wfName = r.workflows.map((w) => w.name);
    d.deps = r.workflows.map((w) => w.required);
    d.opt = r.workflows.map((w) => w.optional);
    d.assessed = r.workflows.map((w) => w.assessed);
    d.A = d.assessed.filter(Boolean).length;
    d.svcName = r.services.map((s) => s.name);
    d.nodeName = r.workers.map((w) => w.name);
    d.podSvc = r.pods.map(() => []);
    r.services.forEach((s, i) => s.pods.forEach((p) => d.podSvc[p].push(i)));
    d.replicas = r.services.map((s) => s.pods.filter((p) => r.pods[p].ready).length);
    d.pods = Array.from({ length: d.N }, () => []);
    r.pods.forEach((p, i) => { if (p.worker != null) d.pods[p.worker].push({ p: i, name: p.name, ready: p.ready }); });
    d.podCount = r.pods.filter((p) => p.worker != null).length;
    d.wfBySvc = Array.from({ length: d.S }, () => []);
    r.workflows.forEach((w, i) => [...w.required, ...w.optional].forEach((s) => d.wfBySvc[s].push(i)));
    d.nodesBySvc = r.services.map((s) => [...new Set(s.pods.filter((p) => r.pods[p].ready && r.pods[p].worker != null).map((p) => r.pods[p].worker))]);
    return d;
  }

  function scenario(sc) {
    const lost = new Map();
    for (const p of sc.lostPods) for (const s of D.podSvc[p]) lost.set(s, (lost.get(s) || 0) + 1);
    const failed = sc.failedWorkflows.map((f) => f.workflow);
    const touched = new Set();
    for (const s of lost.keys()) for (const w of D.wfBySvc[s]) touched.add(w);
    return {
      fail: sc.failed, lostPods: new Set(sc.lostPods), lost, down: sc.down, degraded: sc.degraded, failed,
      missing: new Map(sc.failedWorkflows.map((f) => [f.workflow, f.missing])),
      reduced: new Map(sc.reducedWorkflows.map((f) => [f.workflow, f.lost])),
      touched: [...touched], pods: sc.lostPods.length, blast: sc.blastRadius,
    };
  }

  // A scenario "breaks" something: a workflow when workflows are known, else a Service.
  const hits = (res) => (D.A ? res.failed.length : res.down.length);
  const hitWord = () => (D.A ? "workflow" : "service");

  function resetAcc() {
    acc = { wf: new Uint32Array(D.W), down: new Uint32Array(D.S), nodeBreaks: new Uint32Array(D.N), single: new Int32Array(D.N).fill(-1), breaking: 0, worst: null, checked: 0 };
  }
  function record(res) {
    acc.checked++;
    for (const w of res.failed) acc.wf[w]++;
    for (const s of res.down) acc.down[s]++;
    if (hits(res)) { acc.breaking++; for (const n of res.fail) acc.nodeBreaks[n]++; }
    if (res.fail.length === 1) acc.single[res.fail[0]] = hits(res);
    if (!acc.worst || hits(res) > hits(acc.worst)) acc.worst = res;
  }
  function reveal(upTo) { while (revealed <= upTo && revealed < results.length) record(results[revealed++]); }
  function show(i, ph) { cur = Math.max(-1, Math.min(results.length - 1, i)); phase = ph; phaseAt = performance.now(); if (cur >= 0) reveal(ph >= 3 ? cur : cur - 1); }

  function stop() { playing = false; cancelAnimationFrame(raf); }
  function jump(i, ph = 0) { stop(); manual.fill(false); show(i, ph); settle(); }
  let settling = 0; // while paused, keep drawing briefly so the columns glide to what is now shown
  function settle() { const go = () => { render(); if (!playing && --settling > 0) requestAnimationFrame(go); }; if (!settling) { settling = 45; requestAnimationFrame(go); } else settling = 45; }

  // ---- layout: how a column looks for its size ----
  const CARD_LIMIT = 40, ROW_LIMIT = 200, POD_ROWS = 5;
  const modeFor = (count) => (count <= CARD_LIMIT ? "cards" : count <= ROW_LIMIT ? "rows" : "cells");
  let showAll = false;
  const podsShown = () => showAll ? Infinity : POD_ROWS;
  const podRows = (i) => Math.max(1, Math.min(D.pods[i].length, podsShown() + 1));
  const itemHeights = (c, count) => Array.from({ length: count }, (_, i) => modeFor(count) === "cards" ? cardH(c, i) : 26);
  const itemGap = (count) => modeFor(count) === "cards" ? 14 : 4;
  const cardH = (c, i) => (c === 0 ? 132 : c === 1 ? 104 : 46 + 30 * podRows(i) + 6);
  const scroll = [0, 0, 0], manual = [false, false, false], limits = [0, 0, 0];
  function layout(c, count, B, H, focus) {
    const x = COL[c].left * B, w = COL[c].width * B, mode = modeFor(count);
    if (mode !== "cells") {
      const hs = itemHeights(c, count);
      const sum = hs.reduce((a, b) => a + b, 0);
      let gap = itemGap(count);
      if (!showAll && sum + gap * (count + 1) <= H) gap = (H - sum) / (count + 1);
      const ys = []; let y = gap;
      hs.forEach((h) => { ys.push(y); y += h + gap; });
      limits[c] = Math.max(0, y - H);
      scroll[c] = Math.min(scroll[c], limits[c]);
      if (!manual[c] && limits[c] && focus != null) {
        const goal = Math.max(0, Math.min(limits[c], ys[focus] + hs[focus] / 2 - H / 2));
        scroll[c] += (goal - scroll[c]) * (reduce ? 1 : 0.16);
      }
      const s = scroll[c], vis = [];
      for (let i = 0; i < count; i++) if (ys[i] - s + hs[i] > 0 && ys[i] - s < H) vis.push(i);
      return { mode, vis, scrolls: limits[c] > 0, pos: (i) => ({ x, y: ys[i] - s, w, h: hs[i] }) };
    }
    limits[c] = 0;
    const ratio = c === 2 ? 1.8 : 1;
    const cols = Math.max(1, Math.ceil(Math.sqrt((count * w * ratio) / H))), size = Math.min(w / cols, H / ratio / Math.ceil(count / cols));
    const gap = size > 6 ? 2 : size > 3 ? 1 : 0, bar = c === 2 ? Math.max(1, size * 0.62) : size - gap;
    return { mode, vis: Array.from({ length: count }, (_, i) => i), pos: (i) => ({ x: x + (i % cols) * size, y: Math.floor(i / cols) * size * ratio, w: bar, h: size * ratio - gap }) };
  }
  const MODE_TEXT = { cards: "cards · every pod and link", rows: "rows · follows the analysis", cells: "shapes · redder = breaks more often" };
  const LEGEND = [0, 1, 2].map((c) => `<span><i class="fi-sh t${c}"></i>${TYPE[c]}</span>`).join("") + '<i class="sep"></i>' +
    [["var(--nexa-danger)", "Down / fails / lost"], ["var(--nexa-warning)", "Degraded / reduced"], ["var(--nexa-success)", "Available / survives"]]
      .map(([c, t]) => `<span><i class="fi-sw" style="--c:${c}"></i>${t}</span>`).join("") +
    '<i class="sep"></i><span><i class="fi-sw heat"></i>Breaks more often (rows and shapes)</span>';

  // ---- rendering ----
  const pools = [[], [], []];
  const nameOf = (c, i) => [D.wfName, D.svcName, D.nodeName][c][i];
  const raw = (c, i) => (c === 0 ? acc.wf[i] : c === 1 ? acc.down[i] : acc.single[i] >= 0 ? acc.single[i] : acc.nodeBreaks[i]);
  const wtag = (w) => `<span class="wtag">W${w + 1}</span>`;
  const failName = (fail) => (fail.length === D.N && D.N > 3 ? "All workers" : fail.length <= 3 ? fail.map((n) => `N${n + 1}`).join(" + ") : plural(fail.length, "worker"));
  const failLong = (fail) => (fail.length <= 3 ? fail.map((n) => D.nodeName[n]).join(" + ") : plural(fail.length, "worker"));
  const names = (list) => list.map((s) => D.svcName[s]).join(", ");
  const blastText = (res) => (res.blast == null ? "unknown" : `${Math.round(res.blast)}%`);

  function render(force) {
    if (!D) return;
    const f = cur >= 0 ? results[cur] : null, ph = f ? phase : -1;
    const scene = $("fi-scene"), B = scene.clientWidth;
    if (!B) return; // hidden tab
    const counts = [D.W, D.S, D.N];
    const height = showAll ? Math.max(600, ...counts.map((n, c) => modeFor(n) === "cells" ? 600
      : itemHeights(c, n).reduce((sum, h) => sum + h, itemGap(n) * (n + 1)))) : 0;
    scene.style.height = height ? `${height}px` : "";
    const H = scene.clientHeight;
    const failSet = new Set(f ? f.fail : []), lost = f && ph >= 1 ? f.lost : new Map(), downSet = new Set(f && ph >= 1 ? f.down : []);
    const failedSet = new Set(f && ph >= 2 ? f.failed : []), touched = new Set(f && ph >= 2 ? f.touched : []);
    const focus = [f && ph >= 2 ? (f.failed[0] ?? f.touched[0] ?? null) : null, f && ph >= 1 ? ([...f.lost.keys()][0] ?? null) : null, f ? f.fail[0] : null];
    const L = counts.map((n, c) => layout(c, n, B, H, focus[c]));
    const colMax = counts.map((n, c) => { let m = 0; for (let i = 0; i < n; i++) m = Math.max(m, raw(c, i)); return m || 1; });

    if (!$("fi-heads").children.length) {
      $("fi-heads").innerHTML = HEAD.map(([t, meaning], c) =>
        `<div class="head t${c}" style="left:${COL[c].left * 100}%;width:${COL[c].width * 100}%">${icon(c)}<b>${t}<span></span></b><small>${meaning}<em></em></small><div class="fi-page-lane">
        <button type="button" data-column="${c}" data-direction="-1" aria-label="Previous ${t.toLowerCase()}">↑</button>
        <button type="button" data-column="${c}" data-direction="1" aria-label="Next ${t.toLowerCase()}">↓</button></div></div>`
      ).join("");
    }
    Array.from($("fi-heads").children).forEach((head, c) => {
      const l = L[c];
      head.querySelector("b span").textContent = fmt(counts[c]);
      head.querySelector("em").textContent = l.scrolls && l.vis.length ? `showing ${l.vis[0] + 1}–${l.vis.at(-1) + 1}` : "";
      head.querySelector(".fi-page-lane").hidden = !l.scrolls;
      const buttons = head.querySelectorAll("button");
      buttons[0].setAttribute("aria-disabled", scroll[c] < 1);
      buttons[1].setAttribute("aria-disabled", limits[c] - scroll[c] < 1);
    });
    if (!scene.querySelector(".fi-lane")) COL.forEach((col, c) => scene.insertAdjacentHTML("afterbegin", `<div class="fi-lane t${c}" style="left:${col.left * 100 - 0.6}%;width:${col.width * 100 + 1.2}%"></div>`));
    const gkey = L.map((l) => l.mode).join() + results.length;
    if (force || $("fi-guide")._k !== gkey) {
      $("fi-guide")._k = gkey;
      const plan = D.r.plan;
      $("fi-guide").innerHTML = [["workflows", D.W], ["services", D.S], ["workers", D.N]].map(([name, v], c) =>
        `<div class="fi-g t${c}"><b>${fmt(v)}</b> ${name}<span>${c === 0 && !D.W ? "None saved: <em>impact on users unknown</em>" : `Shown as <em>${MODE_TEXT[L[c].mode]}</em>`}</span></div>`).join("") +
        `<div class="fi-g"><b>${fmt(plan.scenarios)}</b> scenarios<span>${plan.complete ? "Every combination" : `Up to ${plural(plan.maxFailed, "worker")} at once`} · <em>replayed step by step</em></span></div>`;
    }
    if (!$("fi-legend").innerHTML) $("fi-legend").innerHTML = LEGEND;

    for (let c = 0; c < 3; c++) {
      const l = L[c], pool = pools[c];
      let used = 0;
      for (const i of l.vis) {
        let el = pool[used];
        if (!el) { el = document.createElement("button"); el.type = "button"; el.onclick = () => pick(el._c, el._i); scene.append(el); pool.push(el); }
        used++; el._c = c; el._i = i;
        const p = l.pos(i), st = stateOf(c, i, f, ph, failSet, lost, downSet, failedSet);
        const isNow = !!f && ((c === 2 && failSet.has(i)) || (c === 1 && ph >= 1 && lost.has(i)) || (c === 0 && ph >= 2 && touched.has(i)));
        let cls = `fi-it t${c} `;
        if (l.mode === "cards") cls += `cardv ${["flow", "svc", "host"][c]}${st.tone ? ` ${st.tone}` : ""}${isNow ? " now" : ""}`;
        else cls += (l.mode === "rows" ? "rowv" : "cellv") + (isNow && st.tone ? ` hot ${st.tone}` : "");
        if (selected && selected.c === c && selected.i === i) cls += " sel";
        if (el.className !== cls) el.className = cls;
        el.style.cssText = `transform:translate(${p.x}px,${p.y}px);width:${p.w}px;height:${p.h}px;--heat:${Math.round((100 * raw(c, i)) / colMax[c])}%`;
        el.title = `${TYPE[c]} · ${nameOf(c, i)} · ${st.label}`;
        const html = l.mode === "cells" ? "" : l.mode === "rows" ? rowHtml(c, i, st, isNow) : cardHtml(c, i, st, f, ph, failSet);
        if (el._h !== html) { el.innerHTML = html; el._h = html; }
        el.hidden = false;
      }
      for (let k = used; k < pool.length; k++) pool[k].hidden = true;
    }
    emptyWorkflows(B, H);

    // Wires: in card view every link is drawn and the scenario's links are coloured; elsewhere only the scenario's.
    const at = (c, i) => { const p = L[c].pos(i); return p.y + p.h < 0 || p.y > H ? null : p; };
    const cardsAll = L.every((l) => l.mode === "cards"), visible = L.map((l) => new Set(l.vis));
    let wires = "", budget = 400;
    const add = (a, b, color, op, w, dash) => { if (budget-- <= 0) return; const m = (a[0] + b[0]) / 2; wires += `<path d="M${a[0]} ${a[1]}C${m} ${a[1]} ${m} ${b[1]} ${b[0]} ${b[1]}" stroke="${color}" stroke-width="${w}" opacity="${op}"${dash ? ' stroke-dasharray="5 4"' : ""}/>`; };
    const svcColor = (s) => (!f || ph < 1 ? null : downSet.has(s) ? "var(--nexa-danger)" : lost.has(s) ? "var(--nexa-warning)" : "var(--nexa-success)");
    if (cardsAll || f) {
      for (let w = 0; w < D.W; w++) for (const [s, optional] of [...D.deps[w].map((s) => [s, false]), ...D.opt[w].map((s) => [s, true])]) {
        if (!visible[0].has(w) || !visible[1].has(s)) continue;
        const hot = !!f && ph >= 2 && lost.has(s);
        if (!cardsAll && !hot) continue;
        const a = at(0, w), b = at(1, s); if (!a || !b) continue;
        const col = f && ph >= 2 ? (failedSet.has(w) && downSet.has(s) && !optional ? "var(--nexa-danger)" : svcColor(s)) : null;
        add([a.x + a.w, a.y + a.h / 2], [b.x, b.y + b.h / 2], col || "var(--nexa-border-strong)", hot ? 0.95 : col ? 0.5 : 0.55, hot ? 2.4 : 1.6, optional);
      }
      for (let n = 0; n < D.N; n++) D.pods[n].forEach((pod, k) => {
        if (!visible[2].has(n)) return;
        for (const s of D.podSvc[pod.p]) {
          if (!visible[1].has(s)) continue;
          const hot = !!f && failSet.has(n);
          if (!cardsAll && !hot) continue;
          const a = at(1, s), b = at(2, n); if (!a || !b) continue;
          const y = L[2].mode === "cards" ? b.y + 46 + 30 * Math.min(k, podsShown()) + 15 : b.y + b.h / 2;
          const col = hot ? "var(--nexa-danger)" : svcColor(s);
          add([a.x + a.w, a.y + a.h / 2], [b.x, y], col || "var(--nexa-border-strong)", hot ? 0.95 : col ? 0.5 : 0.55, hot ? 2.4 : 1.6);
        }
      });
    }
    if ($("fi-wires")._h !== wires) { $("fi-wires").innerHTML = wires; $("fi-wires")._h = wires; }

    rail(); side(f, ph); table();
  }

  function emptyWorkflows(B, H) {
    let box = $("fi-scene").querySelector(".fi-empty");
    if (D.W) { box?.remove(); return; }
    if (!box) {
      box = document.createElement("div"); box.className = "fi-empty";
      box.innerHTML = `<b>No saved workflow for ${esc(D.r.namespace)}</b><span class="muted">Services and workers are still analyzed. Without a workflow, the impact on users stays unknown, never 0%.</span><a href="#workflows">Declare or save a workflow</a>`;
      $("fi-scene").append(box);
    }
    box.style.cssText = `left:${COL[0].left * B}px;top:${H / 2 - 80}px;width:${COL[0].width * B}px;min-height:160px`;
  }

  function stateOf(c, i, f, ph, failSet, lost, downSet, failedSet) {
    if (c === 2) {
      if (!f) return { tone: "", label: plural(D.pods[i].length, "pod") };
      return failSet.has(i) ? { tone: "bad", label: "Failed" } : { tone: "", label: "Running" };
    }
    if (c === 1) {
      if (!D.replicas[i]) return { tone: "gone", label: "No ready replica today" };
      if (!f || ph < 1) return { tone: "", label: `${D.replicas[i]}/${D.replicas[i]} ready` };
      const r = `${D.replicas[i] - (lost.get(i) || 0)}/${D.replicas[i]} ready`;
      return downSet.has(i) ? { tone: "bad", label: `${r} · Unavailable` } : lost.has(i) ? { tone: "warn", label: `${r} · Degraded` } : { tone: "ok", label: `${r} · Available` };
    }
    if (!D.assessed[i]) return { tone: "gone", label: `Not working today · ${D.r.workflows[i].brokenToday.join(", ")} not ready` };
    if (!f || ph < 2) return { tone: "", label: plural(D.deps[i].length, "required service") };
    if (failedSet.has(i)) return { tone: "bad", label: `× Fails · missing ${names(f.missing.get(i) || [])}` };
    if (f.reduced.has(i)) return { tone: "warn", label: `✓ Survives without ${names(f.reduced.get(i))}` };
    return { tone: "ok", label: "✓ Survives" };
  }
  function cardHtml(c, i, st, f, ph, failSet) {
    if (c === 0) {
      const w = D.r.workflows[i];
      const basis = w.source === "declared" ? "Declared · not observed" : "Observed in traces · candidate roles";
      const foot = !D.assessed[i] || (f && ph >= 2) ? st.label : f ? "Waiting for service survival…"
        : acc.checked ? (acc.wf[i] ? `Fails in ${fmt(acc.wf[i])} of ${plural(acc.checked, "scenario")}` : "Survived every scenario so far") : st.label;
      const needs = [...D.deps[i].map((s) => esc(D.svcName[s])), ...D.opt[i].map((s) => `${esc(D.svcName[s])} (optional)`)].join(", ");
      return `<div class="row">${wtag(i)}<span class="sub">${basis}</span></div><b class="name">${esc(nameOf(0, i))}</b><div class="sub">${needs}</div><div class="foot">${esc(foot)}</div>`;
    }
    if (c === 1) {
      const users = D.wfBySvc[i];
      return `<div class="row">${icon(1)}<b>${esc(nameOf(1, i))}</b></div><div class="line">${esc(st.label)}</div><div class="badges">${users.slice(0, 6).map(wtag).join("")}${users.length > 6 ? `<span class="wtag">+${users.length - 6}</span>` : ""}${users.length ? "" : '<span class="sub">No workflow uses it</span>'}</div>`;
    }
    const down = !!f && failSet.has(i), pods = D.pods[i];
    const pod = (p) => {
      const cls = down && p.ready ? " lost" : p.ready ? "" : " idle";
      const mark = down && p.ready ? "×" : p.ready ? "✓" : "–";
      const what = down && p.ready ? "Lost" : p.ready ? "Ready" : "Not ready";
      return `<div class="fi-pod${cls}"><i>${mark}</i><span>${esc(p.name)}</span><em>${what}</em></div>`;
    };
    return `<div class="row">${icon(2)}<b>N${i + 1} · ${esc(nameOf(2, i))}</b><span class="st">${esc(st.label)}</span></div>` +
      pods.slice(0, podsShown()).map(pod).join("") +
      (pods.length > podsShown() ? `<div class="fi-pod more">+ ${pods.length - podsShown()} more pods</div>` : "") +
      (pods.length ? "" : '<div class="fi-pod more">No pods of this application</div>');
  }
  function rowHtml(c, i, st, isNow) {
    const quiet = c === 0 ? (!D.assessed[i] ? "not working today" : acc.wf[i] ? `fails in ${fmt(acc.wf[i])}` : "no failure yet")
      : c === 1 ? (acc.down[i] ? `down in ${fmt(acc.down[i])}` : `${D.replicas[i]} ready`)
      : acc.single[i] >= 0 ? (acc.single[i] ? `alone breaks ${acc.single[i]}` : "safe alone") : plural(D.pods[i].length, "pod");
    return `${icon(c)}<b class="${c === 1 ? "mono" : ""}">${esc(nameOf(c, i))}</b>${isNow && st.tone ? '<i class="fi-sdot"></i>' : ""}<small class="${!isNow && raw(c, i) ? "hit" : ""}">${esc(isNow && st.tone ? st.label.replace(/ · .*/, "") : quiet)}</small>`;
  }

  function rail() {
    const total = results.length, SHOW = 7;
    let start = 0;
    if (total > SHOW) start = Math.max(0, Math.min(total - SHOW, (cur < 0 ? 0 : cur) - 3));
    const btn = (k) => {
      const r = results[k], seen = k < revealed, n = hits(r);
      const badge = k === cur && phase < 3 ? "●" : seen ? (n ? `${n} ${D.A ? "fail" : "down"}` : "✓") : "—";
      return `<button type="button" class="sc${k === cur ? " cur" : ""}" data-k="${k}" title="${esc(failLong(r.fail))}"><span>${failName(r.fail)}</span><small class="${seen ? (n ? "bad" : "ok") : ""}">${badge}</small></button>`;
    };
    let html = "";
    for (let k = start; k < Math.min(total, start + SHOW); k++) html += btn(k);
    if (total > SHOW) html = `<button type="button" class="sc arrow" data-k="${Math.max(0, start - SHOW + 3)}" ${start ? "" : "disabled"} aria-label="Earlier scenarios">‹</button>${html}<button type="button" class="sc arrow" data-k="${Math.min(total - 1, start + SHOW + 3)}" ${start + SHOW >= total ? "disabled" : ""} aria-label="Later scenarios">›</button>`;
    if (!total) html = '<button type="button" class="sc" disabled><span>No worker to fail</span></button>';
    if ($("fi-rail")._h !== html) { $("fi-rail").innerHTML = html; $("fi-rail")._h = html; }
  }

  function side(f, ph) {
    const n = results.length, done = revealed >= n && n > 0 && !playing;
    const progress = done ? 1 : 0;
    const p = `${Math.round(100 * Math.min(1, progress))}%`;
    $("fi-pct").textContent = p; $("fi-dial").style.setProperty("--pct", p);
    $("fi-state").textContent = done ? "Scan complete" : "Not scanned";
    $("fi-where").textContent = f ? `Scenario ${fmt(cur + 1)} of ${fmt(n)} · ${failLong(f.fail)}` : plural(n, "scenario");
    const plan = D.r.plan, ms = D.r.runMs;
    const space = plan.complete ? `every combination of ${plural(D.N, "worker")}` : `all ${plan.maxFailed === 1 ? "single" : `1- to ${plan.maxFailed}`}-worker failures (of ≈10^${Math.floor(D.N * Math.log10(2))} possible)`;
    $("fi-plan").innerHTML = `The scan checked ${space} in <b>${ms < 1 ? ms.toFixed(2) : ms.toFixed(1)} ms</b>. Pick a scenario to see what it does.`;
    const lines = f ? [
      `${failLong(f.fail)} down · ${plural(f.pods, "ready pod")} lost`,
      `${f.lost.size} hit · ${f.down.length} unavailable · ${f.degraded.length} degraded`,
      D.A ? `${f.failed.length} of ${D.A} would fail` : "No workflow to check",
      D.A ? `${f.failed.length} of ${D.A} workflows · ${blastText(f)}` : "Unknown without a workflow"] : [];
    const steps = STEPS.map((s, k) => {
      const cls = !f ? (done ? "past" : "") : k < ph || (k === 3 && ph >= 3) ? "past" : k === ph ? "on" : "";
      return `<li class="${cls}"><strong>${s}</strong><small>${esc(f && k <= ph ? lines[k] : done ? "Done for every scenario" : "Waiting")}</small></li>`;
    }).join("");
    if ($("fi-steps")._h !== steps) { $("fi-steps").innerHTML = steps; $("fi-steps")._h = steps; }
    if (f && ph >= 2) {
      $("fi-impact").innerHTML = D.A ? `<span class="${f.failed.length ? "bad-t" : "ok-t"}">${f.failed.length} of ${D.A} fail · ${blastText(f)}</span>`
        : `<span class="${f.down.length ? "bad-t" : "ok-t"}">${plural(f.down.length, "service")} down</span>`;
      const why = f.down.slice(0, 3).map((s) => `${D.svcName[s]} had ${D.replicas[s] === 1 ? "its only ready replica" : "every ready replica"} on ${D.nodesBySvc[s].map((x) => D.nodeName[x]).join(", ")}`);
      $("fi-why").textContent = why.length ? `${why.join(". ")}.` : "Every service keeps at least one ready replica.";
    } else { $("fi-impact").textContent = f ? "Checking…" : "—"; $("fi-why").textContent = ""; }
    $("fi-found").innerHTML = acc.checked ? `${plural(acc.checked, "scenario")} checked · <span class="${acc.breaking ? "bad-t" : "ok-t"}">${fmt(acc.breaking)} ${D.A ? "break a workflow" : "take a service down"}</span>` : "—";
    $("fi-worst").innerHTML = acc.worst && hits(acc.worst) ? `Worst · ${chip(2, failLong(acc.worst.fail))} ${D.A ? `breaks ${acc.worst.failed.length} of ${D.A}` : `takes ${plural(acc.worst.down.length, "service")} down`}` : "";
    const singles = [...acc.single].map((v, k) => [v, k]).filter(([v]) => v > 0).sort((a, b) => b[0] - a[0]).slice(0, 5);
    const key = `${singles.map((x) => x.join(":")).join()}|${acc.checked}`;
    if ($("fi-risky")._k !== key) {
      $("fi-risky")._k = key;
      $("fi-risky").innerHTML = singles.length ? singles.map(([v, k]) => `<li data-n="${k}"><b>${chip(2, D.nodeName[k])}</b><span>${D.A ? `breaks ${v}` : `${v} down`}</span></li>`).join("")
        : `<li class="muted">${[...acc.single].some((v) => v === 0) ? "No single worker breaks anything so far." : "Appears once single-worker failures are checked."}</li>`;
    }
    if (selected) detail();
  }
  function table() {
    const list = results.slice(0, revealed);
    const key = `${list.length}:${cur}`;
    if ($("fi-rows")._k === key) return;
    $("fi-rows")._k = key;
    $("fi-rows").innerHTML = list.map((r, k) => {
      const fails = !D.A ? '<span class="muted">Unknown · no workflow</span>' : r.failed.length ? r.failed.slice(0, 6).map((w) => esc(D.wfName[w])).join(", ") + (r.failed.length > 6 ? ` +${r.failed.length - 6}` : "") : "None";
      return `<tr data-k="${k}" class="${k === cur ? "cur" : ""}"><td><b>${failName(r.fail)}</b></td><td>${esc(failLong(r.fail))}</td><td>${r.pods}/${D.podCount}</td><td>${r.down.length}/${D.S}</td><td class="wrap ${D.A ? (r.failed.length ? "bad-t" : "ok-t") : ""}">${fails}</td><td>${D.A ? `${r.failed.length}/${D.A} · ${blastText(r)}` : "—"}</td></tr>`;
    }).join("") || '<tr><td colspan="6" class="muted">No scenario checked.</td></tr>';
    $("fi-ftitle").textContent = `Findings · ${fmt(revealed)} of ${plural(results.length, "scenario")}`;
    $("fi-fsub").textContent = "Click a row to see it";
  }

  function pick(c, i) { selected = { c, i }; detail(); render(); }
  function detail() {
    const { c, i } = selected;
    $("fi-detail").hidden = false;
    $("fi-det-name").innerHTML = chip(c, nameOf(c, i));
    const of = ` of ${plural(acc.checked, "checked scenario")}.`;
    $("fi-det-text").textContent = c === 0
      ? (D.assessed[i] ? `Needs ${names(D.deps[i]) || "no required service"}${D.opt[i].length ? `; optional ${names(D.opt[i])}` : ""}. Fails in ${fmt(acc.wf[i])}${of}` : `Not working today: ${D.r.workflows[i].brokenToday.join(", ")} has no ready replica. Not counted in the blast radius.`)
      : c === 1 ? `${plural(D.replicas[i], "ready replica")}${D.nodesBySvc[i].length ? ` on ${D.nodesBySvc[i].map((n) => D.nodeName[n]).join(", ")}` : ""}. Used by ${plural(D.wfBySvc[i].length, "workflow")}. Down in ${fmt(acc.down[i])}${of}`
      : `${plural(D.pods[i].length, "pod")}. ${acc.single[i] >= 0 ? `Alone, its failure ${D.A ? "breaks" : "takes down"} ${plural(acc.single[i], hitWord())}.` : "Not checked alone yet."} Part of ${fmt(acc.nodeBreaks[i])} breaking scenarios.`;
  }

  // ---- loading ----
  function fail(message) {
    $("fi-error").textContent = message; $("fi-error").hidden = false;
    $("fi-state").textContent = "Analysis unavailable";
  }
  function clearPools() { pools.forEach((pool) => { pool.forEach((el) => el.remove()); pool.length = 0; }); $("fi-scene").querySelector(".fi-empty")?.remove(); }

  async function load() {
    if (loading) return;
    loading = true; stop();
    $("fi-run").disabled = true;
    $("fi-error").hidden = true;
    const namespace = window.applicationScope.namespace;
    $("view-impact").classList.add("scanning");
    try {
      const r = await window.scan.run("/api/prediction", namespace ? `namespace=${encodeURIComponent(namespace)}` : "", $("fi-scan"), `Scanning ${namespace || "the cluster"}`);
      if (!r.ok || !r.data?.ok) throw new Error(r.ok ? r.data?.error?.message || "Prediction unavailable" : `The backend did not answer (${r.error})`);
      if (r.data.format !== FORMAT) throw new Error(`The server sends prediction format ${r.data.format}; this page draws format ${FORMAT}`);
      D = index(r.data); $("fi-show-all").disabled = false; clearPools(); scroll.fill(0); manual.fill(false); selected = null; $("fi-detail").hidden = true;
      results = r.data.scenarios.map(scenario);
      resetAcc(); cur = -1; phase = -1; revealed = 0;
      $("fi-summary").textContent = `${D.r.namespace} · ${plural(D.W, "workflow")} · ${plural(D.S, "service")} · ${plural(D.N, "worker")} · ${plural(D.podCount, "pod")} · read ${new Date().toLocaleTimeString()}`;
      const unresolved = D.r.unresolved.length ? ` · ${plural(D.r.unresolved.length, "item")} not resolved: ${D.r.unresolved.slice(0, 3).join("; ")}${D.r.unresolved.length > 3 ? "…" : ""}` : "";
      $("fi-foot").textContent = `Predicted from the live placement, not observed. Only ready pods count; a failed worker loses every pod on it.${unresolved}`;
      if (results.length) { show(results.length - 1, 3); cur = 0; }
      $("view-impact").classList.remove("scanning"); $("fi-scan").hidden = true;
      render(true);
    } catch (error) {
      fail(error.message);
    } finally {
      $("view-impact").classList.remove("scanning"); $("fi-scan").hidden = true;
      lastRead = Date.now();
      $("fi-run").disabled = false;
      loading = false;
    }
  }

  // ---- controls ----
  function moveColumn(c, distance) {
    const next = Math.max(0, Math.min(limits[c], scroll[c] + distance));
    if (Math.abs(next - scroll[c]) < 1) return false;
    manual[c] = true;
    scroll[c] = next;
    render();
    return true;
  }
  $("fi-heads").onclick = (e) => {
    const button = e.target.closest("button[data-column]");
    if (button) moveColumn(Number(button.dataset.column), Number(button.dataset.direction) * $("fi-scene").clientHeight * 0.75);
  };
  $("fi-scene").addEventListener("wheel", (e) => {
    if (showAll || e.ctrlKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
    const scene = $("fi-scene"), x = (e.clientX - scene.getBoundingClientRect().left) / scene.clientWidth;
    const c = COL.findIndex((col) => x >= col.left && x <= col.left + col.width);
    const scale = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? scene.clientHeight : 1;
    if (c >= 0 && moveColumn(c, e.deltaY * scale)) e.preventDefault();
  }, { passive: false });
  $("fi-show-all").onclick = (e) => {
    showAll = !showAll;
    e.currentTarget.setAttribute("aria-pressed", String(showAll));
    e.currentTarget.textContent = showAll ? "Compact map" : "Show all";
    render();
  };
  $("fi-rail").onclick = (e) => { const b = e.target.closest("button[data-k]"); if (b && !b.disabled) jump(+b.dataset.k, 3); };
  $("fi-rows").onclick = (e) => { const tr = e.target.closest("tr[data-k]"); if (tr) { jump(+tr.dataset.k, 3); $("fi-stage").scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" }); } };
  $("fi-risky").onclick = (e) => { const li = e.target.closest("li[data-n]"); if (li) pick(2, +li.dataset.n); };
  $("fi-run").onclick = load;
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("view-impact").hidden && selected) { selected = null; $("fi-detail").hidden = true; render(); } });
  new ResizeObserver(() => render(true)).observe($("fi-scene"));
  setInterval(() => { if (!playing && !$("view-impact").hidden) render(); }, 500);

  window.impactPage = {
    show() { if (Date.now() - lastRead > STALE_MS) load(); else requestAnimationFrame(() => render(true)); },
  };
})();
