/* ── Recent Skills Timeline: Skill-Centric Multi-App Matrix & Cherry-Pick ── */

let _recentWindow='7d'; // '24h' | '7d' | '8-30d' | 'all'
let _recentScope='active'; // 'active' | 'all'
let _recentAgent=''; // '' = all agents
let _recentKindFilter='all'; // 'all' | 'entity' | 'symlink'
let _recentLockCurrent=false; // false = all-apps matrix view; true = focus/lock current target dir
let _recentQuery='';
let _recentOnlyMissing=false;
let _recentCopyMode=(typeof localStorage!=='undefined'&&localStorage.getItem('sd-recent-copy-mode-v2')==='symlink')?'symlink':'copy';
let _recentSelected=new Set(); // skill_dir strings
let _recentCache={}; // key -> {data, ts}
let _recentLoading=false;
const RECENT_CACHE_TTL=60*1000;

const RECENT_WINDOWS={
  '24h':{days:1,minDays:0,label:'24h'},
  '7d':{days:7,minDays:0,label:'7 天'},
  '8-30d':{days:30,minDays:7,label:'8–30 天'},
  'all':{days:0,minDays:0,label:'全部'},
};

function invalidateRecentCache(){
  _recentCache={};
  _recentSelected.clear();
}

function _recentCacheKey(win,scope){
  return `${win}|${scope}`;
}

function _updateRecentBadge(data){
  const b=$('badge-recent');
  if(!b||!data?.counts)return;
  const n=data.counts.d7??data.counts.d30??0;
  b.textContent=n>0?String(n):'—';
  b.title=`最近 7 天新增/更新 ${data.counts.d7||0} 个 skill（8–30 天 ${data.counts.d8_30||0} 个）`;
}

async function _fetchRecentData(win=_recentWindow,scope=_recentScope,force=false){
  const key=_recentCacheKey(win,scope);
  const hit=_recentCache[key];
  if(!force&&hit&&(Date.now()-hit.ts)<RECENT_CACHE_TTL){
    _updateRecentBadge(hit.data);
    return hit.data;
  }
  const cfg=RECENT_WINDOWS[win]||RECENT_WINDOWS['7d'];
  const limit=win==='all'?2000:300;
  const url=`/api/recent-skills?days=${cfg.days}&min_days=${cfg.minDays}&scope=${encodeURIComponent(scope)}&limit=${limit}`;
  const r=await fetch(url);
  const d=await r.json();
  _recentCache[key]={data:d,ts:Date.now()};
  _updateRecentBadge(d);
  return d;
}

function preloadRecentSkills(){
  _fetchRecentData('7d','active',false).catch(()=>{});
}

function setRecentWindow(win){
  if(!RECENT_WINDOWS[win])win='7d';
  _recentWindow=win;
  _recentAgent='';
  _recentSelected.clear();
  renderRecentView();
}
function setRecentScope(scope){
  _recentScope=scope==='all'?'all':'active';
  _recentAgent='';
  _recentSelected.clear();
  renderRecentView();
}
function setRecentLockMode(locked){
  _recentLockCurrent=!!locked;
  if(!_recentLockCurrent){_recentOnlyMissing=false;_recentSelected.clear();}
  renderRecentView();
}
function setRecentKindFilter(kind){
  _recentKindFilter=['entity','symlink'].includes(kind)?kind:'all';
  renderRecentView();
}
function setRecentAgent(agent){
  _recentAgent=(_recentAgent===agent)?'':agent;
  renderRecentView();
}
function setRecentOnlyMissing(flag){
  _recentOnlyMissing=!!flag;
  renderRecentView();
}
function setRecentCopyMode(mode){
  _recentCopyMode=mode==='symlink'?'symlink':'copy';
  if(typeof localStorage!=='undefined')localStorage.setItem('sd-recent-copy-mode-v2',_recentCopyMode);
  renderRecentView();
}
function onRecentSearchInput(val){
  _recentQuery=String(val||'');
  renderRecentView({keepFocus:true});
}

function _formatRelativeTime(ts){
  if(!ts)return '';
  const diff=Math.max(0,Date.now()/1000-ts);
  if(diff<60)return '刚刚';
  if(diff<3600)return `${Math.floor(diff/60)} 分钟前`;
  if(diff<86400)return `${Math.floor(diff/3600)} 小时前`;
  const d=new Date(ts*1000);
  const pad=n=>String(n).padStart(2,'0');
  if(diff<2*86400)return `昨天 ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if(diff<7*86400)return `${Math.floor(diff/86400)} 天前`;
  return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`;
}

function _timeBucketLabel(ts,nowSec){
  const diff=Math.max(0,(nowSec||Date.now()/1000)-ts);
  if(diff<86400)return '24 小时内';
  if(diff<7*86400)return '2–7 天';
  if(diff<30*86400)return '8–30 天';
  return '30 天前';
}

function toggleRecentSelect(skillDir){
  if(_recentSelected.has(skillDir))_recentSelected.delete(skillDir);
  else _recentSelected.add(skillDir);
  renderRecentView();
}

async function syncRecentToApp(skillDir,name,targetDir,targetLabel,btn,overrideMode){
  const mode=overrideMode||_recentCopyMode;
  const oldText=btn?btn.textContent:'';
  if(btn){btn.disabled=true;btn.textContent='同步中…';}
  try{
    const body={src:skillDir,name,mode};
    if(targetDir)body.target=targetDir;
    const r=await fetch('/api/copy-skill',{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body),
    });
    const d=await r.json();
    if(!d.ok)throw new Error(d.error||'同步失败');
    _recentSelected.delete(skillDir);
    toast(`已${d.mode==='copy'?'独立复制':'软链接'} "${name}" 到 ${targetLabel||'当前目录'}`);
    invalidateRecentCache();
    invalidateTargetsCache();
    clearGlobalSearchCache();
    await loadData();
    await renderRecentView(true);
  }catch(e){
    toast(e.message||'同步失败','error');
    if(btn){btn.disabled=false;btn.textContent=oldText;}
  }
}

async function batchCherryPickRecent(){
  const key=_recentCacheKey(_recentWindow,_recentScope);
  const data=_recentCache[key]?.data;
  if(!data||!_recentSelected.size)return;
  const picks=(data.skills||[]).filter(s=>_recentSelected.has(s.skill_dir)&&!s.in_current);
  if(!picks.length){toast('没有可同步的 skill','error');return;}
  const cur=typeof _currentTargetObj==='function'?_currentTargetObj():{name:'当前目录',path:''};
  const modeLabel=_recentCopyMode==='copy'?'独立复制':'软链接';
  if(!confirm(`确认将选中的 ${picks.length} 个 skill 以「${modeLabel}」方式同步到「${cur.name}」？\n\n${picks.map(p=>p.name).join(', ')}`))return;
  let ok=0,fail=0;
  for(const item of picks){
    try{
      const r=await fetch('/api/copy-skill',{
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({src:item.skill_dir,name:item.name,mode:_recentCopyMode}),
      });
      const d=await r.json();
      d.ok?ok++:fail++;
    }catch{fail++;}
  }
  _recentSelected.clear();
  toast(`已同步 ${ok} 个到 ${cur.name}${fail?`，${fail} 个失败`:''}`);
  invalidateRecentCache();
  invalidateTargetsCache();
  clearGlobalSearchCache();
  await loadData();
  await renderRecentView(true);
}

function _renderAppMatrix(s,targetApps,curDir,locked){
  const locs=s.locations||[];
  const locByAgent=new Map();
  locs.forEach(l=>{
    const prev=locByAgent.get(l.agent);
    // Prefer entity over symlink when same agent has multiple roots
    if(!prev||(l.kind==='entity'&&prev.kind!=='entity'))locByAgent.set(l.agent,l);
  });
  const modeVerb=_recentCopyMode==='copy'?'复制':'软链';
  const shownAgents=new Set();
  const pills=[];

  // 1. Core user-root target apps (always visible for 1-click install / status glance)
  (targetApps||[]).forEach(app=>{
    shownAgents.add(app.agent);
    const loc=locByAgent.get(app.agent);
    const isLockedApp=locked&&curDir&&app.dir===curDir;
    const lockCls=isLockedApp?' is-locked':'';
    if(loc&&loc.kind==='entity'){
      pills.push(`<span class="app-pill is-entity${lockCls}" onclick="event.stopPropagation()" title="实体目录 · ${esc(loc.rel+'/'+s.name)}">✓ 📦 ${escapeHtml(app.agent)}</span>`);
    }else if(loc&&loc.kind==='symlink'){
      pills.push(`<button class="app-pill is-symlink${lockCls}" onclick="event.stopPropagation();syncRecentToApp('${esc(s.skill_dir)}','${esc(s.name)}','${esc(loc.dir)}','${esc(app.agent)}',this,'copy')" title="当前为软链接（${esc(loc.rel+'/'+s.name)}），点击一键转为独立实体复制">🔗 ${escapeHtml(app.agent)}</button>`);
    }else{
      pills.push(`<button class="app-pill is-missing${lockCls}" onclick="event.stopPropagation();syncRecentToApp('${esc(s.skill_dir)}','${esc(s.name)}','${esc(app.dir)}','${esc(app.agent)}',this)" title="未安装 · 点击以${modeVerb}方式同步到 ${esc(app.agent)} (${esc(app.rel)})">＋ ${escapeHtml(app.agent)}</button>`);
    }
  });

  // 2. Any extra installed agents not in top target_apps (e.g. builtin / plugin / project)
  locs.forEach(loc=>{
    if(shownAgents.has(loc.agent))return;
    shownAgents.add(loc.agent);
    if(loc.kind==='entity'){
      pills.push(`<span class="app-pill is-entity" onclick="event.stopPropagation()" title="实体目录 · ${esc(loc.rel+'/'+s.name)}">✓ 📦 ${escapeHtml(loc.agent)}</span>`);
    }else{
      pills.push(`<span class="app-pill is-symlink" onclick="event.stopPropagation()" title="软链接 · ${esc(loc.rel+'/'+s.name)}">🔗 ${escapeHtml(loc.agent)}</span>`);
    }
  });

  return pills.length?`<div class="app-matrix">${pills.join('')}</div>`:'';
}

async function renderRecentView(force=false){
  const opts=typeof force==='object'?force:{force:!!force};
  const el=$('recent-list');
  if(!el)return;
  const key=_recentCacheKey(_recentWindow,_recentScope);
  let data=_recentCache[key]?.data||null;

  if(opts.force||!data||(Date.now()-(_recentCache[key]?.ts||0))>=RECENT_CACHE_TTL){
    if(!data&&!_recentLoading){
      el.innerHTML='<div class="empty">正在统计各应用最近 skill…</div>';
    }
    _recentLoading=true;
    try{
      data=await _fetchRecentData(_recentWindow,_recentScope,!!opts.force);
    }catch(e){
      _recentLoading=false;
      el.innerHTML=`<div class="empty" style="color:var(--red)">加载失败：${escapeHtml(e.message||'')}</div>`;
      return;
    }
    _recentLoading=false;
  }

  const cur=typeof _currentTargetObj==='function'?_currentTargetObj():{name:'当前目录',rel:'',path:''};
  const counts=data.counts||{d1:0,d7:0,d8_30:0,d30:0,all:0};
  const d8_30=counts.d8_30??Math.max(0,(counts.d30||0)-(counts.d7||0));
  const allSkills=data.skills||[];
  const targetApps=data.target_apps||[];
  const q=_recentQuery.trim().toLowerCase();

  let filtered=allSkills;
  if(_recentAgent){
    filtered=filtered.filter(s=>(s.locations||[]).some(l=>l.agent===_recentAgent)||s.agent===_recentAgent);
  }
  if(_recentKindFilter==='entity'){
    filtered=filtered.filter(s=>(s.entity_count||0)>0);
  }else if(_recentKindFilter==='symlink'){
    filtered=filtered.filter(s=>(s.symlink_count||0)>0);
  }
  if(_recentLockCurrent&&_recentOnlyMissing){
    filtered=filtered.filter(s=>!s.in_current);
  }
  if(q){
    filtered=filtered.filter(s=>{
      const locStr=(s.locations||[]).map(l=>`${l.agent} ${l.rel}`).join(' ');
      return (`${s.name} ${s.description||''} ${s.agent||''} ${locStr}`).toLowerCase().includes(q);
    });
  }

  const nowSec=data.now||Date.now()/1000;
  const bucketOrder=['24 小时内','2–7 天','8–30 天','30 天前'];
  const grouped={};
  filtered.forEach(s=>{
    const b=_timeBucketLabel(s.mtime,nowSec);
    (grouped[b]=grouped[b]||[]).push(s);
  });

  const modeVerb=_recentCopyMode==='copy'?'复制':'软链';
  const selPicks=_recentLockCurrent?filtered.filter(s=>_recentSelected.has(s.skill_dir)&&!s.in_current):[];

  const targetBar=`<div class="skills-dir-bar">
    <div class="segmented-control" title="全部视角可直接点任意应用胶囊分发；锁定目录适合批量同步到单一应用">
      <button class="btn btn-sm ${!_recentLockCurrent?'btn-primary':''}" onclick="setRecentLockMode(false)">全部应用视角</button>
      <button class="btn btn-sm ${_recentLockCurrent?'btn-primary':''}" onclick="setRecentLockMode(true)">锁定 · ${escapeHtml(cur.name||'当前目录')}</button>
    </div>
    ${_recentLockCurrent&&cur.rel?`<span class="skills-dir-path" onclick="copyPath('${esc(cur.path||cur.rel)}')" title="点击复制目标路径">${escapeHtml(cur.rel)}</span>`:''}
    <button class="btn btn-sm" onclick="event.stopPropagation();toggleTargetDropdown()" title="切换锁定目标目录">切换目录</button>
    <span style="flex:1"></span>
    <span style="font-size:11px;color:var(--text-muted);display:inline-flex;align-items:center;gap:8px">
      <span title="独立实体目录">📦 实体</span>
      <span title="软链接（点击胶囊可一键转为实体复制）">🔗 软链</span>
    </span>
    <label style="font-size:11px;color:var(--text-muted);display:inline-flex;align-items:center;gap:5px">同步方式
      <select class="skills-sort" style="padding:3px 6px;font-size:11px" onchange="setRecentCopyMode(this.value)">
        <option value="copy" ${_recentCopyMode==='copy'?'selected':''}>📄 独立复制（推荐）</option>
        <option value="symlink" ${_recentCopyMode==='symlink'?'selected':''}>🔗 软链接</option>
      </select>
    </label>
  </div>`;

  const toolbar=`<div class="skills-toolbar">
    <div class="search-wrap skills-search-box">
      <input class="search" id="recent-search" value="${esc(_recentQuery)}" placeholder="筛选当前时间段 skill 名称、描述或应用…" oninput="onRecentSearchInput(this.value)">
    </div>
    <div class="segmented-control" title="点击直接查看对应时间段的 skill（无需手动往下划）">
      <button class="btn btn-sm ${_recentWindow==='24h'?'btn-primary':''}" onclick="setRecentWindow('24h')">24h (${counts.d1})</button>
      <button class="btn btn-sm ${_recentWindow==='7d'?'btn-primary':''}" onclick="setRecentWindow('7d')">7 天 (${counts.d7})</button>
      <button class="btn btn-sm ${_recentWindow==='8-30d'?'btn-primary':''}" onclick="setRecentWindow('8-30d')">8–30 天 (${d8_30})</button>
      <button class="btn btn-sm ${_recentWindow==='all'?'btn-primary':''}" onclick="setRecentWindow('all')">全部 (${counts.all})</button>
    </div>
    <div class="segmented-control" title="按实体 / 软链形态筛选">
      <button class="btn btn-sm ${_recentKindFilter==='all'?'btn-primary':''}" onclick="setRecentKindFilter('all')">全部形态</button>
      <button class="btn btn-sm ${_recentKindFilter==='entity'?'btn-primary':''}" onclick="setRecentKindFilter('entity')">📦 实体</button>
      <button class="btn btn-sm ${_recentKindFilter==='symlink'?'btn-primary':''}" onclick="setRecentKindFilter('symlink')">🔗 含软链</button>
    </div>
    <div class="segmented-control" title="可用+项目含各 Agent 活跃目录与 ~/projects 自建项目；全部含市场/缓存">
      <button class="btn btn-sm ${_recentScope==='active'?'btn-primary':''}" onclick="setRecentScope('active')">可用+项目</button>
      <button class="btn btn-sm ${_recentScope==='all'?'btn-primary':''}" onclick="setRecentScope('all')">全部含库存</button>
    </div>
    ${_recentLockCurrent?`<label style="font-size:11px;color:var(--text-dim);display:inline-flex;align-items:center;gap:4px;cursor:pointer;user-select:none;white-space:nowrap">
      <input type="checkbox" ${_recentOnlyMissing?'checked':''} onchange="setRecentOnlyMissing(this.checked)" style="cursor:pointer"> 仅看 ${escapeHtml(cur.name||'当前')} 未装
    </label>`:''}
    <button class="btn btn-sm" onclick="renderRecentView(true)" title="重新统计最新修改时间">🔄 刷新</button>
  </div>`;

  const agents=data.agents||[];
  const agentPills=agents.length>1?`<div class="recent-agent-pills">
    <button class="recent-pill${!_recentAgent?' active':''}" onclick="setRecentAgent('')">全部应用 <b>${allSkills.length}</b></button>
    ${agents.slice(0,12).map(a=>`<button class="recent-pill${_recentAgent===a.agent?' active':''}" onclick="setRecentAgent('${esc(a.agent)}')">${escapeHtml(a.agent)} <b>${a.count}</b></button>`).join('')}
  </div>`:'';

  const batchBar=selPicks.length?`<div class="skills-batch-bar">
    <span>已选 <strong>${selPicks.length}</strong> 个最近 skill → ${modeVerb}到 <strong>${escapeHtml(cur.name||'当前目录')}</strong></span>
    <span style="flex:1"></span>
    <button class="btn btn-sm btn-primary" onclick="batchCherryPickRecent()">＋ 批量${modeVerb} (${selPicks.length})</button>
    <button class="btn btn-sm" onclick="_recentSelected.clear();renderRecentView()">取消选择</button>
  </div>`:'';

  let bodyHtml='';
  if(!filtered.length){
    const expandHint=_recentWindow!=='all'
      ?`<div style="margin-top:10px;display:flex;gap:8px;justify-content:center;flex-wrap:wrap">
          ${_recentWindow==='24h'&&counts.d7>0?`<button class="btn btn-sm" onclick="setRecentWindow('7d')">查看 7 天 (${counts.d7})</button>`:''}
          ${_recentWindow!=='8-30d'&&d8_30>0?`<button class="btn btn-sm" onclick="setRecentWindow('8-30d')">查看 8–30 天 (${d8_30})</button>`:''}
          <button class="btn btn-sm btn-primary" onclick="setRecentWindow('all')">在全部 (${counts.all}) 中查看${q?' "'+escapeHtml(_recentQuery.trim())+'"':''}</button>
        </div>`
      :'';
    bodyHtml=`<div class="empty">当前条件下暂无匹配 skill${expandHint}</div>`;
  }else{
    if(q&&_recentWindow!=='all'){
      bodyHtml+=`<div class="notice-line"><span>当前仅在「${RECENT_WINDOWS[_recentWindow].label}」内匹配到 ${filtered.length} 个。</span><button class="btn btn-sm" onclick="setRecentWindow('all')">在全部 (${counts.all}) 中搜索</button></div>`;
    }
    bucketOrder.forEach(b=>{
      const items=grouped[b];
      if(!items||!items.length)return;
      bodyHtml+=`<div class="recent-group">
        <div class="recent-group-head">${b} <span>${items.length} 个</span></div>
        <div class="recent-list-card">
          ${items.map(s=>{
            const isSel=_recentSelected.has(s.skill_dir);
            const hasEntity=(s.entity_count||0)>0;
            const hasSym=(s.symlink_count||0)>0;
            const kindBadge=hasEntity&&hasSym
              ?`<span class="kind-pill is-entity" title="实体 ${s.entity_count} 处 · 软链 ${s.symlink_count} 处">📦 ${s.entity_count}实体 · 🔗 ${s.symlink_count}软链</span>`
              :hasEntity
              ?`<span class="kind-pill is-entity" title="独立实体目录（${s.entity_count} 处）">📦 实体${s.entity_count>1?' ×'+s.entity_count:''}</span>`
              :`<span class="kind-pill is-symlink" title="当前仅以软链接存在（${s.symlink_count} 处）">🔗 仅软链</span>`;

            let rightAction='';
            if(_recentLockCurrent){
              if(s.in_current&&s.in_current_kind==='symlink'){
                rightAction=`<button class="btn btn-sm" onclick="event.stopPropagation();syncRecentToApp('${esc(s.skill_dir)}','${esc(s.name)}','${esc(cur.path)}','${esc(cur.name)}',this,'copy')" title="将 ${esc(cur.name)} 中的软链转为实体复制">转为复制</button>`;
              }else if(s.in_current){
                rightAction=`<span class="recent-in-current">✓ ${escapeHtml(cur.name||'当前')}已有</span>`;
              }else{
                rightAction=`<button class="btn btn-sm btn-primary" onclick="event.stopPropagation();syncRecentToApp('${esc(s.skill_dir)}','${esc(s.name)}','${esc(cur.path)}','${esc(cur.name)}',this)">＋ ${modeVerb}到 ${escapeHtml(cur.name||'当前')}</button>`;
              }
            }

            const matrixHtml=_renderAppMatrix(s,targetApps,cur.path,_recentLockCurrent);
            return `<div class="recent-item${isSel?' selected':''}" onclick="if(event.target.type!=='checkbox'&&!event.target.closest('button'))showSkill('${esc(s.name)}','${esc(s.dir)}')">
              ${_recentLockCurrent?`<input type="checkbox" class="recent-item-check" ${isSel?'checked':''} ${s.in_current?'disabled title="已在当前锁定目录中"':''} onclick="event.stopPropagation()" onchange="toggleRecentSelect('${esc(s.skill_dir)}')">`:''}
              <div class="recent-item-main">
                <div class="recent-item-head">
                  <span class="recent-item-name">${escapeHtml(s.name)}</span>
                  ${kindBadge}
                  <span class="recent-time" title="${new Date(s.mtime*1000).toLocaleString('zh-CN')}">${_formatRelativeTime(s.mtime)}</span>
                </div>
                ${s.description?`<div class="recent-item-desc">${escapeHtml(s.description)}</div>`:''}
                ${matrixHtml}
              </div>
              ${rightAction?`<div class="recent-item-actions">${rightAction}</div>`:''}
            </div>`;
          }).join('')}
        </div>
      </div>`;
    });
  }

  const prevFocus=opts.keepFocus&&document.activeElement?.id==='recent-search';
  const selStart=prevFocus?document.activeElement.selectionStart:null;
  el.innerHTML=targetBar+toolbar+agentPills+batchBar+bodyHtml;
  if(prevFocus){
    const inp=$('recent-search');
    if(inp){inp.focus();if(selStart!==null)try{inp.setSelectionRange(selStart,selStart)}catch(e){}}
  }
}
