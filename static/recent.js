/* ── Recent Skills Timeline & Selective Cherry-Pick View ── */

let _recentWindow='7d'; // '24h' | '7d' | '8-30d' | 'all'
let _recentScope='active'; // 'active' | 'all'
let _recentAgent=''; // '' = all agents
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
  const limit=win==='all'?300:180;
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

async function cherryPickRecentSkill(skillDir,name,btn,overrideMode){
  const cur=typeof _currentTargetObj==='function'?_currentTargetObj():{name:'当前目录',path:''};
  const mode=overrideMode||_recentCopyMode;
  if(btn){btn.disabled=true;btn.textContent='处理中…';}
  try{
    const r=await fetch('/api/copy-skill',{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({src:skillDir,name,mode}),
    });
    const d=await r.json();
    if(!d.ok)throw new Error(d.error||'摘取失败');
    _recentSelected.delete(skillDir);
    toast(`已${d.mode==='copy'?'独立复制':'软链接'} "${name}" 到 ${cur.name}`);
    invalidateRecentCache();
    invalidateTargetsCache();
    clearGlobalSearchCache();
    await loadData();
    await renderRecentView(true);
  }catch(e){
    toast(e.message||'摘取失败','error');
    if(btn){btn.disabled=false;btn.textContent=overrideMode==='copy'?'转为复制':'＋ 摘取到当前';}
  }
}

async function batchCherryPickRecent(){
  const key=_recentCacheKey(_recentWindow,_recentScope);
  const data=_recentCache[key]?.data;
  if(!data||!_recentSelected.size)return;
  const picks=(data.skills||[]).filter(s=>_recentSelected.has(s.skill_dir)&&!s.in_current);
  if(!picks.length){toast('没有可摘取的 skill','error');return;}
  const cur=typeof _currentTargetObj==='function'?_currentTargetObj():{name:'当前目录',path:''};
  const modeLabel=_recentCopyMode==='copy'?'独立复制':'软链接';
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

  const nowSec=data.now||Date.now()/1000;
  const bucketOrder=['24 小时内','2–7 天','8–30 天','30 天前'];
  const grouped={};
  filtered.forEach(s=>{
    const b=_timeBucketLabel(s.mtime,nowSec);
    (grouped[b]=grouped[b]||[]).push(s);
  });

  const selPicks=filtered.filter(s=>_recentSelected.has(s.skill_dir)&&!s.in_current);
  const targetBar=`<div class="skills-dir-bar">
    <span style="font-size:11px;color:var(--text-muted)">摘取目标</span>
    <span class="skills-dir-name">${escapeHtml(cur.name||'当前目录')}</span>
    ${cur.rel?`<span class="skills-dir-path" onclick="copyPath('${esc(cur.path||cur.rel)}')" title="点击复制目标路径">${escapeHtml(cur.rel)}</span>`:''}
    <button class="btn btn-sm" onclick="event.stopPropagation();toggleTargetDropdown()" title="切换摘取目标目录">切换目录</button>
    <span style="flex:1"></span>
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

  const modeVerb=_recentCopyMode==='copy'?'复制':'软链';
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
    bodyHtml=`<div class="empty">当前时间段（${RECENT_WINDOWS[_recentWindow]?.label||''}）内暂无匹配 skill${expandHint}</div>`;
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
            const also=(s.copy_agents||[]).length?`<span class="recent-also-chip" title="同步存在于: ${esc(s.copy_agents.join(', '))}">+${s.copy_agents.length} 应用</span>`:'';
            let actionHtml='';
            if(s.in_current&&s.in_current_kind==='symlink'){
              actionHtml=`<span class="recent-also-chip" title="当前目录里是软链接，部分客户端可能不识别">🔗 已软链</span>
                <button class="btn btn-sm" onclick="event.stopPropagation();cherryPickRecentSkill('${esc(s.skill_dir)}','${esc(s.name)}',this,'copy')" title="把当前目录的软链接替换为独立实体目录">转为复制</button>`;
            }else if(s.in_current){
              actionHtml='<span class="recent-in-current">✓ 已在当前</span>';
            }else{
              actionHtml=`<button class="btn btn-sm btn-primary" onclick="event.stopPropagation();cherryPickRecentSkill('${esc(s.skill_dir)}','${esc(s.name)}',this)" title="以 ${_recentCopyMode==='copy'?'独立复制':'软链接'} 方式同步到 ${esc(cur.name||'当前目录')}">＋ ${modeVerb}到当前</button>`;
            }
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
              <div class="recent-item-actions">${actionHtml}</div>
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
