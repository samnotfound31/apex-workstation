const root = '/api/v1/ai/executions';
const terminalStatuses = new Set(['completed', 'partial', 'failed', 'cancelled', 'timed_out']);
const operationalEvents = [
  'execution_started', 'discovery', 'planning', 'subagent_created', 'agent_status', 'agent_message',
  'tool_finished', 'inference', 'tool_started', 'tool_error', 'data_retrieved', 'retry', 'correction',
];
const pretty = value => value.replaceAll('_', ' ');
const date = value => new Date(value).toLocaleString();
const byId = id => document.getElementById(id);

function add(parent, tag, text) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  parent.append(element);
  return element;
}

async function api(path, options) {
  const response = await fetch(path, {cache: 'no-store', ...options});
  const body = await response.json();
  if (!response.ok) {
    const error = new Error(typeof body.detail === 'string' ? body.detail : 'APEX AI request failed.');
    error.status = response.status;
    throw error;
  }
  return body;
}

function disclosure(parent, title) {
  const node = add(parent, 'details');
  add(node, 'summary', title);
  return node;
}

function chart(parent, spec) {
  const box = add(parent, 'figure');
  box.className = 'railChart';
  const titles = {normalized:'Performance from first common close', price:'Closing price', drawdown:'Drawdown from running peak'};
  add(box,'strong',titles[spec.mode] + (spec.unit ? ' · '+spec.unit : ''));
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 400 192');
  box.append(svg);
  function shape(tag, attrs, label) {
    const el = document.createElementNS(svg.namespaceURI,tag);
    for (const [key,value] of Object.entries(attrs)) el.setAttribute(key,value);
    if (label) el.textContent = label;
    svg.append(el);
  }
  const times = spec.lines[0].points.map(p=>Date.parse(p[0]));
  let min=Infinity,max=-Infinity;
  for (const line of spec.lines) for (const [,v] of line.points) {
    min=Math.min(min,v); max=Math.max(max,v);
  }
  const x=i=>62+330*(times[i]-times[0])/(times.at(-1)-times[0]);
  const y=v=>max===min?84:156-144*(v-min)/(max-min);
  const font={fill:'currentColor','font-size':12};
  for(let i=0;i<=(max===min?0:3);i++){
    const value=min+(max-min)*i/3;
    shape('line',{x1:62,x2:392,y1:y(value),y2:y(value),stroke:'var(--border)'});
    shape('text',{...font,x:56,y:y(value)+4,'text-anchor':'end'},String(+value.toPrecision(5)));
  }
  for(const i of [0,times.length-1]){
    shape('text',{...font,x:x(i),y:182,'text-anchor':i?'end':'start'},new Date(times[i]).toISOString().slice(0,times.at(-1)-times[0]<86400000?16:10));
  }
  spec.lines.forEach((line,i)=>{
    const color=['var(--ink)','#0d9488','#db7440','#cc5285','#337cba'][i%5];
    shape('polyline',{points:line.points.map((p,j)=>x(j)+','+y(p[1])).join(' '),fill:'none',stroke:color,'stroke-width':2});
    const legend=add(box,'span','● '+line.symbol+'  '+line.points.at(-1)[1].toLocaleString(undefined,{maximumFractionDigits:4})+' '+spec.unit+'  ');
    legend.style.color=color;
  });
  add(box,'p',times.length+' observations · UTC');
}

function renderComponents(parent,result){
  const refs=new Set(result.analysis.evidence.map(e=>e.reference.id));
  const metric=m=>m?.type==='metric' && refs.has(m.evidence_id) && Number.isFinite(m.value)
    && [m.label,m.asset,m.unit].every(x=>typeof x==='string');
  const format=m=>m.value.toLocaleString(undefined,m.unit==='%'?{maximumFractionDigits:3}:{maximumSignificantDigits:6})+(m.unit==='%'?'%':' '+m.unit);
  let cards;
  for(const c of result.components || []){
    if(metric(c)){
      cards ||= add(parent,'div');
      cards.className='railCards';
      const card=add(cards,'div');
      add(card,'small',c.asset+' · '+c.label);
      add(card,'strong',format(c));
    } else if(c.type==='comparison' && Array.isArray(c.rows) && c.rows.every(metric)){
      const wrapper=add(parent,'div');
      wrapper.className='railTable';
      const table=add(wrapper,'table');
      const header=add(table,'tr');
      for(const title of ['Instrument','Metric','Value']) add(header,'th',title);
      for(const row of c.rows){
        const tr=add(table,'tr');
        for(const text of [row.asset,row.label,format(row)]) add(tr,'td',text);
      }
    } else if(c.type==='chart' && ['price','normalized','drawdown'].includes(c.mode)
        && typeof c.unit==='string' && Array.isArray(c.lines) && c.lines.length
        && c.lines.every(l=>refs.has(l.evidence_id) && typeof l.symbol==='string' && Array.isArray(l.points)
          && l.points.length>=2 && l.points.length===c.lines[0].points.length
          && l.points.every((p,i)=>Array.isArray(p) && Number.isFinite(p[1]) && Number.isFinite(Date.parse(p[0]))
            && p[0]===c.lines[0].points[i][0] && (!i || Date.parse(p[0])>Date.parse(l.points[i-1][0]))))){
      chart(parent,c);
    } else if(c.type==='timeline' && refs.has(c.evidence_id) && Array.isArray(c.articles)){
      add(parent,'h3','News timeline');
      for(const a of c.articles){
        if(!Number.isFinite(Date.parse(a.published_at)) || !/^https?:\/\//i.test(a.url)) continue;
        add(parent,'small',date(a.published_at)+' · '+a.publisher);
        const link=add(add(parent,'p'),'a',a.headline);
        link.href=a.url; link.target='_blank'; link.rel='noopener noreferrer';
      }
    }
  }
}

function traceEvent(container,agents,event){
  if(!event.agent_id) return;
  let agent=agents.get(event.agent_id);
  if(!agent){
    const panel=disclosure(container,'');
    if(event.parent_id) panel.className='child';
    agent={panel,name:event.role || (event.parent_id?'Specialist':'Orchestrator'),calls:new Map(),log:add(panel,'ol')};
    agents.set(event.agent_id,agent);
    if(event.task) panel.insertBefore(document.createElement('p'),agent.log).textContent=event.task;
    const role=id=>agents.get(id)?.name || id.slice(0,8);
    if(event.parent_id) panel.insertBefore(document.createElement('small'),agent.log).textContent=
      'Under '+role(event.parent_id)+(event.dependencies?.length?' · Depends on '+event.dependencies.map(role).join(', '):'');
  }
  if(event.status) agent.status=event.status;
  if(event.kind==='tool_started') agent.calls.set(event.call_id || event.sequence,event.tool);
  if(event.kind==='tool_finished'){
    const id=event.call_id || [...agent.calls].find(([,name])=>name===event.tool)?.[0];
    agent.calls.delete(id);
  }
  if(terminalStatuses.has(agent.status)) agent.calls.clear();
  agent.panel.firstChild.textContent=[agent.name,agent.status,...agent.calls.values()].filter(Boolean).map(pretty).join(' · ');
  const info=[new Date(event.at).toLocaleTimeString(),event.message,event.tool,event.code,
    event.cache_status==='snapshot'?'dataset reused':event.cache_status,event.duration_ms!=null?event.duration_ms+' ms':null];
  const entry=add(agent.log,'li',info.filter(Boolean).map(pretty).join(' · '));
  if(['correction','retry','tool_error'].includes(event.kind)) entry.className='problem';
}
function renderAnalysis(container, result) {
  const analysis=result.analysis;
  add(container, 'h3', 'Executive summary');
  add(container, 'p', analysis.summary);
  renderComponents(container,result);
  const evidence = new Map(analysis.evidence.map((record, index) => [record.reference.id, {record, index: index + 1}]));
  if (analysis.findings.length) {
    add(container,'h3','Key findings');
    const list = add(container, 'ul');
    for (const finding of analysis.findings) {
      const refs = finding.evidence_ids.map(id => evidence.get(id)?.index).filter(Boolean);
      add(list, 'li', `${finding.kind[0].toUpperCase()}${finding.kind.slice(1)} · ${finding.statement}${refs.length ? ` [${refs.join(', ')}]` : ''}`);
    }
  }
  for (const [label, items] of [['Incomplete tasks', analysis.missing_tasks || []], ['Limitations', analysis.limitations], ['Open questions', analysis.unresolved_questions.filter(q=>!/^none[.]?$/i.test(q))]]) {
    if (!items.length) continue;
    const list = add(disclosure(container,label), 'ul');
    for (const item of items) add(list, 'li', item);
  }
  const methods=[...new Set(analysis.evidence.map(e=>e.data?.method).filter(Boolean))];
  if(methods.length){
    const methodology=disclosure(container,'Methodology');
    methods.forEach(m=>add(methodology,'p',m));
  }
  add(disclosure(container,'Inspect JSON'),'pre',JSON.stringify(result,null,2));
  if (!evidence.size) return;
  const details = add(container, 'details');
  add(details, 'summary', 'Sources and tool results');
  const list = add(details, 'ol');
  for (const {record} of evidence.values()) {
    const item = add(list, 'li');
    add(item, 'strong', pretty(record.reference.tool));
    for (const source of record.reference.sources) {
      const freshness = source.upstream_stale || source.cache_status === 'stale' ? ' · stale snapshot' : '';
      add(item, 'p', `${source.provider}${source.as_of ? ' · Data as of ' + date(source.as_of) : ''} · Retrieved ${date(source.retrieved_at)}${freshness}`);
    }
    for (const article of record.data?.articles ?? []) {
      let url;
      try { url = new URL(article.url); } catch { continue; }
      if (!['https:', 'http:'].includes(url.protocol)) continue;
      const link = add(add(item, 'p'), 'a', article.headline);
      link.href = url.href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
    }
    const raw = add(item, 'details');
    add(raw, 'summary', 'Tool result');
    add(raw, 'pre', JSON.stringify(record.data, null, 2));
  }
}

export function initializeResearch(workstation, searchInstruments) {
  const dialog = byId('researchDialog');
  const form = byId('researchForm');
  const prompt = byId('researchPrompt');
  const submit = byId('researchSubmit');
  const cancel = byId('researchCancel');
  const status = byId('researchStatus');
  const answer = byId('researchAnswer');
  const progress = byId('researchProgress');
  const events = byId('researchEvents');
  let active = null;
  let stream;
  let polling;
  let submitting = false;

  const discovered = new Set();
  const used = new Set();
  const runInstruments = byId('runInstruments');
  function recordSymbols(found = [], analyzed = []) {
    for (const symbol of found) discovered.add(symbol);
    for (const symbol of analyzed) used.add(symbol);
    runInstruments.replaceChildren();
    if (used.size) {
      add(runInstruments, 'strong', 'Used');
      for (const symbol of used) add(runInstruments, 'span', symbol);
    }
    if (discovered.size) {
      const details = disclosure(runInstruments, 'Discovered listings · '+discovered.size);
      add(details, 'p', [...discovered].join(' · '));
    }
  }

  function render(result) {
    recordSymbols(result.discovered_symbols, result.used_symbols);
    status.textContent = `Execution ${pretty(result.status)}.`;
    if(result.finished_at) clock(Date.parse(result.finished_at));
    answer.replaceChildren();
    if (result.analysis) renderAnalysis(answer, result);
    if (!result.analysis && result.errors?.length) add(answer, 'p', result.errors.at(-1).message);
  }

  function settle() {
    clearInterval(timer);
    stream?.close();
    stream = null;
    clearTimeout(polling);
    active = null;
    submit.disabled = false;
    cancel.disabled = true;
    if(answer.childElementCount) progress.open=false;
    for(const agent of agents.values()){
      if(!terminalStatuses.has(agent.status)){
        agent.panel.firstChild.textContent=agent.name+' · last recorded '+(agent.status || 'activity');
      }
    }
  }

  async function readResult(id, failures = 0) {
    try {
      const result = await api(`${root}/${id}`);
      if (id !== active) return;
      render(result);
      if (terminalStatuses.has(result.status)) {
        settle();
        return;
      }
      polling = setTimeout(() => readResult(id), 1800);
    } catch (error) {
      if (id !== active) return;
      if (error.status && error.status < 500 && ![408, 429].includes(error.status)) {
        status.textContent = error.message;
        settle();
        return;
      }
      status.textContent = 'Connection interrupted. Reconnecting to this execution…';
      polling = setTimeout(() => readResult(id, failures + 1), Math.min(15000, 900 * 2 ** failures));
    }
  }

  function watch(id) {
    const source = new EventSource(`${root}/${id}/events`);
    stream = source;
    for (const name of operationalEvents) {
      source.addEventListener(name, ({data}) => {
        if (id !== active) return;
        const event = JSON.parse(data);
        const tool = event.tool ? ` · ${pretty(event.tool)}` : '';
        const cache = event.cache_status ? ` · ${event.cache_status}` : '';
        const detail = tool + cache;
        if (event.kind==='discovery') recordSymbols(event.symbols);
        if (event.kind==='data_retrieved' && event.symbols?.length) recordSymbols([],event.symbols);
        traceEvent(events,agents,event);
        status.textContent = event.message + detail;
      });
    }
    function loadFinalStatus() {
      source.close();
      if (id === active && stream === source) {
        stream = null;
        readResult(id);
      }
    }
    source.addEventListener('execution_finished', e=>{
      if(active===id) traceEvent(events,agents,JSON.parse(e.data));
      loadFinalStatus();
    });
    let interruptions=0;
    source.onopen=()=>{interruptions=0};
    source.onerror=()=>{
      if(id!==active) return;
      status.textContent='Reconnecting to execution…';
      if(source.readyState===EventSource.CLOSED || ++interruptions>=3) loadFinalStatus();
    };
  }

  const agents=new Map();
  let began, timer;
  function clock(end=Date.now()){
    const seconds=Math.max(0,Math.floor((end-began)/1000));
    byId('runTime').textContent=Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0');
  }
  const scope = byId('researchScope');
  const chips = byId('contextChips');
  const lookup = byId('instrumentLookup');
  const matches = byId('instrumentMatches');
  const custom = new Set();
  let searchTimer;
  function attached() {
    if (scope.value === 'selected') return [workstation().symbol];
    if (scope.value === 'watchlist') return workstation().saved;
    if (scope.value === 'custom') return [...custom];
    return [];
  }
  function contextChanged() {
    byId('customScope').hidden = scope.value !== 'custom';
    chips.replaceChildren();
    const symbols = attached();
    if (scope.value === 'watchlist' && !symbols.length) {
      chips.textContent = workstation().watchMode === 'loading' ? 'Loading watchlist…' : 'Your watchlist is empty.';
    }
    for (const symbol of symbols) {
      const chip = add(chips, 'button', symbol+' ×');
      chip.type = 'button';
      chip.setAttribute('aria-label', 'Remove '+symbol+' from research');
      chip.onclick = () => {
        custom.clear();
        for (const item of symbols) if (item !== symbol) custom.add(item);
        scope.value = 'custom';
        contextChanged();
        lookup.focus();
      };
    }
  }
  scope.onchange = contextChanged;
  document.addEventListener('instrumentchange', contextChanged);
  document.addEventListener('watchlistchange', contextChanged);
  lookup.onkeydown = event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      matches.querySelector('button')?.click();
    }
  };
  lookup.oninput = () => {
    clearTimeout(searchTimer);
    const query = lookup.value.trim();
    matches.textContent = query ? 'Searching…' : '';
    if (!query) return;
    searchTimer = setTimeout(async () => {
      try {
        const result = await searchInstruments(query);
        if (lookup.value.trim() !== query) return;
        matches.textContent = result.warning || (result.instruments.length ? '' : 'No matching instruments.');
        for (const asset of result.instruments) {
          const button = add(matches,'button',[asset.symbol,asset.name,asset.exchange].join(' · '));
          button.type = 'button';
          button.onclick = () => {
            if (custom.size >= 100) {
              matches.textContent = 'Attach up to 100 instruments.';
              return;
            }
            custom.add(asset.symbol);
            lookup.value = '';
            matches.replaceChildren();
            contextChanged();
            lookup.focus();
          };
        }
      } catch(error) {
        if (lookup.value.trim() === query) matches.textContent = error.message;
      }
    }, 350);
  };
  const grip=byId('railGrip');
  function resize(width){
    const px=Math.max(350,Math.min(width,innerWidth-435));
    document.documentElement.style.setProperty('--rail',px+'px');
    grip.setAttribute('aria-valuenow',px);
    window.dispatchEvent(new Event('resize'));
  }
  grip.onpointerdown=e=>grip.setPointerCapture(e.pointerId);
  grip.onpointermove=e=>{if(grip.hasPointerCapture(e.pointerId)) resize(innerWidth-e.clientX)};
  grip.onkeydown=e=>{
    if(['ArrowLeft','ArrowRight'].includes(e.key)){
      e.preventDefault();
      resize(dialog.offsetWidth+(e.key==='ArrowLeft'?24:-24));
    }
  };
  function toggle(open){
    dialog.hidden=!open;
    document.body.classList.toggle('researchOn',open);
    byId('openResearch').setAttribute('aria-expanded',String(open));
    contextChanged();
    if(open) prompt.focus(); else byId('openResearch').focus();
    window.dispatchEvent(new Event('resize'));
  }
  byId('openResearch').onclick=()=>toggle(dialog.hidden);
  byId('railClose').onclick=()=>toggle(false);
  byId('railExpand').onclick=e=>{
    const full=dialog.classList.toggle('railFull');
    e.currentTarget.textContent=full?'↙':'⤢';
    e.currentTarget.title=full?'Restore sidebar':'Expand research';
    e.currentTarget.setAttribute('aria-label',e.currentTarget.title);
    window.dispatchEvent(new Event('resize'));
  };
  dialog.onkeydown=e=>{
    if(e.key==='Escape') toggle(false);
    if((e.ctrlKey||e.metaKey)&&e.key==='Enter') form.requestSubmit();
  };
  for(const button of dialog.querySelectorAll('[data-query]')) button.onclick=()=>{
    prompt.value=button.dataset.query.replace('SYMBOL',workstation().symbol);
    prompt.focus();
  };
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (active || submitting) return;
    const message = prompt.value.trim();
    if (!message) {
      status.textContent = 'Enter a research question.';
      return;
    }
    const context = workstation();
    const body = {message, scope: scope.value};
    if (scope.value === 'custom' || scope.value === 'watchlist') {
      body.instruments = attached();
      if (!body.instruments.length || body.instruments.length > 100) {
        status.textContent = 'Choose between 1 and 100 instruments for this scope.';
        return;
      }
      if (scope.value === 'watchlist' && context.watchMode === 'local') {
        body.browser_watchlist = body.instruments;
      }
    } else {
      body.selected_symbol = context.symbol;
    }
    discovered.clear();
    used.clear();
    runInstruments.replaceChildren();
    submitting = true;
    agents.clear();
    byId('researchWelcome').hidden=true;
    byId('runQuestion').textContent=message;
    dialog.querySelector('.railScroll').scrollTop=0;
    began=Date.now();
    clock();
    timer=setInterval(clock,1000);
    submit.disabled = true;
    answer.replaceChildren();
    events.replaceChildren();
    progress.hidden = true;
    status.textContent = 'Starting research…';
    try {
      const result = await api(root, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      active = result.execution_id;
      if(result.created_at) began=Date.parse(result.created_at);
      progress.hidden = false;
      progress.open = true;
      cancel.disabled = false;
      watch(active);
    } catch (error) {
      status.textContent = error.message;
      settle();
    } finally {
      submitting = false;
    }
  });

  cancel.addEventListener('click', async () => {
    if (!active) return;
    const id = active;
    cancel.disabled = true;
    try {
      const result = await api(`${root}/${id}/cancel`, {method: 'POST'});
      if (active === id) {
        render(result);
        if(terminalStatuses.has(result.status)) settle();
      }
    } catch (error) {
      if (active !== id) return;
      status.textContent = error.message;
      cancel.disabled = false;
    }
  });
}
