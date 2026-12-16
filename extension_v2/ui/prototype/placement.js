/**
 * Plays the mapping steps of /api/mapping in the order the algorithms ran. Each step adds or updates items,
 * links and labels by id; the page draws them and calculates nothing about the cluster. Grouping replicas
 * and summing CPU/RAM are display only. Measurements come after the algorithms and are labelled as such.
 */
const FORMAT = 1;
const COMPACT_ABOVE = 8; // above this many services, ones no workflow uses start hidden behind "Show all"
const $ = id => document.getElementById(id);
const esc = v => String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const colors = ['#225ada','#983bb4','#007d75','#a64913','#b52a5d','#4e5391'];
const paths = {
  cpu:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3',
  ram:'M2 6h20v12H2zM6 10v4m4-4v4m4-4v4m4-4v4M6 18v3m6-3v3m6-3v3',
  host:'M3 3h18v7H3zM3 14h18v7H3zM7 6.5h1M7 17.5h1',
  cube:'M12 2 2 7v10l10 5 10-5V7zM2 7l10 5 10-5M12 12v10'
};
const icon = (n,s=15) => `<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" aria-hidden="true"><path d="${paths[n]}"/></svg>`;
const count = (n,w) => n+' '+w+(n===1?'':'s');

let items, links, labels, pinned, showAll, response, unplaced;
const reset = () => { items=new Map(); links=new Map(); labels=new Map(); pinned=null; showAll=false;
  unplaced={id:'node:?', kind:'node', name:'Not on a known node', attrs:{}}; };
const of = kind => [...items.values()].filter(i => i.kind===kind);
const linksOf = (kind, end, id) => [...links.values()].filter(l => l.kind===kind && l[end]===id);
const label = (target, key) => labels.get(target)?.[key];

function progress(pct, title, sub, tone='var(--blue)'){
  $('pct').textContent=pct+'%'; $('dial').style.setProperty('--pct',pct+'%'); $('dial').style.setProperty('--tone',tone);
  $('state').textContent=title; $('summary').textContent=sub;
}
function samples(list){
  const sum=k=>list.length&&list.every(u=>Number.isFinite(u?.[k]))?list.reduce((t,u)=>t+u[k],0):null;
  const cpu=sum('nano'), ram=sum('bytes');
  const milli=cpu===null?'—':cpu>0&&cpu<1e5?'<0.1m':(cpu/1e6).toFixed(1)+'m';
  return `<div class="sample"><span title="CPU">${icon('cpu')}${esc(milli)}</span><span title="RAM working set">${icon('ram')}${ram===null?'—':(ram/1048576).toFixed(1)+' MiB'}</span></div>`;
}

// ---- applying a step: data only -------------------------------------------------------------
function apply(step){
  for(const it of step.items){
    const known=items.get(it.id);
    if(known) Object.assign(known.attrs, it.attrs||{}), known.name=it.name||known.name;
    else items.set(it.id, {...it, attrs:{...(it.attrs||{})}});
  }
  for(const l of step.links) links.set(l.id, {...l, attrs:{...(links.get(l.id)?.attrs||{}), ...(l.attrs||{})}});
  for(const lb of step.labels) labels.set(lb.target, {...(labels.get(lb.target)||{}), [lb.key]:lb});
}

// ---- drawing: reconcile the DOM with the data -----------------------------------------------
function tile(it, parent, cls){
  if(!it.el){
    it.el=document.createElement('button');
    it.el.className='tile '+cls;
    it.el.onmouseenter=()=>focusMap(it);
    it.el.onmouseleave=()=>focusMap(pinned);
    it.el.onclick=()=>select(pinned===it?null:it);
    it.fresh=true;
  }
  if(it.el.parentElement!==parent) parent.append(it.el);
  return it.el;
}
const badge = w => `<span class="badge" style="--c:${w.color}">W${w.n}</span>`;

function render(){
  const flows=of('workflow');
  flows.forEach((w,i)=>{ w.n=i+1; w.color=colors[i%colors.length]; });
  for(const w of flows){
    const el=tile(w,$('flows'),'flow');
    el.style.setProperty('--c',w.color);
    const a=w.attrs, uses=linksOf('uses','from',w.id);
    const source=a.source==='declared'?'Declared':a.source==='observed'&&a.requests!=null
      ?(a.enough===false?'Low evidence':'Trace candidate')+' · '+count(a.requests,'request'):'Saved';
    el.innerHTML=`<div class="row">${badge(w)}<small>${esc(source)}</small></div><strong>${esc(w.name)}</strong>
      <div class="routes">${uses.map(u=>'<span>'+esc(items.get(u.to)?.name||u.to)+'</span>').join('')}</div>
      <small>Linked pod usage</small><div class="usage">${samples(w.usage||[])}</div>`;
  }
  $('flows').querySelector('.empty')?.remove();
  if(!flows.length) $('flows').insertAdjacentHTML('beforeend',`<p class="empty">${esc(response?.emptyWorkflows||'No workflows yet')}</p>`);

  for(const s of of('service')){
    const el=tile(s,$('services'),'service');
    const users=linksOf('uses','to',s.id).map(l=>items.get(l.from)).filter(Boolean);
    const place=label(s.id,'placement'), conc=label(s.id,'concentration');
    const text=place?place.value+(conc&&conc.value!=='spread'?' · '+conc.value:''):'Placement not resolved';
    el.innerHTML=`<div class="row">${icon('cube',19)}<strong>${esc(s.name)}</strong></div>
      <small class="${conc?(conc.tone==='good'?'good':'warn'):''}" title="${esc(conc?.why||'')}">${esc(text)}</small>
      <span class="badges">${users.map(badge).join('')}</span>`;
    s.users=users;
  }

  const nodes=of('node');
  for(const n of [...nodes, unplaced]){
    n.box=n.box||document.createElement('section');
    n.box.className='node';
    const ready=n.attrs.ready;
    if(!n.box.firstChild) n.box.innerHTML=`<div class="row">${icon('host',17)}<span class="nm"></span><small></small></div><div class="usage"></div>`;
    n.box.querySelector('.nm').textContent=n.name+(n.attrs.controlPlane?' (control plane)':'');
    const st=n.box.querySelector('.row small');
    st.textContent=n===unplaced?'':ready?'Ready':ready===false?'Not ready':'Unknown';
    st.className=ready?'good':'warn';
    if(n.usage) n.box.querySelector('.usage').innerHTML=samples([n.usage]).replace('<div class="sample">','<div class="sample" title="Whole node, including system pods"><small class="scope">Node total</small>');
    if(!n.box.parentElement) $('nodes').append(n.box);
  }
  const pods=of('pod');
  const rows=new Map(); // display grouping: replicas of one workload on one node share a row
  for(const p of pods){
    const on=linksOf('runs-on','from',p.id)[0]?.to;
    const key=(on||'?')+'|'+(p.attrs.workload||p.id);
    rows.set(key,[...(rows.get(key)||[]),p]);
    p.node=on;
  }
  for(const group of rows.values()){
    const [lead,...rest]=group;
    const box=(items.get(lead.node)||unplaced).box;
    const el=tile(lead,box,'pod');
    lead.replicas=group;
    rest.forEach(p=>{ p.leader=lead; p.el?.remove(); });
    const ready=group.filter(p=>p.attrs.ready).length;
    const name=(lead.attrs.workload||lead.name).replace(/^Deployment\//,'')+(group.length>1?' ×'+group.length:'')+(group.length>1&&ready<group.length?' · '+ready+' ready':'');
    el.innerHTML=`<div class="row"><span><b class="${ready===group.length?'good':'warn'}">${ready===group.length?'✓':'!'}</b> <span class="name">${esc(name)}</span></span></div><div class="usage">${lead.attrs.usage||group.some(p=>p.usage)?samples(group.map(p=>p.usage)):''}</div>`;
  }
  unplaced.box.hidden=!unplaced.box.querySelector('.pod');
  for(const n of nodes) n.box.querySelector('.none')?.remove(), n.box.querySelector('.pod')||n.box.insertAdjacentHTML('beforeend','<small class="none">No pods of this application</small>');
  compact();
  requestAnimationFrame(draw);
}

function compact(){
  const services=of('service'), outside=services.filter(s=>!s.users?.length);
  const on=services.length>COMPACT_ABOVE&&outside.length>0&&of('workflow').length>0&&!showAll;
  for(const s of outside) s.el.hidden=on;
  const hidden=new Set(on?outside.map(s=>s.id):[]);
  for(const pod of of('pod')) if(pod.el&&!pod.leader){
    const by=(pod.replicas||[pod]).flatMap(r=>linksOf('selects','to',r.id)).map(l=>l.from);
    pod.el.hidden=by.length>0&&by.every(id=>hidden.has(id));
  }
  $('services').querySelector('.more')?.remove();
  if(on) $('services').insertAdjacentHTML('beforeend',`<small class="more">+${count(outside.length,'service')} outside workflows</small>`);
  $('clear').textContent=services.length>COMPACT_ABOVE&&outside.length&&showAll?'Workflows only':'Show all';
}

function visibleEl(it){ const t=it?.leader||it; return t?.el&&!t.el.hidden&&t.el.isConnected?t.el:null; }
function draw(){
  const svg=$('wires'), map=$('map').getBoundingClientRect();
  svg.replaceChildren();
  const drawn=new Set();
  for(const l of links.values()){
    if(l.kind!=='uses'&&l.kind!=='selects') continue;
    const from=items.get(l.from), to=items.get(l.to);
    const a=visibleEl(from), b=visibleEl(to);
    const key=(from?.leader||from)?.id+'>'+(to?.leader||to)?.id;
    l.paths=[];
    if(!a||!b||drawn.has(key)) continue;
    drawn.add(key);
    const ra=a.getBoundingClientRect(), rb=b.getBoundingClientRect();
    const x=ra.right-map.left, y=ra.top-map.top+ra.height/2, end=rb.left-map.left-(l.kind==='selects'?12:0), ty=rb.top-map.top+rb.height/2;
    const bend=(end-x)*.48, color=l.kind==='uses'?from.color:'#8da5bf';
    const path=document.createElementNS(svg.namespaceURI,'path');
    path.setAttribute('d',`M${x} ${y} C${x+bend} ${y} ${end-bend} ${ty} ${end} ${ty}`);
    path.setAttribute('fill','none'); path.setAttribute('stroke',color); path.setAttribute('stroke-width','2.1'); path.setAttribute('opacity','.65');
    if(l.fresh){ path.setAttribute('pathLength','1'); path.classList.add('trace'); l.fresh=false; }
    svg.append(path); l.paths.push(path); l.color=color;
  }
  focusMap(pinned);
}

// ---- focus and details ------------------------------------------------------------------------
function related(it){
  const set=new Set([it]);
  const add=id=>{ const x=items.get(id); if(x) set.add(x.leader||x); };
  if(it.kind==='workflow') for(const u of linksOf('uses','from',it.id)){ add(u.to); for(const s of linksOf('selects','from',u.to)) add(s.to); }
  if(it.kind==='service'){ linksOf('uses','to',it.id).forEach(l=>add(l.from)); linksOf('selects','from',it.id).forEach(l=>add(l.to)); }
  if(it.kind==='pod') for(const p of it.replicas||[it]) for(const s of linksOf('selects','to',p.id)){ add(s.from); linksOf('uses','to',s.from).forEach(l=>add(l.from)); }
  return set;
}
function focusMap(it){
  const on=it?related(it):null;
  for(const x of items.values()){ if(!x.el) continue; x.el.classList.toggle('muted',!!on&&!on.has(x)); x.el.classList.toggle('chosen',x===pinned); x.el.setAttribute('aria-pressed',x===pinned); }
  for(const l of links.values()) for(const p of l.paths||[]){
    const lit=!on||(on.has(items.get(l.from)?.leader||items.get(l.from))&&on.has(items.get(l.to)?.leader||items.get(l.to)));
    p.classList.toggle('muted',!lit); p.classList.toggle('active',!!it&&lit);
    p.setAttribute('stroke',it?.color&&lit?it.color:l.color);
  }
}
function details(it){
  if(!it){ $('info').innerHTML='<h2>Reading this map</h2><p>Each step on the right is one algorithm; the map shows only what it returned. Choose a workflow, service or pod to follow it.</p><p>— means unavailable.</p>'; return; }
  const lines=[];
  if(it.kind==='workflow'){
    for(const u of linksOf('uses','from',it.id)){ const r=label(u.id,'role'); lines.push((items.get(u.to)?.name||u.to)+' · '+(r?r.value:'role unknown')); if(r?.why) lines.push('  '+r.why); }
    for(const c of [...links.values()].filter(l=>l.kind==='calls'&&linksOf('uses','from',it.id).some(u=>u.to===l.from)))
      lines.push(items.get(c.from).name+' → '+items.get(c.to).name+(c.attrs.requests!=null?' · '+count(c.attrs.requests,'request'):''));
  }else if(it.kind==='service'){
    for(const lb of Object.values(labels.get(it.id)||{})) lines.push(lb.value+(lb.why?' · '+lb.why:''));
    lines.push(...(it.users||[]).map(w=>'W'+w.n+' · '+w.name), ...linksOf('selects','from',it.id).map(l=>items.get(l.to)?.name+' · '+(items.get(linksOf('runs-on','from',l.to)[0]?.to)?.name||'no node')));
  }else{
    for(const p of it.replicas||[it]) lines.push(p.name+(p.attrs.ready?'':' · not ready')+' · '+(p.attrs.phase||'phase unknown'));
    lines.push(it.attrs.workload||'Owner unknown');
    if(it.usage?.cpuTime) lines.push('Measured '+new Date(it.usage.cpuTime).toLocaleTimeString());
  }
  $('info').innerHTML='<h2>'+esc(it.name)+'</h2>'+lines.map(s=>'<p>'+esc(s)+'</p>').join('');
}
function select(it){ pinned=it; focusMap(it); details(it); }

// ---- activity: one row per algorithm, in the order it ran ---------------------------------------
function row(step){
  const el=document.createElement('div');
  el.className=step.status==='done'?'received':step.status==='running'?'running':'warn';
  const tag=step.kind==='algorithm'?'':step.kind==='measurement'?' <em>measurement</em>':' <em>record</em>';
  const io=step.status==='done'?[step.input,step.output].filter(Boolean).join(' → '):step.status==='blocked'?'Blocked: needs '+step.needs:step.error?.message||'';
  el.innerHTML=`<strong>${esc(step.algorithm)}</strong>${tag}<small>${esc(io)}</small>`;
  if(step.explain?.length){
    el.tabIndex=0; el.title='Show what it decided';
    el.onclick=()=>{ $('info').innerHTML='<h2>'+esc(step.algorithm)+'</h2>'+step.explain.map(s=>'<p>'+esc(s)+'</p>').join(''); };
  }
  return el;
}
async function settle(){
  if(matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const fresh=[...items.values()].filter(i=>i.fresh&&i.el);
  await Promise.allSettled(fresh.map((x,i)=>x.el.animate([{opacity:0},{opacity:1}],{duration:380,delay:i*200/Math.max(1,fresh.length),fill:'backwards',easing:'ease-out'}).finished));
  fresh.forEach(x=>x.fresh=false);
  await Promise.allSettled([...$('wires').getAnimations({subtree:true})].map(a=>a.finished));
}

async function measure(){
  const nodes=of('node');
  const step={algorithm:'Pod and node usage',kind:'measurement',status:'running',input:count(nodes.length,'node')};
  const el=row(step); $('log').append(el);
  let measured=0, failed=0;
  for(const n of nodes){
    const q=new URLSearchParams({namespace:response.namespace,cluster:response.clusterUid,node:n.name});
    const r=await window.api.get('/usage?'+q);
    if(!r.ok||!r.data?.ok){ failed++; continue; }
    n.usage=r.data.node;
    for(const p of of('pod')) if(p.node===n.id&&r.data.pods[p.name]){ p.usage=r.data.pods[p.name]; measured++; }
  }
  for(const w of of('workflow')){
    const pods=new Set();
    for(const u of linksOf('uses','from',w.id)) for(const s of linksOf('selects','from',u.to)) pods.add(items.get(s.to));
    w.usage=[...pods].filter(Boolean).map(p=>p.usage);
  }
  Object.assign(step, failed===nodes.length?{status:'failed',error:{message:'Usage is not available from this server'}}:{status:'done',output:count(measured,'pod')+' measured'});
  el.replaceWith(row(step));
  render();
  return failed<nodes.length;
}

async function scan(){
  $('scan').disabled=$('app').disabled=true;
  const namespace=$('app').value;
  reset();
  for(const id of ['flows','services','nodes','wires','log']) $(id).replaceChildren();
  details(null);
  progress(0,'Scanning','Reading the cluster and traces');
  try{
    const r=await window.api.get('/api/mapping'+(namespace?'?namespace='+encodeURIComponent(namespace):''));
    if(!r.ok||!r.data?.ok) throw new Error(r.data?.error?.message||r.error||'Mapping unavailable');
    response=r.data;
    if(response.format!==FORMAT) throw new Error('The server sends mapping format '+response.format+'; this page draws format '+FORMAT);
    $('app').replaceChildren(...response.applications.map(a=>new Option(a,a)));
    $('app').value=response.namespace;
    response.emptyWorkflows='No workflows in the last '+response.lookbackMinutes+' min of traces';
    const total=response.steps.length+1;
    for(const [i,step] of response.steps.entries()){
      progress(Math.round(100*i/total),step.algorithm,step.kind==='algorithm'?'Applying its output':'Applying');
      const el=row({...step,status:'running'}); $('log').append(el);
      if(step.status==='done'){
        apply(step);
        for(const l of step.links) links.get(l.id).fresh=true;
        render();
        await new Promise(requestAnimationFrame);
        await settle();
      }
      el.replaceWith(row(step));
      $('log').scrollTop=$('log').scrollHeight;
    }
    progress(Math.round(100*(total-1)/total),'Measuring','CPU and RAM, not an algorithm');
    const measured=await measure();
    const flows=of('workflow');
    if(flows.length>1) select(flows.reduce((a,b)=>(b.attrs.requests??-1)>(a.attrs.requests??-1)?b:a));
    const partial=response.steps.some(s=>s.status!=='done')||!measured;
    progress(100,partial?'Partial results':'Map updated',count(flows.length,'workflow')+' · '+count(of('pod').length,'pod'),partial?'#995308':'var(--green)');
  }catch(error){
    progress(0,'Scan incomplete',error.message,'#995308');
  }finally{
    $('stamp').textContent='Last scan '+new Date().toLocaleTimeString()+' · '+($('stamp').dataset.source||'Kubernetes and trace evidence');
    $('scan').disabled=false; $('app').disabled=!$('app').options.length;
  }
}
$('scan').onclick=$('app').onchange=scan;
$('clear').onclick=()=>{ if(of('service').length>COMPACT_ABOVE) showAll=!showAll; select(null); compact(); draw(); };
document.addEventListener('keydown',e=>{ if(e.key==='Escape') select(null); });
new ResizeObserver(()=>draw()).observe($('map'));
reset();
scan();
