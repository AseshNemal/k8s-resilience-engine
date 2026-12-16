/*
 * Nexa variant switcher — framework-free.
 *   <div data-nexa-variant="a" data-label="List + detail">…</div>   (all variants should share one parent)
 *   <script src="variant-switcher.js"></script>
 * Keys 1–9 switch · S toggles side-by-side · ?variant=b (or 2) · ?compare=a,c
 * Dev/prototype only: do not ship to production.
 */
(function () {
  'use strict';
  var nodes = [].slice.call(document.querySelectorAll('[data-nexa-variant]'));
  if (nodes.length < 2) return;
  var ids = nodes.map(function (n, i) { return n.getAttribute('data-nexa-variant') || String(i + 1); });
  var labels = nodes.map(function (n, i) { return n.getAttribute('data-label') || 'Variant ' + (i + 1); });
  var parent = nodes[0].parentElement;
  var parentStyle = parent.getAttribute('style');
  var params = new URLSearchParams(location.search);
  var state = { active: 0, compare: null };

  function resolve(tok) { var i = ids.indexOf(tok); if (i >= 0) return i; var n = parseInt(tok, 10); return n >= 1 && n <= nodes.length ? n - 1 : -1; }
  var v = params.get('variant'); if (v && resolve(v) >= 0) state.active = resolve(v);
  var c = params.get('compare');
  if (c) { var list = c.split(',').map(resolve).filter(function (i) { return i >= 0; }); if (list.length > 1) state.compare = list; }

  var host = document.createElement('div');
  host.setAttribute('data-nexa-ignore', '');
  host.style.cssText = 'position:fixed;left:50%;bottom:12px;transform:translateX(-50%);z-index:2147483646';
  var root = host.attachShadow({ mode: 'open' });
  var style = document.createElement('style');
  style.textContent = '.bar{display:flex;gap:4px;align-items:center;padding:6px;border-radius:10px;background:#15171c;color:#e8eaf0;font:13px system-ui,sans-serif;box-shadow:0 8px 28px rgba(0,0,0,.4)}' +
    'button{min-height:28px;min-width:28px;padding:0 10px;border:1px solid #3a4254;border-radius:6px;background:#262c3a;color:#e8eaf0;font:inherit;cursor:pointer}' +
    'button[aria-pressed=true]{background:#4f7bff;border-color:#4f7bff;color:#fff}button:focus-visible{outline:2px solid #8fb0ff;outline-offset:1px}';
  var bar = document.createElement('div');
  bar.className = 'bar'; bar.setAttribute('role', 'toolbar'); bar.setAttribute('aria-label', 'Design variants');
  root.append(style, bar);

  var captions = [];
  function clearCaptions() { captions.forEach(function (n) { n.remove(); }); captions = []; }

  function render() {
    clearCaptions();
    var show = state.compare || [state.active];
    nodes.forEach(function (n, i) {
      var on = show.indexOf(i) >= 0;
      n.hidden = !on;
      if (on && state.compare) {
        var cap = document.createElement('div');
        cap.textContent = labels[i];
        cap.style.cssText = 'font:600 12px system-ui,sans-serif;color:#667;padding:0 0 6px';
        n.prepend(cap); captions.push(cap);
      }
    });
    if (state.compare) parent.style.cssText = (parentStyle || '') + ';display:grid;gap:24px;grid-template-columns:repeat(' + show.length + ',minmax(0,1fr));align-items:start';
    else if (parentStyle === null) parent.removeAttribute('style'); else parent.setAttribute('style', parentStyle);
    bar.textContent = '';
    nodes.forEach(function (n, i) {
      var b = document.createElement('button');
      b.textContent = (i + 1) + ' ' + labels[i];
      b.setAttribute('aria-pressed', String(!state.compare && i === state.active));
      b.addEventListener('click', function () { state.compare = null; state.active = i; render(); });
      bar.appendChild(b);
    });
    var s = document.createElement('button');
    s.textContent = 'Side by side'; s.setAttribute('aria-pressed', String(!!state.compare));
    s.addEventListener('click', toggleCompare);
    bar.appendChild(s);
    var q = new URLSearchParams(location.search);
    q.delete('variant'); q.delete('compare');
    if (state.compare) q.set('compare', state.compare.map(function (i) { return ids[i]; }).join(',')); else q.set('variant', ids[state.active]);
    history.replaceState(null, '', location.pathname + '?' + q.toString() + location.hash);
  }
  function toggleCompare() {
    state.compare = state.compare ? null : nodes.map(function (_, i) { return i; }).slice(0, 3);
    render();
  }
  document.addEventListener('keydown', function (e) {
    var t = e.target;
    if (e.metaKey || e.ctrlKey || e.altKey || (t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable))) return;
    var n = parseInt(e.key, 10);
    if (n >= 1 && n <= nodes.length) { state.compare = null; state.active = n - 1; render(); }
    else if (e.key === 's' || e.key === 'S') toggleCompare();
  });
  document.documentElement.appendChild(host);
  render();
  window.nexaVariants = { ids: ids, show: function (id) { var i = resolve(String(id)); if (i >= 0) { state.compare = null; state.active = i; render(); } }, compare: function (list) { state.compare = list.map(function (x) { return resolve(String(x)); }).filter(function (i) { return i >= 0; }); if (state.compare.length < 2) state.compare = null; render(); } };
})();
