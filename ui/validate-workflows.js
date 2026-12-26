/*
 * Workflows on the Validate page: the request that stands for each one, what those requests got during a
 * trial, and how often the prediction agreed over every saved trial. Builds markup only; validate.js owns
 * the state and talks to the server.
 *
 * "Measured" is only ever drawn from requests that were sent. "From services" is worked out, and says so.
 */
(function () {
  "use strict";
  const esc = (v) => String(v ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
  const icon = (name) => `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const none = '<span class="vd-none">—</span>';
  const OUTCOME = { survives: ["ok", "Works"], fails: ["bad", "Fails"], intermittent: ["warn", "Sometimes"] };
  const good = (status) => status >= 200 && status < 400;
  const pill = (outcome) => outcome ? `<span class="vd-pill ${OUTCOME[outcome][0]}">${OUTCOME[outcome][1]}</span>` : none;
  const mark = (match) => match == null ? "" : match ? `<span class="ok-t">${icon("ok")}<span class="visually-hidden">as predicted</span></span>` : `<span class="bad-t">${icon("failed")}<span class="visually-hidden">not as predicted</span></span>`;

  // ---- the request that stands for each workflow ----
  function tried(status) {
    if (status === undefined) return "";
    if (status === null) return '<span class="vd-pill none">Not sent</span>';
    return `<span class="vd-pill ${good(status) ? "ok" : "bad"}">${status === 0 ? "No answer" : status}</span>`;
  }
  // Paths hold no spaces, so a space separates the steps.
  const requests = (rows, tries, errors, locked) => rows.map((r) => `<tr><th scope="row"><label for="vd-path-${esc(r.workflow)}">${esc(r.name)}</label></th>
    <td>${r.service && r.ports.length ? `<span class="vd-path"><span title="${esc(r.service)}">${esc(r.service)}</span><input id="vd-path-${esc(r.workflow)}" data-path="${esc(r.workflow)}" value="${esc(r.paths.join(" "))}" placeholder="/path" spellcheck="false" autocomplete="off" ${locked ? "disabled" : ""} ${errors[r.workflow] ? `aria-invalid="true" aria-describedby="vd-path-e-${esc(r.workflow)}"` : ""}></span>${errors[r.workflow] ? `<small class="bad-t" id="vd-path-e-${esc(r.workflow)}">${esc(errors[r.workflow])}</small>` : ""}`
      : `<span class="muted">Set where it starts in <a href="#workflows">Workflows</a></span>`}</td><td class="vd-tried">${tried(tries[r.workflow])}</td></tr>`).join("");

  // ---- one trial ----
  function lane(t, row, total) {
    const answers = t.answers[row.id] ?? [];
    if (!answers.length) return '<div class="vd-lane empty"></div>';
    const parts = answers.map(([sent, finished, status], i) => ({ from: sent, to: answers[i + 1]?.[0] ?? finished, tone: status == null ? "unknown" : good(status) ? "ok" : "bad" }))
      .reduce((out, p) => { const prev = out.at(-1); if (prev?.tone === p.tone) prev.to = p.to; else out.push({ ...p }); return out; }, []);
    const failed = answers.filter(([, , s]) => s != null && !good(s)).length;
    return `<div class="vd-lane" role="img" aria-label="${esc(row.workflow)}: ${failed} of ${plural(answers.length, "request")} failed" title="${failed} of ${plural(answers.length, "request")} failed">${parts.map((p) => `<i class="${p.tone}" style="left:${100 * p.from / total}%;width:${Math.max(0.4, 100 * (p.to - p.from) / total)}%"></i>`).join("")}</div>`;
  }
  function outcomes(t, total) {
    const rank = (r) => r.match === false ? 0 : r.measured && r.measured !== "survives" ? 1 : r.measured ? 2 : 3;
    return [...t.comparison.workflows].sort((a, b) => rank(a) - rank(b) || a.workflow.localeCompare(b.workflow)).map((r) => {
      const judged = r.judged && r.measured ? `${r.judged.sent - r.judged.failed} of ${r.judged.sent} answered` : r.reason;
      return `<tr class="${r.match === false ? "vd-wrong" : ""}"><th scope="row">${esc(r.workflow)}</th><td data-l="Predicted">${pill(r.predicted)}</td><td data-l="From services">${pill(r.derived)}</td>
        <td data-l="Measured" title="${esc(judged)}">${pill(r.measured)}</td><td class="vd-mark">${mark(r.match)}</td><td class="vd-lane-cell">${lane(t, r, total)}</td></tr>`;
    }).join("");
  }
  // The finding a reader must not miss: it was said to survive, and it did not.
  function finding(t) {
    const names = (list) => list.map((r) => `<b>${esc(r.workflow)}</b>`).join(", "), rows = t.comparison.workflows;
    const missed = rows.filter((r) => r.match === false && r.predicted === "survives"), spared = rows.filter((r) => r.match === false && r.predicted === "fails");
    const early = rows.filter((r) => r.measured === "survives" && r.early?.failed);
    const left = rows.filter((r) => r.reason && !r.measured && t.state !== "watching" && t.settledAt);
    return [
      missed.length ? `<li class="bad">${names(missed)} ${missed.length > 1 ? "were" : "was"} predicted to work, but requests failed.</li>` : "",
      spared.length ? `<li class="warn">${names(spared)} ${spared.length > 1 ? "were" : "was"} predicted to fail, but answered.</li>` : "",
      early.length ? `<li class="none">${names(early)} lost some requests until Kubernetes noticed the failure.</li>` : "",
      ...left.map((r) => `<li class="none"><b>${esc(r.workflow)}</b> not measured: ${esc(r.reason)}.</li>`),
    ].join("");
  }

  // ---- every saved trial ----
  function score(title, s) {
    if (!s.compared) return `<div class="vd-score none"><h3>${title}</h3><p class="vd-share"><b>—</b></p><p class="muted small">Nothing measured yet</p></div>`;
    const cell = (n, label, tone) => `<li class="${n ? tone : "none"}"><b>${n}</b> ${label}</li>`;
    return `<div class="vd-score"><h3>${title}</h3><p class="vd-share"><b>${s.agreed}</b> of ${s.compared} as predicted</p>
      <div class="vd-split" role="img" aria-label="${s.agreed} as predicted, ${s.falseSurvives} wrongly predicted to survive, ${s.falseFails} wrongly predicted to fail, ${s.intermittent} sometimes answered">${[["ok", s.agreed], ["bad", s.falseSurvives], ["warn", s.falseFails], ["none", s.intermittent]].filter(([, n]) => n).map(([tone, n]) => `<i class="${tone}" style="flex:${n}"></i>`).join("")}</div>
      <ul>${cell(s.falseSurvives, "failed unexpectedly", "bad")}${cell(s.falseFails, "survived unexpectedly", "warn")}${s.intermittent ? cell(s.intermittent, "only sometimes answered", "warn") : ""}</ul></div>`;
  }
  const share = (s) => s.compared ? `${s.agreed} of ${s.compared}` : "—";
  const results = (r) => ({
    scores: score("Workflows", r.totals.workflows) + score("Services", r.totals.services),
    cases: r.cases.map((c) => `<tr><th scope="row">${esc(c.workers.join(" + "))}</th><td>${c.change ? `<span title="${esc(c.change)}">After a change</span>` : c.phase === "after" ? "After a change" : "As deployed"}</td><td>${c.runs}</td><td>${share(c.workflows)}</td><td>${share(c.services)}</td></tr>`).join(""),
    note: `${plural(r.trials.length, "run")} of ${plural(r.cases.length, "case")}${r.notComparable ? ` · ${r.notComparable} not comparable` : ""}`,
  });

  // ---- roles the measured runs contradict ----
  const ROLE = { required: "Required", optional: "Optional" };
  const runs = (n) => plural(n, "run");
  const use = (workflow, service, role, label, off, title) => `<button type="button" class="button" data-role="${esc(workflow)}" data-service="${esc(service)}" data-to="${role}" aria-label="${esc(title)}" ${off ? "disabled" : ""}>${esc(label)}</button>`;
  function roles(list, off) {
    return list.flatMap((w) => [
      ...w.changes.map((c) => `<tr><th scope="row">${esc(w.name)}</th><td><b>${esc(c.service)}</b><small>${c.to === "required" ? `failed without it in ${runs(c.runs)}` : `answered without it in ${runs(c.runs)}`}</small></td>
        <td class="vd-role"><span class="muted">${ROLE[c.from] ?? "Not listed"}</span> <span aria-hidden="true">→</span><span class="visually-hidden">to</span> <b>${ROLE[c.to]}</b></td><td>${use(w.workflow, c.service, c.to, "Use", off, `Make ${c.service} ${c.to} for ${w.name}`)}</td></tr>`),
      ...w.unclear.map((u) => `<tr><th scope="row">${esc(w.name)}</th><td colspan="3"><span>Failed in ${runs(u.runs)} when these were down together. Which one does it need?</span><span class="vd-picks">${u.services.map((s) => use(w.workflow, s, "required", s, off, `Make ${s} required for ${w.name}`)).join("")}</span></td></tr>`),
      ...(w.unexplained ? [`<tr><th scope="row">${esc(w.name)}</th><td colspan="3" class="muted">${runs(w.unexplained)} failed for a reason no stopped service explains.</td></tr>`] : []),
    ]).join("");
  }

  window.validateWorkflows = { requests, outcomes, finding, results, roles };
})();
