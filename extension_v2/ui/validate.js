/*
 * Validate: stop a worker, apply the recommended change, stop the worker again.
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
  const ACTIVE = ["watching", "down", "returning"], MOVING = ["applying", "rolling", "resetting", "restoring"];
  const STATE = { available: ["ok", "Stays up"], degraded: ["warn", "Fewer replicas"], down: ["bad", "Down"], "down-before": ["none", "Down before"] };
  const SEEN = { ...STATE, available: ["ok", "Stayed up"] };
  const SHOWN_CARDS = 12;

  let data = null, plan = null, options = null, optionsError = null;
  let worker = null, picked = null, choosing = false, confirming = false, look = null, wanted = null;
  let sending = false, timer = null, polledAt = 0, known = new Set();

  // ---- reading the record ----
  const exp = () => data?.experiment ?? null;
  const change = () => exp()?.change ?? null;
  const last = (phase) => (exp()?.trials ?? []).filter((t) => t.phase === phase).at(-1) ?? null;
  const running = () => (exp()?.trials ?? []).find((t) => ACTIVE.includes(t.state)) ?? null;
  const option = () => options?.find((o) => o.id === picked) ?? null;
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
      if (compared(t)) return { n: t.comparison.observedDown.length, of: t.comparison.compared, tone: t.comparison.observedDown.length ? "bad" : "ok" };
      return { text: ACTIVE.includes(t.state) ? { watching: "Watching", down: "Worker down", returning: "Recovering" }[t.state] : "Not compared", tone: ACTIVE.includes(t.state) ? "run" : "none" };
    };
    const fix = c ? { text: c.label, tone: MOVING.includes(c.state) ? "run" : c.state === "stuck" ? "bad" : c.state === "reset" ? "none" : "ok",
      sub: { applying: "Applying", rolling: "Rolling out", applied: "Applied", kept: "Kept", stuck: "Did not finish", resetting: "Resetting", restoring: "Resetting", reset: "Reset" }[c.state] } : null;
    const cards = [["Stop a worker", "server", count(last("before")), "services down"], ["Apply the change", "agent", fix, ""], ["Stop it again", "refresh", count(last("after")), "services down"]];
    put("vd-journey", cards.map(([title, glyph, r, unit], i) => {
      const n = i + 1, open = n === shownStep(), can = r || n === now;
      const value = !r ? '<span class="vd-none">—</span>' : r.n != null ? `<b class="vd-num">${r.n}</b><span>of ${r.of} ${unit}</span>` : `<b class="vd-word" title="${esc(r.text)}">${esc(r.text)}</b>${r.sub ? `<span>${r.sub}</span>` : ""}`;
      return `<li class="${r ? r.tone : ""}${n === now ? " now" : ""}"><button type="button" data-step="${n}" ${open ? 'aria-current="step"' : ""} ${can ? "" : "disabled"}>
        <span class="vd-step">${icon(glyph)}</span><span class="vd-title">${n}. ${title}</span><span class="vd-result">${value}</span></button></li>`;
    }).join(""));
  }

  // ---- the workers ----
  function map() {
    const live = exp()?.live ?? plan?.live;
    if (!live) return put("vd-map", "");
    const s = shownStep(), t = running(), o = s === 2 && !change() ? option() : null;
    const target = t?.failed ?? t?.worker ?? null, pickable = !t && !exp()?.busy && (s === 1 && !choosing || s === 3 || change()?.state === "applied");
    const shown = live.nodes.slice(0, SHOWN_CARDS);
    const targets = new Set((change()?.targets ?? []).map((x) => x.name));
    put("vd-map", shown.map((n) => {
      const pods = live.pods.filter((p) => p.node === n.name), up = n.ready === true, unknown = n.ready == null;
      const soon = o ? o.placement.filter((p) => p.worker === n.name && p.added) : [];
      const moved = o ? movedTo(o, n.name, live) : [];
      const chips = pods.map((p) => `<li class="vd-pod ${p.ready && up ? "ok" : "bad"}${known.size && !known.has(p.name) ? " fresh" : ""}" title="${esc(p.name)}"><i aria-hidden="true"></i><span>${esc(p.services[0])}</span>${p.ready ? "" : "<em>not ready</em>"}</li>`)
        .concat([...soon.map((p) => [p.service, "new"]), ...moved.map((m) => [m, "moves here"])].map(([name, why]) => `<li class="vd-pod sim"><i aria-hidden="true"></i><span>${esc(name)}</span><em>${why}</em></li>`));
      const down = plan?.predicted?.[n.name] && Object.entries(plan.predicted[n.name].services).filter(([, v]) => v === "down").map(([k]) => k);
      const foot = pickable && down ? (down.length ? `<b>${down.length}</b> would go down` : "Nothing would go down") : "";
      const selected = target ? target === n.name : pickable && worker === n.name;
      const inner = `<span class="vd-host">${icon("server")}<b title="${esc(n.name)}">${esc(n.name)}</b><span class="vd-tag">${unknown ? "Unknown" : up ? (target === n.name ? "Stop this one" : "Ready") : "Stopped"}</span></span>
        <ul>${chips.join("") || '<li class="vd-pod none">No pods</li>'}</ul>${foot ? `<span class="vd-foot ${down.length ? "bad" : "ok"}">${foot}</span>` : ""}`;
      const cls = `vd-worker${up ? "" : unknown ? " unknown" : " down"}${selected ? " sel" : ""}`;
      return pickable && up ? `<button type="button" class="${cls}" data-worker="${esc(n.name)}" aria-pressed="${selected}">${inner}</button>` : `<div class="${cls}">${inner}</div>`;
    }).join("") + (live.nodes.length > shown.length ? `<p class="muted small">${live.nodes.length - shown.length} more workers are watched but not drawn.</p>` : ""));
    known = new Set(live.pods.map((p) => p.name));
    $("vd-map-t").textContent = o ? "After this change" : "Workers now";
    $("vd-map-h").textContent = o ? "Predicted placement; Kubernetes chooses the real worker" : targets.size && s === 2 ? "Live" : exp()?.live ? "Live" : pickable ? (last("after") || last("before") && s === 1 ? "Click another worker to try it next" : "Click the worker you will stop") : "";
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
    const from = t ? null : s === 2 ? null : plan?.predicted?.[worker];
    box.hidden = !t && !from;
    if (box.hidden) return;
    const c = t?.comparison;
    const rows = t ? c.services : Object.entries(from.services).map(([service, predicted]) => ({ service, predicted, observed: null, match: null }));
    const total = t ? Math.max(t.seconds, 1) : 1;
    const seen = t && c.observedDown != null;
    $("vd-compare-h").textContent = `${t ? c.worker : worker} stops${t ? ` · ${t.phase} the change` : ""}`;
    const score = $("vd-score");
    score.hidden = !seen;
    if (seen) { score.className = `chip ${c.matched === c.compared ? "ok" : "bad"}`; score.textContent = `${c.matched} of ${c.compared} as predicted`; }
    const pill = (state, words) => state ? `<span class="vd-pill ${words[state][0]}">${words[state][1]}</span>` : '<span class="vd-none">—</span>';
    put("vd-rows", rows.map((r) => `<tr><th scope="row">${esc(r.service)}</th><td data-l="Predicted">${pill(r.predicted, STATE)}</td><td data-l="Observed">${pill(r.observed, SEEN)}</td>
      <td class="vd-mark">${r.match == null ? "" : r.match ? `<span class="ok-t">${icon("ok")}<span class="visually-hidden">as predicted</span></span>` : `<span class="bad-t">${icon("failed")}<span class="visually-hidden">not as predicted</span></span>`}</td>
      <td class="vd-lane-cell">${t ? lane(t, r, total) : '<div class="vd-lane empty"></div>'}</td></tr>`).join(""));
    const share = (at) => Math.min(100, 100 * (at - t.startedAt) / total);
    const mark = (at, label) => at == null ? "" : `<span class="${share(at) > 70 ? "left" : ""}" style="left:${share(at)}%">${label}</span>`;
    const crowded = [t?.downAt, t?.returnedAt].some((at) => at != null && share(at) > 88);
    put("vd-axis", t ? `${mark(t.downAt, "stopped")}${mark(t.returnedAt, "back")}${crowded ? "" : `<em>${clock(total)}</em>`}` : "");
    const flows = $("vd-flows"), names = (list) => list.length ? esc(list.join(", ")) : "none";
    const predicted = t ? c.predictedWorkflows : from.failedWorkflows, assessed = t ? c.assessedWorkflows : from.assessedWorkflows;
    flows.innerHTML = !assessed ? "No saved workflow, so only Services are compared." :
      `<span><b>Workflows that stop</b> predicted: ${names(predicted)}</span>${seen ? `<span title="Worked out from the observed Services, not measured">from observed services: ${names(c.derivedWorkflows)}</span>` : ""}`;
  }
  function lane(t, r, total) {
    const parts = t.segments.map((s, i) => {
      const to = t.segments[i + 1]?.from ?? (ACTIVE.includes(t.state) ? total : s.to);
      const n = s.ready?.[r.service], tone = s.unknown ? "unknown" : !r.before ? "none" : n === 0 ? "bad" : n < r.before ? "warn" : "ok";
      return { from: s.from, to, tone };
    }).reduce((out, s) => { const prev = out.at(-1); if (prev?.tone === s.tone) prev.to = s.to; else out.push(s); return out; }, []);
    const words = r.downSeconds ? `down for ${clock(r.downSeconds)}` : r.observed ? SEEN[r.observed][1] : "watching";
    return `<div class="vd-lane" role="img" aria-label="${esc(r.service)}: ${words}">${parts.map((s) => `<i class="${s.tone}" style="left:${100 * s.from / total}%;width:${Math.max(0.4, 100 * (s.to - s.from) / total)}%">${s.tone === "bad" && (s.to - s.from) / total > 0.12 ? clock(s.to - s.from) : ""}</i>`).join("")}</div>`;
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
  const command = (text) => `<div class="command"><code>${esc(text)}</code><button type="button" class="button" data-text="${esc(text)}">Copy</button></div>`;
  const primary = (act, label, off) => `<button type="button" class="button button-primary vd-go" data-act="${act}" ${off || sending ? "disabled" : ""}>${label}</button>`;
  const second = (act, label) => `<button type="button" class="button" data-act="${act}" ${sending ? "disabled" : ""}>${label}</button>`;
  const canChange = () => data?.canChange;
  const onlyInside = '<p class="muted small">Changing the cluster works only inside Docker Desktop.</p>';

  function next() {
    const c = change(), t = running(), result = exp()?.result;
    if (!plan) return ["", "Reading the cluster", '<p class="muted">Finding workers and pods.</p>', ""];
    if (t) return trialAction(t);
    if (c && MOVING.includes(c.state)) return ["run", c.state.startsWith("res") ? "Putting it back" : "Applying the change", bars(c), ""];
    if (c?.state === "stuck") return ["bad", "The change did not finish", `<p>${esc(c.error)}</p>${canChange() ? "" : onlyInside}`, primary("reset", "Reset", !canChange())];
    const after = last("after"), before = last("before");
    if (c?.state === "reset") return ["", "Back to how it was", "<p>The Deployments hold their original settings again.</p>", primary("new", "New experiment")];
    if (after && !choosing) {
      const again = c.state === "kept" ? "" : second("again", "Run again");
      const keep = c.state === "kept" ? primary("new", "New experiment") : primary("keep", "Keep the change");
      const [tone, title, body] = verdict(after, result);
      return [tone, title, body + (canChange() ? "" : onlyInside), keep + (canChange() ? second("reset", "Reset") : "") + again];
    }
    if (c) return ["ok", "The change is live", `<p>${before ? `Stop ${esc(target())} again to see the difference.` : "Stop a worker to see how it holds."}</p>${c.state === "kept" ? '<p class="muted small">Kept.</p>' : ""}`,
      primary("start", "Start watching", !target()) + (canChange() ? second("reset", "Reset") : "")];
    if (choosing) return chooseAction();
    if (before) {
      const [tone, title, body] = verdict(before, null);
      return [tone, title, body, primary("choose", "Choose the change") + second("again", "Run again")];
    }
    const p = plan.predicted[worker];
    if (!p) return ["", "Pick a worker", "<p>Choose the one you will stop.</p>", primary("start", "Start watching", true)];
    return ["", `Stop ${esc(worker)}`, "<p>The prediction is saved first. Then you stop the worker, and this page watches.</p>",
      primary("start", "Start watching") + second("choose", "Skip to the change")];
  }
  const target = () => worker ?? last("before")?.comparison.worker;

  function trialAction(t) {
    const w = t.failed ?? t.worker, blind = t.unreadable ? `<p class="bad-t">The cluster cannot be read: ${esc(t.unreadable)}</p>` : "";
    if (t.state === "watching") return ["run", `Now stop ${esc(w)}`, `${command(`docker stop ${w}`)}<p class="muted">Kubernetes notices after about 40 seconds.</p>${blind}`, second("stop", "Cancel")];
    if (t.state === "down") return t.comparison.verdict === "settling"
      ? ["bad", `${esc(w)} is down`, `<p>Waiting for Kubernetes to mark its pods.</p>${blind}`, second("stop", "End now")]
      : ["bad", "Bring it back", `<p>The effect is recorded.</p>${command(`docker start ${w}`)}${blind}`, second("stop", "End now")];
    return ["run", "Waiting for recovery", `<p>${esc(w)} is back. Its pods are starting.</p>${blind}`, second("stop", "End now")];
  }

  function verdict(t, result) {
    const c = t.comparison;
    if (c.verdict === "not-comparable") return ["warn", "No comparison this time", `<p>${esc(c.reason)}.</p>`];
    if (c.verdict === "waiting") return ["warn", "No worker went down", "<p>The watch ended first.</p>"];
    if (result && !result.comparable) return ["warn", "Different workers", `<p>${esc(result.reason)}.</p>`];
    if (result) {
      const b = result.before.down.length, a = result.after.down.length;
      const tone = { improved: "ok", same: "warn", worse: "bad" }[result.outcome];
      const flow = result.assessedWorkflows ? `<div><span class="${result.before.workflows.length ? "bad-t" : "ok-t"}">${result.before.workflows.length}</span><i>→</i><span class="${result.after.workflows.length ? "bad-t" : "ok-t"}">${result.after.workflows.length}</span><small>workflows stop</small></div>` : "";
      return [tone, { improved: "The change helped", same: "No difference", worse: "It got worse" }[result.outcome],
        `<div class="vd-ba"><div><span class="${b ? "bad-t" : "ok-t"}">${b}</span><i>→</i><span class="${a ? "bad-t" : "ok-t"}">${a}</span><small>services down</small></div>${flow}</div>
        <p class="muted small">One run each, ${esc(result.worker)} stopped. Repeat it before you generalise.</p>`];
    }
    return c.verdict === "matched" ? ["ok", "As predicted", `<p>${c.observedDown.length ? `${esc(c.observedDown.join(", "))} went down.` : "Every service stayed up."}</p>`]
      : ["warn", "Not as predicted", `<p>${c.compared - c.matched} of ${c.compared} services behaved differently.</p>`];
  }

  function chooseAction() {
    const back = second("back", "Back");
    if (optionsError) return ["bad", "No changes to show", `<p>${esc(optionsError)}</p>`, primary("choose", "Try again") + back];
    if (!options) return ["run", "Finding changes", "<p>Testing placements on a copy.</p>", ""];
    if (!options.length) return ["ok", "Nothing to change", "<p>No Deployment change improves this placement.</p>", back];
    const o = option();
    if (confirming) return ["warn", "Apply this change?", `<p>${plural(o.targets.length, "object")} in <b>${esc(scope())}</b>: ${esc(o.targets.map((t) => t.name).join(", "))}. Their pods restart one by one.</p><p class="muted small">Today's settings are saved first, so Reset can restore them.</p>`,
      primary("apply", "Apply to cluster") + second("unconfirm", "Back")];
    const list = options.map((x) => `<label class="vd-opt"><input type="radio" name="vd-opt" value="${esc(x.id)}" ${x.id === picked ? "checked" : ""}><span><b>${esc(x.label)}</b><small>${x.addedPods ? `+${plural(x.addedPods, "pod")} · ` : ""}${Math.round(100 * x.baseScore.sNow / (x.baseScore.sOf || 1))}% → ${Math.round(100 * x.score.sNow / (x.score.sOf || 1))}% of ${plan.workflows ? "workflows" : "services"} up, one worker down</small>${x.refused ? `<small class="bad-t">${esc(x.refused)}</small>` : x.notRead ? `<small class="warn-t">${plural(x.notRead, "check")} not read</small>` : ""}</span></label>`).join("");
    return ["", "Choose the change", `<fieldset class="vd-opts"><legend class="visually-hidden">Recommended changes</legend>${list}</fieldset>${canChange() ? "" : onlyInside}`,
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
    put("vd-past-rows", list.slice(0, 5).map((h) => `<tr><td>${new Date(h.createdAt * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}</td><td>${h.change ? `${esc(h.change.label)} · ${h.change.state}` : "No change"}</td><td>${h.result?.comparable ? `${h.result.before.down.length} → ${h.result.after.down.length} down` : "—"}</td></tr>`).join(""));
  }

  // Replaces markup only when it changed, so focus and running transitions survive the polling.
  function put(id, html) { const node = $(id); if (node._html !== html) { node.innerHTML = html; node._html = html; } }

  function render() {
    if (!plan && !data) return;
    const p = plan?.live;
    $("vd-summary").textContent = p ? `${scope()} · ${plural(p.nodes.length, "worker")} · ${plural(p.services.length, "service")} · ${plural(plan.workflows, "workflow")}` : "Reading…";
    $("vd-evidence").hidden = !exp()?.trials.length;
    if (exp()?.note) fail(exp().note);
    journey(); map(); table(); details(); action(); past();
  }

  // ---- talking to the server ----
  function fail(message) { $("vd-error").textContent = message || ""; $("vd-error").hidden = !message; }
  const read = async (path) => { const r = await window.api.get(`/api/validation${path}?namespace=${encodeURIComponent(scope())}`); return r.ok ? r.data : { ok: false, error: { message: r.error } }; };

  function take(body) {
    const was = exp(), phase = (e) => `${e?.id}:${e?.change?.state}:${e?.trials.map((t) => t.state)}`;
    data = body; polledAt = performance.now();
    return phase(was) !== phase(exp());
  }
  async function loadPlan() {
    const body = await read("/plan");
    if (!body.ok) { fail(body.error.message); return; }
    plan = body;
    const impact = (n) => Object.values(plan.predicted[n]?.services ?? {}).filter((v) => v === "down").length;
    const names = plan.live.nodes.filter((n) => n.ready && plan.predicted[n.name]).map((n) => n.name);
    const before = last("before")?.comparison.worker;
    if (!names.includes(worker)) worker = names.includes(before) ? before : [...names].sort((a, b) => impact(b) - impact(a))[0] ?? null;
  }
  async function poll() {
    clearTimeout(timer);
    if ($("view-validate").hidden) return;
    const body = await read("");
    if (!body.ok) { fail(body.error.message); }
    else {
      const wasBusy = exp()?.busy, moved = take(body);
      if (!sending) fail("");
      if (moved) look = null;
      if (moved && wasBusy && !exp()?.busy) await loadPlan();
    }
    render();
    schedule();
  }
  function schedule() {
    clearTimeout(timer);
    if (exp()?.busy) timer = setTimeout(poll, 1000);
  }
  async function send(path, body = {}) {
    if (sending) return false;
    sending = true; clearTimeout(timer); render();
    const r = await window.api.post(`/api/validation/${path}`, { namespace: scope(), ...body });
    sending = false;
    const answer = r.ok ? r.data : { ok: false, error: { message: r.error } };
    if (answer.ok) { take(answer); look = null; fail(""); if (!exp()?.busy) await loadPlan(); }
    render(); schedule();
    if (!answer.ok) fail(answer.error.message);
    return answer;
  }
  async function loadOptions() {
    options = null; optionsError = null; render();
    const body = await read("/changes");
    if (body.ok) { options = body.options; picked = options.find((o) => o.id === wanted)?.id ?? options.find((o) => !o.refused)?.id ?? null; wanted = null; }
    else optionsError = body.error.message;
    render();
  }

  const ACTIONS = {
    start: () => send("trial/start", { worker: target() }),
    again: () => send("trial/start", { worker: target() }),
    stop: () => send("trial/stop"),
    choose: () => { choosing = true; look = null; confirming = false; loadOptions(); },
    back: () => { choosing = confirming = false; render(); },
    confirm: () => { confirming = true; render(); },
    unconfirm: () => { confirming = false; render(); },
    apply: async () => {
      const o = option(), answer = await send("apply", { change: o.id, digest: o.digest });
      confirming = false;
      if (answer.ok) choosing = false; else if (answer.error?.code === "CHANGE_OUTDATED") { loadOptions(); }
      render();
    },
    reset: () => send("reset"),
    keep: () => send("keep"),
    new: async () => { if ((await send("close")).ok) { worker = null; choosing = false; await loadPlan(); render(); } },
  };

  const copy = async (button, text) => {
    const label = button.dataset.label ??= button.textContent;
    try { await navigator.clipboard.writeText(text); button.textContent = "Copied"; } catch { button.textContent = "Copy failed"; }
    setTimeout(() => { button.textContent = label; }, 1500);
  };

  $("view-validate").addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    if (button.dataset.act) ACTIONS[button.dataset.act]();
    else if (button.dataset.text) copy(button, button.dataset.text);
    else if (button.dataset.worker) { worker = button.dataset.worker; render(); $("vd-map").querySelector(`[data-worker="${CSS.escape(worker)}"]`)?.focus(); }
    else if (button.dataset.step) { const n = Number(button.dataset.step); look = n === step() ? null : n; render(); $("vd-journey").querySelector(`[data-step="${n}"]`)?.focus(); }
  });
  $("vd-body").addEventListener("change", (event) => {
    if (event.target.name !== "vd-opt") return;
    picked = event.target.value; render();
    $("vd-body").querySelector("input:checked")?.focus();
  });
  $("vd-evidence").addEventListener("click", async (event) => {
    const button = event.currentTarget, body = await read("/evidence");
    if (body.ok) copy(button, JSON.stringify(body.evidence, null, 2)); else fail(body.error.message);
  });
  setInterval(() => { if (!$("view-validate").hidden && running()) action(); }, 500);

  window.validatePage = {
    async show() {
      render();
      const body = await read("");
      if (body.ok) take(body); else fail(body.error.message);
      await loadPlan();
      if (wanted && !change() && !exp()?.busy) ACTIONS.choose();
      render(); schedule();
    },
    // From Recommendations: open with this change chosen.
    pick(id) { wanted = id; location.hash = "#validate"; },
  };
})();
