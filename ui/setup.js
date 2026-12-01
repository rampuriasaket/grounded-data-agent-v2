/* Setup with AI Agent: start page (pick a connection, tables and write the brief) and the run page (the plan on the left, the chat on the right).
   PLAN ONLY: nothing here creates anything in the catalog. Uses the app's globals: api, esc, ui, toast. */
(function(){
const SU={refs:[],conns:[],tabs:[],runs:[],form:{conn:'',picked:[],brief:''},run:null,plan:null,msgs:[],live:null,busy:false,flash:new Set(),editing:null,started:{},max:10};
const q=s=>document.querySelector(s), E=s=>esc(s==null?'':s);
const chip=(t,c)=>`<span class="su-chip ${c||''}">${t}</span>`;
const short=(t,n)=>{ t=String(t==null?'':t); return t.length>n?t.slice(0,n-1)+'…':t; };
function refInfo(kind,id){
  const P=SU.plan||{};
  if(kind==='table'||kind==='column') return {kind,id,label:id};
  if(kind==='agent') return {kind,id,label:'the agent'};
  const sec={join:'joins',measure:'measures',filter:'filters',glossary:'glossary',sample:'samples',question:'questions'}[kind], it=((P[sec])||[]).find(x=>x.id===id);
  if(!it) return {kind,id,label:id};
  const label=kind==='join'?`${it.from} → ${it.to}`:kind==='measure'||kind==='filter'?it.name:kind==='glossary'?it.term:kind==='sample'?it.question:it.text;
  return {kind,id,label:short(label,48)};
}
const attached=(kind,id)=>SU.refs.some(r=>r.kind===kind&&r.id===id);
const disc=(kind,id)=>{ const on=attached(kind,id); return `<button class="su-disc ${on?'on':''}" data-su-ref="${E(kind)}|${E(id)}" title="${on?'Click to stop discussing this':'Reply to the agent about this'}">${on?'Discussing':'Discuss'}</button>`; };
const ron=(kind,id)=>attached(kind,id)?' su-ref-on':'';
const md=t=>E(t).replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/`([^`]+)`/g,'<span class="su-mono">$1</span>').replace(/^- /gm,'• ');
const root=()=>q('#su-root');

/* ───────── one screen: the plan (or saved plans) on the left, the setup form (or the chat) on the right, with a draggable divider ───────── */
function shell(){
  const saved=(()=>{ try{ return localStorage.getItem('gda-su-split')||''; }catch(e){ return ''; } })();
  root().innerHTML=`<div class="su-hd" id="su-hd"></div><div class="su-app" id="su-app" ${saved?`style="--su-l:${saved}"`:''}>
    <section class="su-pane"><div class="su-ph" id="su-lh"></div><div class="su-scroll" id="su-plan"></div></section>
    <div class="su-split" id="su-split" role="separator" aria-orientation="vertical" aria-label="Resize the panes" tabindex="0" title="Drag to resize, double-click to reset"></div>
    <section class="su-pane"><div class="su-ph" id="su-rh"></div><div class="su-rbody" id="su-rb"></div></section></div>`;
}
function resizeTo(pct){ const app=q('#su-app'); if(!app) return; pct=Math.max(28,Math.min(78,pct)); app.style.setProperty('--su-l',pct.toFixed(1)+'%'); try{ localStorage.setItem('gda-su-split',pct.toFixed(1)+'%'); }catch(e){} }
let dragging=false;
document.addEventListener('pointerdown',e=>{ if(e.target.closest&&e.target.closest('#su-split')){ dragging=true; e.preventDefault(); document.body.style.userSelect='none'; } });
document.addEventListener('pointermove',e=>{ if(!dragging) return; const app=q('#su-app'); if(!app) return; const r=app.getBoundingClientRect(); resizeTo((e.clientX-r.left)/r.width*100); });
document.addEventListener('pointerup',()=>{ if(dragging){ dragging=false; document.body.style.userSelect=''; } });
document.addEventListener('dblclick',e=>{ if(e.target.closest&&e.target.closest('#su-split')){ const app=q('#su-app'); if(app) app.style.removeProperty('--su-l'); try{ localStorage.removeItem('gda-su-split'); }catch(x){} } });
document.addEventListener('keydown',e=>{ if(e.target.id==='su-split'&&(e.key==='ArrowLeft'||e.key==='ArrowRight')){ const app=q('#su-app'), l=q('#su-plan'); const cur=l.parentElement.getBoundingClientRect().width/app.getBoundingClientRect().width*100; resizeTo(cur+(e.key==='ArrowLeft'?-3:3)); e.preventDefault(); } });

/* ───────── start (no plan open) ───────── */
async function start(){
  SU.run=null; shell(); q('#su-hd').innerHTML='<h2>Setup using AI Agent</h2><span class="su-tag">PLAN ONLY · nothing is created in the catalog</span>';
  q('#su-lh').innerHTML='<h3>Saved plans</h3>'; q('#su-rh').innerHTML='<h3>New plan</h3>';
  q('#su-plan').innerHTML='<div class="muted" style="padding:20px 0">Loading…</div>';
  try{ [SU.conns,SU.runs]=await Promise.all([api('/api/connections'),api('/api/setup/runs')]); }catch(e){ q('#su-plan').innerHTML=`<div class="alert">${E(e.message)}</div>`; return; }
  if(!SU.conns.find(c=>c.id===SU.form.conn)){ SU.form.conn=(SU.conns[0]||{}).id||''; SU.form.picked=[]; }
  await loadTables(); drawStart();
}
async function loadTables(){ SU.tabs=[]; if(!SU.form.conn) return; try{ SU.tabs=await api('/api/setup/connections/'+encodeURIComponent(SU.form.conn)+'/tables'); }catch(e){ toast('Could not list tables: '+e.message); } }
function optionsFor(kind){
  if(kind==='add'){ const have=Object.keys(SU.plan.tables); return {tabs:SU.avail.filter(t=>!have.includes(t.name)), full:Object.keys(SU.plan.tables).filter(t=>!SU.plan.dropped.includes(t)).length>=SU.max}; }
  return {tabs:SU.tabs.filter(t=>!SU.form.picked.includes(t.name)), full:SU.form.picked.length>=SU.max};
}
function pickList(inp){
  const kind=inp.dataset.suPicker, l=inp.closest('.su-pick').querySelector('.list'), w=inp.value.toLowerCase(), o=optionsFor(kind);
  const left=o.tabs.filter(t=>!w||t.name.toLowerCase().includes(w));
  l.innerHTML=o.full?`<div class="opt muted">At most ${SU.max} tables at a time.${kind==='add'?' Drop one to make room.':''}</div>`:left.slice(0,12).map(t=>`<div class="opt" data-su-opt="${E(t.name)}" data-su-for="${kind}"><span class="su-mono">${E(t.name)}</span><span class="muted">${t.kind}${t.rows!=null?' · '+t.rows+' rows':''}</span></div>`).join('')||'<div class="opt muted">No match.</div>';
  l.hidden=false;
}
function pickerHtml(kind,tagsHtml,placeholder){ return `<div class="su-pick"><div class="tags">${tagsHtml||''}<input data-su-picker="${kind}" placeholder="${E(placeholder)}" autocomplete="off"></div><div class="list" hidden></div></div>`; }
function drawStart(){
  const f=SU.form, ok=ui.admin&&f.conn&&f.picked.length&&f.brief.trim().length>0;
  q('#su-plan').innerHTML=SU.runs.length?`<div class="su-runs">${SU.runs.map(r=>`<div class="su-run"><a class="su-runlink" href="#/setup/${E(r.id)}"><span class="t">${E(r.title)}</span><span class="d">${new Date(r.updated_at*1000).toLocaleString()}</span></a><button class="btn sm ghost danger" data-su-del="${E(r.id)}" ${ui.admin?'':'disabled'}>Delete</button></div>`).join('')}</div>`:'<div class="su-empty">No plans yet.<br>Describe your agent on the right to create the first one.</div>';
  q('#su-rb').innerHTML=`<div class="su-form">${ui.admin?'':'<div class="banner">Turn on <b>Admin mode</b> (top right) to create or change a plan.</div>'}
     <div class="muted">Tell the agent what you want, which tables are involved and how they join. The more you write, the better the plan. It reads the tables (never the values of columns that may hold personal data) and drafts everything for you to review.</div>
     <div><label class="f">Connection</label><select id="su-conn">${SU.conns.map(c=>`<option value="${E(c.id)}" ${c.id===f.conn?'selected':''}>${E(c.name)} (${E(c.engine)})</option>`).join('')||'<option value="">No connections yet</option>'}</select></div>
     <div><label class="f">Tables <span class="muted">(up to ${SU.max}; ${f.picked.length} chosen)</span></label>${pickerHtml('start',f.picked.map(n=>`<span class="su-tagchip">${E(n)}<button data-su-rm="${E(n)}" title="remove">×</button></span>`).join(''),'Search tables')}</div>
     <div><label class="f">Brief</label><textarea id="su-brief" class="su-brief" placeholder="Write it like a note on the back of a napkin: what the agent is for, who asks, what each table is, how tables join, how key numbers are defined, what to ignore, what is sensitive.">${E(f.brief)}</textarea></div>
     <div><button class="btn primary" id="su-create" ${ok?'':'disabled'}>Create plan</button></div></div>`;
}

/* ───────── a plan is open ───────── */
async function open_(id){
  const again=SU.busy&&SU.run&&SU.run.id===id;      // the page was redrawn while the agent is working: keep what is on screen
  shell(); q('#su-plan').innerHTML='<div class="muted" style="padding:20px 0">Loading…</div>';
  if(!again){
    try{ SU.run=await api('/api/setup/runs/'+encodeURIComponent(id)); }catch(e){ q('#su-plan').innerHTML=`<div class="alert">${E(e.message)} <a href="#/setup">Back</a></div>`; return; }
    SU.plan=SU.run.plan; SU.msgs=SU.run.messages||[]; SU.live=null; SU.editing=null; SU.flash=new Set();
  }
  q('#su-hd').innerHTML=`<a class="btn sm" href="#/setup">← Setup</a><h2 id="su-title">${E(SU.plan.agent.name||SU.run.title)}</h2><span class="su-tag">PLAN ONLY · nothing is created in the catalog</span><span class="muted" id="su-state"></span>`;
  q('#su-lh').innerHTML=`<h3>Plan</h3><div class="su-counts" id="su-counts"></div><span style="flex:1"></span><button class="btn" id="su-approve" disabled title="Plan only for now: nothing is created yet">Approve and set up</button>`;
  q('#su-rh').innerHTML=`<h3>Setup agent</h3>${chip('plans first, you decide','acc')}`;
  q('#su-rb').innerHTML=`<div class="su-log" id="su-log"></div><div class="su-composer"><div class="su-refs" id="su-refs" hidden></div><form id="su-form"><textarea id="su-msg" rows="1" placeholder="Tell the agent what to change, add tables, or ask a question"></textarea><button class="btn primary" type="submit" id="su-send">Send</button></form><div class="k">Enter to send · Shift+Enter for a new line</div></div>`;
  SU.refs=again?SU.refs:[]; loadAvail(); drawPlan(); drawChat(); drawRefs(); busy(SU.busy);
  if(!again && !SU.msgs.length && !SU.started[id]){ SU.started[id]=true; send(''); }
}
function drawRefs(){
  const el=q('#su-refs'), m=q('#su-msg'); if(!el) return;
  SU.refs=SU.refs.map(r=>({...refInfo(r.kind,r.id)}));
  el.hidden=!SU.refs.length;
  el.innerHTML=SU.refs.length?`<span class="lab">Replying about</span>${SU.refs.map((r,i)=>`<span class="su-refchip"><b>${E(r.kind)}</b> ${E(r.label)}<button data-su-unref="${i}" title="Remove" aria-label="Stop discussing ${E(r.label)}">×</button></span>`).join('')}`:'';
  if(m) m.placeholder=SU.refs.length?(SU.refs.length===1?`What should change about ${SU.refs[0].label}?`:'What should change about these?'):'Tell the agent what to change, add tables, or ask a question';
}
async function loadAvail(){ SU.avail=[]; try{ SU.avail=await api('/api/setup/connections/'+encodeURIComponent(SU.run.connection_id)+'/tables'); }catch(e){} }
async function addTables(names){
  if(SU.busy) return;
  try{ const r=await api(`/api/setup/runs/${SU.run.id}/tables`,{method:'POST',body:{tables:names.map(n=>{ const x=SU.avail.find(y=>y.name===n)||{}; return {schema:x.schema||'main',name:n}; })}}); SU.plan=r.plan; (r.changed||[]).forEach(x=>SU.flash.add(x)); drawPlan(); }
  catch(e){ toast(e.message); return; }
  send(`I added ${names.length===1?'the table':'the tables'} ${names.join(', ')} to the plan. Study ${names.length===1?'it':'them'}, then update the joins and anything else that is affected.`);
}
function busy(b){ SU.busy=b; const s=q('#su-state'); if(s) s.innerHTML=b?'<span class="su-spin"></span> working':''; const t=q('#su-send'); if(t) t.disabled=b||!ui.admin; const m=q('#su-msg'); if(m) m.disabled=b; document.querySelectorAll('[data-su-q]').forEach(x=>x.disabled=b); const a=q('[data-su-picker="add"]'); if(a) a.disabled=b; }

const fl=id=>SU.flash.has(id)?' su-flash':'';
function dropBtn(kind,id,drop){ return `<button class="btn sm ghost" data-su-drop="${E(kind)}|${E(id)}" ${ui.admin?'':'disabled'}>${drop?'Keep':'Drop'}</button>`; }
function editable(path,value,label,rows){
  if(SU.editing&&SU.editing.path===path) return `<div class="su-edit"><textarea id="su-ed" rows="${rows||3}">${E(SU.editing.value)}</textarea><div style="margin-top:6px;display:flex;gap:6px"><button class="btn sm primary" data-su-save>Save</button><button class="btn sm" data-su-cancel>Cancel</button></div></div>`;
  return `${E(value)||'<span class="muted">(empty)</span>'} ${ui.admin?`<button class="btn sm ghost" data-su-edit="${E(path)}" title="${E(label||'Edit')}">Edit</button>`:''}`;
}
function synonymsHtml(t,c){
  const key=`${t}|${c.name}`;
  return `<div class="su-chips">${(c.synonyms||[]).map((s,i)=>`<span class="su-tagchip">${E(s)}${ui.admin?`<button data-su-syn-del="${E(key)}|${i}" title="remove">×</button>`:''}</span>`).join('')}${ui.admin?`<input class="su-synin" data-su-syn-add="${E(key)}" placeholder="add" style="width:78px;padding:2px 6px;font-size:12.5px">`:''}</div>`
   +Object.entries(c.valueSyn||{}).map(([v,l])=>`<div class="muted" style="font-size:12px">value ${E(v)}: ${l.map(E).join(', ')}</div>`).join('');
}
function tableHtml(t,drop){
  const st=`<span>${t.status==='studying'?(SU.busy?`<span class="su-spin"></span> ${chip('studying','acc')}`:chip('not studied')):t.status==='needs_answer'?chip('needs you','warn'):chip('ready','ok')}</span>`;
  const p=t.profile, cols=[...t.columns].sort((a,b)=>(b.important?1:0)-(a.important?1:0));
  const body=!p&&!t.columns.length?'<div class="su-tbody"><div class="su-ev">The table analyst has not looked at this table yet.</div></div>':`<div class="su-tbody">
    <dl class="su-kv"><dt>Description</dt><dd>${editable(`tables.${t.name}.description`,t.description,'Edit the description')}</dd>
      <dt>Kind</dt><dd>${t.kind?chip(E(t.kind)):'<span class="muted">(not set)</span>'} <span class="muted su-mono">${t.entity?'entity '+E(t.entity):''}</span></dd>
      <dt>Grain</dt><dd>${t.grain.length?t.grain.map(g=>chip(E(g),'acc')).join(' ')+' '+(t.grain_check?(t.grain_check.unique?chip('unique by query','ok'):chip('NOT unique','bad')):''):'<span class="muted">(not set)</span>'}</dd>
      ${p?`<dt>Size</dt><dd>${p.rows!=null?p.rows+' rows':'?'} · ${p.columns_total} columns${p.kind==='view'?' · a view':''}</dd>`:''}</dl>
    ${cols.length?`<div class="su-tw"><table class="su-cols"><tr><th>Column</th><th>Description</th><th>Also called</th></tr>${cols.map(c=>`<tr class="${c.important?'imp':''}${fl('c:'+t.name+'.'+c.name)}${ron('column',t.name+'.'+c.name)}"><td class="su-mono">${E(c.name)} ${c.pii==='suspect'||c.pii==='yes'?chip('withheld: personal data','bad'):c.pii==='no'?chip('cleared','ok'):''}</td><td>${editable(`tables.${t.name}.columns.${c.name}.desc`,c.desc,'Edit',2)} ${disc('column',t.name+'.'+c.name)}</td><td>${synonymsHtml(t.name,c)}</td></tr>`).join('')}</table></div>`:''}
    ${t.evidence.length?`<div class="su-ev">${t.evidence.map(E).join('<br>')}</div>`:''}</div>`;
  return `<details class="su-t${fl('t:'+t.name)}${ron('table',t.name)}${drop?' su-row drop':''}" ${t.status==='needs_answer'?'open':''}><summary><span class="cv">›</span><span class="nm">${E(t.name)}</span>${st}<span class="pv">${E(t.description)}</span><span class="by">${disc('table',t.name)}</span></summary>${body}<div style="padding:0 8px 10px 36px">${dropBtn('table',t.name,drop)}</div></details>`;
}
function rowHtml(kind,it,main,sub,side,extra){ const d=SU.plan.dropped.includes(it.id); return `<div class="su-row${d?' drop':''}${fl(it.id)}${ron(kind,it.id)}"><div class="main"><b><span class="su-id">${E(it.id)}</span>${main}</b><div class="sub">${sub}</div>${extra||''}</div><div class="side">${side||''}${disc(kind,it.id)}${dropBtn(kind,it.id,d)}</div></div>`; }
SU.closed=new Set((()=>{ try{ return JSON.parse(localStorage.getItem('gda-su-closed')||'[]'); }catch(e){ return []; } })());
const group=(title,by,inner,n)=>`<details class="su-group" data-su-g="${E(title)}" ${SU.closed.has(title)?'':'open'}><summary class="su-gl"><span class="car">›</span><h4>${title}</h4>${n!=null?`<span class="n">${n}</span>`:''}${by?`<span class="by">${by}</span>`:''}</summary>${inner}</details>`;
document.addEventListener('toggle',e=>{ const g=e.target; if(!g.dataset||!g.dataset.suG) return; if(g.open) SU.closed.delete(g.dataset.suG); else SU.closed.add(g.dataset.suG); try{ localStorage.setItem('gda-su-closed',JSON.stringify([...SU.closed])); }catch(x){} },true);
function drawPlan(){
  const el=q('#su-plan'); if(!el) return; const P=SU.plan, dr=new Set(P.dropped), open=P.questions.filter(x=>x.answer==null&&!dr.has(x.id)).length;
  const ti=q('#su-title'); if(ti&&P.agent.name) ti.textContent=P.agent.name;
  const c=q('#su-counts'); if(c) c.innerHTML=`<span><b>${Object.keys(P.tables).filter(t=>!dr.has(t)).length}</b> tables</span><span><b>${P.joins.filter(x=>!dr.has(x.id)).length}</b> joins</span><span><b>${P.measures.filter(x=>!dr.has(x.id)).length}</b> measures</span><span><b>${P.filters.filter(x=>!dr.has(x.id)).length}</b> filters</span>${P.questions.length?`<span><b>${open}</b> open questions</span>`:''}`;
  let h='';
  if(P.questions.length) h+=`<div class="su-qs${fl('questions')}">${P.questions.map(x=>`<div class="su-q ${x.answer!=null?'done':''}${fl(x.id)}${ron('question',x.id)}"><div><span class="su-id">${E(x.id)}</span>${E(x.text)}</div><div class="o">${x.answer!=null?chip('You chose: '+E(x.answer.text),'ok'):x.options.map((o,i)=>`<button class="btn sm ${i===0?'primary':''}" data-su-q="${E(x.id)}|${i}" ${ui.admin&&!SU.busy?'':'disabled'}>${E(o)}${i===0?' (recommended)':''}</button>`).join('')}${disc('question',x.id)}</div></div>`).join('')}</div>`;
  const a=P.agent;
  h+=`<div class="su-sum${fl('agent')}${ron('agent','agent')}"><div><b>${E(a.name)||'<span class="muted">Agent name not set yet</span>'}</b> ${ui.admin?`<button class="btn sm ghost" data-su-edit="agent.name">Edit</button>`:''} ${disc('agent','agent')}</div><div class="muted">${SU.editing&&SU.editing.path==='agent.purpose'?editable('agent.purpose',a.purpose):(E(a.purpose)||'Purpose not set yet.')+(ui.admin&&!(SU.editing&&SU.editing.path==='agent.purpose')?` <button class="btn sm ghost" data-su-edit="agent.purpose">Edit</button>`:'')}</div>${SU.editing&&SU.editing.path==='agent.name'?editable('agent.name',a.name,'',1):''}<div class="su-chips">${chip(E(a.model))}${a.tables.map(t=>chip(E(t))).join('')}</div></div>`;
  h+=group('Tables',Object.values(P.tables).filter(t=>t.status!=='studying').length+' of '+Object.keys(P.tables).length+' studied',(ui.admin?`<div style="margin:4px 0 8px">${pickerHtml('add','','Add tables from the connection')}</div>`:'')+Object.values(P.tables).map(t=>tableHtml(t,dr.has(t.name))).join(''),Object.keys(P.tables).length);
  if(P.joins.length) h+=group('Joins','joins planner',P.joins.map(j=>rowHtml('join',j,`${E(j.from)} → ${E(j.to)}`,`<span class="su-mono">${j.from_cols.map(E).join(', ')} = ${j.to_cols.map(E).join(', ')}</span> · ${E(j.card)}<br>${E(j.evidence)}`,chip(E(j.confidence),j.confidence==='high'?'ok':j.confidence==='medium'?'warn':'bad'))).join(''),P.joins.length);
  if(P.measures.length) h+=group('Measures','measures planner',P.measures.map(m=>rowHtml('measure',m,`<span class="su-mono">${E(m.name)}</span>`,E(m.desc)+(m.synonyms.length?`<br>also called: ${m.synonyms.map(E).join(', ')}`:''),chip('ran · '+E(m.check.ms)+' ms','ok'),`<details class="su-sql"><summary>SQL and result</summary><pre class="su-sql">${E(m.sql)}${m.check.rows?'\n\n-- result: '+E(JSON.stringify(m.check.rows)):''}</pre></details>`)).join(''),P.measures.length);
  if(P.filters.length) h+=group('Filters','filters',P.filters.map(f=>rowHtml('filter',f,`<span class="su-mono">${E(f.name)}</span> on <span class="su-mono">${E(f.table)}</span>`,`<span class="su-mono">${E(f.sql)}</span><br>${E(f.why||'')}${f.why?' · ':''}${E(f.evidence||'')}`,chip(E(f.kind),f.kind==='mandatory'?'acc':''))).join(''),P.filters.length);
  if(P.glossary.length) h+=group('Glossary','definitions planner',P.glossary.map(g=>rowHtml('glossary',g,E(g.term),E(g.def),chip('term'))).join(''),P.glossary.length);
  if(P.samples.length) h+=group('Sample questions','definitions planner',P.samples.map(s=>rowHtml('sample',s,E(s.question),`ran: ${E(s.check.rows)} row(s)`,chip('sample','acc'),`<details class="su-sql"><summary>SQL</summary><pre class="su-sql">${E(s.sql)}</pre></details>`)).join(''),P.samples.length);
  el.innerHTML=h||'<div class="su-empty">The plan builds here as the agents work.</div>';
  SU.flash=new Set();
  const ed=q('#su-ed'); if(ed){ ed.focus(); ed.setSelectionRange(ed.value.length,ed.value.length); }
}
function drawChat(){
  const L=q('#su-log'); if(!L) return; let h='';
  SU.msgs.forEach(m=>{
    if(m.role==='user') h+=`<div class="su-msg u"><small>You</small>${(m.refs&&m.refs.length)?`<div class="su-msgrefs">${m.refs.map(r=>`<span class="su-refchip static"><b>${E(r.kind)}</b> ${E(r.label)}</span>`).join('')}</div>`:''}${E(m.text)}</div>`;
    else { if(m.steps&&m.steps.length) h+=workHtml(m.steps,false,false); h+=`<div class="su-msg a ${m.error?'err':''}"><small>Setup agent</small>${md(m.text||'(no reply)')}</div>`; }
  });
  if(SU.live) h+=workHtml(SU.live.steps,true,true);
  L.innerHTML=h||'<div class="su-empty" style="padding:50px 10px">The conversation starts when the brief is sent.</div>'; L.scrollTop=L.scrollHeight;
}
function workHtml(steps,open,live){ return `<details class="su-work" ${open?'open':''}><summary>${live?'<span class="su-spin"></span> ':''}Agent activity · ${steps.length} update${steps.length===1?'':'s'}</summary>${steps.map(s=>`<div class="ln ${/^Could not/.test(s.text)?'err':''}"><b>${E(s.who)}</b> ${E(s.text)}</div>`).join('')}</details>`; }

/* ───────── talking to the agent ───────── */
async function send(message,withRefs){
  if(SU.busy) return; const shown=message||`Brief\n\n${SU.run.brief}\n\nTables: ${Object.keys(SU.plan.tables).join(', ')}`;
  const refs=withRefs?SU.refs.map(r=>({kind:r.kind,id:r.id,label:r.label})):[]; if(withRefs){ SU.refs=[]; drawRefs(); drawPlan(); }
  SU.msgs.push({role:'user',text:shown,...(refs.length?{refs}:{})}); SU.live={steps:[]}; busy(true); drawChat();
  let err=null, reply=null;
  try{
    const resp=await fetch(`/api/setup/runs/${SU.run.id}/chat`,{method:'POST',headers:{'Content-Type':'application/json',...(ui.admin?{'X-Admin':'1'}:{})},body:JSON.stringify({message,refs})});
    if(!resp.ok){ let d=''; try{ d=(await resp.json()).detail; }catch(e){} throw new Error(d||('HTTP '+resp.status)); }
    const reader=resp.body.getReader(), dec=new TextDecoder(); let buf='';
    for(;;){ const {done,value}=await reader.read(); if(done) break; buf+=dec.decode(value,{stream:true}); let i;
      while((i=buf.indexOf('\n\n'))>=0){ const chunk=buf.slice(0,i); buf=buf.slice(i+2); if(!chunk.startsWith('data: ')) continue; const ev=JSON.parse(chunk.slice(6));
        if(ev.type==='plan'){ SU.plan=ev.plan; (ev.changed||[]).forEach(x=>SU.flash.add(x)); drawPlan(); }
        else if(ev.type==='step'){ SU.live.steps.push(ev); drawChat(); }
        else if(ev.type==='message') reply=ev; else if(ev.type==='error') err=ev; } }
  }catch(e){ err={message:String(e.message||e)}; }
  const steps=SU.live?SU.live.steps:[]; SU.live=null;
  SU.msgs.push(err?{role:'assistant',text:'Stopped: '+err.message,error:true,steps}:{role:'assistant',text:(reply&&reply.text)||'',steps});
  busy(false); drawChat(); drawPlan(); const m=q('#su-msg'); if(m) m.focus();
}
async function patch(edits){ try{ const r=await api(`/api/setup/runs/${SU.run.id}/plan`,{method:'PATCH',body:{edits}}); SU.plan=r.plan; (r.changed||[]).forEach(i=>SU.flash.add(i)); drawPlan(); }catch(e){ toast(e.message); } }
async function answer(qid,i){
  const qq=SU.plan.questions.find(x=>x.id===qid); if(!qq) return;
  try{ const r=await api(`/api/setup/runs/${SU.run.id}/answer`,{method:'POST',body:{question_id:qid,option:i}}); SU.plan=r.plan; (r.changed||[]).forEach(x=>SU.flash.add(x)); drawPlan(); }catch(e){ toast(e.message); return; }
  send(`My answer to "${qq.text}": ${qq.options[i]}`);
}

/* ───────── events ───────── */
document.addEventListener('click',async e=>{
  if(!q('#su-root')) return; const t=e.target;
  const rm=t.closest('[data-su-rm]'); if(rm){ SU.form.picked=SU.form.picked.filter(x=>x!==rm.dataset.suRm); SU.form.brief=(q('#su-brief')||{}).value||''; drawStart(); return; }
  if(t.closest('#su-create')){ SU.form.brief=q('#su-brief').value; const tabs=SU.form.picked.map(n=>{ const x=SU.tabs.find(y=>y.name===n)||{}; return {schema:x.schema||'main',name:n}; });
    try{ const r=await api('/api/setup/runs',{method:'POST',body:{connection_id:SU.form.conn,tables:tabs,brief:SU.form.brief}}); SU.form.picked=[]; SU.form.brief=''; location.hash='#/setup/'+r.id; }catch(err){ toast(err.message); } return; }
  const del=t.closest('[data-su-del]'); if(del){ try{ await api('/api/setup/runs/'+del.dataset.suDel,{method:'DELETE'}); SU.runs=await api('/api/setup/runs'); drawStart(); }catch(err){ toast(err.message); } return; }
  const rf=t.closest('[data-su-ref]'); if(rf){ e.preventDefault(); const [kind,...rest]=rf.dataset.suRef.split('|'), id=rest.join('|'); const i=SU.refs.findIndex(r=>r.kind===kind&&r.id===id);
    if(i>=0) SU.refs.splice(i,1); else if(SU.refs.length<6) SU.refs.push(refInfo(kind,id)); else toast('Reply about up to 6 items at a time');
    drawPlan(); drawRefs(); if(i<0){ const m=q('#su-msg'); m&&!m.disabled&&m.focus(); } return; }
  const ur=t.closest('[data-su-unref]'); if(ur){ SU.refs.splice(+ur.dataset.suUnref,1); drawPlan(); drawRefs(); return; }
  const dr=t.closest('[data-su-drop]'); if(dr){ const [kind,id]=dr.dataset.suDrop.split('|'); patch([{op:SU.plan.dropped.includes(id)?'restore':'drop',kind,id}]); return; }
  const ed=t.closest('[data-su-edit]'); if(ed){ const path=ed.dataset.suEdit, parts=path.split('.'); let v=''; try{ v=parts[0]==='agent'?SU.plan.agent[parts[1]]:parts.length===3?SU.plan.tables[parts[1]][parts[2]]:SU.plan.tables[parts[1]].columns.find(c=>c.name===parts[3])[parts[4]]; }catch(x){} SU.editing={path,value:v||''}; drawPlan(); return; }
  if(t.closest('[data-su-cancel]')){ SU.editing=null; drawPlan(); return; }
  if(t.closest('[data-su-save]')){ const v=q('#su-ed').value, path=SU.editing.path; SU.editing=null; await patch([{op:'set',path,value:v}]); return; }
  const sd=t.closest('[data-su-syn-del]'); if(sd){ const [tb,col,i]=sd.dataset.suSynDel.split('|'); const c=SU.plan.tables[tb].columns.find(x=>x.name===col); patch([{op:'set',path:`tables.${tb}.columns.${col}.synonyms`,value:c.synonyms.filter((_,k)=>k!==+i)}]); return; }
  const qa=t.closest('[data-su-q]'); if(qa){ const [qid,i]=qa.dataset.suQ.split('|'); answer(qid,+i); return; }
});
document.addEventListener('change',async e=>{ if(e.target.id==='su-conn'){ SU.form.conn=e.target.value; SU.form.picked=[]; SU.form.brief=(q('#su-brief')||{}).value||''; await loadTables(); drawStart(); } });
document.addEventListener('input',e=>{
  const t=e.target; if(t.dataset&&t.dataset.suPicker) pickList(t);
  if(t.id==='su-brief'){ SU.form.brief=t.value; const b=q('#su-create'); if(b) b.disabled=!(ui.admin&&SU.form.conn&&SU.form.picked.length&&t.value.trim()); }
  if(t.id==='su-msg'){ t.style.height='auto'; t.style.height=Math.min(t.scrollHeight,140)+'px'; }
});
document.addEventListener('focusin',e=>{ if(e.target.dataset&&e.target.dataset.suPicker) pickList(e.target); });
document.addEventListener('focusout',e=>{ const t=e.target; if(t.dataset&&t.dataset.suPicker) setTimeout(()=>{ const l=t.closest('.su-pick')&&t.closest('.su-pick').querySelector('.list'); if(l) l.hidden=true; },180); });
document.addEventListener('mousedown',e=>{ const o=e.target.closest&&e.target.closest('[data-su-opt]'); if(!o) return; e.preventDefault(); const name=o.dataset.suOpt;
  if(o.dataset.suFor==='add'){ addTables([name]); return; }
  if(SU.form.picked.length<SU.max) SU.form.picked.push(name); SU.form.brief=(q('#su-brief')||{}).value||SU.form.brief; drawStart(); const i=q('[data-su-picker="start"]'); i&&i.focus(); },true);
document.addEventListener('keydown',e=>{
  const t=e.target;
  if(t.id==='su-msg'&&e.key==='Enter'&&!e.shiftKey&&!e.isComposing){ e.preventDefault(); const v=t.value.trim(); if(v&&!SU.busy&&ui.admin){ t.value=''; t.style.height='auto'; send(v,true); } }
  if(t.classList&&t.classList.contains('su-synin')&&e.key==='Enter'){ e.preventDefault(); const v=t.value.trim(); if(!v) return; const [tb,col]=t.dataset.suSynAdd.split('|'); const c=SU.plan.tables[tb].columns.find(x=>x.name===col); patch([{op:'set',path:`tables.${tb}.columns.${col}.synonyms`,value:[...(c.synonyms||[]),v]}]); }
});
document.addEventListener('submit',e=>{ if(e.target.id==='su-form'){ e.preventDefault(); const t=q('#su-msg'), v=t.value.trim(); if(v&&!SU.busy&&ui.admin){ t.value=''; t.style.height='auto'; send(v,true); } } });

window.SETUP={ mount(runId){ if(runId) open_(runId); else start(); } };
})();
