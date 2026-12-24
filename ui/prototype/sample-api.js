/* Prototype only: a made-up shop on 6 workers, to see how placement.html behaves at scale. Never real cluster data. */
(function () {
  const workers = Array.from({ length: 6 }, (_, i) => 'worker-' + (i + 1));
  const names = ['frontend', 'checkout', 'payment', 'cart', 'catalog', 'inventory', 'shipping', 'email',
    'recommendation-engine-with-a-very-long-service-name', 'auth', 'search', 'currency',
    'adservice', 'logging-agent', 'metrics-exporter', 'legacy-batch'];
  const replicas = [2, 3, 1, 2, 3, 1, 2, 1, 2, 3, 2, 1, 2, 1, 1, 2];
  const services = names.map((name, i) => {
    const pods = Array.from({ length: replicas[i] }, (_, k) => ({
      name: `${name}-7f9c${i}-${k}ab`, node: workers[(i + k * (i % 3 === 0 ? 0 : 2)) % 6],
      ready: !(i === 5 && k === 0) && !(i === 9 && k === 1), phase: 'Running', workload: 'Deployment/' + name,
    }));
    const perNode = {};
    pods.filter(p => p.ready).forEach(p => { perNode[p.node] = (perNode[p.node] || 0) + 1; });
    const ready = Object.values(perNode).reduce((a, b) => a + b, 0);
    const concentration = ready === 0 ? 'none' : ready === 1 ? 'single' : Object.keys(perNode).length === 1 ? 'concentrated' : 'spread';
    return { service: name, concentration, readyPerNode: perNode, pods };
  });
  const flows = [
    ['GET /', ['frontend', 'catalog', 'currency', 'recommendation-engine-with-a-very-long-service-name'], 40],
    ['POST /cart', ['frontend', 'cart', 'auth'], 47],
    ['POST /checkout', ['frontend', 'checkout', 'payment', 'shipping', 'email', 'cart', 'currency'], 90],
    ['GET /product/{id}', ['frontend', 'catalog', 'inventory', 'search'], 61],
    ['POST /login', ['auth'], 68],
    ['GET /search', ['search', 'catalog'], 75],
  ];
  const pods = services.flatMap(s => s.pods);
  const sample = () => ({ nano: 2e6 + Math.random() * 5e6, bytes: 5e7 + Math.random() * 2e8,
    cpuTime: new Date().toISOString(), memoryTime: new Date().toISOString() });
  const count = (n, w) => n + ' ' + w + (n === 1 ? '' : 's');
  const wid = op => 'workflow:' + op;
  const findings = { single: ['single point', 'warn', 'One ready replica: losing its node stops this service'],
    concentrated: ['single point', 'warn', 'All ready replicas share one node: losing it stops this service'],
    spread: ['spread', 'good', 'Ready replicas run on more than one node'], none: ['down', 'bad', 'No ready replica'] };
  const step = (algorithm, kind, input, output, parts) => ({ algorithm, kind, status: 'done', input, output,
    explain: [], items: [], links: [], labels: [], ...parts });
  const svc = name => ({ id: 'service:' + name, kind: 'service', name, attrs: {} });
  const mapping = () => ({ ok: true, format: 1, clusterUid: 'sample', namespace: 'sample-shop', applications: ['sample-shop'],
    lookbackMinutes: 60, steps: [
      step('Saved workflows', 'record', '0 saved workflows', '0 workflows in sample-shop', {}),
      step('Root-Span Grouping', 'algorithm', '381 traces', count(flows.length, 'workflow'), {
        items: flows.map(([op, used, requests]) => ({ id: wid(op), kind: 'workflow', name: op,
          attrs: { source: 'observed', entryService: used[0], requests, enough: true } })),
        explain: flows.map(([op, used, r]) => `${op}: ${r} requests entered at ${used[0]}`) }),
      step('Frequency Classification', 'algorithm', count(flows.length, 'workflow'),
        count(flows.reduce((t, f) => t + f[1].length, 0), 'candidate role'), {
        items: [...new Set(flows.flatMap(f => f[1]))].map(svc),
        links: flows.flatMap(([op, used, requests]) => used.map(s => ({ id: `uses:${wid(op)}>${s}`, kind: 'uses',
          from: wid(op), to: 'service:' + s, attrs: { requests } }))),
        labels: flows.flatMap(([op, used, requests]) => used.map(s => ({ target: `uses:${wid(op)}>${s}`, key: 'role',
          value: 'required (candidate)', tone: 'info', why: `${s} took part in ${requests} of ${requests} requests (100%)` }))),
        explain: ['Roles come from how often a service takes part: candidates, not validated'] }),
      step('Call-Graph Extraction', 'algorithm', count(flows.length, 'workflow'), '', (() => {
        const edges = {};
        flows.forEach(([, used, r]) => used.slice(1).forEach(s => { edges[used[0] + '>' + s] = (edges[used[0] + '>' + s] || 0) + r; }));
        return { output: count(Object.keys(edges).length, 'call'),
          links: Object.entries(edges).map(([k, r]) => { const [a, b] = k.split('>');
            return { id: 'calls:' + k, kind: 'calls', from: 'service:' + a, to: 'service:' + b, attrs: { requests: r } }; }),
          explain: Object.entries(edges).map(([k, r]) => k.replace('>', ' → ') + ': ' + r + ' requests') };
      })()),
      step('Selector-Based Service Resolution', 'algorithm', count(names.length, 'Service'),
        count(pods.length, 'pod') + ' · ' + count(workers.length, 'node'), {
        items: [...workers.map(n => ({ id: 'node:' + n, kind: 'node', name: n, attrs: { ready: true, controlPlane: false } })),
          ...names.map(svc),
          ...pods.map(p => ({ id: 'pod:' + p.name, kind: 'pod', name: p.name,
            attrs: { ready: p.ready, phase: p.phase, workload: p.workload, node: p.node } }))],
        links: [...pods.map(p => ({ id: 'runs-on:' + p.name, kind: 'runs-on', from: 'pod:' + p.name, to: 'node:' + p.node })),
          ...services.flatMap(s => s.pods.map(p => ({ id: `selects:${s.service}>${p.name}`, kind: 'selects',
            from: 'service:' + s.service, to: 'pod:' + p.name })))] }),
      step('Replica Concentration Analysis', 'algorithm', count(names.length, 'Service'),
        services.filter(s => s.concentration !== 'spread').length + ' of ' + count(names.length, 'Service') + ' not spread', {
        labels: services.flatMap(s => { const [value, tone, why] = findings[s.concentration];
          const ready = Object.values(s.readyPerNode).reduce((a, b) => a + b, 0);
          return [{ target: 'service:' + s.service, key: 'placement', tone, why,
                    value: `${ready}/${s.pods.length} ready · ${count(Object.keys(s.readyPerNode).length, 'node')}` },
                  { target: 'service:' + s.service, key: 'concentration', value, tone, why }]; }) }),
    ] });
  const answers = {
    '/api/mapping': mapping,
    '/usage': url => ({ ok: true, node: sample(), pods: Object.fromEntries(pods
      .filter(p => p.node === new URL(url, location.href).searchParams.get('node')).map(p => [p.name, sample()])) }),
  };
  window.api = {
    get: async url => {
      await new Promise(done => setTimeout(done, 250 + Math.random() * 300));
      const answer = answers[url.split('?')[0]];
      return answer ? { ok: true, data: answer(url) } : { ok: false, error: 'Not in sample' };
    },
  };
})();
