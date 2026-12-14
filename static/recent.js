/* ── Recent Skills Timeline & Selective Cherry-Pick View ── */

let _recentDays=30; // 1 | 7 | 30 | 0 (all)
let _recentScope='active'; // 'active' | 'all'
let _recentAgent=''; // '' = all agents
let _recentQuery='';
let _recentOnlyMissing=false;
let _recentCopyMode=(typeof localStorage!=='undefined'&&localStorage.getItem('sd-recent-copy-mode')==='copy')?'copy':'symlink';
let _recentSelected=new Set(); // skill_dir strings
let _recentCache={}; // key -> {data, ts}
let _recentLoading=false;
const RECENT_CACHE_TTL=60*1000;

function invalidateRecentCache(){
  _recentCache={};
  _recentSelected.clear();
}

function _recentCacheKey(days,scope){
  return `${days}|${scope}`;
}

function _updateRecentBadge(data){
  const b=$('badge-recent');
  if(!b||!data?.counts)return;
  const n=data.counts.d7??data.counts.d30??0;
  b.textContent=n>0?String(n):'—';
  b.title=`最近 7 天新增/更新 ${data.counts.d7||0} 个 skill（30 天内 ${data.counts.d30||0} 个）`;
}

async function _fetchRecentData(days=_recentDays,scope=_recentScope,force=false){
  const key=_recentCacheKey(days,scope);
  const hit=_recentCache[key];
  if(!force&&hit&&(Date.now()-hit.ts)<RECENT_CACHE_TTL){
    _updateRecentBadge(hit.data);
    return hit.data;
  }
  const url=`/api/recent-skills?days=${days}&scope=${encodeURIComponent(scope)}&limit=150`;
  const r=await fetch(url);
  const d=await r.json();
  _recentCache[key]={data:d,ts:Date.now()};
  _updateRecentBadge(d);
  return d;
}

function preloadRecentSkills(){
  _fetchRecentData(30,'active',false).catch(()=>{});
}

function setRecentDays(days){
  _recentDays=days;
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
function setRecentAgent(agent){
  _recentAgent=(_recentAgent===agent)?'':agent;
  renderRecentView();
}
function setRecentOnlyMissing(flag){
  _recentOnlyMissing=!!flag;
  renderRecentView();
}
function setRecentCopyMode(mode){
  _recentCopyMode=mode==='copy'?'copy':'symlink';
  if(typeof localStorage!=='undefined')localStorage.setItem('sd-recent-copy-mode',_recentCopyMode);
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

function _timeBucketLabel(ts){
  const now=new Date();
  const startToday=new Date(now.getFullYear(),now.getMonth(),now.getDate()).getTime()/1000;
  if(ts>=startToday)return '今天';
  if(ts>=startToday-86400)return '昨天';
  if(ts>=startToday-7*86400)return '最近 7 天';
  if(ts>=startToday-30*86400)return '最近 30 天';
  return '更早';
}

function toggleRecentSelect(skillDir){
  if(_recentSelected.has(skillDir))_recentSelected.delete(skillDir);
  else _recentSelected.add(skillDir);
  renderRecentView();
}

async function cherryPickRecentSkill(skillDir,name,btn){
  const cur=typeof _currentTargetObj==='function'?_currentTargetObj():{name:'当前目录',path:''};
  if(btn){btn.disabled=true;btn.textContent='摘取中…';}
  try{
    const r=await fetch('/api/copy-skill',{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({src:skillDir,name,mode:_recentCopyMode}),
    });
    const d=await r.json();
    if(!d.ok)throw new Error(d.error||'摘取失败');
    _recentSelected.delete(skillDir);
    toast(`已${d.mode==='copy'?'复制':'链接'} "${name}" 到 ${cur.name}`);
    invalidateRecentCache();
    invalidateTargetsCache();
    clearGlobalSearchCache();
    await loadData();
    await renderRecentView(true);
  }catch(e){
    toast(e.message||'摘取失败','error');
    if(btn){btn.disabled=false;btn.textContent='＋ 摘取到当前';}
  }
}

async function batchCherryPickRecent(){
  const key=_recentCacheKey(_recentDays,_recentScope);
  const data=_recentCache[key]?.data;
  if(!data||!_recentSelected.size)return;
  const picks=(data.skills||[]).filter(s=>_recentSelected.has(s.skill_dir)&&!s.in_current);
  if(!picks.length){toast('没有可摘取的 skill','error');return;}
  const cur=typeof _currentTargetObj==='function'?_currentTargetObj():{name:'当前目录',path:''};
  const modeLabel=_recentCopyMode==='copy'?'复制':'软链接';
  if(!confirm(`确认将选中的 ${picks.length} 个 skill 以「${modeLabel}」方式摘取到「${cur.name}」？\n\n${picks.map(p=>p.name).join(', ')}`))return;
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
  toast(`已摘取 ${ok} 个到 ${cur.name}${fail?`，${fail} 个失败`:''}`);
  invalidateRecentCache();
  invalidateTargetsCache();
  clearGlobalSearchCache();
  await loadData();
  await renderRecentView(true);
}

async function renderRecentView(force=false){
  const opts=typeof force==='object'?force:{force:!!force};
  const el=$('recent-list');
  if(!el)return;
  const key=_recentCacheKey(_recentDays,_recentScope);
  let data=_recentCache[key]?.data||null;

  if(opts.force||!data||(Date.now()-(_recentCache[key]?.ts||0))>=RECENT_CACHE_TTL){
    if(!data&&!_recentLoading){
      el.innerHTML='<div class="empty">正在统计各应用最近 skill…</div>';
    }
    _recentLoading=true;
    try{
      data=await _fetchRecentData(_recentDays,_recentScope,!!opts.force);
    }catch(e){
      _recentLoading=false;
      el.innerHTML=`<div class="empty" style="color:var(--red)">加载失败：${escapeHtml(e.message||'')}</div>`;
      return;
    }
    _recentLoading=false;
  }

  const cur=typeof _currentTargetObj==='function'?_currentTargetObj():{name:'当前目录',rel:'',path:''};
  const counts=data.counts||{d1:0,d7:0,d30:0,all:0};
  const allSkills=data.skills||[];
  const q=_recentQuery.trim().toLowerCase();

  let filtered=allSkills;
  if(_recentAgent){
    filtered=filtered.filter(s=>s.agent===_recentAgent||(s.copy_agents||[]).includes(_recentAgent));
  }
  if(_recentOnlyMissing){
    filtered=filtered.filter(s=>!s.in_current);
  }
  if(q){
    filtered=filtered.filter(s=>(`${s.name} ${s.description||''} ${s.agent||''} ${s.rel||''}`).toLowerCase().includes(q));
  }

  // Group by relative date bucket
  const bucketOrder=['今天','昨天','最近 7 天','最近 30 天','更早'];
  const grouped={};
  filtered.forEach(s=>{
    const b=_timeBucketLabel(s.mtime);
    (grouped[b]=grouped[b]||[]).push(s);
  });

  const selPicks=filtered.filter(s=>_recentSelected.has(s.skill_dir)&&!s.in_current);
  const targetBar=`<div class="skills-dir-bar">
    <span style="font-size:11px;color:var(--text-muted)">摘取目标</span>
    <span class="skills-dir-name">${escapeHtml(cur.name||'当前目录')}</span>
    ${cur.rel?`<span class="skills-dir-path" onclick="copyPath('${esc(cur.path||cur.rel)}')" title="点击复制目标路径">${escapeHtml(cur.rel)}</span>`:''}
    <button class="btn btn-sm" onclick="toggleTargetDropdown()" title="切换摘取目标目录">切换目录</button>
    <span style="flex:1"></span>
    <label style="font-size:11px;color:var(--text-muted);display:inline-flex;align-items:center;gap:5px">同步方式
      <select class="skills-sort" style="padding:3px 6px;font-size:11px" onchange="setRecentCopyMode(this.value)">
        <option value="symlink" ${_recentCopyMode==='symlink'?'selected':''}>🔗 软链接（推荐）</option>
        <option value="copy" ${_recentCopyMode==='copy'?'selected':''}>📄 独立复制</option>
      </select>
    </label>
  </div>`;

  const toolbar=`<div class="skills-toolbar">
    <div class="search-wrap skills-search-box">
      <input class="search" id="recent-search" value="${esc(_recentQuery)}" placeholder="筛选最近 skill 名称、描述或应用…" oninput="onRecentSearchInput(this.value)">
    </div>
    <div class="segmented-control" title="按更新时间窗口统计">
      <button class="btn btn-sm ${_recentDays===1?'btn-primary':''}" onclick="setRecentDays(1)">24h (${counts.d1})</button>
      <button class="btn btn-sm ${_recentDays===7?'btn-primary':''}" onclick="setRecentDays(7)">7 天 (${counts.d7})</button>
      <button class="btn btn-sm ${_recentDays===30?'btn-primary':''}" onclick="setRecentDays(30)">30 天 (${counts.d30})</button>
      <button class="btn btn-sm ${_recentDays===0?'btn-primary':''}" onclick="setRecentDays(0)">全部 (${counts.all})</button>
    </div>
    <div class="segmented-control" title="筛选来源范围">
      <button class="btn btn-sm ${_recentScope==='active'?'btn-primary':''}" onclick="setRecentScope('active')">当前可用</button>
      <button class="btn btn-sm ${_recentScope==='all'?'btn-primary':''}" onclick="setRecentScope('all')">全部含库存</button>
    </div>
    <label style="font-size:11px;color:var(--text-dim);display:inline-flex;align-items:center;gap:4px;cursor:pointer;user-select:none;white-space:nowrap">
      <input type="checkbox" ${_recentOnlyMissing?'checked':''} onchange="setRecentOnlyMissing(this.checked)" style="cursor:pointer"> 仅看未摘取
    </label>
    <button class="btn btn-sm" onclick="renderRecentView(true)" title="重新统计最新修改时间">🔄 刷新</button>
  </div>`;

  const agents=data.agents||[];
  const agentPills=agents.length>1?`<div class="recent-agent-pills">
    <button class="recent-pill${!_recentAgent?' active':''}" onclick="setRecentAgent('')">全部应用 <b>${allSkills.length}</b></button>
    ${agents.slice(0,12).map(a=>`<button class="recent-pill${_recentAgent===a.agent?' active':''}" onclick="setRecentAgent('${esc(a.agent)}')">${escapeHtml(a.agent)} <b>${a.count}</b></button>`).join('')}
  </div>`:'';

  const batchBar=selPicks.length?`<div class="skills-batch-bar">
    <span>已选 <strong>${selPicks.length}</strong> 个最近 skill → 摘取到 <strong>${escapeHtml(cur.name||'当前目录')}</strong></span>
    <span style="flex:1"></span>
    <button class="btn btn-sm btn-primary" onclick="batchCherryPickRecent()">＋ 批量摘取 (${selPicks.length})</button>
    <button class="btn btn-sm" onclick="_recentSelected.clear();renderRecentView()">取消选择</button>
  </div>`:'';

  let bodyHtml='';
  if(!filtered.length){
    bodyHtml=`<div class="empty">当前筛选条件下暂无最近 skill${_recentDays>0?'，可切到「30 天」或「全部」查看':''}</div>`;
  }else{
    bucketOrder.forEach(b=>{
      const items=grouped[b];
      if(!items||!items.length)return;
      bodyHtml+=`<div class="recent-group">
        <div class="recent-group-head">${b} <span>${items.length} 个</span></div>
        <div class="recent-list-card">
          ${items.map(s=>{
            const isSel=_recentSelected.has(s.skill_dir);
            const also=(s.copy_agents||[]).length?`<span class="recent-also-chip" title="同步存在于: ${esc(s.copy_agents.join(', '))}">+${s.copy_agents.length} 应用</span>`:'';
            return `<div class="recent-item${isSel?' selected':''}" onclick="if(event.target.type!=='checkbox'&&!event.target.closest('button'))showSkill('${esc(s.name)}','${esc(s.dir)}')">
              <input type="checkbox" class="recent-item-check" ${isSel?'checked':''} ${s.in_current?'disabled title="已在当前目录中"':''} onclick="event.stopPropagation()" onchange="toggleRecentSelect('${esc(s.skill_dir)}')">
              <div class="recent-item-main">
                <div class="recent-item-head">
                  <span class="recent-item-name">${escapeHtml(s.name)}</span>
                  <span class="recent-agent-chip">${escapeHtml(s.agent)}</span>
                  ${also}
                  <span class="recent-time" title="${new Date(s.mtime*1000).toLocaleString('zh-CN')}">${_formatRelativeTime(s.mtime)}</span>
                </div>
                ${s.description?`<div class="recent-item-desc">${escapeHtml(s.description)}</div>`:''}
                <div class="recent-item-path">${escapeHtml(s.rel)}/${escapeHtml(s.name)}</div>
              </div>
              <div class="recent-item-actions">
                ${s.in_current
                  ?'<span class="recent-in-current">✓ 已在当前</span>'
                  :`<button class="btn btn-sm btn-primary" onclick="event.stopPropagation();cherryPickRecentSkill('${esc(s.skill_dir)}','${esc(s.name)}',this)" title="以 ${_recentCopyMode==='copy'?'复制':'软链接'} 方式摘取到 ${esc(cur.name||'当前目录')}">＋ 摘取到当前</button>`}
              </div>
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
