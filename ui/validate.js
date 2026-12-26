/*
 * Validate: stop workers, apply the recommended change, stop the same workers again.
 *
 * The server watches and writes; this page shows its record and offers one next action at a time. Nothing
 * here is replayed or estimated: "Observed" is drawn only from samples the server read.
 */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
  const icon = (name) => `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
  const scope = () => window.applicationScope.namespace;
  const ACTIVE = ["watching", "down", "returning"], MOVING = ["applying", "rolling", "checking", "resetting", "restoring"];
  const STATE = { available: ["ok", "Stays up"], degraded: ["warn", "Fewer replicas"], down: ["bad", "Down"], "down-before": ["none", "Down before"] };
  const SEEN = { ...STATE, available: ["ok", "Stayed up"] };
  const SHOWN_CARDS = 12, SHOWN_CHARTS = 8, SHOWN_ROWS = 10;
  const HOLDS = [["0", "Auto"], ["300", "5 min"], ["600", "10 min"], ["1200", "20 min"], ["custom", "Custom"], ["", "Until I start them"]];
  const charts = window.validateCharts, flows = window.validateWorkflows;

  let data = null, plan = null, options = null, optionsError = null;
  let chosen = new Set(), hold = "0", minutes = 15, picked = null, choosing = false, confirming = false, look = null, wanted = null, again = false;
  let sending = false, timer = null, polledAt = 0, known = new Set(), asked = 0;
  let measure = true, tries = {}, pathErrors = {}, trying = false, results = null, roles = [], single = [], check = true, avoid = null;
  const more = { workers: false, services: false, usage: false };

  // ---- reading the record ----
  const exp = () => data?.experiment ?? null;
  const change = () => exp()?.change ?? null;
  const last = (phase) => (exp()?.trials ?? []).filter((t) => t.phase === phase).at(-1) ?? null;
  const running = () => (exp()?.trials ?? []).find((t) => ACTIVE.includes(t.state)) ?? null;
  const short = (label) => { const parts = label.split(" + "); return parts.length > 3 ? `${parts.slice(0, 2).join(" + ")} + ${parts.length - 2} more` : label; };
  const option = () => options?.find((o) => o.id === picked) ?? null;
  const names = (list) => list.length > 2 ? plural(list.length, "worker") : list.join(" and ");
  const them = (list) => list.length > 1 ? "them" : "it";
  const selection = () => plan ? plan.live.nodes.map((n) => n.name).filter((n) => chosen.has(n)) : [];
  const canStop = () => data?.canChange && selection().length > 0 && selection().every((n) => plan.containers[n]);
  const holdSeconds = () => hold === "" ? null : hold === "custom" ? minutes * 60 : Number(hold);
  const compared = (t) => t && !ACTIVE.includes(t.state) && ["matched", "different"].includes(t.comparison.verdict);

  function step() {
    if (last("after")) return 3;
    if (change() || choosing) return 2;
    return 1;
  }
  const shownStep = () => look ?? step();
  const shownTrial = () => { const s = shownStep(); return s === 1 ? last("before") : s === 3 ? last("after") : null; };

  // ---- the three steps, each with its result ----
  function journey() {
    const c = change(), now = step();
    const count = (t) => {
      if (!t) return null;
      if (compared(t)) return { n: t.comparison.observedDown.length, of: t.comparison.compared, tone: t.comparison.observedDown.length ? "bad" : "ok",
        flows: t.comparison.comparedWorkflows ? t.comparison.workflows.filter((r) => r.measured && r.measured !== "survives").length : null, asked: t.comparison.workflows.filter((r) => r.measured).length };
      return { text: ACTIVE.includes(t.state) ? { watching: t.stops && t.stopAt ? "Stopped" : "Watching", down: plural(t.workers.length, "worker") + " down", returning: "Recovering" }[t.state] : "Not compared", tone: ACTIVE.includes(t.state) ? "run" : "none" };
    };
    const fix = c ? { text: short(c.label), full: c.label, tone: MOVING.includes(c.state) ? "run" : c.state === "stuck" ? "bad" : c.state === "reset" ? "none" : "ok",
      sub: { applying: "Applying", rolling: "Rolling out", checking: "Checking", applied: "Applied", kept: "Kept", stuck: "Did not finish", resetting: "Resetting", restoring: "Resetting", reset: "Reset" }[c.state] } : null;
    const cards = [["Stop workers", "server", count(last("before"))], ["Apply the change", "agent", fix], ["Stop them again", "refresh", count(last("after"))]];
    put("vd-journey", cards.map(([title, glyph, r], i) => {
      const n = i + 1, open = n === shownStep(), can = r || n === now;
      const value = !r ? '<span class="vd-none">—</span>' : r.n != null ? `<b class="vd-num">${r.n}</b><span>of ${r.of} services</span>${r.flows != null ? `<b class="vd-num">${r.flows}</b><span>of ${r.asked} workflows</span>` : ""}<span>down</span>` : `<b class="vd-word" title="${esc(r.full ?? r.text)}">${esc(r.text)}</b>${r.sub ? `<span>${r.sub}</span>` : ""}`;
      return `<li class="${r ? r.tone : ""}${n === now ? " now" : ""}"><button type="button" data-step="${n}" ${open ? 'aria-current="step"' : ""} ${can ? "" : "disabled"}>
        <span class="vd-step">${icon(glyph)}</span><span class="vd-title">${n}. ${title}</span><span class="vd-result">${value}</span></button></li>`;
    }).join(""));
  }

  // ---- the workers ----
  function map() {
    const live = exp()?.live ?? plan?.live;
    if (!live) return put("vd-map", "");
    const s = shownStep(), t = running(), o = s === 2 && !change() ? option() : null;
    const target = new Set(t?.workers ?? []), pickable = !t && !exp()?.busy && (s === 1 && !choosing || s === 3 || change()?.state === "applied");
    // Many workers: the ones that matter now stay in view.
    const matters = (n) => target.has(n.name) || pickable && chosen.has(n.name) || n.ready !== true;
    const shown = more.workers || live.nodes.length <= SHOWN_CARDS ? live.nodes : [...live.nodes].sort((a, b) => matters(b) - matters(a)).slice(0, SHOWN_CARDS);
    const targets = new Set((change()?.targets ?? []).map((x) => x.name));
    put("vd-map", shown.map((n) => {
      const pods = live.pods.filter((p) => p.node === n.name), up = n.ready === true, unknown = n.ready == null;
      const soon = o ? o.placement.filter((p) => p.worker === n.name && p.added) : [];
      const moved = o ? movedTo(o, n.name, live) : [];
      const chips = pods.map((p) => `<li class="vd-pod ${p.ready && up ? "ok" : "bad"}${known.size && !known.has(p.name) ? " fresh" : ""}" title="${esc(p.name)}"><i aria-hidden="true"></i><span>${esc(p.services[0])}</span>${p.ready ? "" : "<em>not ready</em>"}</li>`)
        .concat([...soon.map((p) => [p.service, "new"]), ...moved.map((m) => [m, "moves here"])].map(([name, why]) => `<li class="vd-pod sim"><i aria-hidden="true"></i><span>${esc(name)}</span><em>${why}</em></li>`));
      const down = plan?.predicted?.[n.name] && Object.entries(plan.predicted[n.name].services).filter(([, v]) => v === "down").map(([k]) => k);
      const foot = pickable && down ? (down.length ? `<b>${down.length}</b> would go down` : "Nothing would go down") : "";
      const selected = target.size ? target.has(n.name) : pickable && chosen.has(n.name);
      const busy = target.has(n.name) && t.stops ? (t.startAt ? "Starting" : t.stopAt ? "Stopping" : "Next") : target.has(n.name) ? "Stop this one" : null;
      const inner = `<span class="vd-host">${icon("server")}<b title="${esc(n.name)}">${esc(n.name)}</b>${pickable && up ? '<span class="vd-check" aria-hidden="true"></span>' : `<span class="vd-tag">${unknown ? "Unknown" : up ? busy ?? "Ready" : t?.startAt ? "Starting" : "Stopped"}</span>`}</span>
        <ul>${chips.join("") || '<li class="vd-pod none">No pods</li>'}</ul>${foot ? `<span class="vd-foot ${down.length ? "bad" : "ok"}">${foot}</span>` : ""}`;
      const cls = `vd-worker${up ? "" : unknown ? " unknown" : " down"}${selected ? " sel" : ""}`;
      return pickable && up ? `<button type="button" class="${cls}" data-worker="${esc(n.name)}" aria-pressed="${selected}">${inner}</button>` : `<div class="${cls}">${inner}</div>`;
    }).join(""));
    moreButton("vd-map-more", "workers", live.nodes.length, SHOWN_CARDS, "workers");
    const all = $("vd-all"), ready = live.nodes.filter((n) => n.ready === true).length;
    all.hidden = !pickable || ready < 2;
    all.textContent = chosen.size >= ready ? "Choose none" : "Choose all";
    known = new Set(live.pods.map((p) => p.name));
    $("vd-map-t").textContent = o ? "After this change" : "Workers now";
    $("vd-map-h").textContent = o ? "Predicted placement; Kubernetes chooses the real worker" : targets.size && s === 2 ? "Live" : exp()?.live ? "Live" : pickable ? "Choose one or more to stop" : "";
  }
  // Pods the option takes off one worker and puts on another: more of a Service here than today, not counted as added.
  function movedTo(o, name, live) {
    const out = [];
    for (const service of live.services) {
      const want = o.placement.filter((p) => p.worker === name && p.service === service && !p.added).length;
      const have = live.pods.filter((p) => p.node === name && p.ready && p.services.includes(service)).length;
      for (let i = have; i < want; i++) out.push(service);
    }
    return out;
  }

  // ---- predicted against observed ----
  function table() {
    const t = shownTrial(), s = shownStep(), box = $("vd-compare");
    const from = t ? null : s === 2 ? null : plan?.together;
    box.hidden = !t && !from;
    if (box.hidden) return;
    const c = t?.comparison;
    const every = t ? c.services : Object.entries(from.services).map(([service, predicted]) => ({ service, predicted, observed: null, match: null }));
    // The services something happens to come first; the rest wait behind one button.
    const rank = (r) => r.match === false ? 0 : r.observed === "down" || r.predicted === "down" ? 1 : r.observed === "degraded" || r.predicted === "degraded" ? 2 : 3;
    const sorted = [...every].sort((a, b) => rank(a) - rank(b) || a.service.localeCompare(b.service));
    const affected = sorted.filter((r) => rank(r) < 3).length, few = every.length <= SHOWN_ROWS ? every.length : Math.min(20, Math.max(affected, 1));
    const rows = more.services ? sorted : sorted.slice(0, few);
    moreButton("vd-rows-more", "services", every.length, few, "services", few === affected ? `Show only the ${affected} affected` : "Show fewer");
    const total = t ? charts.total(t) : 1;
    const seen = t && c.observedDown != null;
    $("vd-compare-h").textContent = `${names(t ? c.workers : selection())} ${(t ? c.workers : selection()).length > 1 ? "stop" : "stops"}${t ? ` · ${t.phase} the change` : ""}`;
    const score = $("vd-score");
    score.hidden = !seen;
    if (seen) { score.className = `chip ${c.matched === c.compared ? "ok" : "bad"}`; score.textContent = `${c.matched} of ${c.compared} as predicted`; }
    const pill = (state, words) => state ? `<span class="vd-pill ${words[state][0]}">${words[state][1]}</span>` : '<span class="vd-none">—</span>';
    put("vd-rows", rows.map((r) => `<tr><th scope="row">${esc(r.service)}</th><td data-l="Predicted">${pill(r.predicted, STATE)}</td><td data-l="Observed">${pill(r.observed, SEEN)}</td>
      <td class="vd-mark">${r.match == null ? "" : r.match ? `<span class="ok-t">${icon("ok")}<span class="visually-hidden">as predicted</span></span>` : `<span class="bad-t">${icon("failed")}<span class="visually-hidden">not as predicted</span></span>`}</td>
      <td class="vd-lane-cell">${t ? lane(t, r, total) : '<div class="vd-lane empty"></div>'}</td></tr>`).join(""));
    const width = $("vd-axis").clientWidth;
    axis("vd-axis", t, width);
  }

  // ---- workflows: the requests to send, then what they got ----
  const ready = () => (plan?.requests ?? []).filter((r) => r.paths.length);
  function workflows() {
    const t = shownTrial(), shown = !t || again, rows = plan?.requests ?? [];
    $("vd-requests").hidden = !shown || shownStep() === 2 || running() || !rows.length;
    if (!$("vd-requests").hidden) {
      put("vd-ask-rows", flows.requests(rows, tries, pathErrors, !canChange()));
      const failed = ready().filter((r) => r.workflow in tries && !(tries[r.workflow] >= 200 && tries[r.workflow] < 400)).length;
      $("vd-requests-h").textContent = failed ? `${plural(failed, "request")} did not work, so ${failed > 1 ? "those workflows" : "that workflow"} cannot be measured` : "Sent while the workers are down. Separate steps with a space.";
      $("vd-try").disabled = trying || !ready().length || !canChange();
      $("vd-try").textContent = trying ? "Trying…" : "Try them once";
    }
    $("vd-flows").hidden = !t || !t.comparison.workflows.length;
    if ($("vd-flows").hidden) return;
    const c = t.comparison, badge = $("vd-flows-score");
    axis("vd-flows-axis", t, $("vd-flows-axis").clientWidth);
    put("vd-flow-rows", flows.outcomes(t, charts.total(t)));
    put("vd-findings", flows.finding(t));
    $("vd-flows-h").textContent = t.requests.length ? "" : "No requests were sent in this run";
    badge.hidden = !c.comparedWorkflows;
    badge.className = `chip ${c.matchedWorkflows === c.comparedWorkflows ? "ok" : "bad"}`;
    badge.textContent = `${c.matchedWorkflows} of ${c.comparedWorkflows} as predicted`;
  }
  const surely = () => roles.flatMap((w) => w.changes.map((c) => ({ workflow: w.workflow, service: c.service, role: c.to })));
  function corrections() {
    $("vd-roles").hidden = !roles.length || Boolean(exp()?.busy);
    if ($("vd-roles").hidden) return;
    put("vd-role-rows", flows.roles(roles, !canChange() || sending));
    $("vd-roles-all").hidden = surely().length < 2;
    $("vd-roles-all").disabled = !canChange() || sending;
  }
  async function useRoles(list) {
    if (sending) return;
    sending = true; render();
    const r = await window.api.post("/api/validation/roles", { namespace: scope(), roles: list }), answer = r.ok ? r.data : { ok: false, error: { message: r.error } };
    sending = false;
    if (answer.ok) { results = answer.results; roles = answer.roles; options = null; fail(""); await loadPlan(); }
    render();
    if (!answer.ok) fail(answer.error.message);
  }
  function overall() {
    $("vd-results").hidden = !results?.trials.length;
    if ($("vd-results").hidden) return;
    const r = flows.results(results);
    put("vd-scores", r.scores); put("vd-case-rows", r.cases);
    $("vd-results-h").textContent = r.note;
  }
  function axis(id, t, width) {
    const total = t ? charts.total(t) : 1, marks = t && width ? charts.labels(charts.events(t), (at) => width * at / total, width) : [];
    $(id).style.height = `${18 * (Math.max(-1, ...marks.map((m) => m.row)) + 1)}px`;
    put(id, marks.map((m) => `<span class="${m.left ? "left" : ""}" style="left:${100 * m.at / total}%;top:${18 * m.row}px">${m.label}</span>`).join(""));
  }
  function lane(t, r, total) {
    const parts = t.segments.map((s, i) => {
      const to = t.segments[i + 1]?.from ?? (ACTIVE.includes(t.state) ? t.seconds : s.to);
      const n = s.ready?.[r.service], tone = s.unknown ? "unknown" : !r.before ? "none" : n === 0 ? "bad" : n < r.before ? "warn" : "ok";
      return { from: s.from, to, tone };
    }).reduce((out, s) => { const prev = out.at(-1); if (prev?.tone === s.tone) prev.to = s.to; else out.push(s); return out; }, []);
    const words = r.downSeconds ? `down for ${clock(r.downSeconds)}` : r.observed ? SEEN[r.observed][1] : "watching";
    return `<div class="vd-lane" role="img" aria-label="${esc(r.service)}: ${words}">${parts.map((s) => `<i class="${s.tone}" style="left:${100 * s.from / total}%;width:${Math.max(0.4, 100 * (s.to - s.from) / total)}%">${s.tone === "bad" && (s.to - s.from) / total > 0.12 ? clock(s.to - s.from) : ""}</i>`).join("")}</div>`;
  }

  // ---- charts of what was recorded ----
  function moreButton(id, key, count, few, word, less = "Show fewer") {
    const button = $(id);
    button.hidden = count <= few;
    button.textContent = more[key] ? less : `Show all ${count} ${word}`;
  }
  function drawCharts() {
    const t = shownTrial(), box = $("vd-charts"), before = last("before");
    box.hidden = !t || !t.segments.length;
    if (box.hidden) return;
    const width = $("vd-chart-services").clientWidth, both = t.phase === "after" && before && compared(before) ? [before, t] : [t];
    put("vd-chart-services", both.map((x) => `${both.length > 1 ? `<h3>${x.phase === "before" ? "Before the change" : "After the change"}</h3>` : ""}${charts.services(x, width)}`).join(""));
    $("vd-usage").hidden = !t.usage.length;
    if (!t.usage.length) return;
    const load = charts.workers(t, $("vd-usage").clientWidth, more.usage ? Infinity : SHOWN_CHARTS);
    $("vd-chart-workers").style.gridTemplateColumns = `repeat(${load.columns}, minmax(0, 1fr))`;
    put("vd-chart-workers", load.html);
    $("vd-usage-h").textContent = load.scale;
    moreButton("vd-usage-more", "usage", load.count, SHOWN_CHARTS, "workers");
    put("vd-usage-rows", charts.table(t));
  }

  // ---- the change: what is written, what it is predicted to do ----
  const show = (v) => v == null ? "none" : Array.isArray(v) ? (v.length ? v.map((r) => `${({ "kubernetes.io/hostname": "across workers", "topology.kubernetes.io/zone": "across zones" })[r.topologyKey] ?? r.topologyKey} · ${r.whenUnsatisfiable === "DoNotSchedule" ? "required" : "preferred"}`).join(", ") : "none") : String(v);
  const FIELD = { replicas: "Replicas", topologySpreadConstraints: "Spread rule", minReplicas: "Autoscaler minimum" };
  function details() {
    const c = change(), o = option(), box = $("vd-change");
    box.hidden = shownStep() !== 2 || !(c || o);
    if (box.hidden) return;
    const targets = c?.targets ?? o.targets ?? [];
    put("vd-fields", targets.flatMap((t) => Object.keys(t.desired).filter((k) => JSON.stringify(t.prior[k]) !== JSON.stringify(t.desired[k])).map((k, i) =>
      `<tr><th scope="row">${i ? `<span class="visually-hidden">${esc(t.name)}</span>` : esc(t.name)}</th><td>${FIELD[k]}</td><td class="muted">${esc(show(t.prior[k]))}</td><td aria-hidden="true">→</td><td><b>${esc(show(t.desired[k]))}</b></td></tr>`)).join(""));
    const before = c ? c.predictedBefore : plan?.predicted ?? {};
    const downs = (p) => p && Object.entries(p.services).filter(([, v]) => v === "down").map(([k]) => k);
    const after = (w) => c ? downs(c.predictedAfter?.[w]) : o.predicted[w]?.down;
    put("vd-effect", Object.keys(before).slice(0, SHOWN_CARDS).map((w) => { const a = downs(before[w]), b = after(w);
      return `<li><span>${esc(w)} stops</span><b class="${a.length ? "bad-t" : "ok-t"}" title="${esc(a.join(", "))}">${a.length}</b><span aria-hidden="true">→</span><b class="${b == null ? "" : b.length ? "bad-t" : "ok-t"}" title="${esc((b ?? []).join(", "))}">${b == null ? "—" : b.length}</b></li>`; }).join(""));
    $("vd-effect-h").textContent = c?.predictedAfter ? "Recalculated from the pods now running" : "Predicted";
  }

  // ---- the next action ----
  const primary = (act, label, off) => `<button type="button" class="button button-primary vd-go" data-act="${act}" ${off || sending ? "disabled" : ""}>${label}</button>`;
  const second = (act, label) => `<button type="button" class="button" data-act="${act}" ${sending ? "disabled" : ""}>${label}</button>`;
  const canChange = () => data?.canChange;
  const onlyInside = '<p class="muted small">Changing the cluster works only inside Docker Desktop.</p>';

  function next() {
    const c = change(), t = running(), result = exp()?.result;
    if (!plan) return ["", "Reading the cluster", '<p class="muted">Finding workers and pods.</p>', ""];
    if (t) return trialAction(t);
    if (c && MOVING.includes(c.state)) return ["run", c.state.startsWith("res") ? "Putting it back" : c.state === "checking" ? "Checking the workflows" : "Applying the change", c.state === "checking" ? "<p>Sending each workflow a few requests with every worker up.</p>" : bars(c), ""];
    if (c?.state === "stuck") return ["bad", "The change did not finish", `<p>${esc(c.error)}</p>${canChange() ? "" : onlyInside}`, primary("reset", "Reset", !canChange())];
    const after = last("after"), before = last("before"), checked = c?.check;
    if (c?.state === "applied" && checked?.broken.length) return ["bad", `The change broke ${checked.broken.length > 1 ? plural(checked.broken.length, "workflow") : esc(checked.broken[0])}`,
      `<ul class="vd-broken">${checked.workflows.filter((w) => w.broken).map((w) => `<li><span>${esc(w.workflow)}</span><b class="bad-t">${w.failed} of ${w.sent} failed</b></li>`).join("")}</ul>${avoidList(checked.suspects)}${canChange() ? "" : onlyInside}`,
      primary("undo", "Reset", !canChange()) + second("keep", "Keep it anyway")];
    if (c?.state === "reset") return ["", "Back to how it was", "<p>The Deployments hold their original settings again.</p>", primary("new", "New experiment")];
    const idle = plan.live.nodes.filter((n) => n.ready !== true).map((n) => n.name);
    if (idle.length) {
      const waiting = idle.filter((n) => plan.containers[n] !== false), stopped = idle.filter((n) => plan.containers[n] === false);
      return stopped.length && canChange() ? ["bad", `${esc(names(stopped))} ${stopped.length > 1 ? "are" : "is"} stopped`, `<p>Start ${them(stopped)} before the next experiment.</p>`, primary("wake", `Start ${esc(names(stopped))}`)]
        : ["run", `Waiting for ${esc(names(waiting))}`, "<p>Not Ready yet.</p>", ""];
    }
    if (!c && !Object.values(plan.ready).some(Boolean)) return ["warn", "Nothing is running", `<p>No service in <b>${esc(scope())}</b> has a ready pod. Start the application first.</p>`, ""];
    if (choosing && !c) return chooseAction();
    if (again) return stopAction("", null, second("unagain", "Back"));
    if (after && !choosing) {
      const again = c.state === "kept" ? "" : second("again", "Run again");
      const keep = c.state === "kept" ? primary("new", "New experiment") : primary("keep", "Keep the change");
      const [tone, title, body] = verdict(after, result);
      return [tone, title, body + (canChange() ? "" : onlyInside), keep + (canChange() ? second("reset", "Reset") : "") + again];
    }
    if (c) {
      const asked = checked?.workflows.filter((w) => w.broken === false).length, [tone, title, body, buttons] = stopAction("ok", "The change is live", canChange() ? second("reset", "Reset") : "");
      return [tone, title, (asked ? `<p class="ok-t">${plural(asked, "workflow")} still answer${asked === 1 ? "s" : ""}.</p>` : "") + body, buttons];
    }
    if (before) {
      const [tone, title, body] = verdict(before, null);
      return [tone, title, body, primary("choose", "Choose the change") + second("again", "Run again")];
    }
    return stopAction("", null, second("choose", "Skip to the change"));
  }

  // Choose how long, then one button stops the workers, records what happens and starts them again.
  function stopAction(tone, title, extra) {
    const list = selection(), p = plan.together, who = esc(names(list));
    if (!list.length) return [tone, title ?? "Choose workers", "<p>Click the workers that should fail together.</p>", primary("start", "Stop workers", true) + extra];
    const down = p ? Object.values(p.services).filter((v) => v === "down").length : null, flows = p?.failedWorkflows.length;
    const forecast = p ? `<p class="muted small">Predicted</p><div class="vd-ba"><div><span class="${down ? "bad-t" : "ok-t"}">${down}</span><small>services down</small></div>${p.assessedWorkflows ? `<div><span class="${flows ? "bad-t" : "ok-t"}">${flows}</span><small>of ${plural(p.assessedWorkflows, "workflow")} down</small></div>` : ""}</div>` : '<p class="muted">Predicting…</p>';
    if (!canStop()) return [tone, title ?? `Stop ${who}`, `${forecast}<p class="muted small">${canChange() ? "These workers do not run in this Docker. Stop them yourself; this page records it." : "Workers can be stopped only inside Docker Desktop. Stop them yourself; this page records it."}</p>`, primary("start", "Start watching", !p) + extra];
    const seconds = holdSeconds();
    const hint = seconds === 0 ? "About two minutes: until the effect is recorded." : seconds === null ? "They stay stopped until you press Start." : seconds >= 300 ? "After about 5 minutes Kubernetes moves their pods to other workers." : "Then they start again.";
    const time = `<fieldset class="vd-hold"><legend>Keep ${them(list)} stopped</legend><div>${HOLDS.map(([v, label]) => `<label><input type="radio" name="vd-hold" value="${v}" ${v === hold ? "checked" : ""}><span>${label}</span></label>`).join("")}</div>
      ${hold === "custom" ? `<label class="vd-minutes"><input type="number" id="vd-minutes" min="1" max="1440" step="1" value="${minutes}" inputmode="numeric"> minutes</label>` : ""}<p class="muted small">${hint}</p></fieldset>`;
    const asks = ready().length;
    const ask = asks ? `<label class="vd-measure"><input type="checkbox" id="vd-measure" ${measure ? "checked" : ""}><span><b>Measure ${plural(asks, "workflow")}</b><small>One real request every 2 seconds to each. Links that change data will change it.</small></span></label>` : "";
    return [tone, title ?? `Stop ${who}`, forecast + ask + time, primary("start", `Stop ${list.length > 1 ? plural(list.length, "worker") : who}`, !p) + extra];
  }

  function trialAction(t) {
    const who = esc(names(t.workers)), blind = t.unreadable ? `<p class="bad-t">The cluster cannot be read: ${esc(t.unreadable)}</p>` : "";
    if (!t.stops) {
      if (t.state === "watching") return ["run", `Now stop ${who}`, `<p class="muted">Kubernetes notices after about 40 seconds.</p>${blind}`, second("stop", "Cancel")];
      if (t.state === "down") return ["bad", t.settledAt ? `Start ${who} again` : `${who} down`, `<p>${t.settledAt ? "The effect is recorded." : "Waiting for Kubernetes to mark every pod."}</p>${blind}`, second("stop", "End now")];
      return ["run", "Waiting for recovery", `<p>The pods are starting.</p>${blind}`, second("stop", "End now")];
    }
    const now = t.startedAt + t.seconds, left = t.hold && t.stopAt && !t.startAt ? Math.max(0, t.stopAt + t.hold - now) : null;
    const stages = [["Record normal operation", t.startedAt, t.stopAt], ["Stopped, Kubernetes has not noticed", t.stopAt, t.downAt ?? t.startAt], ["Record the effect", t.downAt, t.startAt],
      ["Start again", t.startAt, t.returnedAt], ["Services recover", t.returnedAt, t.recoveredAt]];
    const list = stages.map(([label, from, to]) => `<li class="${to != null && from != null ? "done" : from != null ? "now" : ""}"><span>${label}</span><em>${from == null ? "" : clock((to ?? now) - from)}</em></li>`).join("");
    const trouble = t.workerError ? `<p class="bad-t">${esc(t.workerError)}</p>` : "";
    const countdown = left != null ? `<p>Starts again in <b>${clock(left)}</b></p>` : t.hold === null && t.stopAt && !t.startAt ? `<p>Stopped until you start ${them(t.workers)}.</p>` : "";
    const title = t.startAt ? `Starting ${who}` : t.stopAt ? `${who} stopped` : `Stopping ${who} soon`;
    const button = !t.stopAt ? second("stop", "Cancel") : t.startAt ? second("stop", "Stop recording") : t.release ? second("stop", "Starting…") : t.hold === null ? primary("stop", `Start ${who}`) : second("stop", `Start ${them(t.workers)} now`);
    return [t.startAt ? "run" : t.stopAt ? "bad" : "run", title, `<ol class="vd-stages">${list}</ol>${countdown}${trouble}${blind}`, button];
  }

  function verdict(t, result) {
    const c = t.comparison;
    if (c.verdict === "not-comparable") return ["warn", "No comparison this time", `<p>${esc(c.reason)}.</p>`];
    if (c.verdict === "waiting") return ["warn", "No worker went down", `<p>${esc(t.workerError ?? "It ended before Kubernetes noticed.")}</p>`];
    if (result && !result.comparable) return ["warn", "Different workers", `<p>${esc(result.reason)}.</p>`];
    if (result) {
      const b = result.before.down.length, a = result.after.down.length;
      const tone = { improved: "ok", same: "warn", worse: "bad" }[result.outcome];
      const real = result.measuredWorkflows > 0, wb = real ? result.before.measured : result.before.workflows, wa = real ? result.after.measured : result.after.workflows;
      const flow = result.assessedWorkflows ? `<div><span class="${wb.length ? "bad-t" : "ok-t"}">${wb.length}</span><i>→</i><span class="${wa.length ? "bad-t" : "ok-t"}">${wa.length}</span><small>workflows down, ${real ? "measured" : "from services"}</small></div>` : "";
      return [tone, { improved: "The change helped", same: "No difference", worse: "It got worse" }[result.outcome],
        `<div class="vd-ba"><div><span class="${b ? "bad-t" : "ok-t"}">${b}</span><i>→</i><span class="${a ? "bad-t" : "ok-t"}">${a}</span><small>services down</small></div>${flow}</div>
        ${result.broken?.length ? `<p class="bad-t">The change broke ${esc(result.broken.join(", "))}: requests failed with every worker up. Reset it.</p>` : ""}<p class="muted small">One run each, ${esc(names(result.workers))} stopped. Repeat it before you generalise.</p>`];
    }
    const wrong = c.comparedWorkflows - c.matchedWorkflows;
    if (wrong) return ["warn", "Not as predicted", `<div class="vd-ba"><div><span class="bad-t">${wrong}</span><small>of ${plural(c.comparedWorkflows, "workflow")} behaved differently</small></div><div><span class="${c.matched === c.compared ? "ok-t" : "bad-t"}">${c.compared - c.matched}</span><small>of ${plural(c.compared, "service")}</small></div></div>`];
    return c.verdict === "matched" ? ["ok", "As predicted", `<p>${c.observedDown.length ? `${c.observedDown.length > 6 ? `${c.observedDown.length} services` : esc(c.observedDown.join(", "))} went down.` : "Every service stayed up."}${c.comparedWorkflows ? ` All ${plural(c.comparedWorkflows, "measured workflow")} did as predicted.` : ""}</p>`]
      : ["warn", "Not as predicted", `<p>${c.compared - c.matched} of ${c.compared} services behaved differently.</p>`];
  }

  // Two copies of a Service that keeps its data in memory answer differently; the cluster does not say which do.
  function avoidList(suspects) {
    if (!suspects?.length) return "";
    avoid ??= new Set(suspects);
    return `<fieldset class="vd-avoid"><legend>Second copies may not share their data. Keep as one copy:</legend>${suspects.map((s) => `<label><input type="checkbox" data-avoid="${esc(s)}" ${avoid.has(s) ? "checked" : ""}><span>${esc(s)}</span></label>`).join("")}</fieldset>`;
  }
  const chips = (list, to, verb) => `<span class="vd-picks">${list.map((s) => `<button type="button" class="button" data-copy="${esc(s)}" data-single="${to}" aria-label="${verb} ${esc(s)}" ${canChange() && !sending ? "" : "disabled"}>${esc(s)}${icon("close")}</button>`).join("")}</span>`;
  const kept = () => single.length ? `<div class="vd-copies"><p class="muted small">Kept as one copy</p>${chips(single, false, "Allow a second copy of")}</div>` : "";
  async function setCopies(services, on) {
    const answer = await send("copies", { services, single: on });
    if (answer.ok) { confirming = false; await loadOptions(); }
  }

  function chooseAction() {
    const back = second("back", "Back");
    if (optionsError) return ["bad", "No changes to show", `<p>${esc(optionsError)}</p>`, primary("choose", "Try again") + back];
    if (!options) return ["run", "Finding changes", "<p>Testing placements on a copy.</p>", ""];
    if (!options.length) return single.length ? ["warn", "No safe change left", `<p>Nothing else improves this placement while these run as one copy. Give them shared storage first.</p>${kept()}`, back]
      : ["ok", "Nothing to change", "<p>No Deployment change improves this placement.</p>", back];
    const o = option();
    const asks = ready().length;
    if (confirming) return ["warn", "Apply this change?", `${o.copies.length ? `<div class="vd-copies"><p><b>Second copy of</b></p>${chips(o.copies, true, "Leave out")}<p class="muted small">Leave out a service that keeps its data in memory.</p></div>` : ""}${asks ? `<label class="vd-measure"><input type="checkbox" id="vd-check" ${check ? "checked" : ""}><span><b>Check ${plural(asks, "workflow")} before and after</b><small>A few real requests to each. Links that change data will change it.</small></span></label>` : ""}<p>${plural(o.targets.length, "object")} in <b>${esc(scope())}</b>: ${esc(o.targets.map((t) => t.name).join(", "))}. Their pods restart one by one.</p><p class="muted small">Today's settings are saved first, so Reset can restore them.</p>`,
      primary("apply", "Apply to cluster") + second("unconfirm", "Back")];
    const list = options.map((x) => `<label class="vd-opt"><input type="radio" name="vd-opt" value="${esc(x.id)}" ${x.id === picked ? "checked" : ""}><span title="${esc(x.label)}"><b>${esc(short(x.label))}</b><small>${x.addedPods ? `+${plural(x.addedPods, "pod")} · ` : ""}${Math.round(100 * x.baseScore.sNow / (x.baseScore.sOf || 1))}% → ${Math.round(100 * x.score.sNow / (x.score.sOf || 1))}% of ${plan.workflows ? "workflows" : "services"} up, one worker down</small>${x.broke.length ? `<small class="bad-t">Broke ${esc(x.broke.join(", "))} before</small>` : ""}${x.refused ? `<small class="bad-t">${esc(x.refused)}</small>` : x.notRead ? `<small class="warn-t">${plural(x.notRead, "check")} not read</small>` : ""}</span></label>`).join("");
    return ["", "Choose the change", `<fieldset class="vd-opts"><legend class="visually-hidden">Recommended changes</legend>${list}</fieldset>${kept()}${canChange() ? "" : onlyInside}`,
      primary("confirm", "Review and apply", !o || o.refused || !canChange()) + back];
  }

  const bars = (c) => `<ul class="vd-bars">${c.targets.map((t) => { const p = t.progress, share = p ? Math.min(100, 100 * p.available / Math.max(1, p.wanted)) : 0;
    return `<li class="${p?.done ? "ok" : ""}"><span>${esc(t.name)}</span><em>${p?.done ? "Ready" : p ? `${p.available} of ${p.wanted}` : "Waiting"}</em><i><u style="width:${p?.done ? 100 : share}%"></u></i></li>`; }).join("")}</ul>`;

  function action() {
    const [tone, title, body, buttons] = next();
    $("vd-action").className = `vd-action ${tone}`;
    if ($("vd-next").textContent !== title) $("vd-next").innerHTML = title;
    put("vd-body", body);
    put("vd-buttons", buttons);
    const t = running();
    $("vd-clock").hidden = !t;
    if (t) $("vd-clock").textContent = clock(t.seconds + (performance.now() - polledAt) / 1000);
  }

  function past() {
    const list = data?.history ?? [];
    $("vd-past").hidden = !list.length;
    put("vd-past-rows", list.slice(0, 5).map((h) => `<tr><td>${new Date(h.createdAt * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}</td><td>${h.change ? `${esc(short(h.change.label))} · ${h.change.state}` : "No change"}</td><td>${h.result?.comparable ? `${h.result.before.down.length} → ${h.result.after.down.length} down` : "—"}</td></tr>`).join(""));
  }

  // Replaces markup only when it changed, so focus and running transitions survive the polling.
  function put(id, html) {
    const node = $(id), active = document.activeElement;
    if (node._html === html) return;
    const held = active?.id && node.contains(active) ? { id: active.id, value: active.value, text: active.type === "text" } : null;
    node.innerHTML = html; node._html = html;
    const back = held && $(held.id);
    if (back && back !== document.activeElement) { if (held.text) back.value = held.value; back.focus(); }
  }

  function render() {
    if (!plan && !data) return;
    const p = plan?.live;
    $("vd-summary").textContent = p ? `${scope()} · ${plural(p.nodes.length, "worker")} · ${plural(p.services.length, "service")} · ${plural(plan.workflows, "workflow")}` : "Reading…";
    $("vd-evidence").hidden = !exp()?.trials.length;
    if (exp()?.note) fail(exp().note);
    $("vd-left").classList.toggle("result-first", Boolean(shownTrial()) && !running() && !again);
    journey(); map(); workflows(); table(); drawCharts(); details(); action(); corrections(); overall(); past();
  }

  // ---- talking to the server ----
  function fail(message) { $("vd-error").textContent = message || ""; $("vd-error").hidden = !message; }
  const read = async (path, query = "") => { const r = await window.api.get(`/api/validation${path}?namespace=${encodeURIComponent(scope())}${query}`); return r.ok ? r.data : { ok: false, error: { message: r.error } }; };

  // worker2 before worker10.
  const inOrder = (live) => live?.nodes.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  function take(body) {
    const was = exp(), phase = (e) => `${e?.id}:${e?.change?.state}:${e?.trials.map((t) => t.state)}`;
    data = body; polledAt = performance.now(); inOrder(exp()?.live);
    return phase(was) !== phase(exp());
  }
  async function loadPlan() {
    const mine = ++asked, want = chosen.size ? [...chosen] : last("before")?.workers ?? [];
    let body = await read("/plan", want.map((w) => `&workers=${encodeURIComponent(w)}`).join(""));
    if (mine !== asked) return;
    if (!body.ok) { fail(body.error.message); return; }
    plan = body; inOrder(plan.live);
    const ready = plan.live.nodes.filter((n) => n.ready && plan.predicted[n.name]).map((n) => n.name);
    chosen = new Set(want.filter((w) => ready.includes(w)));
    if (!want.length && ready.length) {  // start with the worker whose failure hurts most
      const impact = (n) => Object.values(plan.predicted[n].services).filter((v) => v === "down").length;
      const worst = [...ready].sort((x, y) => impact(y) - impact(x))[0];
      chosen = new Set([worst]);
      plan.together = plan.predicted[worst];
    } else if (chosen.size !== want.length) plan.together = chosen.size === 1 ? plan.predicted[[...chosen][0]] : null;
  }
  async function choose(list) {
    chosen = new Set(list);
    again = Boolean(last(change() ? "after" : "before"));  // a new choice after a result: offer to stop these
    if (chosen.size < 2) { asked += 1; plan.together = plan.predicted[list[0]] ?? null; render(); return; }
    plan.together = null; render();
    await loadPlan(); render(); schedule();
  }
  async function poll() {
    clearTimeout(timer);
    if ($("view-validate").hidden) return;
    const body = await read("");
    if (!body.ok) { fail(body.error.message); }
    else if (!exp()?.busy && !body.experiment?.busy) { take(body); await loadPlan(); }  // waiting for a worker to be Ready
    else {
      const wasBusy = exp()?.busy, moved = take(body);
      if (!sending) fail("");
      if (moved) look = null;
      if (moved && wasBusy && !exp()?.busy) await loadPlan();
    }
    if (!exp()?.busy) await loadResults();
    render();
    schedule();
  }
  async function loadResults() { const body = await read("/results"); if (body.ok) { results = body.results; roles = body.roles; } }
  async function savePath(input) {
    const id = input.dataset.path, row = plan.requests.find((r) => r.workflow === id), paths = input.value.trim().split(/\s+/).filter(Boolean);
    if (!paths.length || paths.join(" ") === row.paths.join(" ")) { input.value = row.paths.join(" "); delete pathErrors[id]; render(); return; }
    const r = await window.api.post(`/api/workflows/${encodeURIComponent(id)}/entry`, { service: row.service, port: row.port ?? row.ports[0], path: paths.at(-1), first: paths.slice(0, -1) });
    const answer = r.ok ? r.data : { ok: false, error: { message: r.error } };
    if (answer.ok) { row.paths = paths; row.port = answer.entry.port; delete pathErrors[id]; delete tries[id]; } else pathErrors[id] = answer.error.message;
    render();
  }
  function schedule() {
    clearTimeout(timer);
    if (exp()?.busy) timer = setTimeout(poll, 1000);
    else if (plan?.live.nodes.some((n) => n.ready !== true)) timer = setTimeout(poll, 3000);
  }
  async function send(path, body = {}) {
    if (sending) return false;
    sending = true; clearTimeout(timer); render();
    const r = await window.api.post(`/api/validation/${path}`, { namespace: scope(), ...body });
    sending = false;
    const answer = r.ok ? r.data : { ok: false, error: { message: r.error } };
    if (answer.ok) { take(answer); look = null; again = false; fail(""); if (!exp()?.busy) await loadPlan(); }
    render(); schedule();
    if (!answer.ok) fail(answer.error.message);
    return answer;
  }
  async function loadOptions() {
    options = null; optionsError = null; render();
    const body = await read("/changes");
    if (body.ok) { options = body.options; picked = options.find((o) => o.id === wanted)?.id ?? options.find((o) => !o.refused && !o.broke.length)?.id ?? options.find((o) => !o.refused)?.id ?? null; wanted = null; single = body.singleCopies; }
    else optionsError = body.error.message;
    render();
  }

  const ACTIONS = {
    start: () => send("trial/start", { workers: selection(), stop: Boolean(canStop()), hold: holdSeconds(), measure: Boolean(canChange() && measure && ready().length) }),
    again: () => { again = true; look = null; render(); },
    unagain: () => { again = false; render(); },
    try: async () => {
      trying = true; render();
      const r = await window.api.post("/api/validation/requests/try", { namespace: scope() }), answer = r.ok ? r.data : { ok: false, error: { message: r.error } };
      trying = false;
      if (answer.ok) { tries = answer.statuses; fail(""); } else fail(answer.error.message);
      render();
    },
    wake: () => send("workers/start"),
    all: () => { const ready = plan.live.nodes.filter((n) => n.ready === true).map((n) => n.name); choose(chosen.size >= ready.length ? [] : ready); },
    stop: () => send("trial/stop"),
    choose: () => { choosing = true; look = null; confirming = false; loadOptions(); },
    back: () => { choosing = confirming = false; render(); },
    confirm: () => { confirming = true; render(); },
    unconfirm: () => { confirming = false; render(); },
    apply: async () => {
      const o = option(), answer = await send("apply", { change: o.id, digest: o.digest, check: Boolean(check && ready().length) });
      confirming = false; avoid = null;
      if (answer.ok) choosing = false; else if (answer.error?.code === "CHANGE_OUTDATED") { loadOptions(); }
      render();
    },
    reset: () => send("reset"),
    undo: async () => { if (!avoid?.size || (await send("copies", { services: [...avoid], single: true })).ok) await send("reset"); },
    roles: () => useRoles(surely()),
    keep: () => send("keep"),
    new: async () => { if ((await send("close")).ok) { chosen = new Set(); choosing = false; await loadPlan(); render(); } },
  };

  const copy = async (button, text) => {
    const label = button.dataset.label ??= button.textContent;
    try { await navigator.clipboard.writeText(text); button.textContent = "Copied"; } catch { button.textContent = "Copy failed"; }
    setTimeout(() => { button.textContent = label; }, 1500);
  };

  $("view-validate").addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    if (button.dataset.role) useRoles([{ workflow: button.dataset.role, service: button.dataset.service, role: button.dataset.to }]);
    else if (button.dataset.copy) setCopies([button.dataset.copy], button.dataset.single === "true");
    else if (button.dataset.act) ACTIONS[button.dataset.act]();
    else if (button.dataset.more) { more[button.dataset.more] = !more[button.dataset.more]; render(); }
    else if (button.dataset.worker) {
      const name = button.dataset.worker, next = new Set(chosen);
      if (!next.delete(name)) next.add(name);
      choose([...next]); $("vd-map").querySelector(`[data-worker="${CSS.escape(name)}"]`)?.focus();
    }
    else if (button.dataset.step) { const n = Number(button.dataset.step); look = n === step() ? null : n; render(); $("vd-journey").querySelector(`[data-step="${n}"]`)?.focus(); }
  });
  $("vd-body").addEventListener("change", (event) => {
    if (event.target.id === "vd-minutes") { minutes = Math.min(1440, Math.max(1, Math.round(Number(event.target.value)) || 1)); event.target.value = minutes; render(); return; }
    if (event.target.id === "vd-check") { check = event.target.checked; return; }
    if (event.target.dataset.avoid) { avoid[event.target.checked ? "add" : "delete"](event.target.dataset.avoid); return; }
    if (event.target.id === "vd-measure") { measure = event.target.checked; return; }
    if (event.target.name === "vd-hold") { hold = event.target.value; render(); (hold === "custom" ? $("vd-minutes") : $("vd-body").querySelector("[name=vd-hold]:checked"))?.focus(); return; }
    if (event.target.name !== "vd-opt") return;
    picked = event.target.value; render();
    $("vd-body").querySelector("input:checked")?.focus();
  });
  $("vd-ask-rows").addEventListener("change", (event) => { if (event.target.dataset.path) savePath(event.target); });
  $("vd-ask-rows").addEventListener("keydown", (event) => { if (event.key === "Enter" && event.target.dataset.path) event.target.blur(); });
  $("vd-csv").addEventListener("click", async (event) => {
    const button = event.currentTarget, body = await read("/results/csv");
    if (body.ok) copy(button, body.csv); else fail(body.error.message);
  });
  $("vd-evidence").addEventListener("click", async (event) => {
    const button = event.currentTarget, body = await read("/evidence");
    if (body.ok) copy(button, JSON.stringify(body.evidence, null, 2)); else fail(body.error.message);
  });
  charts.attach($("view-validate"), (id) => (exp()?.trials ?? []).find((t) => t.id === id));
  let resized = null;
  addEventListener("resize", () => { clearTimeout(resized); resized = setTimeout(() => { if (!$("view-validate").hidden) render(); }, 120); });
  setInterval(() => { if (!$("view-validate").hidden && running()) action(); }, 500);

  window.validatePage = {
    async show() {
      render();
      const body = await read("");
      if (body.ok) take(body); else fail(body.error.message);
      await Promise.all([loadPlan(), loadResults()]);
      if (wanted && !change() && !exp()?.busy) ACTIONS.choose();
      render(); schedule();
    },
    // From Recommendations: open with this change chosen.
    pick(id) { wanted = id; location.hash = "#validate"; },
  };
})();
