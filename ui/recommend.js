// Replay the server’s placement decisions. Patches are for review only.
(function () {
'use strict'
const FORMAT = 2
const $ = id => document.getElementById(id)
const esc = v => String(v).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;')
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`
const pct = (a, b) => b ? `${Math.round(100 * a / b)}%` : '—'
const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches
const TYPE = ['Workflow', 'Service', 'Worker']
const ICON = ['M4 7h11m0 0-3-3m3 3-3 3M20 17H9m0 0 3-3m-3 3 3 3', 'M12 3 20 7.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9', 'M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01']
const icon = c => `<svg class="ticon" viewBox="0 0 24 24" aria-hidden="true"><path d="${ICON[c]}"/></svg>`
const HEAD = [['Workflows', 'What users do · weight'], ['Services', 'What workflows need'], ['Workers and pods', 'Where pods run · memory in use']]
const COL = [{ left: 0, width: 0.27 }, { left: 0.325, width: 0.25 }, { left: 0.63, width: 0.37 }]
const GiB = 1024
const mb = v => v >= GiB ? `${+(v / GiB).toFixed(1)} GiB` : `${Math.round(v)}Mi`
const yamlHead = (C, kind, name, api = 'apps/v1') => [`apiVersion: ${api}`, `kind: ${kind}`, 'metadata:', `  name: ${esc(name)}`, `  namespace: ${esc(C.app)}`]
// Patch text for a cluster change: advice for whoever runs the cluster.
const CLUSTER_PATCH = {
  ADD_WORKER: (C, c) => [`<span class="c"># Add one worker: ≥ ${c.v.size} allocatable, no taints</span>`,
    `<span class="c"># Sizes tested: ${esc(c.tried || '')}</span>`,
    '<span class="c"># Docker Desktop / kind: add it to the cluster config, then recreate the cluster</span>',
    'nodes:', y(0, '- role: worker', 'add'), ...(Object.keys(c.g.labels || {}).length ? [y(2, `labels: { ${Object.entries(c.g.labels).map(([k, v]) => `${esc(k)}: ${esc(v)}`).join(', ')} }`, 'add')] : []),
    '<span class="c"># Cloud: add 1 node of this size to the node pool</span>'],
  RESIZE_WORKER: (C, c) => { const wk = c.model.workers[c.g.w]
    return [`<span class="c"># Replace ${esc(wk.name)} with a node of ≥ ${wk.cpu.alloc / 1000} CPU · ${mb(wk.mem.alloc)} allocatable</span>`,
      `<span class="c"># Sized by simulation: ${esc(c.tried || '')}</span>`,
      `kubectl cordon ${esc(wk.name)}`, `kubectl drain ${esc(wk.name)} --ignore-daemonsets --delete-emptydir-data`,
      '<span class="c"># replace or resize the machine, then:</span>', `kubectl uncordon ${esc(wk.name)}`] },
  SET_REQUESTS: (C, c) => c.g.list.map(x => { const d = C.services[x.si].deploys[x.di]
    return [`<span class="c"># ${esc(d.name)}: requests ${Math.round(x.from.cpu)}m · ${Math.round(x.from.mem)}Mi → measured use ${Math.round(d.use.cpu)}m · ${Math.round(d.use.mem)}Mi</span>`, ...yamlHead(C, 'Deployment', d.name), 'spec:',
      y(2, 'template:'), y(4, 'spec:'), y(6, 'containers:'), y(6, `- name: ${esc(d.label)}`) + ' <span class="c"># check the container name</span>', y(8, 'resources:'), y(10, 'requests:'),
      y(12, `cpu: ${x.cpu}m`, 'add'), y(12, `memory: ${x.mem}Mi`, 'add')].join('\n') }),
  FIX_NODE: (C, c) => { const wk = C.workers[c.g.w], disk = wk.pressure.includes('DiskPressure')
    return [`<span class="c"># ${esc(wk.name)}: ${esc(wk.pressure.join(', '))} · no new pods are scheduled there</span>`, `kubectl describe node ${esc(wk.name)}   <span class="c"># Conditions</span>`,
      ...(disk ? ['<span class="c"># free disk on the node: remove unused images, old logs, emptyDir data</span>', 'crictl rmi --prune'] : ['<span class="c"># find what uses the memory or process IDs on the node</span>'])] },
  LIFT_TAINT: (C, c) => { const wk = C.workers[c.g.w]
    return [`<span class="c"># Only if ${esc(wk.name)} is not reserved for other work</span>`, ...wk.taints.map(t => `kubectl taint nodes ${esc(wk.name)} ${esc(t)}-`)] },
}
let KIND = {}
const off = new Set()
function expand(run) {
  KIND = Object.fromEntries([['BASELINE', 'No change (baseline)'], ['COMBINATION', 'Combination'], ...run.strategies.map(s => [s.id, s.name]), ...run.clusterStrategies.map(s => [s.id, s.name])])
  run.ranked = run.ranked.map(i => run.cands[i]); run.rankedCluster = run.rankedCluster.map(i => run.cands[i])
}

// ---------- the replay plan ----------
function plan(R) {
  const P = [{ step: 0, c: 0, what: 'gen' }]
  R.cands.forEach((c, ci) => {
    if (ci > 0 && c.kind === 'COMBINATION' && R.cands[ci - 1].kind !== 'COMBINATION') P.push({ step: 0, c: ci, what: 'combine' })
    if (c.group === 'cluster' && R.cands[ci - 1].group !== 'cluster') P.push({ step: 0, c: ci, what: 'cluster' })
    if (ci > 0) P.push({ step: 1, c: ci, what: 'feas' })
    if (!c.r.ok) return
    if (ci > 0) P.push({ step: 2, c: ci, what: 'apply' })
    R.sets.forEach((_, k) => {
      P.push({ step: 3, c: ci, s: k, what: 'fail' }, { step: 4, c: ci, s: k, what: 'atfail' })
    })
    P.push({ step: 5, c: ci, what: 'score' })
  })
  P.push({ step: 6, c: R.ranked[0] ? R.cands.indexOf(R.ranked[0]) : 0, what: 'rank' })
  return P
}

// ---------- view ----------
// C is the cluster being drawn: today's (C0), or the copy a cluster change made.
let C, C0, R, P, at = -1, playing = false, timer, pickedRow = null
// After the search: the compare view (chosen candidate against today, on one failure set).
let cmpSet = null, cmpStart = null
const comparing = () => R && at >= P.length - 1 && !playing
const bestIndex = () => R.cands.indexOf(R.rankedCluster[0] || R.ranked[0] || R.cands[0])
const selIndex = () => pickedRow ?? bestIndex()
const scoreSeen = () => { const m = new Set(); for (let i = 0; i <= at && i < P.length; i++) if (P[i].what === 'score') m.add(P[i].c); return m }
const feasSeen = () => { const m = new Set(); for (let i = 0; i <= at && i < P.length; i++) if (P[i].what === 'feas') m.add(P[i].c); return m }
const nodeName = n => C.workers[n].name
const failName = f => f.map(n => `N${n + 1}`).join(' + ')
const svcNames = l => l.map(s => C.services[s].name).join(', ')
const ms = v => v < 1 ? v.toFixed(2) : v.toFixed(1)
const SET_PHASES = new Set(['fail', 'atfail'])
function stop() { playing = false; clearTimeout(timer); $('rv-replay').textContent = 'Replay' }

function jump(i) { stop(); at = Math.max(0, Math.min(P.length - 1, i)); render() }

function render() {
  const started = at >= 0, e = P[Math.max(0, at)]
  const ci = comparing() ? selIndex() : started ? e.c : 0, cand = R.cands[ci], phase = started ? e.what : 'idle'
  C = cand.model || C0
  const res = SET_PHASES.has(phase) ? cand.res[e.s] : null
  const cmp = comparing()
  if (!cmp) { scene(cand, view(cand, phase, res), res, phase); rails(ci, started ? e : null) }
  $('rc-plan').hidden = !cmp
  $('rc-cmp').hidden = !cmp
  side(cand, ci, e, phase, res)
  findings()
  if (cmp) compareView()
}

function view(cand, phase, res, model = C) {
  const row = (p, mark, what, cls) => ({ name: p.name, svc: p.svc, mark, what, cls, wire: !/lost|moved/.test(cls) })
  const before = phase === 'feas' || phase === 'combine' || phase === 'cluster' || phase === 'gen' || phase === 'idle' || !cand.r.ok
  const base = before ? model.pods : cand.r.pods
  const memBase = before ? model.workers.map(w => w.use) : cand.r.st.use
  const V = { perW: model.workers.map(() => []), mem: model.workers.map((w, i) => memBase[i] && w.mem ? memBase[i].mem / w.mem.alloc : null),
    cpu: model.workers.map((w, i) => memBase[i] && w.cpu ? memBase[i].cpu / w.cpu.alloc : null), state: model.workers.map(() => '') }
  const down = new Set(res ? res.fail : [])
  base.forEach(p => {
    const lost = down.has(p.w) && !p.moved
    V.perW[p.w].push(row(p, lost ? '×' : p.sim ? '+' : p.moved ? '→' : '✓', lost ? 'Lost' : p.sim ? 'Simulated' : p.moved ? 'Moved' : 'Ready',
      `${p.sim ? ' sim' : ''}${p.moved ? ' moved' : ''}${lost ? ' lost' : ''}${p.sim && phase === 'apply' && !reduce ? ' pop' : ''}`))
  })
  down.forEach(w => { V.state[w] = 'down' })
  return V
}
const HOST_TOP = 84 // worker card header plus the memory and CPU bars
const cardH = (c, n) => c === 0 ? 120 : c === 1 ? 96 : HOST_TOP + 30 * Math.max(1, n) + 6
function scene(cand, V, res, phase) {
  const sc = $('rv-scene'), B = sc.clientWidth
  if (!B) return
  const col2 = V.perW.map(l => cardH(2, l.length))
  const counts = [C.workflows.length, C.services.length, C.workers.length]
  const hs = [Array.from({ length: counts[0] }, () => cardH(0)), Array.from({ length: counts[1] }, () => cardH(1)), col2]
  const need = Math.max(...hs.map(h => h.reduce((a, b) => a + b, 0) + 16 * (h.length + 1)), 600)
  sc.style.height = `${need}px`
  const pos = hs.map((h, c) => { const sum = h.reduce((a, b) => a + b, 0), gap = (need - sum) / (h.length + 1); let y = gap; return h.map(v => { const p = { x: COL[c].left * B, y, w: COL[c].width * B, h: v }; y += v + gap; return p }) })
  if (!$('rv-heads')._h) { $('rv-heads').innerHTML = HEAD.map(([t, m], c) => `<div class="head t${c}" style="left:${COL[c].left * 100}%;width:${COL[c].width * 100}%">${icon(c)}<b>${t}<span id="rc-h${c}"></span></b><small>${m}</small></div>`).join(''); $('rv-heads')._h = 1 }
  counts.forEach((n, c) => { $(`rc-h${c}`).textContent = n })
  if (!sc.querySelector('.fi-lane')) COL.forEach((col, c) => sc.insertAdjacentHTML('afterbegin', `<div class="fi-lane t${c}" style="left:${col.left * 100 - 0.6}%;width:${col.width * 100 + 1.2}%"></div>`))
  const at1 = phase === 'atfail'
  const downSet = new Set(res?.down), degSet = new Set(res?.degraded)
  const changed = new Set([...cand.changes.map(ch => ch.svc), ...(cand.touch || [])])
  const genFocus = phase === 'gen' || phase === 'combine' ? new Set((phase === 'gen' ? R.gen : R.feasible).map(g => g.svc)) : new Set()
  const feasFocus = phase === 'feas' || phase === 'apply' ? changed : new Set()
  const serviceState = (r, i) => r.down.includes(i) ? 'Down' : r.degraded.includes(i) ? 'Degraded' : 'Up'
  const flowState = (r, i) => r.failed.includes(i) ? 'Down' : C.workflows[i].opt.some(s => r.down.includes(s)) ? 'Degraded' : 'Up'
  const status = (state, i) => {
    const now = state(res, i), was = V.before && state(V.before, i)
    return [{ Up: 'ok', Degraded: 'warn', Down: 'bad' }[now], was && was !== now ? `${was} → ${now}` : now]
  }
  let html = ''
  C.workflows.forEach((w, i) => {
    const p = pos[0][i]
    let tone = '', foot = `${plural(w.req.length, 'required service')} · ${w.crit ? `${w.crit} ×${w.weight}` : 'weight 1 (not set)'}`
    if (at1) [tone, foot] = status(flowState, i)
    const basis = w.source === 'example' ? 'Example workflow' : w.source === 'declared' ? 'Declared · not observed' : 'Observed in traces'
    html += `<div class="fi-it cardv flow t0 ${tone}" style="transform:translate(${p.x}px,${p.y}px);width:${p.w}px;height:${p.h}px">
      <div class="row"><span class="wtag">W${i + 1}</span><span class="sub">${basis}</span></div><b class="name" title="${esc(w.name)}">${esc(w.name)}</b>
      <div class="sub">${[...w.req.map(s => esc(C.services[s].name)), ...w.opt.map(s => esc(C.services[s].name) + ' (optional)')].join(', ')}</div><div class="foot">${esc(foot)}</div></div>`
  })
  const readyNow = s => V.perW.flat().filter(r => r.svc === s && r.wire).length
  C.services.forEach((s, i) => {
    const p = pos[1][i], d = s.deploys[0], n = readyNow(i)
    const rq = { cpu: d.cpu, mem: d.mem }
    let tone = '', line = `${n} ready · ${d.kind && d.kind !== 'Deployment' ? d.kind + ' · ' : ''}${rq.cpu != null ? `${Math.round(rq.cpu)}m · ${Math.round(rq.mem)}Mi` : '? requests'}`
    if (at1) {
      const [color, label] = status(serviceState, i)
      tone = color
      line = `${n} ready · ${label}`
    }
    else if (phase === 'gen' && genFocus.has(i)) line = R.gen.find(g => g.svc === i).why
    const cls = `${tone}${genFocus.has(i) ? ' single' : ''}${feasFocus.has(i) ? ' focus' : ''}`
    const users = C.workflows.map((w, k) => [...w.req, ...w.opt].includes(i) ? k : -1).filter(k => k >= 0)
    const tag = changed.has(i) && cand.kind !== 'BASELINE' ? '<span class="st" style="color:var(--nexa-link)">changed</span>' : genFocus.has(i) ? '<span class="st" style="color:var(--nexa-warning)">candidate</span>' : ''
    html += `<div class="fi-it cardv svc t1 ${cls}" style="transform:translate(${p.x}px,${p.y}px);width:${p.w}px;height:${p.h}px">
      <div class="row">${icon(1)}<b>${esc(s.name)}</b>${tag}</div>
      <div class="line">${esc(line)}</div><div class="badges">${users.map(k => `<span class="wtag">W${k + 1}</span>`).join('') || '<span class="sub">No workflow uses it</span>'}</div></div>`
  })
  const podRows = list => list.map(r => `<div class="fi-pod${r.cls}"><i>${r.mark}</i><span>${esc(r.name)}</span><em title="${esc(r.what)}">${esc(r.what)}</em></div>`).join('')
  C.workers.forEach((wk, w) => {
    const p = pos[2][w], st = V.state[w], m = V.mem[w]
    const mark = wk.added || wk.changed
    const tag = st === 'down' ? 'Failed' : mark ? '✦ ' + esc(mark) : wk.taints?.length ? '⚠ ' + esc(wk.taints[0]) : plural(V.perW[w].filter(r => r.wire).length, 'pod')
    const B = V.before
    const gone = st === 'down'
    const memLine = gone ? '<div class="rc-mem"><span class="l">Memory</span><span class="b"></span><span class="v">failed</span></div><div class="rc-mem"><span class="l">CPU</span><span class="b"></span><span class="v">pods moved</span></div>'
      : bar('Memory', B && B.mem[w], m, !!B, B && B.isNew[w]) + bar('CPU', B && B.cpu[w], V.cpu[w], !!B, B && B.isNew[w])
    const tone = gone ? 'bad now' : ''
    const target = phase === 'apply' && (cand.r.steps.some(s => s.to === w) || mark)
    html += `<div class="fi-it cardv host t2 ${tone}${target ? ' focus' : ''}${wk.added ? ' added' : ''}" style="transform:translate(${p.x}px,${p.y}px);width:${p.w}px;height:${p.h}px">
      <div class="row">${icon(2)}<b>N${w + 1} · ${esc(wk.name)}</b><span class="st">${tag}</span></div>${memLine}${podRows(V.perW[w]) || '<div class="fi-pod more">No pods of this application</div>'}</div>`
  })
  let box = sc.querySelector('.rc-items')
  if (!box) { box = document.createElement('div'); box.className = 'rc-items'; sc.append(box) }
  if (box._h !== html) { box.innerHTML = html; box._h = html }
  let wires = ''
  const add = (a, b, col, op, wd, dash) => { const m = (a[0] + b[0]) / 2; wires += `<path d="M${a[0]} ${a[1]}C${m} ${a[1]} ${m} ${b[1]} ${b[0]} ${b[1]}" stroke="${col}" stroke-width="${wd}" opacity="${op}"${dash ? ' stroke-dasharray="5 4"' : ''}/>` }
  const svcCol = s => at1 ? (downSet.has(s) ? 'var(--nexa-danger)' : degSet.has(s) ? 'var(--nexa-warning)' : 'var(--nexa-success)')
    : null
  C.workflows.forEach((w, i) => [...w.req.map(s => [s, 0]), ...w.opt.map(s => [s, 1])].forEach(([s, opt]) => {
    const a = pos[0][i], b = pos[1][s]
    add([a.x + a.w, a.y + a.h / 2], [b.x, b.y + b.h / 2], svcCol(s) || 'var(--nexa-border-strong)', svcCol(s) ? .85 : .55, svcCol(s) ? 2.2 : 1.6, opt)
  }))
  C.workers.forEach((_, w) => V.perW[w].forEach((r, k) => {
    if (!r.wire) return
    const a = pos[1][r.svc], b = pos[2][w], y = b.y + HOST_TOP + 30 * k + 15
    const col = r.cls.includes('sim') ? 'var(--nexa-accent)' : svcCol(r.svc) || 'var(--nexa-border-strong)'
    const hot = /sim/.test(r.cls)
    add([a.x + a.w, a.y + a.h / 2], [b.x, y], col, hot ? .95 : .55, hot ? 2.2 : 1.6)
  }))
  if ($('rv-wires')._h !== wires) { $('rv-wires').innerHTML = wires; $('rv-wires')._h = wires }
}
const tone = v => v == null ? '' : v > 1 ? ' over' : v > 0.9 ? ' hot' : ''
const wpct = v => Math.min(100, 100 * v)
function bar(label, was, now, cmp, isNew) {
  if (now == null && was == null) return `<div class="rc-mem"><span class="l">${label}</span><span class="v">not read</span></div>`
  const p = v => v == null ? '—' : `${Math.round(100 * v)}%`
  const val = !cmp ? p(now) : isNew ? `new · ${p(now)}` : now == null ? 'not read' : `${p(was)} → ${p(now)}`
  const past = cmp && was != null ? `<i class="was${tone(was)}" style="width:${wpct(was)}%"></i>` : ''
  return `<div class="rc-mem${cmp && was != null ? ' cmp' : ''}${tone(now)}"><span class="l">${label}</span><span class="b">${past}${now != null ? `<i class="now${tone(now)}" style="width:${wpct(now)}%"></i>` : ''}${past ? `<u style="left:${wpct(was)}%"></u>` : ''}</span><span class="v">${val}</span></div>`
}

// ---------- compare view (after the search) ----------
const unit = n => C0.workflows.length ? (n === 1 ? 'workflow' : 'workflows') : (n === 1 ? 'Service' : 'Services')
const countDown = r => C0.workflows.length ? r.failed.length : r.down.length
function defaultSet(c) {
  const base = R.cands[0].res, gain = k => c.res[k].okNow - base[k].okNow
  const ks = R.sets.map((_, k) => k).sort((a, b) => R.sets[a].length - R.sets[b].length)
  return ks.filter(k => R.sets[k].length === 1).sort((a, b) => gain(b) - gain(a) || base[a].okNow - base[b].okNow)[0] ?? 0
}

function verdict(best) {
  if (!best.rank) {
    if (R.ranked.length) return ['ok', 'Today’s placement']
    const unknown = R.cands.some(c => !c.r.ok && c.r.checks.at(-1)?.s === 'unk')
    return ['warn', unknown ? 'Placement checks incomplete' : 'No change improves this placement']
  }
  if (best.unknown) return ['warn', `${best.label} · ${best.unknown} checks need verification`]
  return best.score.sNow === best.score.sOf
    ? ['ok', `${best.label} keeps every ${unit(1)} up when any one worker fails`]
    : ['warn', `Best placement tested · ${best.label}`]
}
// Use the scan's placement before any failure, independent of the selected failure set.
function planView(cand, base) {
  const today = view(base, 'plan', null, C0).perW
  const after = cand !== base && view(cand, 'plan', null).perW
  const locations = C0.services.map(() => new Set())
  today.forEach((pods, w) => pods.forEach(p => locations[p.svc].add(w)))
  const changes = cand.changes.map(ch => {
    const d = C0.services[ch.svc].deploys[0], name = d?.name ?? C0.services[ch.svc].name ?? '—'
    if (ch.kind === 'REPLICA_INCREASE') {
      const count = rows => rows.flat().filter(p => p.wire && p.svc === ch.svc).length
      return `${name} replicas ${count(today)} → ${count(after)}`
    }
    if (ch.kind === 'HPA_MIN_REPLICAS' && d?.hpa?.min != null)
      return `${name} HPA min ${d.hpa.min} → ${d.hpa.min + 1}`
    return `${name} ${KIND[ch.kind] ?? '—'}`
  })
  if (cand.group === 'cluster') changes.unshift(cand.title ?? cand.label ?? '—')
  const keys = new Set(cand.changes.map(ch => ch.topologySpreadConstraints[0].topologyKey))
  if (keys.size) changes.push(`${[...keys].join(' · ')} · DoNotSchedule`)
  const chip = (p, w, current) => {
    const name = esc(C0.services[p.svc].name ?? '—')
    if (current && locations[p.svc].size === 1)
      return `<span>${name} <b title="All ready copies on one worker" aria-label="Single point">⚠</b></span>`
    if (p.what !== 'Simulated') return `<span>${name}</span>`
    const move = cand.r.steps.find(s => s.svc === p.svc && s.to === w && s.from != null)
    return move ? `<span class="sim" title="From ${esc(C0.workers[move.from]?.name ?? '—')}">${name} · moved</span>`
      : `<span class="sim">${name} + new</span>`
  }
  const row = (label, rows) => `<div class="rc-plan-row"><b>${label}</b>${rows.map((pods, w) => {
    const added = w >= today.length
    const chips = pods.filter(p => p.wire).map(p => chip(p, w, rows === today)).join('')
    return `<div class="rc-plan-worker${added ? ' sim' : ''}"><strong>${esc(C.workers[w].name ?? '—')}${added ? ' + new' : ''}</strong>${chips || '—'}</div>`
  }).join('')}</div>`
  $('rc-plan').innerHTML = `<div class="rc-railh"><b>${after ? 'Suggested change' : 'Today · no change'}</b>${esc(changes.join(' · '))}</div>
    <div class="rc-plan-grid" style="--workers:${C.workers.length}">${row('Today', today)}${after ? row('After', after) : ''}</div>`
}

function compareView() {
  const sel = selIndex(), cand = R.cands[sel], base = R.cands[0]
  C = cand.model || C0
  planView(cand, base)
  if (cmpSet == null || !cand.res) cmpSet = cand.res ? defaultSet(cand) : 0
  const k = cmpSet, res = cand.res ? cand.res[k] : base.res[k], bres = base.res[k]
  const V = view(cand, 'atfail', res)
  if (sel && res) {
    const today = view(base, 'atfail', bres, C0)
    V.before = { ...bres, mem: today.mem, cpu: today.cpu, isNew: C.workers.map((_, w) => w >= C0.workers.length) }
  }
  scene(cand, V, res, res ? 'atfail' : 'plan')
  // Candidates: today, then the ranked Deployment changes, then the ranked cluster changes.
  const list = [0, ...R.ranked.map(c => R.cands.indexOf(c)), ...R.rankedCluster.map(c => R.cands.indexOf(c))], SHOW = 6
  const pos = list.indexOf(sel), start = cmpStart ?? Math.max(0, Math.min(list.length - SHOW, pos - 2))
  let html = ''
  for (const i of list.slice(Math.max(0, start), Math.max(0, start) + SHOW)) {
    const c = R.cands[i], cl = c.group === 'cluster'
    const title = cl ? (c.v?.size ? `${KIND[c.kind]} · ${c.v.size}` : c.title) : c.label
    const what = i === 0 ? 'Today · no change' : cl ? `Cluster${c.changes.length ? ` + ${c.changes.map(ch => C0.services[ch.svc].name).join(' + ')}` : ' only'}` : c.changes.length > 1 ? `${c.changes.length} changes together` : KIND[c.kind]
    html += `<button type="button" class="sc${i === sel ? ' cur' : ''}${i === 0 ? ' base' : ''}${i === bestIndex() && i ? ' best' : ''}" data-c="${i}" title="${esc(c.label)}">
      <span class="k">${i === 0 ? '—' : c.rank}</span><b>${esc(title)}</b><small class="${c.score.sOf && c.score.sNow === c.score.sOf ? 'ok' : ''}">${pct(c.score.sNow, c.score.sOf)}</small><span class="what">${esc(what)}</span></button>`
  }
  if (list.length > SHOW) html = `<button type="button" class="arrow" data-start="${Math.max(0, start - SHOW)}" ${start > 0 ? '' : 'disabled'} aria-label="Earlier">‹</button>${html}<button type="button" class="arrow" data-start="${start + SHOW}" ${start + SHOW < list.length ? '' : 'disabled'} aria-label="Later">›</button>`
  if ($('rc-cands')._h !== html) { $('rc-cands').innerHTML = html; $('rc-cands')._h = html }
  $('rc-cand-t').textContent = 'Candidates'
  $('rc-cand-h').textContent = `${R.ranked.length} Deployment · ${R.rankedCluster.length} cluster · ranked · % of ${unit(2)} up when 1 worker fails`
  let sets = ''
  const SHOWS = 12, s0 = R.sets.length > SHOWS ? Math.max(0, Math.min(R.sets.length - SHOWS, k - 4)) : 0
  for (let j = s0; j < Math.min(R.sets.length, s0 + SHOWS); j++) {
    const b = countDown(base.res[j]), a = cand.res ? countDown(cand.res[j]) : b
    const lbl = !sel || a === b ? (a ? `${a} down` : '✓') : `${b} → ${a}`
    sets += `<button type="button" class="sc${j === k ? ' cur' : ''}" data-s="${j}" title="${esc(R.sets[j].map(n => C0.workers[n].name).join(' + '))}"><span>${failName(R.sets[j])}</span><small class="${a ? (a < b ? '' : 'bad') : 'ok'}">${lbl}</small></button>`
  }
  if ($('rv-rail')._h !== sets) { $('rv-rail').innerHTML = sets; $('rv-rail')._h = sets }
  $('rc-rail-t').textContent = 'Compare on'
  $('rc-rail-h').textContent = sel ? `${unit(2)} down at failure · today → with this change` : `${unit(2)} down at failure · today`
  const [vt, vx] = verdict(cand), r = res
  if (!r) {
    $('rc-rail-h').textContent = 'No failure set leaves a worker running'
    $('rc-cmp').innerHTML = ''
    return
  }
  const fact = `${failName(r.fail)} down · ${unit(2)} down ${sel ? countDown(bres) + ' → ' : ''}${countDown(r)}`
  $('rc-cmp').innerHTML = `<div class="v ${vt}"><b>${vt === 'ok' ? '✓' : vt === 'bad' ? '×' : '!'}</b><span>${esc(vx)}</span></div>
    <div class="f"><span class="muted">${sel ? `Comparing <b>${esc(cand.label)}</b> with today` : 'Today, no change'}</span><span>${esc(fact)}</span>
    <span class="leg"><i class="was"></i>today <i class="now"></i>with this change</span></div>`
  $('rv-where').textContent = `${sel ? cand.label : 'Today'} · ${R.sets[k].map(n => C0.workers[n].name).join(' + ')} down`
}
const sc1 = c => pct(c.score.sNow, c.score.sOf)
function badge(c, ci, scored, feas, e) {
  if (c.kind !== 'BASELINE' && feas.has(ci) && !c.r.ok) return ['✗', 'bad']
  if (scored.has(ci)) return [sc1(c), c.score.sOf && c.score.sNow === c.score.sOf ? 'ok' : ci === 0 ? 'bad' : '']
  if (e && e.c === ci) return ['●', 'run']
  return ['—', '']
}

function rails(ci, e) {
  const scored = scoreSeen(), feas = feasSeen(), total = R.cands.length, SHOW = 6
  const start = total > SHOW ? Math.max(0, Math.min(total - SHOW, ci - 2)) : 0
  const done = at >= P.length - 1, best = R.ranked[0] ? R.cands.indexOf(R.ranked[0]) : -1
  let html = ''
  for (let k = start; k < Math.min(total, start + SHOW); k++) {
    const c = R.cands[k], [b, cls] = badge(c, k, scored, feas, e)
    const what = c.kind === 'COMBINATION' ? `${c.changes.length} changes together` : c.group === 'cluster' ? `Cluster · ${KIND[c.kind].toLowerCase()}` : KIND[c.kind]
    html += `<button type="button" class="sc${e && k === ci ? ' cur' : ''}${c.kind === 'BASELINE' ? ' base' : ''}${feas.has(k) && !c.r.ok ? ' out' : ''}${done && k === best ? ' best' : ''}" data-c="${k}" title="${esc(c.label)} · ${esc(what)}">
      <span class="k">${k === 0 ? '—' : 'C' + k}</span><b>${esc(c.label)}</b><small class="${cls}">${b}</small><span class="what">${esc(what)}</span></button>`
  }
  if (total > SHOW) html = `<button type="button" class="arrow" data-c="${Math.max(0, start - 1)}" ${start ? '' : 'disabled'} aria-label="Earlier">‹</button>${html}<button type="button" class="arrow" data-c="${Math.min(total - 1, start + SHOW)}" ${start + SHOW >= total ? 'disabled' : ''} aria-label="Later">›</button>`
  if ($('rc-cands')._h !== html) { $('rc-cands').innerHTML = html; $('rc-cands')._h = html }
  $('rc-cand-t').textContent = 'Changes tried'; $('rc-rail-t').textContent = 'Failures tested on'
  $('rc-cand-h').textContent = `${R.gen.length} found · ${R.combos} combinations · ${R.pruned} skipped · ${R.clusterGen.length} cluster · ${total - 1} tried`
  const c = R.cands[ci]
  let sets = ''
  if (c.r.ok) {
    const SHOWS = 12, si = e && e.s != null ? e.s : 0, s0 = R.sets.length > SHOWS ? Math.max(0, Math.min(R.sets.length - SHOWS, si - 4)) : 0
    for (let k = s0; k < Math.min(R.sets.length, s0 + SHOWS); k++) {
      const f = R.sets[k], seen = at >= P.findIndex(p => p.c === ci && p.s === k && p.what === 'atfail'), now = e && e.c === ci && e.s === k
      const bad = countDown(c.res[k])
      const b = now && !seen ? '●' : seen ? (bad ? `${bad} down` : '✓') : '—'
      sets += `<button type="button" class="sc${now ? ' cur' : ''}${seen || now ? '' : ' pend'}" data-p="${P.findIndex(p => p.c === ci && p.s === k)}" title="${esc(f.map(nodeName).join(' + '))}"><span>${failName(f)}</span><small class="${seen ? (bad ? 'bad' : 'ok') : ''}">${b}</small></button>`
    }
    $('rc-rail-h').textContent = `${R.sets.length} sets · ${c.kind === 'BASELINE' ? 'today\'s placement' : c.group === 'cluster' ? 'the cluster copy with this change' : 'the copy with this change'}`
  } else { sets = `<button type="button" class="sc" disabled><span>Not tested · ${feas.has(ci) ? 'failed feasibility' : 'waiting for feasibility'}</span></button>`; $('rc-rail-h').textContent = '—' }
  if ($('rv-rail')._h !== sets) { $('rv-rail').innerHTML = sets; $('rv-rail')._h = sets }
}

function checkRows(cand) {
  let html = '', svc = -1
  for (const k of cand.r.checks) {
    if ((cand.changes.length > 1 || cand.group === 'cluster') && k.svc !== svc) { svc = k.svc; html += `<div class="rc-ckh">${svc < 0 ? 'Cluster' : esc(C.services[svc].name)}</div>` }
    html += `<div class="rc-ck ${k.s === 'unk' ? 'unk' : k.s}"><i>${k.s === 'unk' ? '?' : k.s === 'pass' ? '✓' : '×'}</i>${esc(k.name)}<span>${esc(k.note)}</span></div>`
  }
  return `<div class="rc-checks">${html}</div>`
}

function setLines(res, phase) {
  if (!res) return {}
  const out = { 3: `${res.fail.map(nodeName).join(' + ')} down · ${plural(res.lost, 'pod')} of this application lost` }
  if (phase !== 'fail') out[4] = `${res.down.length} unavailable · ${res.degraded.length} degraded · ${plural(res.failed.length, 'workflow')} down at once`
  return out
}

function side(cand, ci, e, phase, res) {
  const started = at >= 0, done = at >= P.length - 1
  const p = `${Math.round(100 * (started ? (at + 1) / P.length : 0))}%`
  $('rv-pct').textContent = p; $('rv-dial').style.setProperty('--pct', p)
  $('rv-state').textContent = playing ? 'Searching for changes' : done ? 'Search complete' : started ? 'Paused' : 'Ready'
  $('rv-where').textContent = started ? `${ci === 0 ? 'Baseline' : 'C' + ci} · ${cand.label}${res ? ' · ' + res.fail.map(nodeName).join(' + ') + ' down' : ''}` : `${R.cands.length - 1} changes to try`
  $('rv-plan').innerHTML = `The search took <b>${ms(R.ms)} ms</b>. Pick a change and a failure to compare with today.`
  const fc = cand.r.checks, blocked = fc.find(c => c.s === 'fail') || fc.findLast(c => c.s === 'unk'), unknown = fc.filter(c => c.s === 'unk').length
  const sl = setLines(res, phase)
  const lines = [
    phase === 'combine' ? `Every combination of the ${R.feasible.length} feasible changes`
      : phase === 'cluster' || cand.group === 'cluster' ? `${plural(R.clusterGen.length, 'cluster change')} from today's results: ${R.clusterGen.map(g => KIND[g.kind].toLowerCase()).join(', ') || 'none needed'}`
      : `${plural(R.gen.length, 'change')}: ${R.gen.map(g => `${C.services[g.svc].name} (${KIND[g.kind].toLowerCase()})`).join(', ') || 'none needed'}`,
    ci === 0 ? 'Baseline needs no check' : fc.length ? (cand.r.ok ? `${fc.length - unknown} pass${unknown ? ` · ${unknown} not read` : ''}` : `Blocked · ${blocked.name}: ${blocked.note}`) : '',
    ci === 0 ? 'Today\'s placement, unchanged' : cand.group === 'cluster' ? `${cand.why}${cand.tried ? ` · sizes tried: ${cand.tried}` : ''}` : cand.r.ok ? cand.r.steps.map(s => s.to == null ? `${C.services[s.svc].name}: zone rule` : `${C.services[s.svc].name} → ${nodeName(s.to)}${s.from != null ? ` (from ${nodeName(s.from)})` : ''}`).join(' · ') : 'Skipped',
    sl[3], sl[4],
    cand.score && (phase === 'score' || phase === 'rank') ? `1 down · ${sc1(cand)} · all sets · ${pct(cand.score.aNow, cand.score.aOf)}` : '',
    R.ranked.length ? `${plural(R.ranked.length, 'change')} improve · best: ${R.ranked[0].label}${R.rankedCluster.length ? ` · cluster: ${R.rankedCluster[0].label}` : ''}`
      : R.rankedCluster.length ? `No Deployment change helps · cluster: ${R.rankedCluster[0].label}` : 'No change improves this placement']
  const steps = R.steps.map((s, k) => {
    const cls = !started ? '' : done ? 'past' : k === e.step ? 'on' : k < e.step || k === 0 ? 'past' : ''
    let txt = 'Waiting'
    if (done) txt = k === 6 ? lines[6] : k === 0 ? lines[0] : 'Done for every change'
    else if (started && (k <= e.step || k === 0)) txt = lines[k] || (k >= 3 && k <= 4 ? 'Waiting for this failure set' : 'Waiting')
    const extra = k === 1 && started && !done && fc.length && e.step >= 1 ? checkRows(cand) : ''
    return `<li class="${cls}"><strong>${s}</strong><small>${esc(txt)}</small>${extra}</li>`
  }).join('')
  if ($('rv-steps')._h !== steps) { $('rv-steps').innerHTML = steps; $('rv-steps')._h = steps }
  if (cand.r.ok && started) {
    const upto = P.slice(0, at + 1).filter(q => q.c === ci && q.what === 'atfail').map(q => cand.res[q.s])
    const now = upto.reduce((a, r) => a + r.okNow, 0), of = upto.reduce((a, r) => a + r.units, 0)
    $('rc-now').textContent = of ? `${now} of ${of} · weighted` : '—'
    $('rc-why').textContent = phase === 'atfail' ? (res.down.length ? `${svcNames(res.down)} had every ready pod on ${res.fail.map(nodeName).join(' + ')}.` : 'Every service keeps a ready pod elsewhere.')
      : ''
  } else { $('rc-now').innerHTML = started && feasSeen().has(ci) ? blocked?.s === 'unk' ? 'Not verified' : '<span class="bad-t">Not possible</span>' : '—'; $('rc-why').textContent = '' }
  const scored = scoreSeen()
  const list = R.cands.map((c, k) => ({ c, k })).filter(({ c, k }) => scored.has(k) && (!done || !k || c.rank)).sort((a, b) => b.c.score.sNow - a.c.score.sNow || b.c.score.aNow - a.c.score.aNow || a.c.unknown - b.c.unknown).slice(0, 6)
  const board = list.map(({ c, k }, i) => `<li class="${k === 0 ? 'base' : ''}" data-c="${k}"><span class="muted">${k === 0 ? '—' : i + 1}</span><b>${esc(c.label)}</b><em class="${c.score.sOf && c.score.sNow === c.score.sOf ? 'ok-t' : ''}">${sc1(c)}</em><span class="bar"><i style="width:${c.score.sOf ? 100 * c.score.sNow / c.score.sOf : 0}%"></i></span></li>`).join('') || '<li class="muted">Fills in as each change is scored</li>'
  if ($('rc-board')._h !== board) { $('rc-board').innerHTML = board; $('rc-board')._h = board }
  const seen = P.slice(0, at + 1), simsSoFar = seen.filter(q => q.what === 'atfail').length
  const tried = new Set(seen.filter(q => q.what === 'feas').map(q => q.c)).size
  const cost = [['Changes tried', `${tried} / ${R.cands.length - 1}`], ['Combinations skipped', R.pruned], ['Failure sets followed', `${done ? R.sims : simsSoFar} / ${R.sims}`], ['Real run time', `${ms(R.ms)} ms`]]
    .map(([a, b]) => `<span class="muted">${a}</span><b>${b}</b>`).join('')
  if ($('rc-cost')._h !== cost) { $('rc-cost').innerHTML = cost; $('rc-cost')._h = cost }
}
const y = (k, v, cls = '') => `${' '.repeat(k)}${cls ? `<span class="${cls}">` : ''}${v}${cls ? '</span>' : ''}`
function spread(ch) {
  const rule = ch.topologySpreadConstraints[0]
  return [y(6, 'topologySpreadConstraints:', 'add'), y(6, `- maxSkew: ${rule.maxSkew}`, 'add'),
    ...['minDomains', 'topologyKey', 'whenUnsatisfiable'].map(k => y(8, `${k}: ${esc(rule[k])}`, 'add')),
    y(8, `labelSelector: ${esc(JSON.stringify(rule.labelSelector))}`, 'add')]
}

function patch(c) {
  if (!c || c.kind === 'BASELINE') return '<span class="c"># No change</span>'
  if (c.group === 'cluster') return ['<span class="c"># Cluster change · advice for whoever runs the cluster · not applied by this app</span>\n' + CLUSTER_PATCH[c.kind](C0, c).join('\n'),
    ...(c.changes.length ? [deployPatch(c.changes)] : [])].join('\n<span class="c">---</span>\n')
  return deployPatch(c.changes)
}

function deployPatch(changes) {
  return changes.map(ch => {
    const s = C.services[ch.svc], d = s.deploys[0], n = C.pods.filter(p => p.svc === ch.svc).length + (ch.kind === 'REPLICA_INCREASE' || ch.kind === 'HPA_MIN_REPLICAS' ? 1 : 0)
    const head = kind => [`<span class="c"># ${s.name}: ${esc(KIND[ch.kind].toLowerCase())}</span>`, kind === 'Pdb' ? 'apiVersion: policy/v1' : kind === 'Hpa' ? 'apiVersion: autoscaling/v2' : 'apiVersion: apps/v1',
      `kind: ${kind === 'Pdb' ? 'PodDisruptionBudget' : kind === 'Hpa' ? 'HorizontalPodAutoscaler' : 'Deployment'}`, 'metadata:', `  name: ${esc(d.name)}`, `  namespace: ${esc(C.app)}`, 'spec:']
    const out = []
    if (ch.kind === 'HPA_MIN_REPLICAS') out.push(...head('Hpa'), y(2, `minReplicas: ${d.hpa.min + 1}`, 'add'), '<span class="c">---</span>')
    out.push(...head('Deploy'))
    if (ch.kind === 'REPLICA_INCREASE') out.push(y(2, `replicas: ${n}`, 'add'))
    out.push(y(2, 'template:'), y(4, 'spec:'), ...spread(ch))
    if (d.pdb === false && n >= 2) out.push(`<span class="c">--- # guard: keep one ${esc(s.name)} pod during drains</span>`, ...head('Pdb').slice(1), y(2, 'minAvailable: 1', 'add'), y(2, `selector: ${esc(JSON.stringify(ch.topologySpreadConstraints[0].labelSelector))}`, 'add'))
    return out.join('\n')
  }).join('\n<span class="c">---</span>\n')
}

function worst(sel) {
  const c = R.cands[sel]
  $('rc-worst-h').textContent = c.label
  $('rc-worst').innerHTML = c.res.map((r, i) => ({ r, i })).filter(({ r }) => r.fail.length === 1)
    .sort((a, b) => a.r.okNow - b.r.okNow)
    .map(({ r, i }) => `<tr data-s="${i}"><td>${esc(r.fail.map(nodeName).join(' + '))}</td><td>${countDown(r)}</td><td>${r.lost}</td><td>${esc(svcNames(r.degraded)) || '—'}</td></tr>`).join('')

}

function findings() {
  const done = at >= P.length - 1
  const sel = selIndex()
  const key = `${done}:${sel}`
  if ($('rc-rank')._k === key) return
  $('rc-rank')._k = key
  const keep = C; C = R.cands[sel].model || C0
  $('rc-fsub').textContent = done ? `${R.ranked.length + R.rankedCluster.length} of ${R.cands.length - 1} changes improve on today · weighted by criticality` : 'Appears when the search finishes'
  const chk = c => { const n = c.r.checks.length; return c.unknown ? `<span class="ok-t">✓${n - c.unknown}</span> <span class="warn-t">?${c.unknown}</span>` : `<span class="ok-t">✓${n}</span>` }
  const cell = (a, b) => `<td class="${b && a === b ? 'ok-t' : ''}">${pct(a, b)}</td>`
  const sc = c => cell(c.score.sNow, c.score.sOf) + cell(c.score.aNow, c.score.aOf)
  const size = c => c.group === 'cluster' ? `${c.v?.size ? esc(c.v.size) : KIND[c.kind]}${c.changes.length ? ` + ${plural(c.changes.length, 'workload')}` : ''}`
    : `${plural(c.changes.length, 'workload')}${c.pods ? ` · +${c.pods} pod${c.pods > 1 ? 's' : ''}` : ''}`
  const tr = c => { const k = R.cands.indexOf(c); return `<tr data-c="${k}" class="${sel === k ? 'cur' : ''}"><td>${c.rank}</td><td class="mono">${esc(c.label)}</td>${sc(c)}<td>${chk(c)}</td><td>${size(c)}</td></tr>` }
  const grp = (t, s) => `<tr class="grp"><td colspan="6"><b>${t}</b> <span class="muted">${s}</span></td></tr>`
  $('rc-rank').innerHTML = !done ? '<tr><td colspan="6" class="muted">Ranked when every change has been tested.</td></tr>'
    : [`<tr data-c="0" class="${sel === 0 ? 'cur' : ''}"><td>—</td><td class="mono">Now</td>${sc(R.cands[0])}<td>—</td><td>—</td></tr>`,
      grp('Deployment changes', 'YAML for this application'), ...(R.ranked.length ? R.ranked.map(tr) : ['<tr><td></td><td colspan="5" class="muted">None improves on today</td></tr>']),
      grp('Cluster changes', 'capacity, nodes, policy · advice for whoever runs the cluster, no Apply'),
      ...(R.rankedCluster.length ? R.rankedCluster.map(tr) : ['<tr><td></td><td colspan="5" class="muted">No pair improves on the leading Deployment change</td></tr>']),
      ...(R.guards.length ? [`<tr><td></td><td colspan="5" class="muted">Guard, not scored: a PodDisruptionBudget for ${esc(svcNames(R.guards))} keeps one pod running during drains and upgrades</td></tr>`] : []),
      ...(R.bestEffort.length ? [`<tr><td></td><td colspan="5" class="warn-t">${esc(svcNames(R.bestEffort))}: no CPU or memory requests (BestEffort) · set requests from measured use</td></tr>`] : []),
    ].join('')
  const s = sel ? R.cands[sel] : null
  $('rc-yaml').innerHTML = done ? (s?.unknown ? `<span class="c"># ${s.unknown} check${s.unknown > 1 ? 's' : ''} not read: verify before apply</span>\n` : '') + patch(s) : '<span class="c"># The best change appears here</span>'
  $('rc-patch-h').textContent = done && sel ? R.cands[sel].label : ''
  $('rc-validate').hidden = !(done && s && s.rank && s.group !== 'cluster')
  if (done) worst(sel); else { $('rc-worst').innerHTML = ''; $('rc-worst-h').textContent = '' }
  C = keep
  plugins()
}

function plugins() {
  const tally = {}
  for (const c of R.cands) for (const k of c.r.checks || []) { const t = tally[k.id] ||= { pass: 0, fail: 0, unk: 0 }; t[k.s]++ }
  const used = {}; for (const g of [...R.gen, ...R.clusterGen]) used[g.kind] = (used[g.kind] || 0) + 1
  const row = (id, name, sub, t) => `<label><input type="checkbox" ${R.checks.some(k => k.id === id) ? 'disabled' : ''} data-plug="${id}" ${off.has(id) ? '' : 'checked'}><b>${esc(name)}</b><span class="t">${t}</span><small>${esc(sub)}</small></label>`
  const counts = t => t ? `<span class="p">✓${t.pass}</span>${t.fail ? `<span class="f">×${t.fail}</span>` : ''}${t.unk ? `<span class="u">?${t.unk}</span>` : ''}` : '<span class="muted">—</span>'
  const html = R.strategies.map(s => row(s.id, s.name, `Change · ${s.note}`, used[s.id] ? `<span class="p">${used[s.id]}</span>` : '<span class="muted">—</span>')).join('') +
    R.clusterStrategies.map(s => row(s.id, s.name, `Cluster · ${s.note}`, used[s.id] ? `<span class="p">${used[s.id]}</span>` : '<span class="muted">—</span>')).join('') +
    R.checks.map(k => row(k.id, k.name, `Check · ${k.group}`, counts(tally[k.id]))).join('')
  if ($('rc-plug')._h !== html) { $('rc-plug').innerHTML = html; $('rc-plug')._h = html }
  $('rc-plug-h').textContent = `${R.strategies.length} change types · ${R.clusterStrategies.length} cluster changes · ${R.checks.length} checks · placement checks required${D.singleCopies.length ? ` · kept as one copy: ${D.singleCopies.join(', ')}` : ''}`
}

// ---------- loading ----------
let D = null, loading = false
function start() {
  stop()
  R = D.run; P = plan(R); at = -1; pickedRow = null; cmpSet = null; cmpStart = null; $('rc-rank')._k = null
  $('rv-scene').querySelector('.rc-items')?.remove()
  $('rv-guide').innerHTML = [[R.gen.length, 'changes found', 'single points and crowded replicas', 1], [R.combos, 'combinations', `every size · ${R.pruned} skipped (answer known)`, 1], [R.clusterGen.length, 'cluster changes', 'capacity, nodes, policy · sizes simulated', 2], [R.sets.length, 'failure sets', 'at least one worker remains', 2], [R.sims, 'failures followed', `${ms(R.ms)} ms`, -1]]
    .map(([n, t, sub, c]) => `<div class="fi-g${c >= 0 ? ' t' + c : ''}"><b>${n}</b> ${t}<span>${sub}</span></div>`).join('')
  render()
}
async function load() {
  if (loading) return
  loading = true; stop(); $('rv-run').disabled = true; $('rv-error').hidden = true
  const app = window.applicationScope.namespace, q = new URLSearchParams()
  if (app) q.set('namespace', app)
  if (off.size) q.set('off', [...off].join(','))
  $('view-recommend').classList.add('scanning')
  const r = await window.scan.run('/api/recommendation', q.toString(), $('rv-scan'), `Scanning ${app || 'the cluster'} for changes`)
  $('view-recommend').classList.remove('scanning'); $('rv-scan').hidden = true
  loading = false; $('rv-run').disabled = false
  const body = r.ok ? r.data : null
  if (!body || !body.ok || body.format !== FORMAT) {
    $('rv-error').textContent = body?.error?.message || r.error || 'The answer is in an unknown format'
    $('rv-error').hidden = false; $('rv-summary').textContent = 'Not analyzed'; return
  }
  D = body; C = C0 = D.model; expand(D.run)
  const nr = D.notRead.map(x => ({ node_usage: 'node memory in use', pod_usage: 'pod memory in use', autoscalers: 'autoscalers', budgets: 'disruption budgets', quotas: 'quotas', claims: 'volumes' })[x] || x)
  $('rc-data').className = `chip ${nr.length ? 'sim' : 'ok'}`
  $('rc-data').textContent = nr.length ? `Not read: ${nr.join(', ')}` : 'Live cluster · every input read'
  $('rc-wf').hidden = C.workflows.length > 0
  $('rv-summary').textContent = `${C.app} · ${plural(C.workflows.length, 'workflow')} · ${plural(C.services.length, 'service')} · ${plural(C.workers.length, 'worker')} · ${plural(C.pods.length, 'pod')}`
  if (!$('rv-legend').innerHTML) $('rv-legend').innerHTML = [0, 1, 2].map(c => `<span><i class="fi-sh t${c}"></i>${TYPE[c]}</span>`).join('') + '<i class="sep"></i>' +
    [['var(--nexa-danger)', 'Down / lost'], ['var(--nexa-warning)', 'Degraded / not read'], ['var(--nexa-success)', 'Survives'], ['var(--nexa-accent)', 'Added on the copy']].map(([c, t]) => `<span><i class="fi-sw" style="--c:${c}"></i>${t}</span>`).join('')
  start()
  jump(P.length - 1)
}
$('rc-cands').onclick = ev => {
  const b = ev.target.closest('button'); if (!b || b.disabled) return
  if (comparing()) { if (b.dataset.start != null) cmpStart = +b.dataset.start; else { pickedRow = +b.dataset.c; cmpSet = null; $('rc-rank')._k = null } render(); return }
  if (b.dataset.c == null) return
  const k = +b.dataset.c; const i = P.findIndex(p => p.c === k && p.what !== 'gen' && p.what !== 'combine' && p.what !== 'cluster'); jump(i >= 0 ? i : 0) }
$('rv-rail').onclick = ev => { const b = ev.target.closest('button'); if (!b) return
  if (comparing() && b.dataset.s != null) { cmpSet = +b.dataset.s; render(); return }
  if (b.dataset.p != null) jump(+b.dataset.p + 1) }
$('rc-board').onclick = ev => { const li = ev.target.closest('li[data-c]'); if (li) { pickedRow = +li.dataset.c; cmpSet = null; cmpStart = null; $('rc-rank')._k = null; render() } }
$('rc-rank').onclick = ev => { const tr = ev.target.closest('tr[data-c]'); if (tr) { pickedRow = +tr.dataset.c; cmpSet = null; cmpStart = null; $('rc-rank')._k = null; render(); $('rv-stage').scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' }) } }
$('rc-worst').onclick = ev => { const tr = ev.target.closest('tr[data-s]'); if (tr) { cmpSet = +tr.dataset.s; render(); $('rv-stage').scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' }) } }
$('rc-plug').onchange = ev => { const id = ev.target.dataset.plug; if (!id) return; ev.target.checked ? off.delete(id) : off.add(id); load() }
$('rc-validate').onclick = () => window.validatePage.pick(R.cands[selIndex()].changes.map(ch => `${ch.kind}:${C0.services[ch.svc].name}`).sort().join('+'))
$('rv-run').onclick = () => load()
$('rv-replay').onclick = () => {
  if (!R || loading) return
  if (playing) { jump(P.length - 1); return }
  start()
  playing = true
  $('rv-replay').textContent = 'Show results'
  function tick() {
    if (at + 1 >= P.length - 1) { jump(P.length - 1); return }
    at++
    render()
    timer = setTimeout(tick, 550)
  }
  tick()
}
new ResizeObserver(() => R && !$('view-recommend').hidden && render()).observe($('rv-scene'))
window.recommendPage = { show: () => { if (!D && !loading) load(); else if (R) render() } }
})()
