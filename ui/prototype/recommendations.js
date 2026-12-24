// Prototype only: stage 5 run once in the page (its real time is shown), then replayed step by step in
// the Failure impact view. Checks and change types are plug-ins; null means "not read" and is reported
// as unknown, never assumed. No time limit: every failure set and every combination is tried. Not shipped.
(function () {
'use strict'
const $ = id => document.getElementById(id)
const esc = v => String(v).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;')
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`
const pct = (a, b) => b ? `${Math.round(100 * a / b)}%` : '—'
const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches
const PHASE_MS = 600      // one replay step at 1×
const EVICT_AFTER_S = 300 // default tolerationSeconds for not-ready / unreachable: replacements start after this
const WEIGHT = { High: 3, Medium: 2, Low: 1 }
const HEADROOM = 0.85     // a cluster change is sized so survivors stay under this memory share when one worker fails

const TYPE = ['Workflow', 'Service', 'Worker']
const ICON = ['M4 7h11m0 0-3-3m3 3-3 3M20 17H9m0 0 3-3m-3 3 3 3', 'M12 3 20 7.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9', 'M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01']
const icon = c => `<svg class="ticon" viewBox="0 0 24 24" aria-hidden="true"><path d="${ICON[c]}"/></svg>`
const HEAD = [['Workflows', 'What users do · weight'], ['Services', 'What workflows need'], ['Workers and pods', 'Where pods run · memory in use']]
const COL = [{ left: 0, width: 0.27 }, { left: 0.325, width: 0.25 }, { left: 0.63, width: 0.37 }]
const STEPS = ['Candidate Generation', 'Feasibility Check', 'What-if Copy', 'Node Failure', 'Survival at Failure', 'Rescheduling', 'Pressure Check', 'Survival after Rescheduling', 'Scoring', 'Ranking']

// ---------- plug-in 1: change types ----------
const STRATEGIES = [
  { id: 'REPLICA_INCREASE', name: '+1 replica, spread', note: 'single pod, no autoscaler',
    match: (d, pods) => pods.length === 1 && !d.hpa, why: () => 'single point · 1 ready pod' },
  { id: 'HPA_MIN_REPLICAS', name: 'Raise HPA minimum', note: 'single pod owned by an HPA',
    match: (d, pods) => pods.length === 1 && d.hpa && d.hpa.min < 2, why: d => `HPA min ${d.hpa.min} · 1 ready pod` },
  { id: 'TOPOLOGY_SPREAD', name: 'Spread replicas', note: 'replicas crowded on one worker',
    match: (d, pods, nodes) => pods.length > 1 && nodes.size < pods.length, why: (d, pods, nodes) => `${pods.length} pods on ${plural(nodes.size, 'worker')}` },
  { id: 'ZONE_SPREAD', name: 'Spread across zones', note: 'spread on workers, not zones',
    match: (d, pods, nodes) => nodes.size > 1 && nodes.size === pods.length, why: (d, pods, nodes) => `spread over ${nodes.size} workers, not zones` },
]

// ---------- plug-in 3: cluster changes ----------
// When the problem is room, not placement, no Deployment change helps. These change the cluster copy (capacity,
// node state, scheduling policy) and face the same failure sets of today's workers. They are advice for whoever
// runs the cluster: a patch to read, never an Apply. A size is not guessed: each size on the ladder is simulated
// and the smallest one that reaches the best result is kept.
const GiB = 1024
const known = C => C.workers.every(w => w.cpu && w.mem && w.use && w.other)
const mb = v => v >= GiB ? `${+(v / GiB).toFixed(1)} GiB` : `${Math.round(v)}Mi`
const shortTxt = r => `${failName(r.fail)} down: ${r.fin.pending.length ? plural(r.fin.pending.length, 'pod') + ' pending' : 'other workloads pending'}, short by ${Math.round(r.short.cpu)}m · ${mb(r.short.mem)}`
const isShort = r => r.short.cpu + r.short.mem > 1 || r.fin.pending.length > 0 || r.fin.overloaded.size > 0
// The first failure (fewest workers, then most short) that leaves work with no room.
const firstShort = base => base.res.filter(isShort).sort((a, b) => a.fail.length - b.fail.length || (b.short.cpu + b.short.mem) - (a.short.cpu + a.short.mem))[0]
const hotWorkers = (C, r) => [...r.fin.pressure].filter(w => !C.workers[w].pressure?.length && !r.fail.includes(w))
const blocking = (C, wk) => C.services.some(s => s.deploys.some(d => tolerated(wk, d) === false))
const reqDelta = (C, d) => { const r = reqOf(C, d)
  if (!d.use || r.cpu == null || r.mem == null) return null
  const cpu = Math.max(r.cpu, Math.ceil(d.use.cpu / 10) * 10), mem = Math.max(r.mem, Math.ceil(d.use.mem / 32) * 32)
  return cpu > r.cpu || mem > r.mem ? { from: r, cpu, mem } : null }
const yamlHead = (C, kind, name, api = 'apps/v1') => [`apiVersion: ${api}`, `kind: ${kind}`, 'metadata:', `  name: ${esc(name)}`, ...(kind === 'PriorityClass' ? [] : [`  namespace: ${esc(C.app)}`])]
const CLUSTER = [
  { id: 'ADD_WORKER', name: 'Add a worker', note: 'work left with no room after a failure',
    gen: (C, base) => { const r = firstShort(base); if (!known(C) || !r) return []
      // Every node carries daemonsets and system pods: the lightest worker's other load stands for them (worst case).
      const o = C.workers.reduce((a, w) => !a || w.other.mem < a.mem ? w.other : a, null)
      const labels = Object.assign({}, ...C.services.flatMap(s => s.deploys.map(d => d.selector || {})))
      return [{ why: shortTxt(r), label: v => `Add a worker · ${v.size}`, labels,
        checks: () => [unk('can this cluster add a node: node pool / kind config not read')],
        variants: [[2, 4], [4, 8], [8, 16]].map(([cpu, g]) => ({ size: `${cpu} CPU · ${g} GiB`, cpu, g,
          apply: C2 => { C2.workers.push({ ...W('new-worker', o.cpu, o.mem, 0, { cpu: o.useCpu, mem: o.useMem }, { labels: { ...labels } }),
            cpu: { alloc: cpu * 1000, req: o.cpu }, mem: { alloc: g * GiB, cap: g * GiB + 512, req: o.mem }, other: { ...o }, added: `New · ${cpu} CPU · ${g} GiB` }) } })) }] },
    patch: (C, c) => [`<span class="c"># Add one worker: ≥ ${c.v.size} allocatable, no taints</span>`,
      `<span class="c"># Sized by simulation (survivors under ${Math.round(100 * HEADROOM)}% memory with 1 worker down): ${esc(c.tried)}</span>`,
      '<span class="c"># Docker Desktop / kind: add it to the cluster config, then recreate the cluster</span>',
      'nodes:', y(0, '- role: worker', 'add'), ...(Object.keys(c.g.labels).length ? [y(2, `labels: { ${Object.entries(c.g.labels).map(([k, v]) => `${esc(k)}: ${esc(v)}`).join(', ')} }`, 'add')] : []),
      '<span class="c"># Cloud: add 1 node of this size to the node pool</span>'] },
  { id: 'RESIZE_WORKER', name: 'Resize a worker', note: 'a survivor runs out of memory',
    gen: (C, base) => { if (!known(C)) return []
      const n = C.workers.map(() => 0), peak = C.workers.map(() => 0)
      for (const r of base.res.filter(r => r.fail.length === 1)) for (const w of hotWorkers(C, r)) { n[w]++; peak[w] = Math.max(peak[w], ...r.snaps.map(s => s.mem[w] ?? 0)) }
      const w = n.indexOf(Math.max(...n)); if (!n[w]) return []
      const wk = C.workers[w]
      return [{ why: `${wk.name} reaches ${Math.round(100 * peak[w])}% memory when ${plural(n[w], 'other worker')} fails`, label: v => `Resize ${wk.name} · ${v.size}`, w,
        checks: () => [unk('resizing replaces the node: needs a drain and a window')],
        variants: [[1, 2], [2, 4], [4, 8]].map(([cpu, g]) => ({ size: `+${cpu} CPU · +${g} GiB`, cpu, g,
          apply: C2 => { const x = C2.workers[w]; x.cpu.alloc += cpu * 1000; x.mem.alloc += g * GiB; x.mem.cap += g * GiB; x.changed = `Resized · +${cpu} CPU · +${g} GiB` } })) }] },
    patch: (C, c) => { const wk = C.workers[c.g.w]
      return [`<span class="c"># Replace ${esc(wk.name)} with a node of ≥ ${wk.cpu.alloc / 1000} CPU · ${mb(wk.mem.alloc)} allocatable</span>`,
        `<span class="c"># Sized by simulation: ${esc(c.tried)}</span>`,
        `kubectl cordon ${esc(wk.name)}`, `kubectl drain ${esc(wk.name)} --ignore-daemonsets --delete-emptydir-data`,
        '<span class="c"># replace or resize the machine, then:</span>', `kubectl uncordon ${esc(wk.name)}`] } },
  { id: 'SET_REQUESTS', name: 'Set requests to use', note: 'pods use more than they request',
    gen: C => { const list = []
      C.services.forEach((s, si) => { if (!required(C).has(si)) return; s.deploys.forEach((d, di) => { const x = reqDelta(C, d); if (x) list.push({ si, di, ...x }) }) })
      if (!list.length) return []
      return [{ why: `${list.map(x => C.services[x.si].name).join(', ')} use more than requested: evicted first under pressure, placed where they don't fit`,
        label: () => `Set requests · ${list.map(x => C.services[x.si].name).join(', ')}`, list, touch: list.map(x => x.si),
        checks: C2 => { const q = C.ns.quota, add = list.reduce((a, x) => { const k = C.pods.filter(p => p.svc === x.si && p.dep === x.di).length
            return { cpu: a.cpu + k * (x.cpu - x.from.cpu), mem: a.mem + k * (x.mem - x.from.mem) } }, { cpu: 0, mem: 0 })
          const quota = q == null ? unk('quota not read') : !q ? pass('no quota') : q.cpu < add.cpu || q.mem < add.mem ? fail(`needs +${add.cpu}m · +${add.mem}Mi, quota has ${q.cpu}m · ${q.mem}Mi`) : pass(`+${add.cpu}m · +${add.mem}Mi of quota`)
          const tight = C2.workers.filter(w => w.cpu && w.cpu.req > w.cpu.alloc || w.mem && w.mem.req > w.mem.alloc).map(w => w.name)
          return [quota, tight.length ? fail(`rollout: ${tight.join(', ')} over its allocatable`) : pass('every pod still fits its worker')] },
        apply: C2 => { for (const x of list) { const d = C2.services[x.si].deploys[x.di]
          for (const p of C2.pods.filter(p => p.svc === x.si && p.dep === x.di)) { C2.workers[p.w].cpu.req += x.cpu - x.from.cpu; C2.workers[p.w].mem.req += x.mem - x.from.mem }
          d.cpu = x.cpu; d.mem = x.mem } } }] },
    patch: (C, c) => c.g.list.map(x => { const d = C.services[x.si].deploys[x.di]
      return [`<span class="c"># ${esc(d.name)}: requests ${x.from.cpu}m · ${x.from.mem}Mi → measured use ${d.use.cpu}m · ${d.use.mem}Mi</span>`, ...yamlHead(C, 'Deployment', d.name), 'spec:',
        y(2, 'template:'), y(4, 'spec:'), y(6, 'containers:'), y(6, `- name: ${esc(d.label)}`) + ' <span class="c"># check the container name</span>', y(8, 'resources:'), y(10, 'requests:'),
        y(12, `cpu: ${x.cpu}m`, 'add'), y(12, `memory: ${x.mem}Mi`, 'add')].join('\n') }) },
  { id: 'FIX_NODE', name: 'Fix a node condition', note: 'a worker refuses new pods',
    gen: C => C.workers.map((wk, w) => wk.pressure?.length ? { why: `${wk.name} has ${wk.pressure.join(', ')}: the scheduler places nothing there`, label: () => `Fix ${wk.pressure[0]} · ${wk.name}`, w,
      checks: () => [pass('node maintenance · no workload change')], apply: C2 => { C2.workers[w].pressure = []; C2.workers[w].changed = `${wk.pressure[0]} fixed` } } : null).filter(Boolean),
    patch: (C, c) => { const wk = C.workers[c.g.w], disk = wk.pressure.includes('DiskPressure')
      return [`<span class="c"># ${esc(wk.name)}: ${esc(wk.pressure.join(', '))} · no new pods are scheduled there</span>`, `kubectl describe node ${esc(wk.name)}   <span class="c"># Conditions</span>`,
        ...(disk ? ['<span class="c"># free disk on the node: remove unused images, old logs, emptyDir data</span>', 'crictl rmi --prune'] : ['<span class="c"># find what uses the memory or process IDs on the node</span>'])] } },
  { id: 'LIFT_TAINT', name: 'Remove a taint', note: 'a worker refuses this app',
    gen: C => C.workers.map((wk, w) => wk.taints?.length && blocking(C, wk) ? { why: `${wk.taints[0]} keeps this app off ${wk.name}`, label: () => `Untaint ${wk.name}`, w,
      checks: () => [unk(`is ${wk.name} reserved (GPU, licences)? not known`)], apply: C2 => { C2.workers[w].taints = []; C2.workers[w].changed = 'Taint removed' } } : null).filter(Boolean),
    patch: (C, c) => { const wk = C.workers[c.g.w]
      return [`<span class="c"># Only if ${esc(wk.name)} is not reserved for other work</span>`, ...wk.taints.map(t => `kubectl taint nodes ${esc(wk.name)} ${esc(t)}-`)] } },
  { id: 'PRIORITY_CLASS', name: 'Priority for critical services', note: 'critical pods evicted like any other',
    gen: C => { const top = Math.max(0, ...C.workflows.filter(w => w.crit).map(w => w.weight)); if (!top || !known(C)) return []
      const svcs = [...new Set(C.workflows.filter(w => w.weight === top).flatMap(w => w.req))]
      const crit = C.workflows.find(w => w.weight === top).crit
      return [{ why: `${svcs.map(s => C.services[s].name).join(', ')} serve ${crit} workflows: today the kubelet may evict them before other workloads, and nothing preempts for them`,
        label: () => `Priority · ${crit} services`, svcs, touch: svcs, checks: () => [pass('cluster-scoped PriorityClass · needs cluster admin')], apply: C2 => { C2.priority = svcs } }] },
    patch: (C, c) => [...yamlHead(C, 'PriorityClass', `${C.app}-critical`, 'scheduling.k8s.io/v1'), y(0, 'value: 100000', 'add'), 'globalDefault: false', 'preemptionPolicy: PreemptLowerPriority',
      ...c.g.svcs.map(s => { const d = C.services[s].deploys[0]; return ['<span class="c">---</span>', ...yamlHead(C, 'Deployment', d.name), 'spec:', y(2, 'template:'), y(4, 'spec:'), y(6, `priorityClassName: ${esc(C.app)}-critical`, 'add')].join('\n') })] },
]
const KIND = Object.fromEntries([['BASELINE', 'No change (baseline)'], ['COMBINATION', 'Combination'], ...STRATEGIES.map(s => [s.id, s.name]), ...CLUSTER.map(s => [s.id, s.name])])

// Requests as the scheduler sees them: a number, 'unset' (LimitRange default, else 0 = BestEffort), or null (not read).
function reqOf(C, d) {
  const lr = C.ns.limitRange
  const one = (v, k) => typeof v === 'number' ? v : v === 'unset' ? (lr ? lr[k] : lr === false ? 0 : null) : null
  return { cpu: one(d.cpu, 'cpu'), mem: one(d.mem, 'mem') }
}
function qosOf(C, d) {
  const r = reqOf(C, d)
  if (r.cpu == null || r.mem == null) return null
  if (d.guaranteed) return 'Guaranteed'
  return r.cpu === 0 && r.mem === 0 ? 'BestEffort' : 'Burstable'
}

// ---------- plug-in 2: feasibility checks ----------
const pass = note => ({ s: 'pass', note }), fail = note => ({ s: 'fail', note }), unk = note => ({ s: 'unk', note })
const adds = ch => ch.kind !== 'ZONE_SPREAD'
function perWorker(x, test, label) {
  const out = [], unknown = []
  x.targets = x.targets.filter(w => { const r = test(w); if (r === null) { unknown.push(w); return true } if (!r) out.push(w); return r })
  const name = w => x.C.workers[w].name
  if (!x.targets.length) return fail(`no worker left · ${label}`)
  if (unknown.length === x.targets.length) return unk('not read')
  const msg = out.length ? `${out.map(name).join(', ')} excluded` : `${plural(x.targets.length, 'worker')} fit`
  return unknown.length ? unk(`${msg} · ${unknown.map(name).join(', ')} not read`) : pass(msg)
}
const CHECKS = [
  { id: 'kind', name: 'Workload kind', group: 'Workload', when: adds,
    run: x => x.d.kind === 'Deployment' ? pass('Deployment') : x.d.kind == null ? unk('not read') : fail(`${x.d.kind}: needs its own volume and identity per replica`) },
  { id: 'storage', name: 'Volumes', group: 'Workload', when: adds,
    run: x => x.d.volume == null ? unk('not read') : x.d.volume === 'none' ? pass('no volume') : fail(x.d.volume === 'local-path' ? 'local-path volume pins the pod to its node' : 'ReadWriteOnce volume attaches to one node') },
  { id: 'hpa', name: 'Autoscaler', group: 'Workload', when: adds,
    run: x => { const h = x.d.hpa
      if (h == null) return unk('HPA not read · needs read permission')
      if (!h) return pass('none')
      if (x.ch.kind === 'HPA_MIN_REPLICAS') return h.min + 1 <= h.max ? pass(`min ${h.min} → ${h.min + 1} of max ${h.max}`) : fail(`max ${h.max} reached`)
      if (x.ch.kind === 'REPLICA_INCREASE') return fail('HPA owns replicas')
      return pass(`HPA ${h.min}–${h.max} keeps the spread rule`) } },
  { id: 'limits', name: 'Requests / LimitRange', group: 'Resources', when: adds,
    run: x => { const d = x.d
      if (d.cpu == null || d.mem == null) return unk('requests not read')
      if (typeof d.cpu === 'number' && typeof d.mem === 'number') return pass(`${d.cpu}m · ${d.mem}Mi requested`)
      if (x.req.cpu == null) return unk('requests not set · LimitRange not read')
      return x.req.cpu === 0 && x.req.mem === 0 ? pass('none set · BestEffort, evicted first') : pass(`LimitRange default ${x.req.cpu}m · ${x.req.mem}Mi`) } },
  { id: 'ready', name: 'Ready workers', group: 'Placement', when: adds, run: x => perWorker(x, w => x.C.workers[w].ready, 'none ready') },
  { id: 'pressure', name: 'Node pressure', group: 'Placement', when: adds,
    run: x => perWorker(x, w => { const p = x.C.workers[w].pressure; return p == null ? null : !p.length }, 'every worker under pressure') },
  { id: 'taints', name: 'Taints', group: 'Placement', when: adds,
    run: x => perWorker(x, w => tolerated(x.C.workers[w], x.d), 'every worker tainted') },
  { id: 'selector', name: 'Node selector / affinity', group: 'Placement', when: adds,
    run: x => { const sel = x.d.selector
      if (sel == null) return unk('not read')
      if (!Object.keys(sel).length) return pass('none')
      return perWorker(x, w => selects(x.C.workers[w], x.d), `no worker has ${Object.entries(sel).map(([k, v]) => `${k}=${v}`).join(', ')}`) } },
  { id: 'cpu', name: 'CPU', group: 'Resources', when: adds,
    run: x => perWorker(x, w => x.req.cpu == null || x.st.cpu[w] == null ? null : x.st.cpu[w] >= x.req.cpu, `${x.req.cpu}m does not fit`) },
  { id: 'mem', name: 'Memory', group: 'Resources', when: adds,
    run: x => perWorker(x, w => x.req.mem == null || x.st.mem[w] == null ? null : x.st.mem[w] >= x.req.mem, `${x.req.mem}Mi does not fit`) },
  { id: 'maxpods', name: 'Pod slots', group: 'Resources', when: adds,
    run: x => perWorker(x, w => x.st.slots[w] == null ? null : x.st.slots[w] >= 1, 'max pods reached') },
  { id: 'quota', name: 'Namespace quota', group: 'Resources', when: adds,
    run: x => { const q = x.st.quota
      if (q == null) return unk('not read')
      if (!q) return pass('none')
      if (q.pods < 1) return fail('pod quota used up')
      if (x.req.cpu != null && q.cpu < x.req.cpu) return fail(`${q.cpu}m CPU quota left`)
      if (x.req.mem != null && q.mem < x.req.mem) return fail(`${q.mem}Mi memory quota left`)
      return pass(`${plural(q.pods, 'pod')} · ${q.cpu}m left`) } },
  { id: 'pdb', name: 'Disruption budget', group: 'Workload', when: ch => ch.kind === 'TOPOLOGY_SPREAD',
    run: x => { const b = x.d.pdb, n = x.st.pods.filter(p => p.svc === x.ch.svc && !p.moved).length
      if (b == null) return unk('PDB not read')
      if (!b) return pass('none · moving one pod is allowed')
      return n - b.minAvailable >= 1 ? pass(`${n - b.minAvailable} disruption allowed`) : fail(`minAvailable ${b.minAvailable} of ${n}: no pod may move`) } },
  { id: 'zones', name: 'Zone labels', group: 'Placement', when: ch => ch.kind === 'ZONE_SPREAD',
    run: x => { const z = new Set(x.C.workers.map(w => w.zone).filter(Boolean)); return z.size >= 2 ? pass(`${z.size} zones`) : fail(z.size ? '1 zone' : 'none on any node') } },
]
const off = new Set()
function tolerated(wk, d) {
  if (wk.taints == null || d.tolerations == null) return null
  return wk.taints.every(t => !/NoSchedule|NoExecute/.test(t) || d.tolerations.includes(t.split(':')[0]))
}
function selects(wk, d) {
  if (d.selector == null) return null
  if (!Object.keys(d.selector).length) return true
  return wk.labels == null ? null : Object.entries(d.selector).every(([k, v]) => wk.labels[k] === v)
}

// ---------- inputs: live topology or an example cluster ----------
function build(app, workers, svcDefs, wfDefs, ns, extra = {}) {
  const services = svcDefs.map(s => ({ name: s.name, deploys: s.deploys.map(d => ({ label: s.name, ...d, pods: undefined })) }))
  const pods = []
  svcDefs.forEach((s, si) => s.deploys.forEach((d, di) => d.pods.forEach(p => pods.push({ name: p.name, svc: si, dep: di, w: p.w }))))
  const ix = Object.fromEntries(services.map((s, i) => [s.name, i]))
  const workflows = wfDefs.filter(w => w.req.every(n => n in ix)).map(w => ({ name: w.name, source: w.source, crit: w.crit ?? null, weight: WEIGHT[w.crit] ?? 1,
    req: w.req.map(n => ix[n]), opt: (w.opt || []).filter(n => n in ix).map(n => ix[n]) }))
  // What other workloads on each worker request and use: they need a new home too when the worker fails.
  workers.forEach((w, i) => {
    if (!w.cpu || !w.mem || !w.use) { w.other = null; return }
    const mine = pods.filter(p => p.w === i).map(p => services[p.svc].deploys[p.dep])
    const sum = f => mine.reduce((a, d) => a + (f(d) ?? 0), 0)
    w.other = { cpu: Math.max(0, w.cpu.req - sum(d => reqOf({ ns }, d).cpu)), mem: Math.max(0, w.mem.req - sum(d => reqOf({ ns }, d).mem)),
      useCpu: Math.max(0, w.use.cpu - sum(d => d.use?.cpu)), useMem: Math.max(0, w.use.mem - sum(d => d.use?.mem)) }
  })
  return { app, workers, services, pods, workflows, ns, ...extra }
}
const W = (name, cpu, mem, pods, use, o = {}) => ({ name, ready: true, zone: null, taints: [], pressure: [], labels: {},
  cpu: { alloc: 4000, req: cpu }, mem: { alloc: 8192, cap: 8704, req: mem }, pods: { max: 110, used: pods }, use, ...o })
const D = (name, cpu, mem, use, pods, o = {}) => ({ name, kind: 'Deployment', cpu, mem, use, volume: 'none', hpa: false, pdb: false, selector: {}, tolerations: [], pods, ...o })
const EX_WF = [{ name: 'View product', req: ['productpage', 'details', 'reviews'], opt: ['ratings'], crit: 'High', source: 'example' }, { name: 'Read reviews', req: ['productpage', 'reviews', 'ratings'], crit: 'Medium', source: 'example' }]
const SOURCES = {
  bookinfo: async () => build('bookinfo',
    [W('desktop-worker', 1800, 3000, 14, { cpu: 900, mem: 3600 }), W('desktop-worker2', 2600, 4200, 21, { cpu: 1500, mem: 5200 }), W('desktop-worker3', 2400, 3900, 19, { cpu: 1200, mem: 4300 })],
    [{ name: 'details', deploys: [D('details-v1', 100, 64, { cpu: 5, mem: 40 }, [{ w: 2, name: 'details-v1-9d46f' }])] },
     { name: 'productpage', deploys: [D('productpage-v1', 200, 128, { cpu: 20, mem: 120 }, [{ w: 1, name: 'productpage-v1-6d49f' }], { hpa: { min: 1, max: 3 } })] },
     { name: 'ratings', deploys: [D('ratings-v1', 100, 64, { cpu: 5, mem: 40 }, [{ w: 1, name: 'ratings-v1-d998c' }])] },
     { name: 'reviews', deploys: [D('reviews-v2', 100, 128, { cpu: 30, mem: 300 }, [{ w: 2, name: 'reviews-v2-jz8m6' }, { w: 0, name: 'reviews-v2-qxl5j' }, { w: 1, name: 'reviews-v2-z6q7k' }])] }],
    EX_WF, { quota: false, limitRange: false }, { example: true }),
  shop: async () => build('shop',
    [W('worker-a', 1600, 3000, 30, { cpu: 1100, mem: 3900 }, { labels: { disk: 'ssd' } }), W('worker-b', 2000, 3600, 26, { cpu: 1500, mem: 4600 }),
     W('worker-c', 1000, 2400, 18, { cpu: 600, mem: 2800 }, { pressure: ['DiskPressure'] }),
     W('worker-gpu', 400, 1000, 4, { cpu: 200, mem: 1500 }, { taints: ['gpu=true:NoSchedule'], cpu: { alloc: 16000, req: 400 } })],
    [{ name: 'frontend', deploys: [D('frontend', 150, 128, { cpu: 50, mem: 200 }, [{ w: 0, name: 'frontend-a481' }, { w: 0, name: 'frontend-b207' }])] },
     { name: 'cart', deploys: [D('cart-redis', 100, 256, { cpu: 20, mem: 300 }, [{ w: 1, name: 'cart-redis-0' }], { kind: 'StatefulSet', volume: 'pvc-rwo' })] },
     { name: 'catalog', deploys: [D('catalog', 100, 128, { cpu: 30, mem: 150 }, [{ w: 0, name: 'catalog-a733' }, { w: 1, name: 'catalog-b190' }])] },
     { name: 'checkout', deploys: [D('checkout', 200, 256, { cpu: 40, mem: 250 }, [{ w: 1, name: 'checkout-a512' }, { w: 1, name: 'checkout-b884' }], { pdb: { minAvailable: 2 } })] },
     { name: 'payment', deploys: [D('payment', 'unset', 'unset', { cpu: 20, mem: 100 }, [{ w: 1, name: 'payment-a265' }])] },
     { name: 'shipping', deploys: [D('shipping', 100, 128, { cpu: 10, mem: 80 }, [{ w: 0, name: 'shipping-a649' }], { hpa: null })] },
     { name: 'email', deploys: [D('email', 100, 64, { cpu: 5, mem: 60 }, [{ w: 1, name: 'email-a318' }], { selector: { disk: 'ssd' } })] },
     { name: 'currency', deploys: [D('currency', 100, 64, { cpu: 10, mem: 90 }, [{ w: 0, name: 'currency-a904' }, { w: 1, name: 'currency-b377' }])] }],
    [{ name: 'Checkout', req: ['frontend', 'cart', 'checkout', 'payment', 'shipping'], opt: ['email'], crit: 'High', source: 'example' },
     { name: 'Add to cart', req: ['frontend', 'cart', 'catalog'], crit: 'Medium', source: 'example' },
     { name: 'Browse', req: ['frontend', 'catalog', 'currency'], crit: 'Low', source: 'example' }],
    { quota: { pods: 3, cpu: 400, mem: 1024 }, limitRange: { cpu: 100, mem: 128 } }, { example: true }),
  live: async () => {
    const ns = 'bookinfo'
    const [t, w] = await Promise.all([fetch(`/api/topology?namespace=${ns}`).then(r => r.json()), fetch('/api/workflows').then(r => r.json())])
    if (!t.ok) throw new Error(t.error?.message || 'Topology unavailable')
    // The topology reads nodes, pods and owners only: every other field stays null (not read).
    const workers = t.nodes.filter(n => !n.controlPlane).map(n => ({ name: n.name, ready: n.ready, zone: n.zone, taints: null, pressure: null, labels: null, cpu: null, mem: null, pods: null, use: null }))
    const wi = Object.fromEntries(workers.map((x, i) => [x.name, i]))
    const svcs = t.services.map(s => {
      const by = {}
      for (const p of s.pods) if (p.ready && p.node in wi) (by[p.workload] ||= []).push({ w: wi[p.node], name: p.name })
      return { name: s.service, deploys: Object.entries(by).map(([wl, pods]) => { const [kind, name] = wl.split('/')
        return { name, kind, cpu: null, mem: null, use: null, volume: null, hpa: null, pdb: null, selector: null, tolerations: null, pods } }) }
    }).filter(s => s.deploys.length)
    const saved = (w.workflows || []).filter(x => x.namespace === ns).map(x => ({ name: x.name, source: x.source || 'declared', crit: x.criticality,
      req: x.services.filter(s => s.role === 'required').map(s => s.service), opt: x.services.filter(s => s.role !== 'required').map(s => s.service) }))
    return build(ns, workers, svcs, saved.length ? saved : EX_WF, { quota: null, limitRange: null }, { live: true, exampleWf: !saved.length })
  }
}

// ---------- the algorithms (run once; the view replays them) ----------
// Every set of 1 to N workers, smallest first: no budget.
function failureSets(N) {
  const out = [], rec = (start, pick) => { if (pick.length) out.push(pick); for (let i = start; i < N; i++) rec(i + 1, [...pick, i]) }
  rec(0, [])
  return out.sort((a, b) => a.length - b.length || a.join().localeCompare(b.join()))
}
const readyBy = (C, running) => { const n = C.services.map(() => 0); for (const p of running) n[p.svc]++; return n }
const evictRank = q => q === 'BestEffort' ? 0 : q === 'Guaranteed' ? 2 : 1

// One failure set, followed through what Kubernetes does next:
// 1. the pods on the failed workers are lost (stage 4's rule decides survival at this moment);
// 2. after EVICT_AFTER_S the controllers create replacements and the scheduler places them where requests,
//    taints, node selector and pod slots allow. Other workloads from the failed workers compete for the same
//    room and are placed first (worst case for this application). StatefulSet and node-bound volumes wait;
// 3. a worker whose memory use passes allocatable gets MemoryPressure: no new pods, and the kubelet evicts
//    (BestEffort first, then Burstable using most above its request). Still above capacity after that, it is
//    treated as NotReady (worst case) and its pods move as well. Repeat until nothing moves.
function simulate(C, r, fail) {
  const N = C.workers.length, down = new Set(fail)
  const free = { cpu: [...r.st.cpu], mem: [...r.st.mem], slots: [...r.st.slots] }
  const use = r.st.use.map(u => u && { ...u })
  const pressure = new Set(C.workers.map((w, i) => w.pressure?.length ? i : -1).filter(i => i >= 0)), overloaded = new Set()
  const info = p => { const d = C.services[p.svc].deploys[p.dep]; return { d, req: reqOf(C, d), qos: qosOf(C, d) } }
  let running = r.pods.filter(p => !p.moved).map((p, i) => ({ ...p, id: i }))
  const gone = running.filter(p => down.has(p.w)).map(p => ({ ...p, why: 'Lost' }))
  running = running.filter(p => !down.has(p.w))
  const nowReady = readyBy(C, running)
  const worstCase = $('rc-mode').value === 'worst'
  const othersOn = C.workers.map((w, i) => down.has(i) || !w.other ? null : { ...w.other })
  let queue = gone.map(p => ({ ...p })), othersQ = fail.map(w => C.workers[w].other)
  let pending = [], stuck = [], unknown = [], othersPending = { cpu: 0, mem: 0 }, othersUnknown = false, othersEvicted = 0
  const snaps = []
  const alive = w => !down.has(w) && C.workers[w].ready
  const snap = (kind, extra) => ({ kind, running: running.map(p => ({ ...p })), gone: gone.slice(), pending: pending.slice(), stuck: stuck.slice(), unknown: unknown.slice(),
    mem: C.workers.map((w, i) => use[i] && w.mem ? use[i].mem / w.mem.alloc : null), cpu: C.workers.map((w, i) => use[i] && w.cpu ? use[i].cpu / w.cpu.alloc : null),
    pressure: new Set(pressure), overloaded: new Set(overloaded), down: new Set(down), others: { ...othersPending }, othersUnknown, othersEvicted, ...extra })

  // The scheduler's default score (LeastAllocated): the share of CPU and memory still free.
  const roomy = w => { const wk = C.workers[w]; return (free.cpu[w] ?? 0) / (wk.cpu?.alloc || 1) + (free.mem[w] ?? 0) / (wk.mem?.alloc || 1) }
  const pri = new Set(C.priority || [])
  // Other workloads move as 20 equal parts, each to the roomiest worker it fits on, as pods spread one by one.
  const PARTS = 20
  const moveOthers = o => {
    if (o == null) { othersUnknown = true; return }
    if (!o.cpu && !o.mem) return
    const part = { cpu: o.cpu / PARTS, mem: o.mem / PARTS, useCpu: o.useCpu / PARTS, useMem: o.useMem / PARTS }
    const cand = C.workers.map((_, i) => i).filter(i => alive(i) && !pressure.has(i) && C.workers[i].taints?.length === 0)
    if (cand.some(w => free.cpu[w] == null || free.mem[w] == null)) othersUnknown = true
    for (let k = 0; k < PARTS; k++) {
      const w = cand.filter(w => free.cpu[w] != null && free.mem[w] != null && free.cpu[w] >= part.cpu - 1e-9 && free.mem[w] >= part.mem - 1e-9).sort((a, b) => roomy(b) - roomy(a))[0]
      if (w == null) { othersPending.cpu += part.cpu; othersPending.mem += part.mem; continue }
      free.cpu[w] -= part.cpu; free.mem[w] -= part.mem
      if (use[w]) { use[w].cpu += part.useCpu; use[w].mem += part.useMem }
      const t = othersOn[w] ||= { cpu: 0, mem: 0, useCpu: 0, useMem: 0 }
      t.cpu += part.cpu; t.mem += part.mem; t.useCpu += part.useCpu; t.useMem += part.useMem
    }
  }
  // A pod with a higher priority that fits nowhere preempts lower-priority pods (here: other workloads) on a worker
  // that passes every other filter. Returns the worker, or null.
  const preempt = (d, req) => {
    for (let w = 0; w < N; w++) {
      const o = othersOn[w]
      if (!alive(w) || !o || !o.cpu || pressure.has(w) || tolerated(C.workers[w], d) === false || selects(C.workers[w], d) === false || (free.slots[w] ?? 1) < 1) continue
      if (req.cpu == null || req.mem == null || free.cpu[w] == null || free.mem[w] == null) continue
      const f = Math.max(0, (req.cpu - free.cpu[w]) / o.cpu, o.mem ? (req.mem - free.mem[w]) / o.mem : 0)
      if (f > 1) continue
      const p = { cpu: f * o.cpu, mem: f * o.mem, useCpu: f * o.useCpu, useMem: f * o.useMem }
      o.cpu -= p.cpu; o.mem -= p.mem; o.useCpu -= p.useCpu; o.useMem -= p.useMem
      free.cpu[w] += p.cpu; free.mem[w] += p.mem
      if (use[w]) { use[w].cpu -= p.useCpu; use[w].mem -= p.useMem }
      othersEvicted += p.mem; othersQ.push(p)
      return w
    }
    return null
  }
  const fits = (w, d, req) => {
    const wk = C.workers[w], name = wk.name
    if (pressure.has(w)) return [false, `${name}: memory pressure`]
    const t = tolerated(wk, d); if (t === false) return [false, `${name}: tainted`]
    const s = selects(wk, d); if (s === false) return [false, `${name}: selector`]
    if (free.slots[w] != null && free.slots[w] < 1) return [false, `${name}: max pods`]
    if (req.cpu != null && free.cpu[w] != null && free.cpu[w] < req.cpu) return [false, `${name}: ${Math.max(0, Math.round(free.cpu[w]))}m CPU free`]
    if (req.mem != null && free.mem[w] != null && free.mem[w] < req.mem) return [false, `${name}: ${Math.max(0, Math.round(free.mem[w]))}Mi free`]
    if (t == null || s == null || free.slots[w] == null || req.cpu == null || free.cpu[w] == null || req.mem == null || free.mem[w] == null) return [null, `${name}: not read`]
    return [true, '']
  }

  for (let round = 0; round < 50 && (queue.length || othersQ.length); round++) {
    const retry = othersPending; othersPending = { cpu: 0, mem: 0 }
    if (retry.cpu || retry.mem) othersQ.push({ cpu: retry.cpu, mem: retry.mem, useCpu: 0, useMem: 0 })
    for (const o of othersQ) moveOthers(o)
    othersQ = []
    pending = []
    const placed = []
    queue.sort((a, b) => (info(b).req.cpu ?? 0) - (info(a).req.cpu ?? 0) || a.name.localeCompare(b.name))
    for (const p of queue) {
      const { d, req } = info(p)
      if (d.kind === 'StatefulSet') { stuck.push({ ...p, why: 'StatefulSet waits until the node is removed' }); continue }
      if (d.volume === 'pvc-rwo' || d.volume === 'local-path') { stuck.push({ ...p, why: 'volume still bound to the failed node' }); continue }
      if (d.kind == null || d.volume == null) { unknown.push({ ...p, why: 'kind or volumes not read' }); continue }
      const sure = [], why = []
      let maybe = false
      for (let w = 0; w < N; w++) {
        if (!alive(w)) continue
        const [ok, reason] = fits(w, d, req)
        if (ok) sure.push(w); else { if (ok === null) maybe = true; why.push(reason) }
      }
      if (!sure.length && !maybe && pri.has(p.svc)) { const w = preempt(d, req); if (w != null) sure.push(w) }
      if (!sure.length) { (maybe ? unknown : pending).push({ ...p, why: why.join(' · ') || 'no worker left' }); continue }
      const same = w => running.filter(q => q.svc === p.svc && q.w === w).length
      const to = sure.sort((a, b) => same(a) - same(b) || roomy(b) - roomy(a))[0]
      const q = { ...p, w: to, resched: true, sim: p.sim }
      running.push(q); placed.push(q)
      free.cpu[to] -= req.cpu; free.mem[to] -= req.mem; free.slots[to] -= 1
      if (use[to]) { if (d.use) { use[to].cpu += d.use.cpu; use[to].mem += d.use.mem } else use[to] = null }
    }
    snaps.push(snap('place', { placed, round }))

    const next = [], evicted = []
    for (let w = 0; w < N; w++) {
      const wk = C.workers[w]
      if (!alive(w) || !use[w] || !wk.mem) continue
      if (use[w].mem <= wk.mem.alloc) continue
      pressure.add(w)
      // Kubelet order: BestEffort, then Burstable using most above its request, Guaranteed last. Other
      // workloads are one Burstable group evicted after this application's pods that use more than they request
      // (worst case for this application); in the worst-case model they are not evicted at all.
      const over = p => { const { d, req } = info(p); return (d.use?.mem ?? 0) - (req.mem ?? 0) }
      const mine = running.filter(p => p.w === w).map(p => ({ p, r: evictRank(info(p).qos), o: over(p) }))
      // A priority class puts this application's critical pods after the other workloads.
      const lo = mine.filter(x => !pri.has(x.p.svc)), hi = mine.filter(x => pri.has(x.p.svc))
      const tier = l => [...l.filter(x => x.r === 0), ...l.filter(x => x.r === 1 && x.o > 0).sort((a, b) => b.o - a.o)]
      const order = [...tier(lo), ...(worstCase ? [] : [{ others: true }]), ...tier(hi), ...mine.filter(x => x.r === 1 && x.o <= 0), ...mine.filter(x => x.r === 2)]
      for (const x of order) {
        if (use[w].mem <= wk.mem.alloc) break
        if (x.others) {
          const o = othersOn[w]; if (!o || !o.useMem) continue
          const f = Math.min(1, (use[w].mem - wk.mem.alloc) / o.useMem)
          const part = { cpu: f * o.cpu, mem: f * o.mem, useCpu: f * o.useCpu, useMem: f * o.useMem }
          use[w].cpu -= part.useCpu; use[w].mem -= part.useMem; free.cpu[w] += part.cpu; free.mem[w] += part.mem
          o.cpu -= part.cpu; o.mem -= part.mem; o.useCpu -= part.useCpu; o.useMem -= part.useMem
          othersEvicted += part.mem; othersQ.push(part); continue
        }
        const p = x.p, { d, req } = info(p)
        running = running.filter(q => q !== p)
        if (d.use) { use[w].cpu -= d.use.cpu; use[w].mem -= d.use.mem }
        free.cpu[w] += req.cpu ?? 0; free.mem[w] += req.mem ?? 0; free.slots[w] += 1
        gone.push({ ...p, why: 'Evicted' }); evicted.push(p); next.push({ ...p, resched: false })
      }
      if (use[w].mem > (wk.mem.cap ?? wk.mem.alloc)) {
        down.add(w); overloaded.add(w)
        for (const p of running.filter(q => q.w === w)) { gone.push({ ...p, why: 'Lost' }); next.push({ ...p, resched: false }) }
        running = running.filter(q => q.w !== w)
        othersQ.push(othersOn[w]); othersOn[w] = null
      }
    }
    snaps.push(snap('press', { evicted, round }))
    if (!next.length && !othersQ.length) break
    queue = [...next, ...pending]
  }
  if (!snaps.length) { snaps.push(snap('place', { placed: [], round: 0 })); snaps.push(snap('press', { evicted: [], round: 0 })) }

  // Outcome: at once (stage 4's rule) and after rescheduling.
  const fin = snaps[snaps.length - 1], after = readyBy(C, fin.running), unk = new Set(fin.unknown.map(p => p.svc))
  const svc = C.services.map((_, s) => after[s] ? (nowReady[s] ? 'ok' : 'recovers') : unk.has(s) ? 'unknown' : 'lost')
  const svcDown = C.services.map((_, s) => s).filter(s => !nowReady[s])
  const degraded = C.services.map((_, s) => s).filter(s => nowReady[s] && gone.some(p => p.svc === s && fail.includes(p.w)))
  const ds = new Set(svcDown)
  const failed = C.workflows.map((w, i) => w.req.some(s => ds.has(s)) ? i : -1).filter(i => i >= 0)
  const missing = new Map(failed.map(i => [i, C.workflows[i].req.filter(s => ds.has(s))]))
  const wfAfter = C.workflows.map(w => { const st = w.req.map(s => svc[s]); return st.includes('lost') ? 'fails' : st.includes('unknown') ? 'unknown' : st.includes('recovers') ? 'recovers' : 'ok' })
  const wt = C.workflows.length ? C.workflows.map(w => w.weight) : C.services.map(() => 1)
  const units = wt.reduce((a, b) => a + b, 0)
  const okNow = C.workflows.length ? units - failed.reduce((a, i) => a + wt[i], 0) : units - svcDown.length
  const afterStates = C.workflows.length ? wfAfter : svc.map(s => s === 'lost' ? 'fails' : s)
  const okAfter = afterStates.reduce((a, s, i) => a + (s === 'ok' || s === 'recovers' ? wt[i] : 0), 0)
  const unkAfter = afterStates.reduce((a, s, i) => a + (s === 'unknown' ? wt[i] : 0), 0)
  const shortReq = [...fin.pending].map(p => info(p).req)
  const short = { cpu: shortReq.reduce((a, q) => a + (q.cpu ?? 0), 0) + fin.others.cpu, mem: shortReq.reduce((a, q) => a + (q.mem ?? 0), 0) + fin.others.mem }
  const lostIds = new Set(gone.filter(p => fail.includes(p.w) && p.why === 'Lost').map(p => p.id))
  return { fail, lostIds, gone, snaps, svc, wfAfter, down: svcDown, degraded, failed, missing, okNow, okAfter, unkAfter, units, short, fin,
    peakMem: Math.max(0, ...snaps.flatMap(s => s.mem.filter((v, i) => v != null && !s.down.has(i)))) }
}
const required = C => C.workflows.length ? new Set(C.workflows.flatMap(w => w.req)) : new Set(C.services.map((_, i) => i))

function generate(C) {
  const req = required(C), out = []
  C.services.forEach((s, si) => {
    if (!req.has(si) || s.deploys.length !== 1) return
    const d = s.deploys[0], pods = C.pods.filter(p => p.svc === si), nodes = new Set(pods.map(p => p.w))
    const st = STRATEGIES.find(t => !off.has(t.id) && t.match(d, pods, nodes))
    if (st) out.push({ kind: st.id, svc: si, why: st.why(d, pods, nodes) })
  })
  return out
}
function copyState(C) {
  const q = C.ns.quota
  return { pods: C.pods.map(p => ({ ...p })), cpu: C.workers.map(w => w.cpu ? w.cpu.alloc - w.cpu.req : null), mem: C.workers.map(w => w.mem ? w.mem.alloc - w.mem.req : null),
    slots: C.workers.map(w => w.pods ? w.pods.max - w.pods.used : null), use: C.workers.map(w => w.use ? { ...w.use } : null), quota: q ? { ...q } : q }
}
function whatIf(C, changes) {
  const st = copyState(C), checks = [], steps = []
  for (const ch of changes) {
    const d = C.services[ch.svc].deploys[0], mine = st.pods.filter(p => p.svc === ch.svc && !p.moved), has = new Set(mine.map(p => p.w))
    const x = { C, ch, d, st, req: reqOf(C, d), targets: C.workers.map((_, i) => i).filter(i => !has.has(i)) }
    for (const k of CHECKS) {
      if (off.has(k.id) || !k.when(ch)) continue
      const r = k.run(x); checks.push({ ...r, id: k.id, name: k.name, svc: ch.svc })
      if (r.s === 'fail') return { ok: false, checks }
    }
    if (ch.kind === 'ZONE_SPREAD') { steps.push({ svc: ch.svc }); continue }
    const known = x.targets.every(w => st.cpu[w] != null)
    const load = w => st.pods.filter(p => p.w === w && !p.moved).length
    const to = [...x.targets].sort((a, b) => known ? st.cpu[b] - st.cpu[a] : load(a) - load(b))[0]
    const useAdd = (w, sign) => { if (st.use[w] && d.use) { st.use[w].cpu += sign * d.use.cpu; st.use[w].mem += sign * d.use.mem } }
    if (ch.kind === 'TOPOLOGY_SPREAD') {
      const crowded = mine.find((p, i) => mine.findIndex(q => q.w === p.w) !== i)
      crowded.moved = true; steps.push({ svc: ch.svc, from: crowded.w, to })
      if (st.cpu[crowded.w] != null && x.req.cpu != null) st.cpu[crowded.w] += x.req.cpu
      if (st.mem[crowded.w] != null && x.req.mem != null) st.mem[crowded.w] += x.req.mem
      if (st.slots[crowded.w] != null) st.slots[crowded.w] += 1
      useAdd(crowded.w, -1)
    } else steps.push({ svc: ch.svc, to })
    st.pods.push({ name: `${d.name}-new`, svc: ch.svc, dep: 0, w: to, sim: true })
    if (st.cpu[to] != null && x.req.cpu != null) st.cpu[to] -= x.req.cpu
    if (st.mem[to] != null && x.req.mem != null) st.mem[to] -= x.req.mem
    if (st.slots[to] != null) st.slots[to] -= 1
    useAdd(to, 1)
    if (st.quota && ch.kind !== 'TOPOLOGY_SPREAD') { st.quota.pods -= 1; st.quota.cpu -= x.req.cpu ?? 0; st.quota.mem -= x.req.mem ?? 0 }
  }
  return { ok: true, pods: st.pods, st, checks, steps }
}

function runAll(C) {
  const t0 = performance.now(), sets = failureSets(C.workers.length)
  const score = res => { const one = res.filter(r => r.fail.length === 1), sum = (rs, k) => rs.reduce((a, r) => a + r[k], 0)
    return { sNow: sum(one, 'okNow'), sAfter: sum(one, 'okAfter'), sOf: sum(one, 'units'), aNow: sum(res, 'okNow'), aAfter: sum(res, 'okAfter'), aOf: sum(res, 'units'), unk: sum(res, 'unkAfter') } }
  const full = c => c.score && c.score.aNow === c.score.aOf
  let sims = 0, pruned = 0
  const test = c => { if (c.r.ok) { c.res = sets.map(f => simulate(c.C || C, c.r, f)); sims += sets.length; c.score = score(c.res); c.pods = c.r.steps.filter(s => s.to != null && s.from == null).length; c.unknown = c.r.checks.filter(k => k.s === 'unk').length } return c }
  const cands = [test({ kind: 'BASELINE', changes: [], label: 'Now', r: { ok: true, pods: C.pods.map(p => ({ ...p })), st: copyState(C), checks: [], steps: [] } })]
  const gen = generate(C), byKey = new Map()
  for (const g of gen) { const c = test({ kind: g.kind, changes: [g], label: C.services[g.svc].name, why: g.why, r: whatIf(C, [g]) }); cands.push(c); byKey.set(String(g.svc), c) }
  const feasible = gen.filter(g => byKey.get(String(g.svc)).r.ok)
  // Every size of combination. Skipped only when the answer is already known: a smaller part survives every
  // failure set (a larger set can only rank lower) or could not be placed (a larger set needs at least that room).
  let layer = feasible.map(g => [g]), combos = 0
  for (let k = 2; k <= feasible.length; k++) {
    const next = []
    for (const set of layer) for (const g of feasible) {
      if (g.svc <= set[set.length - 1].svc) continue
      const s2 = [...set, g], parts = s2.map((_, i) => s2.filter((__, j) => j !== i).map(c => c.svc).join())
      if (parts.some(p => { const c = byKey.get(p); return !c || !c.r.ok || full(c) })) { pruned++; continue }
      const c = test({ kind: 'COMBINATION', changes: s2, label: s2.map(c => C.services[c.svc].name).join(' + '), r: whatIf(C, s2) })
      cands.push(c); byKey.set(s2.map(c => c.svc).join(), c); next.push(s2); combos++
    }
    layer = next
  }
  const base = cands[0].score
  const key = c => [c.score.sNow, c.score.sAfter, c.score.aNow, c.score.aAfter]
  const cmp = (a, b) => { const A = key(a), B = key(b); for (let i = 0; i < 4; i++) if (A[i] !== B[i]) return B[i] - A[i]; return 0 }
  const improves = c => c.r.ok && (c.score.aNow > base.aNow || c.score.aAfter > base.aAfter)
  // Same survival: the one that leaves survivors with the most memory headroom when one worker fails wins.
  const peak1 = c => Math.max(0, ...c.res.filter(r => r.fail.length === 1).map(r => r.peakMem))
  const hot = c => Math.round(100 * Math.max(peak1(c), HEADROOM)) // under the headroom line counts as equal
  const rank = list => list.filter(improves).sort((a, b) => cmp(a, b) || hot(a) - hot(b) || a.unknown - b.unknown || a.changes.length - b.changes.length || a.pods - b.pods)
  const ranked = rank(cands.filter(c => c.kind !== 'BASELINE'))
  ranked.forEach((c, i) => { c.rank = i + 1 })

  // Cluster changes: found from today's results, tested on a copy of the cluster against the same failure sets.
  // A size ladder is simulated in full. Sized for N+1: the smallest size with the best result when one worker
  // fails is kept; the larger sizes and what they add for bigger failures are shown, not chosen.
  // Among sizes with that result, the smallest that keeps HEADROOM wins; if none does, the roomiest.
  const one = c => [c.score.sNow, c.score.sAfter, peak1(c) <= HEADROOM ? 1 : -peak1(c)]
  const clusterGen = []
  for (const s of CLUSTER) if (!off.has(s.id)) for (const g of s.gen(C, cands[0])) clusterGen.push({ ...g, kind: s.id, strat: s })
  const tryCluster = (g, changes, label) => {
    let best = null
    const tried = (g.variants || [{ apply: g.apply }]).map(v => {
      const C2 = structuredClone(C); v.apply(C2)
      const r = whatIf(C2, changes), own = g.checks ? g.checks(C2).map((k, i) => ({ ...k, id: g.kind, name: i ? 'Fits after the change' : KIND[g.kind], svc: -1 })) : []
      const c = test({ kind: g.kind, group: 'cluster', g, v, C: C2, changes, touch: g.touch || [], why: g.why, label: label(g.label(v)),
        r: { ...r, ok: r.ok && !own.some(k => k.s === 'fail'), checks: [...own, ...r.checks] } })
      const A = c.r.ok && one(c), B = best && one(best), i = A && B ? A.findIndex((v, k) => v !== B[k]) : -1
      if (A && (!best || (i >= 0 && A[i] > B[i]))) best = c
      return c
    })
    const pick = best || tried[0]
    pick.tried = tried.length > 1 ? tried.map(c => `${c.v.size}: ${c.r.ok ? `1 down ${pct(c.score.sAfter, c.score.sOf)}, peak ${Math.round(100 * peak1(c))}%, all sets ${pct(c.score.aAfter, c.score.aOf)}` : '✗'}${c === pick ? ' ← kept' : ''}`).join(' · ') : ''
    return pick
  }
  const clusterCands = clusterGen.map(g => tryCluster(g, [], l => l))
  const lead = ranked[0]
  if (lead) clusterGen.forEach((g, i) => { if (clusterCands[i].r.ok) clusterCands.push(tryCluster(g, lead.changes, l => `${l} + ${lead.label}`)) })
  cands.push(...clusterCands)
  // Paired with the lead Deployment change, a cluster change must beat that change alone, or it adds nothing.
  const rankedCluster = rank(clusterCands.filter(c => !c.changes.length || cmp(c, lead) < 0))
  rankedCluster.forEach((c, i) => { c.rank = `K${i + 1}` })
  const guards = C.services.map((s, i) => required(C).has(i) && s.deploys.length === 1 && s.deploys[0].pdb === false && C.pods.filter(p => p.svc === i).length >= 2 ? i : -1).filter(i => i >= 0)
  // Single points no change here can fix: pods that wait for their node (StatefulSet, node-bound volume).
  const stuck = [...new Set(cands[0].res.filter(r => r.fail.length === 1).flatMap(r => r.fin.stuck.map(p => p.svc)))]
  return { sets, cands, gen, feasible, combos, pruned, sims, ranked, clusterGen, rankedCluster, guards, stuck, ms: performance.now() - t0 }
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
      c.res[k].snaps.forEach((sn, i) => P.push({ step: sn.kind === 'place' ? 5 : 6, c: ci, s: k, snap: i, what: sn.kind === 'place' ? 'resched' : 'press' }))
      P.push({ step: 7, c: ci, s: k, what: 'after' })
    })
    P.push({ step: 8, c: ci, what: 'score' })
  })
  P.push({ step: 9, c: R.ranked[0] ? R.cands.indexOf(R.ranked[0]) : 0, what: 'rank' })
  return P
}

// ---------- view ----------
// C is the cluster being drawn: today's (C0), or the copy a cluster change made.
let C, C0, R, P, at = -1, playing = false, raf, last = 0, pickedRow = null
// After the search: the compare view (chosen candidate against today, on one failure set).
let cmpSet = null, cmpStart = null
const comparing = () => R && at >= P.length - 1 && !playing
const bestIndex = () => { const b = R.ranked[0] && R.rankedCluster[0] && R.rankedCluster[0].score.sAfter > R.ranked[0].score.sAfter ? R.rankedCluster[0] : R.ranked[0] || R.rankedCluster[0]; return b ? R.cands.indexOf(b) : 0 }
const selIndex = () => pickedRow ?? bestIndex()
const scoreSeen = () => { const m = new Set(); for (let i = 0; i <= at && i < P.length; i++) if (P[i].what === 'score') m.add(P[i].c); return m }
const feasSeen = () => { const m = new Set(); for (let i = 0; i <= at && i < P.length; i++) if (P[i].what === 'feas') m.add(P[i].c); return m }
const nodeName = n => C.workers[n].name
const failName = f => f.map(n => `N${n + 1}`).join(' + ')
const svcNames = l => l.map(s => C.services[s].name).join(', ')
const ms = v => v < 1 ? v.toFixed(2) : v.toFixed(1)
const SET_PHASES = new Set(['fail', 'atfail', 'resched', 'press', 'after'])
const SLOW = { atfail: 1.5, after: 1.6, score: 1.5, feas: 1.5, apply: 1.5, resched: 1.4, press: 1.3, fail: 0.8 }

function frame(now) {
  const e = P[at], k = e ? SLOW[e.what] ?? 1 : 1
  if (now - last >= PHASE_MS * +$('fi-speed').value * k) { if (at + 1 < P.length) { at++; last = now; render() } else { playing = false; render() } }
  if (playing) raf = requestAnimationFrame(frame)
}
function play() { if (at >= P.length - 1) at = -1; playing = true; last = 0; raf = requestAnimationFrame(frame); render() }
function stop() { playing = false; cancelAnimationFrame(raf) }
function jump(i) { stop(); at = Math.max(0, Math.min(P.length - 1, i)); render() }

function render() {
  const started = at >= 0, e = P[Math.max(0, at)]
  const ci = started ? e.c : 0, cand = R.cands[ci], phase = started ? e.what : 'idle'
  C = cand.C || C0
  const res = SET_PHASES.has(phase) ? cand.res[e.s] : null
  const cmp = comparing()
  if (!cmp) { scene(cand, view(cand, e, phase, res), res, phase); rails(ci, started ? e : null) }
  $('rc-cmp').hidden = !cmp
  side(cand, ci, e, phase, res)
  findings()
  if (cmp) compareView()
  $('fi-time').max = Math.max(1, P.length - 1); $('fi-time').value = Math.max(0, at)
  $('fi-step').textContent = started ? STEPS[e.step] : 'Ready'
  $('fi-tick').textContent = `${Math.max(0, at + 1)} / ${P.length}`
  $('fi-play').textContent = playing ? 'Pause' : at >= P.length - 1 ? 'Run again' : started ? 'Resume' : 'Find changes'
}

// What each worker card shows at this step: pods with their state, memory in use, and a Pending card.
function view(cand, e, phase, res) {
  const N = C.workers.length, row = (p, mark, what, cls) => ({ name: p.name, svc: p.svc, mark, what, cls, wire: !/lost|moved|evicted/.test(cls) })
  const before = phase === 'feas' || phase === 'combine' || phase === 'cluster' || phase === 'gen' || phase === 'idle' || !cand.r.ok
  const base = before ? C.pods : cand.r.pods
  const memBase = before ? copyState(C).use : cand.r.st.use
  const V = { perW: C.workers.map(() => []), mem: C.workers.map((w, i) => memBase[i] && w.mem ? memBase[i].mem / w.mem.alloc : null),
    cpu: C.workers.map((w, i) => memBase[i] && w.cpu ? memBase[i].cpu / w.cpu.alloc : null), state: C.workers.map(() => ''), extra: null }
  if (!res || phase === 'fail' || phase === 'atfail') {
    const down = new Set(res ? res.fail : [])
    base.forEach(p => {
      const lost = down.has(p.w) && !p.moved
      V.perW[p.w].push(row(p, lost ? '×' : p.sim ? '+' : p.moved ? '→' : '✓', lost ? 'Lost' : p.sim ? 'Simulated' : p.moved ? 'Moved' : 'Ready',
        `${p.sim ? ' sim' : ''}${p.moved ? ' moved' : ''}${lost ? ' lost' : ''}${p.sim && phase === 'apply' && !reduce ? ' pop' : ''}`))
    })
    down.forEach(w => { V.state[w] = 'down' })
    return V
  }
  const sn = phase === 'after' ? res.snaps[res.snaps.length - 1] : res.snaps[e.snap]
  const shownGone = sn.gone
  for (const p of shownGone) V.perW[p.w].push(row(p, p.why === 'Evicted' ? '⇣' : '×', p.why, p.why === 'Evicted' ? ' evicted' : ' lost'))
  const fresh = new Set((sn.placed || []).map(p => p.id))
  for (const p of sn.running) V.perW[p.w].push(row(p, p.resched ? '↻' : p.sim ? '+' : '✓', p.resched ? 'Rescheduled' : p.sim ? 'Simulated' : 'Ready',
    `${p.resched ? ' resched' : ''}${p.sim ? ' sim' : ''}${p.resched && fresh.has(p.id) && !reduce ? ' pop' : ''}`))
  V.mem = sn.mem; V.cpu = sn.cpu
  for (let w = 0; w < N; w++) V.state[w] = sn.overloaded.has(w) ? 'over' : sn.down.has(w) ? 'down' : sn.pressure.has(w) ? 'press' : ''
  const rows = [...sn.pending.map(p => ({ name: p.name, svc: p.svc, mark: '…', what: p.why, cls: ' pend', wire: false })),
    ...sn.stuck.map(p => ({ name: p.name, svc: p.svc, mark: '⏸', what: p.why, cls: ' pend', wire: false })),
    ...sn.unknown.map(p => ({ name: p.name, svc: p.svc, mark: '?', what: p.why, cls: ' unkp', wire: false }))]
  if (sn.others.cpu > 1 || sn.others.mem > 1) rows.push({ name: 'other workloads', mark: '…', what: `${Math.round(sn.others.cpu)}m · ${Math.round(sn.others.mem)}Mi do not fit`, cls: ' pend', wire: false })
  if (rows.length) V.extra = { title: 'Pending · no worker fits', rows }
  return V
}

const HOST_TOP = 84 // worker card header plus the memory and CPU bars
const cardH = (c, n) => c === 0 ? 120 : c === 1 ? 96 : HOST_TOP + 30 * Math.max(1, n) + 6
function scene(cand, V, res, phase) {
  const sc = $('fi-scene'), B = sc.clientWidth
  if (!B) return
  const col2 = [...V.perW.map(l => cardH(2, l.length)), ...(V.extra ? [cardH(2, V.extra.rows.length) - 20] : [])]
  const counts = [C.workflows.length, C.services.length, C.workers.length]
  const hs = [Array.from({ length: counts[0] }, () => cardH(0)), Array.from({ length: counts[1] }, () => cardH(1)), col2]
  const need = Math.max(...hs.map(h => h.reduce((a, b) => a + b, 0) + 16 * (h.length + 1)), 600)
  sc.style.height = `${need}px`
  const pos = hs.map((h, c) => { const sum = h.reduce((a, b) => a + b, 0), gap = (need - sum) / (h.length + 1); let y = gap; return h.map(v => { const p = { x: COL[c].left * B, y, w: COL[c].width * B, h: v }; y += v + gap; return p }) })

  if (!$('fi-heads')._h) { $('fi-heads').innerHTML = HEAD.map(([t, m], c) => `<div class="head t${c}" style="left:${COL[c].left * 100}%;width:${COL[c].width * 100}%">${icon(c)}<b>${t}<span id="rc-h${c}"></span></b><small>${m}</small></div>`).join(''); $('fi-heads')._h = 1 }
  counts.forEach((n, c) => { $(`rc-h${c}`).textContent = n })
  if (!sc.querySelector('.fi-lane')) COL.forEach((col, c) => sc.insertAdjacentHTML('afterbegin', `<div class="fi-lane t${c}" style="left:${col.left * 100 - 0.6}%;width:${col.width * 100 + 1.2}%"></div>`))

  const at1 = phase === 'atfail', aft = phase === 'after', failSet = new Set(res ? res.fail : [])
  const downSet = new Set(at1 ? res.down : []), degSet = new Set(at1 ? res.degraded : []), failedSet = new Set(at1 ? res.failed : [])
  const changed = new Set([...cand.changes.map(ch => ch.svc), ...(cand.touch || [])])
  const genFocus = phase === 'gen' || phase === 'combine' ? new Set((phase === 'gen' ? R.gen : R.feasible).map(g => g.svc)) : new Set()
  const feasFocus = phase === 'feas' || phase === 'apply' ? changed : new Set()
  const SVC = { ok: ['ok', 'Available'], recovers: ['warn', `Down ≥${EVICT_AFTER_S / 60} min, then back`], lost: ['bad', 'Stays down'], unknown: ['warn', 'Not known'] }
  const WF = { ok: ['ok', '✓ Survives'], recovers: ['warn', `↻ Down ≥${EVICT_AFTER_S / 60} min, then back`], fails: ['bad', '× Stays down'], unknown: ['warn', '? Not known'] }

  let html = ''
  C.workflows.forEach((w, i) => {
    const p = pos[0][i]
    let tone = '', foot = `${plural(w.req.length, 'required service')} · ${w.crit ? `${w.crit} ×${w.weight}` : 'weight 1 (not set)'}`
    if (at1) { if (failedSet.has(i)) { tone = 'bad'; foot = `× Fails at once · missing ${svcNames(res.missing.get(i))}` } else { tone = 'ok'; foot = '✓ No downtime' } }
    if (aft) [tone, foot] = WF[res.wfAfter[i]]
    if (V.before) { const b = V.before.wfAfter[i], a = res.wfAfter[i]; foot = b === a ? WF[a][1] : `${WORD[b]} → ${WF[a][1]}`; if (b !== a) tone += RANK[a] > RANK[b] ? ' better' : ' worse' }
    const basis = w.source === 'example' ? 'Example workflow' : w.source === 'declared' ? 'Declared · not observed' : 'Observed in traces'
    html += `<div class="fi-it cardv flow t0 ${tone}" style="transform:translate(${p.x}px,${p.y}px);width:${p.w}px;height:${p.h}px">
      <div class="row"><span class="wtag">W${i + 1}</span><span class="sub">${basis}</span></div><b class="name">${esc(w.name)}</b>
      <div class="sub">${[...w.req.map(s => esc(C.services[s].name)), ...w.opt.map(s => esc(C.services[s].name) + ' (optional)')].join(', ')}</div><div class="foot">${esc(foot)}</div></div>`
  })
  const readyNow = s => V.perW.flat().filter(r => r.svc === s && r.wire).length
  C.services.forEach((s, i) => {
    const p = pos[1][i], d = s.deploys[0], n = readyNow(i)
    const rq = reqOf(C, d)
    let tone = '', line = `${n} ready · ${d.kind && d.kind !== 'Deployment' ? d.kind + ' · ' : ''}${rq.cpu != null ? rq.cpu + 'm · ' + rq.mem + 'Mi' : '? requests'}`
    if (at1) { if (downSet.has(i)) { tone = 'bad'; line = `${n} ready · Unavailable` } else if (degSet.has(i)) { tone = 'warn'; line = `${n} ready · Degraded` } else { tone = 'ok'; line = `${n} ready · Available` } }
    else if (aft) { const [t, l] = SVC[res.svc[i]]; tone = t; line = `${n} ready · ${l}`
      if (V.before && V.before.svc[i] !== res.svc[i]) line = `${n} ready · ${SVC[V.before.svc[i]][1]} → ${l}` }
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
    const tag = st === 'over' ? 'Overloaded · NotReady (worst case)' : st === 'down' ? 'Failed' : st === 'press' ? '⚠ ' + esc(wk.pressure?.[0] || 'MemoryPressure') : mark ? '✦ ' + esc(mark) : wk.taints?.length ? '⚠ ' + esc(wk.taints[0]) : plural(V.perW[w].filter(r => r.wire).length, 'pod')
    const B = V.before
    const gone = st === 'down' || st === 'over'
    const memLine = gone && B ? '<div class="rc-mem"><span class="l">Memory</span><span class="b"></span><span class="v">failed</span></div><div class="rc-mem"><span class="l">CPU</span><span class="b"></span><span class="v">pods moved</span></div>'
      : bar('Memory', B && B.mem[w], m, !!B, B && B.isNew[w]) + bar('CPU', B && B.cpu[w], V.cpu[w], !!B, B && B.isNew[w])
    const tone = st === 'down' || st === 'over' ? 'bad now' : st === 'press' ? 'press' : ''
    const target = phase === 'apply' && (cand.r.steps.some(s => s.to === w) || mark)
    html += `<div class="fi-it cardv host t2 ${tone}${target ? ' focus' : ''}${wk.added ? ' added' : ''}" style="transform:translate(${p.x}px,${p.y}px);width:${p.w}px;height:${p.h}px">
      <div class="row">${icon(2)}<b>N${w + 1} · ${esc(wk.name)}</b><span class="st">${tag}</span></div>${memLine}${podRows(V.perW[w]) || '<div class="fi-pod more">No pods of this application</div>'}</div>`
  })
  if (V.extra) { const p = pos[2][C.workers.length]
    html += `<div class="fi-it cardv host t2 pendbox" style="transform:translate(${p.x}px,${p.y}px);width:${p.w}px;height:${p.h}px"><div class="row"><b>${esc(V.extra.title)}</b></div>${podRows(V.extra.rows)}</div>` }
  let box = sc.querySelector('.rc-items')
  if (!box) { box = document.createElement('div'); box.className = 'rc-items'; sc.append(box) }
  if (box._h !== html) { box.innerHTML = html; box._h = html }

  let wires = ''
  const add = (a, b, col, op, wd, dash) => { const m = (a[0] + b[0]) / 2; wires += `<path d="M${a[0]} ${a[1]}C${m} ${a[1]} ${m} ${b[1]} ${b[0]} ${b[1]}" stroke="${col}" stroke-width="${wd}" opacity="${op}"${dash ? ' stroke-dasharray="5 4"' : ''}/>` }
  const svcCol = s => at1 ? (downSet.has(s) ? 'var(--nexa-danger)' : degSet.has(s) ? 'var(--nexa-warning)' : 'var(--nexa-success)')
    : aft ? ({ ok: 'var(--nexa-success)', recovers: 'var(--nexa-warning)', lost: 'var(--nexa-danger)', unknown: 'var(--nexa-warning)' })[res.svc[s]] : null
  C.workflows.forEach((w, i) => [...w.req.map(s => [s, 0]), ...w.opt.map(s => [s, 1])].forEach(([s, opt]) => {
    const a = pos[0][i], b = pos[1][s]
    add([a.x + a.w, a.y + a.h / 2], [b.x, b.y + b.h / 2], svcCol(s) || 'var(--nexa-border-strong)', svcCol(s) ? .85 : .55, svcCol(s) ? 2.2 : 1.6, opt)
  }))
  C.workers.forEach((_, w) => V.perW[w].forEach((r, k) => {
    if (!r.wire) return
    const a = pos[1][r.svc], b = pos[2][w], y = b.y + HOST_TOP + 30 * k + 15
    const col = r.cls.includes('resched') ? 'var(--nexa-link)' : r.cls.includes('sim') ? 'var(--nexa-accent)' : svcCol(r.svc) || 'var(--nexa-border-strong)'
    const hot = /resched|sim/.test(r.cls)
    add([a.x + a.w, a.y + a.h / 2], [b.x, y], col, hot ? .95 : .55, hot ? 2.2 : 1.6, hot)
  }))
  if ($('fi-wires')._h !== wires) { $('fi-wires').innerHTML = wires; $('fi-wires')._h = wires }
}

// One bar per resource. In the compare view today's value is drawn bright and the candidate's lighter on top:
// the bright part that shows past the light one is the pressure the change removes.
const tone = v => v == null ? '' : v > 1 ? ' over' : v > 0.9 ? ' hot' : ''
const wpct = v => Math.min(100, 100 * v)
function bar(label, was, now, cmp, isNew) {
  if (now == null && was == null) return `<div class="rc-mem"><span class="l">${label}</span><span class="v">not read</span></div>`
  const p = v => v == null ? '—' : `${Math.round(100 * v)}%`
  const val = !cmp ? p(now) : isNew ? `new · ${p(now)}` : now == null ? 'failed' : `${p(was)} → ${p(now)}`
  const past = cmp && was != null ? `<i class="was${tone(was)}" style="width:${wpct(was)}%"></i>` : ''
  return `<div class="rc-mem${cmp && was != null ? ' cmp' : ''}${tone(now)}"><span class="l">${label}</span><span class="b">${past}${now != null ? `<i class="now${tone(now)}" style="width:${wpct(now)}%"></i>` : ''}${past ? `<u style="left:${wpct(was)}%"></u>` : ''}</span><span class="v">${val}</span></div>`
}
const WORD = { ok: 'Survived', recovers: 'Back ≥5 min', fails: 'Stayed down', unknown: 'Not known' }
const RANK = { fails: 0, unknown: 1, recovers: 2, ok: 3 }
const peakOf = (res, key, w) => { let m = null; for (const sn of res.snaps) { if (sn.down.has(w)) continue; const v = sn[key][w]; if (v != null) m = Math.max(m ?? 0, v) } return m }

// ---------- compare view (after the search) ----------
const downAfter = r => r.wfAfter.filter(x => x === 'fails').length + (C0.workflows.length ? 0 : r.svc.filter(x => x === 'lost').length)
function defaultSet(c) {
  const base = R.cands[0].res, gain = k => (c.res[k].okAfter - base[k].okAfter) + (c.res[k].okNow - base[k].okNow)
  const ks = R.sets.map((_, k) => k).sort((a, b) => R.sets[a].length - R.sets[b].length)
  return ks.filter(k => R.sets[k].length === 1).sort((a, b) => gain(b) - gain(a) || base[a].okAfter - base[b].okAfter)[0] ?? 0
}
function verdict() {
  const d = R.ranked[0], k = R.rankedCluster[0], of = R.cands[0].score.sOf
  const full = c => c && c.score.sNow === of && c.score.sAfter === of
  const singles = c => c.res.filter(r => r.fail.length === 1)
  const short = c => singles(c).reduce((a, r) => ({ cpu: Math.max(a.cpu, r.short.cpu), mem: Math.max(a.mem, r.short.mem) }), { cpu: 0, mem: 0 })
  const left = R.stuck.length ? ` · ${svcNames(R.stuck)} still waits for its node: run it replicated` : ''
  if (full(d)) return known(C0) ? ['ok', `${d.label} keeps every workflow up when any one worker fails`]
    : ['warn', `${d.label} keeps every workflow up when any one worker fails, if the moved pods fit: requests and node capacity are not read${left}`]
  if (k && (!d || k.score.sAfter > d.score.sAfter || k.score.sNow > d.score.sNow)) {
    const s = short(k), add = R.rankedCluster.find(c => c.kind === 'ADD_WORKER' && c !== k)
    const more = s.cpu + s.mem > 1 ? ` · still short by ${Math.round(s.cpu)}m · ${mb(s.mem)}: ${add ? add.g.label(add.v).toLowerCase() : 'add a node'}` : ''
    return [full(k) ? 'ok' : 'warn', `${d ? 'Deployment changes alone are not enough' : 'No Deployment change helps'}: ${k.label}${more}${left}`] }
  const s = short(R.cands[0])
  if (s.cpu + s.mem > 1) return ['bad', `No change fixes it here: add a node with at least ${Math.round(s.cpu)}m CPU · ${mb(s.mem)} free for this load${left}`]
  if (!known(C0)) return ['warn', `${d ? d.label + ' is the best change found' : 'No change found'} · capacity not read, so a missing node cannot be ruled out${left}`]
  return ['warn', `${d ? d.label + ' is the best change found' : 'No change improves today'}${left}`]
}
function compareView() {
  const sel = selIndex(), cand = R.cands[sel], base = R.cands[0]
  C = cand.C || C0
  if (cmpSet == null || !cand.res) cmpSet = cand.res ? defaultSet(cand) : 0
  const k = cmpSet, res = cand.res ? cand.res[k] : base.res[k], bres = base.res[k]
  const V = view(cand.res ? cand : base, {}, 'after', res)
  const N0 = C0.workers.length
  if (sel) {
    V.before = { wfAfter: bres.wfAfter, svc: bres.svc, isNew: C.workers.map((_, w) => w >= N0),
      mem: C.workers.map((_, w) => w < N0 ? peakOf(bres, 'mem', w) : null), cpu: C.workers.map((_, w) => w < N0 ? peakOf(bres, 'cpu', w) : null) }
    // What was pending today and finds a place with this change.
    const still = new Set([...res.fin.pending, ...res.fin.stuck].map(p => p.name))
    const fixed = [...bres.fin.pending].filter(p => !still.has(p.name)).map(p => ({ name: p.name, svc: p.svc, mark: '✓', what: 'Placed with this change', cls: ' fixedp', wire: false }))
    if (fixed.length) V.extra = { title: 'Pending', rows: [...(V.extra?.rows || []), ...fixed] }
    if (V.extra) V.extra.title = `Pending · ${bres.fin.pending.length + bres.fin.stuck.length} today → ${res.fin.pending.length + res.fin.stuck.length}`
  }
  V.mem = C.workers.map((_, w) => peakOf(res, 'mem', w)); V.cpu = C.workers.map((_, w) => peakOf(res, 'cpu', w))
  scene(cand.res ? cand : base, V, res, 'after')

  // Candidates: today, then the ranked Deployment changes, then the ranked cluster changes.
  const list = [0, ...R.ranked.map(c => R.cands.indexOf(c)), ...R.rankedCluster.map(c => R.cands.indexOf(c))], SHOW = 6
  const pos = list.indexOf(sel), start = cmpStart ?? Math.max(0, Math.min(list.length - SHOW, pos - 2))
  let html = ''
  for (const i of list.slice(Math.max(0, start), Math.max(0, start) + SHOW)) {
    const c = R.cands[i], cl = c.group === 'cluster'
    const title = cl ? (c.v?.size ? `${KIND[c.kind]} · ${c.v.size}` : c.g.label(c.v)) : c.label
    const what = i === 0 ? 'Today · no change' : cl ? `Cluster${c.changes.length ? ` + ${c.changes.map(ch => C0.services[ch.svc].name).join(' + ')}` : ' only'}` : c.changes.length > 1 ? `${c.changes.length} changes together` : KIND[c.kind]
    html += `<button type="button" class="sc${i === sel ? ' cur' : ''}${i === 0 ? ' base' : ''}${i === bestIndex() && i ? ' best' : ''}" data-c="${i}" title="${esc(c.label)}">
      <span class="k">${i === 0 ? '—' : c.rank}</span><b>${esc(title)}</b><small class="${c.score.sAfter === c.score.sOf && c.score.sNow === c.score.sOf ? 'ok' : ''}">${pct(c.score.sNow, c.score.sOf)} · ${pct(c.score.sAfter, c.score.sOf)}</small><span class="what">${esc(what)}</span></button>`
  }
  if (list.length > SHOW) html = `<button type="button" class="arrow" data-start="${Math.max(0, start - SHOW)}" ${start > 0 ? '' : 'disabled'} aria-label="Earlier">‹</button>${html}<button type="button" class="arrow" data-start="${start + SHOW}" ${start + SHOW < list.length ? '' : 'disabled'} aria-label="Later">›</button>`
  if ($('rc-cands')._h !== html) { $('rc-cands').innerHTML = html; $('rc-cands')._h = html }
  $('rc-cand-t').textContent = 'Candidates'
  $('rc-cand-h').textContent = `${R.ranked.length} Deployment · ${R.rankedCluster.length} cluster · ranked · % of workflows up when 1 worker fails: at once · after rescheduling`

  let sets = ''
  const SHOWS = 12, s0 = R.sets.length > SHOWS ? Math.max(0, Math.min(R.sets.length - SHOWS, k - 4)) : 0
  for (let j = s0; j < Math.min(R.sets.length, s0 + SHOWS); j++) {
    const b = downAfter(base.res[j]), a = cand.res ? downAfter(cand.res[j]) : b
    const lbl = !sel || a === b ? (a ? `${a} down` : '✓') : `${b} → ${a}`
    sets += `<button type="button" class="sc${j === k ? ' cur' : ''}" data-s="${j}" title="${esc(R.sets[j].map(n => C0.workers[n].name).join(' + '))}"><span>${failName(R.sets[j])}</span><small class="${a ? (a < b ? '' : 'bad') : 'ok'}">${lbl}</small></button>`
  }
  if ($('fi-rail')._h !== sets) { $('fi-rail').innerHTML = sets; $('fi-rail')._h = sets }
  $('rc-rail-t').textContent = 'Compare on'
  $('rc-rail-h').textContent = sel ? 'workflows down after rescheduling · today → with this change' : 'workflows down after rescheduling · today'

  const [vt, vx] = verdict(), r = res
  const peak = rr => { const v = C.workers.map((_, w) => peakOf(rr, 'mem', w)).filter(x => x != null); return v.length ? `${Math.round(100 * Math.max(...v))}%` : 'not read' }
  const nowDown = rr => rr.failed.length || (C0.workflows.length ? 0 : rr.down.length)
  const fact = sel ? `${failName(r.fail)} down · workflows down at once ${nowDown(bres)} → ${nowDown(r)} · after rescheduling ${downAfter(bres)} → ${downAfter(r)} · ${peak(r) === 'not read' ? 'memory not read' : `peak memory ${peak(bres)} → ${peak(r)}`}${bres.fin.pending.length ? ` · pending ${bres.fin.pending.length} → ${r.fin.pending.length}` : ''}`
    : `${failName(r.fail)} down · today: ${nowDown(r)} workflows down at once, ${downAfter(r)} after rescheduling · peak memory ${peak(r)}`
  $('rc-cmp').innerHTML = `<div class="v ${vt}"><b>${vt === 'ok' ? '✓' : vt === 'bad' ? '×' : '!'}</b><span>${esc(vx)}</span></div>
    <div class="f"><span class="muted">${sel ? `Comparing <b>${esc(cand.label)}</b> with today` : 'Today, no change'}</span><span>${esc(fact)}</span>
    <span class="leg"><i class="was"></i>today <i class="now"></i>with this change</span>${sel ? `<button type="button" class="button" data-replay="${sel}">Replay this change</button>` : ''}</div>`
  $('fi-where').textContent = `${sel ? cand.label : 'Today'} · ${R.sets[k].map(n => C0.workers[n].name).join(' + ')} down`
}

const sc1 = c => pct(c.score.sNow, c.score.sOf)
function badge(c, ci, scored, feas, e) {
  if (c.kind !== 'BASELINE' && feas.has(ci) && !c.r.ok) return ['✗', 'bad']
  if (scored.has(ci)) return [sc1(c), c.score.sNow === c.score.sOf ? 'ok' : ci === 0 ? 'bad' : '']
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
      const f = R.sets[k], seen = at >= P.findIndex(p => p.c === ci && p.s === k && p.what === 'after'), now = e && e.c === ci && e.s === k
      const r = c.res[k], bad = r.units - r.okAfter, slow = r.units - r.okNow
      const b = now && !seen ? '●' : seen ? (bad ? `${r.wfAfter.filter(x => x === 'fails').length || '?'} down` : slow ? '↻' : '✓') : '—'
      sets += `<button type="button" class="sc${now ? ' cur' : ''}${seen || now ? '' : ' pend'}" data-p="${P.findIndex(p => p.c === ci && p.s === k)}" title="${esc(f.map(nodeName).join(' + '))}"><span>${failName(f)}</span><small class="${seen ? (bad ? 'bad' : slow ? '' : 'ok') : ''}">${b}</small></button>`
    }
    $('rc-rail-h').textContent = `${R.sets.length} sets · every combination of 1 to ${C0.workers.length} of today's workers · ${c.kind === 'BASELINE' ? 'today\'s placement' : c.group === 'cluster' ? 'the cluster copy with this change' : 'the copy with this change'}`
  } else { sets = `<button type="button" class="sc" disabled><span>Not tested · ${feas.has(ci) ? 'failed feasibility' : 'waiting for feasibility'}</span></button>`; $('rc-rail-h').textContent = '—' }
  if ($('fi-rail')._h !== sets) { $('fi-rail').innerHTML = sets; $('fi-rail')._h = sets }
}

function checkRows(cand) {
  let html = '', svc = -1
  for (const k of cand.r.checks) {
    if ((cand.changes.length > 1 || cand.group === 'cluster') && k.svc !== svc) { svc = k.svc; html += `<div class="rc-ckh">${svc < 0 ? 'Cluster' : esc(C.services[svc].name)}</div>` }
    html += `<div class="rc-ck ${k.s === 'unk' ? 'unk' : k.s}"><i>${k.s === 'unk' ? '?' : k.s === 'pass' ? '✓' : '×'}</i>${esc(k.name)}<span>${esc(k.note)}</span></div>`
  }
  return `<div class="rc-checks">${html}</div>`
}
function setLines(res, e, phase) {
  if (!res) return {}
  const sn = e.snap != null ? res.snaps[e.snap] : res.snaps[res.snaps.length - 1]
  const out = { 3: `${res.fail.map(nodeName).join(' + ')} down · ${plural(res.lostIds.size, 'pod')} of this application lost` }
  if (phase !== 'fail') out[4] = `${res.down.length} unavailable · ${res.degraded.length} degraded · ${plural(res.failed.length, 'workflow')} down at once`
  if (phase === 'resched' || phase === 'press' || phase === 'after') {
    const pl = res.snaps.find(x => x.kind === 'place' && x.round === sn.round) || sn
    out[5] = `Round ${sn.round + 1} · ${plural((pl.placed || []).length, 'pod')} placed · ${sn.pending.length} pending · ${sn.stuck.length} stuck${sn.unknown.length ? ` · ${sn.unknown.length} not known` : ''}${sn.others.cpu > 1 ? ' · other workloads short' : ''}`
    const hot = [...sn.pressure].filter(w => !C.workers[w].pressure?.length)
    if (phase !== 'resched') out[6] = sn.overloaded.size ? `${[...sn.overloaded].map(nodeName).join(', ')} overloaded → NotReady` : hot.length ? `${hot.map(nodeName).join(', ')} over its memory → MemoryPressure · ${plural((sn.evicted || []).length, 'pod')} of this app evicted${sn.othersEvicted > 1 ? ` · ${Math.round(sn.othersEvicted)}Mi of other workloads` : ''}` : 'No worker over its memory'
  }
  if (phase === 'after') { const f = res.wfAfter.filter(x => x === 'fails').length, rc = res.wfAfter.filter(x => x === 'recovers').length, u = res.wfAfter.filter(x => x === 'unknown').length
    out[7] = `${f} stay down · ${rc} back after ≥${EVICT_AFTER_S / 60} min${u ? ` · ${u} not known` : ''}` }
  return out
}
function side(cand, ci, e, phase, res) {
  const started = at >= 0, done = at >= P.length - 1
  const p = `${Math.round(100 * (started ? (at + 1) / P.length : 0))}%`
  $('fi-pct').textContent = p; $('fi-dial').style.setProperty('--pct', p)
  $('fi-state').textContent = playing ? 'Searching for changes' : done ? 'Search complete' : started ? 'Paused' : 'Ready'
  $('fi-where').textContent = started ? `${ci === 0 ? 'Baseline' : 'C' + ci} · ${cand.label}${res ? ' · ' + res.fail.map(nodeName).join(' + ') + ' down' : ''}` : `${R.cands.length - 1} changes to try`
  $('fi-plan').innerHTML = `The search took <b>${ms(R.ms)} ms</b>. This view replays its steps.`

  const fc = cand.r.checks || [], blocked = fc.find(c => c.s === 'fail'), unknown = fc.filter(c => c.s === 'unk').length
  const sl = setLines(res, e, phase)
  const lines = [
    phase === 'combine' ? `Every combination of the ${R.feasible.length} feasible changes`
      : phase === 'cluster' || cand.group === 'cluster' ? `${plural(R.clusterGen.length, 'cluster change')} from today's results: ${R.clusterGen.map(g => KIND[g.kind].toLowerCase()).join(', ') || 'none needed'}`
      : `${plural(R.gen.length, 'change')}: ${R.gen.map(g => `${C.services[g.svc].name} (${KIND[g.kind].toLowerCase()})`).join(', ') || 'none needed'}`,
    ci === 0 ? 'Baseline needs no check' : fc.length ? (cand.r.ok ? `${fc.length - unknown} pass${unknown ? ` · ${unknown} not read` : ''}` : `Blocked · ${blocked.name}: ${blocked.note}`) : '',
    ci === 0 ? 'Today\'s placement, unchanged' : cand.group === 'cluster' ? `${cand.why}${cand.tried ? ` · sizes tried: ${cand.tried}` : ''}` : cand.r.ok ? cand.r.steps.map(s => s.to == null ? `${C.services[s.svc].name}: zone rule` : `${C.services[s.svc].name} → ${nodeName(s.to)}${s.from != null ? ` (from ${nodeName(s.from)})` : ''}`).join(' · ') : 'Skipped',
    sl[3], sl[4] || (res ? 'Checking…' : ''), sl[5] || (res && phase !== 'fail' && phase !== 'atfail' ? '' : ''), sl[6], sl[7],
    cand.score && (phase === 'score' || phase === 'rank') ? `1 down: ${cand.score.sNow}/${cand.score.sOf} at once · ${cand.score.sAfter}/${cand.score.sOf} after (weighted)` : '',
    R.ranked.length ? `${plural(R.ranked.length, 'change')} improve · best: ${R.ranked[0].label}${R.rankedCluster.length ? ` · cluster: ${R.rankedCluster[0].label}` : ''}`
      : R.rankedCluster.length ? `No Deployment change helps · cluster: ${R.rankedCluster[0].label}` : 'No change improves this placement']
  const steps = STEPS.map((s, k) => {
    const cls = !started ? '' : done ? 'past' : k === e.step ? 'on' : k < e.step || k === 0 ? 'past' : ''
    let txt = 'Waiting'
    if (done) txt = k === 9 ? lines[9] : k === 0 ? lines[0] : 'Done for every change'
    else if (started && (k <= e.step || k === 0)) txt = lines[k] || (k >= 3 && k <= 7 ? 'Waiting for this failure set' : 'Waiting')
    const extra = k === 1 && started && !done && fc.length && e.step >= 1 ? checkRows(cand) : ''
    return `<li class="${cls}"><strong>${s}</strong><small>${esc(txt)}</small>${extra}</li>`
  }).join('')
  if ($('fi-steps')._h !== steps) { $('fi-steps').innerHTML = steps; $('fi-steps')._h = steps }

  if (cand.r.ok && started) {
    const upto = P.slice(0, at + 1).filter(q => q.c === ci && q.what === 'after').map(q => cand.res[q.s])
    const ok = upto.reduce((a, r) => a + r.okAfter, 0), now = upto.reduce((a, r) => a + r.okNow, 0), of = upto.reduce((a, r) => a + r.units, 0)
    $('rc-now').innerHTML = of ? `<span class="${now === of ? 'ok-t' : 'bad-t'}">${now} of ${of}</span> <span class="muted small">at once</span> · <span class="${ok === of ? 'ok-t' : 'bad-t'}">${ok}</span> <span class="muted small">after rescheduling</span>` : '—'
    const sn = res && (phase === 'resched' || phase === 'press') ? res.snaps[e.snap] : null
    $('rc-why').textContent = phase === 'atfail' ? (res.down.length ? `${svcNames(res.down)} had every ready pod on ${res.fail.map(nodeName).join(' + ')}.` : 'Every service keeps a ready pod elsewhere.')
      : sn && sn.pending[0] ? `${sn.pending[0].name}: ${sn.pending[0].why}` : sn && sn.stuck[0] ? `${sn.stuck[0].name}: ${sn.stuck[0].why}`
      : phase === 'after' && res.svc.includes('lost') ? `${svcNames(res.svc.map((s, i) => s === 'lost' ? i : -1).filter(i => i >= 0))} stay down: no worker can take ${res.svc.filter(s => s === 'lost').length > 1 ? 'them' : 'it'}.` : ''
  } else { $('rc-now').innerHTML = started && feasSeen().has(ci) ? '<span class="bad-t">Not possible</span>' : '—'; $('rc-why').textContent = '' }

  const scored = scoreSeen()
  const list = R.cands.map((c, k) => ({ c, k })).filter(({ k }) => scored.has(k)).sort((a, b) => b.c.score.sNow - a.c.score.sNow || b.c.score.sAfter - a.c.score.sAfter || b.c.score.aNow - a.c.score.aNow || a.c.unknown - b.c.unknown).slice(0, 6)
  const board = list.map(({ c, k }, i) => `<li class="${k === 0 ? 'base' : ''}" data-c="${k}"><span class="muted">${k === 0 ? '—' : i + 1}</span><b>${esc(c.label)}</b><em class="${c.score.sNow === c.score.sOf ? 'ok-t' : ''}">${sc1(c)}</em><span class="bar"><i style="width:${100 * c.score.sNow / c.score.sOf}%"></i></span></li>`).join('') || '<li class="muted">Fills in as each change is scored</li>'
  if ($('rc-board')._h !== board) { $('rc-board').innerHTML = board; $('rc-board')._h = board }

  const seen = P.slice(0, at + 1), simsSoFar = seen.filter(q => q.what === 'after').length
  const tried = new Set(seen.filter(q => q.what === 'feas').map(q => q.c)).size
  const cost = [['Changes tried', `${tried} / ${R.cands.length - 1}`], ['Combinations skipped', R.pruned], ['Failure sets followed', `${simsSoFar} / ${R.sims}`], ['Real run time', `${ms(R.ms)} ms`]]
    .map(([a, b]) => `<span class="muted">${a}</span><b>${b}</b>`).join('')
  if ($('rc-cost')._h !== cost) { $('rc-cost').innerHTML = cost; $('rc-cost')._h = cost }
}

const y = (k, v, cls = '') => `${' '.repeat(k)}${cls ? `<span class="${cls}">` : ''}${v}${cls ? '</span>' : ''}`
function spread(d) {
  return [y(6, 'topologySpreadConstraints:', 'add'), y(6, '- maxSkew: 1', 'add'), y(8, 'topologyKey: kubernetes.io/hostname', 'add'), y(8, 'whenUnsatisfiable: DoNotSchedule', 'add'), y(8, 'labelSelector:', 'add'), y(10, `matchLabels: { app: ${esc(d.label)} }`, 'add')]
}
function patch(c) {
  if (!c || c.kind === 'BASELINE') return '<span class="c"># No change</span>'
  if (c.group === 'cluster') return ['<span class="c"># Cluster change · advice for whoever runs the cluster · not applied by this app</span>\n' + c.g.strat.patch(C0, c).join('\n'),
    ...(c.changes.length ? [deployPatch(c.changes)] : [])].join('\n<span class="c">---</span>\n')
  return deployPatch(c.changes)
}
function deployPatch(changes) {
  return changes.map(ch => {
    const s = C.services[ch.svc], d = s.deploys[0], n = C.pods.filter(p => p.svc === ch.svc).length + (ch.kind === 'REPLICA_INCREASE' || ch.kind === 'HPA_MIN_REPLICAS' ? 1 : 0)
    const head = kind => [`<span class="c"># ${s.name}: ${esc(KIND[ch.kind].toLowerCase())}</span>`, kind === 'Pdb' ? 'apiVersion: policy/v1' : kind === 'Hpa' ? 'apiVersion: autoscaling/v2' : 'apiVersion: apps/v1',
      `kind: ${kind === 'Pdb' ? 'PodDisruptionBudget' : kind === 'Hpa' ? 'HorizontalPodAutoscaler' : 'Deployment'}`, 'metadata:', `  name: ${esc(d.name)}`, `  namespace: ${esc(C.app)}`, 'spec:']
    const out = []
    if (ch.kind === 'HPA_MIN_REPLICAS') out.push(...head('Hpa'), y(2, `minReplicas: ${d.hpa.min + 1}`, 'add'), '<span class="c">---</span>', ...head('Deploy'), y(2, 'template:'), y(4, 'spec:'), ...spread(d))
    else if (ch.kind === 'ZONE_SPREAD') out.push(...head('Deploy'), y(2, 'template:'), y(4, 'spec:'), ...spread(d).map(l => l.replace('kubernetes.io/hostname', 'topology.kubernetes.io/zone')))
    else out.push(...head('Deploy'), ch.kind === 'REPLICA_INCREASE' ? y(2, `replicas: ${n}`, 'add') : y(2, `replicas: ${n}`), y(2, 'template:'), y(4, 'spec:'), ...spread(d))
    if (d.pdb === false && n >= 2) out.push(`<span class="c">--- # guard: keep one ${esc(s.name)} pod during drains</span>`, ...head('Pdb').slice(1), y(2, 'minAvailable: 1', 'add'), y(2, `selector: { matchLabels: { app: ${esc(d.label)} } }`, 'add'))
    return out.join('\n')
  }).join('\n<span class="c">---</span>\n')
}

// Worst case for the chosen change: what each worker's failure does, and the largest failure it survives.
function worst(sel) {
  const c = R.cands[sel], N = C0.workers.length
  if (!c?.res) { $('rc-worst').innerHTML = ''; $('rc-worst-sum').innerHTML = ''; return }
  const tolerate = mode => { let k = 0; for (let n = 1; n < N; n++) { const rs = c.res.filter(r => r.fail.length === n); if (rs.every(r => (mode === 'now' ? r.okNow : r.okAfter + r.unkAfter) === r.units)) k = n; else break } return k }
  const anyUnk = c.res.some(r => r.unkAfter)
  const tNow = tolerate('now'), tAfter = tolerate('after')
  const firstBreak = c.res.filter(r => r.wfAfter.includes('fails') || (!C.workflows.length && r.svc.includes('lost'))).sort((a, b) => a.fail.length - b.fail.length || a.okAfter - b.okAfter)[0]
  const singles = c.res.filter(r => r.fail.length === 1)
  const worstOne = [...singles].sort((a, b) => a.okAfter - b.okAfter || a.okNow - b.okNow || b.peakMem - a.peakMem)[0]
  const hot = [...singles].sort((a, b) => b.peakMem - a.peakMem)[0]
  const fmtShort = r => r.short.cpu > 0.5 || r.short.mem > 0.5 ? `${Math.round(r.short.cpu)}m · ${Math.round(r.short.mem)}Mi` : '—'
  $('rc-worst-h').textContent = `${c.kind === 'BASELINE' ? 'Today' : c.label} · every failure set followed through rescheduling`
  const cards = [
    [tNow ? `Any ${plural(tNow, 'worker')}` : 'Not even 1 worker', 'fails with no downtime'],
    [tAfter ? `Any ${plural(tAfter, 'worker')}` : 'Not even 1 worker', anyUnk ? 'recovers after rescheduling, if requests fit (not read)' : 'recovers after rescheduling'],
    [firstBreak ? failName(firstBreak.fail) : 'None', firstBreak ? `first failure that keeps ${plural(firstBreak.wfAfter.filter(x => x === 'fails').length, 'workflow')} down` : 'every set recovers'],
    [worstOne ? `N${worstOne.fail[0] + 1} · ${nodeName(worstOne.fail[0])}` : '—', 'worst single worker to lose'],
    [hot && hot.peakMem ? `${Math.round(100 * hot.peakMem)}%` : '—', hot && hot.peakMem ? `peak memory on a survivor (N${hot.fail[0] + 1} down)` : 'memory not read'],
  ]
  $('rc-worst-sum').innerHTML = cards.map(([a, b]) => `<div><b>${esc(a)}</b><span class="muted">${esc(b)}</span></div>`).join('')
  const nowTxt = r => { const n = r.failed.length; return n ? `<span class="bad-t">${plural(n, 'workflow')} down</span>` : '<span class="ok-t">No downtime</span>' }
  const afterTxt = r => { const f = r.wfAfter.filter(x => x === 'fails').length, rc = r.wfAfter.filter(x => x === 'recovers').length, u = r.wfAfter.filter(x => x === 'unknown').length
    return f ? `<span class="bad-t">${f} stay down</span>` : u ? `<span class="warn-t">${u} not known</span>` : rc ? `<span class="warn-t">${rc} back after ≥${EVICT_AFTER_S / 60} min</span>` : '<span class="ok-t">Fine</span>' }
  const rows = [...singles, ...c.res.filter(r => r.fail.length > 1 && r.fail.length < N && r.okAfter < r.units).slice(0, 6)]
  $('rc-worst').innerHTML = rows.map(r => { const fin = r.fin, k = c.res.indexOf(r)
    const press = [...fin.pressure].filter(w => !C.workers[w].pressure?.length).map(nodeName), over = [...fin.overloaded].map(nodeName)
    return `<tr data-p="${P.findIndex(p => p.c === sel && p.s === k)}"><td class="mono">${failName(r.fail)} · ${esc(r.fail.map(nodeName).join(' + '))}</td><td>${nowTxt(r)}</td><td>${afterTxt(r)}</td>
      <td>${r.gone.filter(p => p.why === 'Lost' && r.fail.includes(p.w)).length}</td>
      <td>${fin.pending.length || fin.stuck.length ? `<span class="bad-t">${fin.pending.length} pending · ${fin.stuck.length} stuck</span>` : fin.unknown.length ? `<span class="warn-t">${fin.unknown.length} not known</span>` : '—'}</td>
      <td>${over.length ? `<span class="bad-t">${esc(over.join(', '))} NotReady</span>` : press.length ? `<span class="warn-t">${esc(press.join(', '))}</span>` : r.peakMem ? `peak ${Math.round(100 * r.peakMem)}%` : '—'}</td><td>${fmtShort(r)}</td></tr>` }).join('')
}
function findings() {
  const done = at >= P.length - 1, base = R.cands[0].score
  const sel = selIndex()
  const key = `${done}:${sel}`
  if ($('rc-rank')._k === key) return
  $('rc-rank')._k = key
  const keep = C; C = R.cands[sel].C || C0
  $('rc-fsub').textContent = done ? `${R.ranked.length} of ${R.cands.length - 1} changes improve on today · weighted by criticality` : 'Appears when the search finishes'
  const chk = c => { const n = c.r.checks.length; return c.unknown ? `<span class="ok-t">✓${n - c.unknown}</span> <span class="warn-t">?${c.unknown}</span>` : `<span class="ok-t">✓${n}</span>` }
  const cell = (a, b) => `<td class="${a === b ? 'ok-t' : ''}">${pct(a, b)}</td>`
  const sc = c => cell(c.score.sNow, c.score.sOf) + cell(c.score.sAfter, c.score.sOf) + cell(c.score.aNow, c.score.aOf) + cell(c.score.aAfter, c.score.aOf)
  const size = c => c.group === 'cluster' ? `${c.v?.size ? esc(c.v.size) : KIND[c.kind]}${c.changes.length ? ` + ${plural(c.changes.length, 'workload')}` : ''}`
    : `${plural(c.changes.length, 'workload')}${c.pods ? ` · +${c.pods} pod${c.pods > 1 ? 's' : ''}` : ''}`
  const tr = c => { const k = R.cands.indexOf(c); return `<tr data-c="${k}" class="${sel === k ? 'cur' : ''}"><td>${c.rank}</td><td class="mono">${esc(c.label)}</td>${sc(c)}<td>${chk(c)}</td><td>${size(c)}</td></tr>` }
  const grp = (t, s) => `<tr class="grp"><td colspan="8"><b>${t}</b> <span class="muted">${s}</span></td></tr>`
  $('rc-rank').innerHTML = !done ? '<tr><td colspan="8" class="muted">Ranked when every change has been tested.</td></tr>'
    : [`<tr data-c="0" class="${sel === 0 ? 'cur' : ''}"><td>—</td><td class="mono">Now</td>${sc(R.cands[0])}<td>—</td><td>—</td></tr>`,
      grp('Deployment changes', 'YAML for this application'), ...(R.ranked.length ? R.ranked.map(tr) : ['<tr><td></td><td colspan="7" class="muted">None improves on today</td></tr>']),
      grp('Cluster changes', 'capacity, nodes, policy · advice for whoever runs the cluster, no Apply'),
      ...(R.rankedCluster.length ? R.rankedCluster.map(tr) : [`<tr><td></td><td colspan="7" class="muted">${R.clusterGen.length ? 'None improves on today' : known(C0) ? 'None needed' : 'Not tested: requests, allocatable and memory use are not read'}</td></tr>`]),
      ...(R.guards.length ? [`<tr><td></td><td colspan="7" class="muted">Guard, not scored: a PodDisruptionBudget for ${esc(svcNames(R.guards))} keeps one pod running during drains and upgrades</td></tr>`] : []),
      ...(R.stuck.length ? [`<tr><td></td><td colspan="7" class="warn-t">No change here fixes ${esc(svcNames(R.stuck))}: ${R.stuck.length > 1 ? 'they wait' : 'it waits'} for the failed node (StatefulSet or a ReadWriteOnce volume) · run it replicated, or on storage that can attach on another node</td></tr>`] : [])].join('')
  const s = sel ? R.cands[sel] : null
  $('rc-yaml').innerHTML = done ? (s?.unknown ? `<span class="c"># ${s.unknown} check${s.unknown > 1 ? 's' : ''} not read: verify before apply</span>\n` : '') + patch(s) : '<span class="c"># The best change appears here</span>'
  $('rc-patch-h').textContent = done && sel ? R.cands[sel].label : ''
  if (done) worst(sel); else { $('rc-worst').innerHTML = '<tr><td colspan="7" class="muted">Filled in when the search finishes.</td></tr>'; $('rc-worst-sum').innerHTML = ''; $('rc-worst-h').textContent = '' }
  C = keep
  plugins()
}
function plugins() {
  const tally = {}
  for (const c of R.cands) for (const k of c.r.checks || []) { const t = tally[k.id] ||= { pass: 0, fail: 0, unk: 0 }; t[k.s]++ }
  const used = {}; for (const g of [...R.gen, ...R.clusterGen]) used[g.kind] = (used[g.kind] || 0) + 1
  const row = (id, name, sub, t) => `<label><input type="checkbox" data-plug="${id}" ${off.has(id) ? '' : 'checked'}><b>${esc(name)}</b><span class="t">${t}</span><small>${esc(sub)}</small></label>`
  const counts = t => t ? `<span class="p">✓${t.pass}</span>${t.fail ? `<span class="f">×${t.fail}</span>` : ''}${t.unk ? `<span class="u">?${t.unk}</span>` : ''}` : '<span class="muted">—</span>'
  const html = STRATEGIES.map(s => row(s.id, s.name, `Change · ${s.note}`, used[s.id] ? `<span class="p">${used[s.id]}</span>` : '<span class="muted">—</span>')).join('') +
    CLUSTER.map(s => row(s.id, s.name, `Cluster · ${s.note}`, used[s.id] ? `<span class="p">${used[s.id]}</span>` : '<span class="muted">—</span>')).join('') +
    CHECKS.map(k => row(k.id, k.name, `Check · ${k.group}`, counts(tally[k.id]))).join('')
  if ($('rc-plug')._h !== html) { $('rc-plug').innerHTML = html; $('rc-plug')._h = html }
  $('rc-plug-h').textContent = `${STRATEGIES.length} change types · ${CLUSTER.length} cluster changes · ${CHECKS.length} checks · switch one off to rerun without it`
}

function run() {
  stop()
  C = C0; R = runAll(C0); P = plan(R); at = -1; pickedRow = null; cmpSet = null; cmpStart = null; $('rc-rank')._k = null
  $('fi-scene').querySelector('.rc-items')?.remove()
  $('fi-guide').innerHTML = [[R.gen.length, 'changes found', 'single points and crowded replicas', 1], [R.combos, 'combinations', `every size · ${R.pruned} skipped (answer known)`, 1], [R.clusterGen.length, 'cluster changes', 'capacity, nodes, policy · sizes simulated', 2], [R.sets.length, 'failure sets', `every set of 1 to ${C.workers.length} workers`, 2], [R.sims, 'failures followed', `through rescheduling · ${ms(R.ms)} ms`, -1]]
    .map(([n, t, s, c]) => `<div class="fi-g${c >= 0 ? ' t' + c : ''}"><b>${n}</b> ${t}<span>${s}</span></div>`).join('')
  render()
}
async function load() {
  stop(); $('fi-play').disabled = true
  try { C = C0 = await SOURCES[$('rc-src').value]() }
  catch (err) { $('rc-data').className = 'chip bad'; $('rc-data').textContent = `Live: ${err.message}`; return }
  finally { $('fi-play').disabled = false }
  $('rc-data').className = `chip ${C.live ? 'ok' : 'sim'}`; $('rc-data').textContent = C.live ? 'Live topology · resources, taints, HPA not read' : 'Example data'
  $('rc-wf').hidden = !C.exampleWf
  $('fi-summary').textContent = `${C.app} · ${plural(C.workflows.length, 'workflow')} · ${plural(C.services.length, 'service')} · ${plural(C.workers.length, 'worker')} · ${plural(C.pods.length, 'pod')}`
  if (!$('fi-legend').innerHTML) $('fi-legend').innerHTML = [0, 1, 2].map(c => `<span><i class="fi-sh t${c}"></i>${TYPE[c]}</span>`).join('') + '<i class="sep"></i>' +
    [['var(--nexa-danger)', 'Down / lost / pending'], ['var(--nexa-warning)', 'Degraded / pressure / back later / not read'], ['var(--nexa-success)', 'Survives'], ['var(--nexa-accent)', 'Added on the copy'], ['var(--nexa-link)', 'Rescheduled']].map(([c, t]) => `<span><i class="fi-sw" style="--c:${c}"></i>${t}</span>`).join('')
  run(); play()
}

$('rc-cands').onclick = ev => {
  const b = ev.target.closest('button'); if (!b || b.disabled) return
  if (comparing()) { if (b.dataset.start != null) cmpStart = +b.dataset.start; else { pickedRow = +b.dataset.c; cmpSet = null; $('rc-rank')._k = null } render(); return }
  if (b.dataset.c == null) return
  const k = +b.dataset.c; const i = P.findIndex(p => p.c === k && p.what !== 'gen' && p.what !== 'combine' && p.what !== 'cluster'); jump(i >= 0 ? i : 0) }
$('fi-rail').onclick = ev => { const b = ev.target.closest('button'); if (!b) return
  if (comparing() && b.dataset.s != null) { cmpSet = +b.dataset.s; render(); return }
  if (b.dataset.p != null) jump(+b.dataset.p + 1) }
$('rc-cmp').onclick = ev => { const b = ev.target.closest('button[data-replay]'); if (b) { const c = +b.dataset.replay; const keep = pickedRow; jump(P.findIndex(p => p.c === c && p.what === 'feas')); pickedRow = keep; play() } }
$('rc-board').onclick = ev => { const li = ev.target.closest('li[data-c]'); if (li) jump(P.findIndex(p => p.c === +li.dataset.c && p.what === 'score')) }
$('rc-rank').onclick = ev => { const tr = ev.target.closest('tr[data-c]'); if (tr) { pickedRow = +tr.dataset.c; cmpSet = null; cmpStart = null; $('rc-rank')._k = null; render(); if (comparing()) $('fi-stage').scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' }) } }
$('rc-worst').onclick = ev => { const tr = ev.target.closest('tr[data-p]'); if (tr) { const keep = pickedRow; jump(+tr.dataset.p); pickedRow = keep; $('fi-stage').scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' }) } }
$('rc-plug').onchange = ev => { const id = ev.target.dataset.plug; if (!id) return; ev.target.checked ? off.delete(id) : off.add(id); run(); jump(P.length - 1) }
$('fi-play').onclick = () => playing ? (stop(), render()) : play()
$('fi-skip').onclick = () => { jump(P.length - 1); $('fi-findings').scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'nearest' }) }
$('fi-back').onclick = () => jump(at - 1)
$('fi-fwd').onclick = () => jump(at + 1)
$('fi-time').oninput = ev => jump(+ev.target.value)
$('rc-src').onchange = load
$('rc-mode').onchange = () => { run(); jump(P.length - 1) }
new ResizeObserver(() => R && render()).observe($('fi-scene'))
load()
})()
