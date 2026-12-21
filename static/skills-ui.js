/* ── Skills View, Cross-Directory Search, ⌘K Palette & Detail Drawer ── */

let _skillCatFilter=null;
let _skillsViewMode=(typeof localStorage!=='undefined'&&localStorage.getItem('sd-skills-view')==='list')?'list':'card';
let _skillsSort=(typeof localStorage!=='undefined'&&localStorage.getItem('sd-skills-sort')==='category')?'category':'name';
let _skillsSearchScope='local'; // 'local' | 'global'
let _skillsGlobalTimer=null;
let _skillsGlobalQuery='';
let _skillsGlobalData=null;
let _skillsGlobalLoading=false;
let _lastRenderedSkillNames=[];
let _activeDrawerSkill=null;

function _currentTargetObj(){
  const cur=(typeof targets!=='undefined'&&Array.isArray(targets))?targets.find(t=>t.is_current):null;
  return cur||{name:scan?.target?.label||'当前目录',path:scan?.target?.path||'',rel:(scan?.target?.path||'').replace(/^\/Users\/[^/]+/,'~'),count:skills.length};
}

function renderSkillsDirBar(){
  const bar=$('skills-dir-bar');
  if(!bar)return;
  const cur=_currentTargetObj();
  const displayPath=cur.rel||cur.path||'';
  bar.innerHTML=`
    <span class="skills-dir-name">${escapeHtml(cur.name||'当前目录')}</span>
    ${displayPath?`<span class="skills-dir-path" onclick="copyPath('${esc(cur.path||displayPath)}')" title="点击复制完整路径: ${esc(cur.path||displayPath)}">${escapeHtml(displayPath)}</span>`:''}
    <button class="btn btn-sm" onclick="event.stopPropagation();toggleTargetDropdown()" title="切换其他 Agent 或项目目录">切换目录</button>
    <span class="skills-dir-count">${skills.length} 个 skill</span>`;
}

function _syncSkillsToolbar(){
  const scopeWrap=$('skills-scope-toggle');
  if(scopeWrap){
    scopeWrap.querySelectorAll('button').forEach(b=>{
      b.classList.toggle('btn-primary',b.dataset.scope===_skillsSearchScope);
    });
  }
  const viewWrap=$('skills-view-toggle');
  if(viewWrap){
    viewWrap.querySelectorAll('button').forEach(b=>{
      b.classList.toggle('btn-primary',b.dataset.mode===_skillsViewMode);
    });
  }
  const sortEl=$('skills-sort');
  if(sortEl)sortEl.value=_skillsSort;
  const inp=$('search');
  if(inp){
    inp.placeholder=_skillsSearchScope==='global'
      ?'跨全部目录搜索 skill 名称（实时搜索）…'
      :'搜索当前目录 skill 名称、描述或场景…';
    const clr=$('search-clear');
    if(clr)clr.classList.toggle('hidden',!(inp.value||'').length);
  }
}

function setSkillsViewMode(mode){
  _skillsViewMode=mode==='list'?'list':'card';
  if(typeof localStorage!=='undefined')localStorage.setItem('sd-skills-view',_skillsViewMode);
  _syncSkillsToolbar();
  renderSkillsList();
}

function setSkillsSort(sort){
  _skillsSort=sort==='category'?'category':'name';
  if(typeof localStorage!=='undefined')localStorage.setItem('sd-skills-sort',_skillsSort);
  renderSkillsList();
}

function setSkillsSearchScope(scope){
  _skillsSearchScope=scope==='global'?'global':'local';
  _syncSkillsToolbar();
  const q=($('search')?.value||'').trim();
  if(_skillsSearchScope==='global'&&q.length>=2){
    _triggerSkillsGlobalFetch(q);
  }
  renderSkillsList();
}

function clearSkillsSearch(){
  const inp=$('search');
  if(inp){inp.value='';inp.focus();}
  _skillsGlobalQuery='';
  _skillsGlobalData=null;
  _skillsGlobalLoading=false;
  clearTimeout(_skillsGlobalTimer);
  _syncSkillsToolbar();
  renderSkillsList();
}

function onSkillsSearchInput(val){
  const q=String(val||'').trim();
  _syncSkillsToolbar();
  clearTimeout(_skillsGlobalTimer);
  if(q.length>=2){
    _skillsGlobalTimer=setTimeout(()=>_triggerSkillsGlobalFetch(q),200);
  }else{
    _skillsGlobalQuery='';
    _skillsGlobalData=null;
    _skillsGlobalLoading=false;
  }
  renderSkillsList();
}

async function _fetchGlobalSkillsCached(q,limit=60){
  const key=`${q.toLowerCase()}|${limit}`;
  const cached=_globalSearchCache[key];
  if(cached&&(Date.now()-cached.ts)<GLOBAL_SEARCH_CACHE_TTL)return cached.data;
  const r=await fetch('/api/search-skills?q='+encodeURIComponent(q)+'&limit='+limit);
  const d=await r.json();
  _globalSearchCache[key]={data:d,ts:Date.now()};
  return d;
}

async function _triggerSkillsGlobalFetch(q){
  const norm=q.trim();
  if(norm.length<2)return;
  if(_skillsGlobalQuery===norm&&_skillsGlobalData)return;
  _skillsGlobalQuery=norm;
  _skillsGlobalLoading=true;
  if(_skillsSearchScope==='global')renderSkillsList();
  try{
    const d=await _fetchGlobalSkillsCached(norm,60);
    if(_skillsGlobalQuery!==norm)return;
    _skillsGlobalData=d;
  }catch(e){
    if(_skillsGlobalQuery!==norm)return;
    _skillsGlobalData={error:'跨目录搜索失败',groups:[]};
  }finally{
    if(_skillsGlobalQuery===norm){
      _skillsGlobalLoading=false;
      renderSkillsList();
    }
  }
}

function _renderCrossDirGroupsHtml(data,opts={}){
  const excludeDir=opts.excludeDir||'';
  const rawGroups=data?.groups||[];
  const groups=rawGroups.map(g=>{
    const items=(g.skills||[]).filter(s=>!excludeDir||s.dir!==excludeDir);
    return items.length?{...g,skills:items}:null;
  }).filter(Boolean);
  if(!groups.length)return '';
  const totalCount=groups.reduce((n,g)=>n+g.skills.length,0);
  const title=opts.fallback
    ?`其他目录也找到 ${totalCount} 个相关 skill`
    :`全部目录找到 ${data.total_matches||totalCount} 个匹配（显示 ${totalCount} 个）`;
  return `<div class="skills-global-section">
    <div class="skills-global-head">
      <strong>${escapeHtml(title)}</strong>
      <span style="font-size:11px;color:var(--text-muted)">点击预览详情，或一键切换到所在目录</span>
    </div>
    ${groups.map(g=>`<div class="skills-global-group">
      <div class="skills-global-ghead"><span>${escapeHtml(g.agent)}</span><span>${g.skills.length}</span></div>
      ${g.skills.map(s=>`<div class="skills-global-row" onclick="showSkill('${esc(s.name)}','${esc(s.dir)}')" title="${esc((s.description||'')+'\n'+s.rel+'/'+s.name)}">
        <div style="flex:1;min-width:0">
          <div style="display:flex;align-items:center;gap:8px;min-width:0">
            <span class="skills-global-row-name">${escapeHtml(s.name)}</span>
            <span class="skills-global-row-rel">${escapeHtml(s.rel)}</span>
          </div>
          ${s.description?`<div style="font-size:11px;color:var(--text-dim);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-top:2px">${escapeHtml(s.description)}</div>`:''}
        </div>
        <button class="btn btn-sm" onclick="event.stopPropagation();switchAndShow('${esc(s.dir)}','${esc(s.name)}')" title="切换到该目录并打开详情">切目录</button>
      </div>`).join('')}
    </div>`).join('')}
  </div>`;
}

function renderSkillsList(){
  renderSkillsDirBar();
  _syncSkillsToolbar();
  const listEl=$('skills-list');
  if(!listEl)return;

  const rawQ=($('search')?.value||'').trim();
  const q=rawQ.toLowerCase();

  // Global search scope inside Skills view
  if(_skillsSearchScope==='global'){
    if(rawQ.length<2){
      listEl.innerHTML=`<div class="empty">输入至少 2 个字符即可跨全部目录搜索 skill<br><span style="font-size:11px;color:var(--text-muted)">提示：在任意页面按 <kbd style="font-family:var(--mono);padding:1px 5px;border:1px solid var(--border);border-radius:4px">⌘K</kbd> 也能随时全局找 skill</span></div>`;
      return;
    }
    if(_skillsGlobalLoading&&!_skillsGlobalData){
      listEl.innerHTML='<div class="empty">正在跨目录搜索…</div>';
      return;
    }
    if(_skillsGlobalData?.error){
      listEl.innerHTML=`<div class="empty" style="color:var(--red)">${escapeHtml(_skillsGlobalData.error)}</div>`;
      return;
    }
    const crossHtml=_renderCrossDirGroupsHtml(_skillsGlobalData,{fallback:false});
    listEl.innerHTML=crossHtml||`<div class="empty">全部目录中未找到匹配 "${escapeHtml(rawQ)}" 的 skill</div>`;
    return;
  }

  let filtered=skills.filter(s=>!q||skillUnderstandingText(s).includes(q));
  if(_skillCatFilter&&_skillCatFilter.size>0){
    filtered=filtered.filter(s=>_skillCatFilter.has(s.category||'other'));
  }
  filtered=[...filtered].sort((a,b)=>{
    if(_skillsSort==='category'){
      const ca=catLabel(a.category||'other'),cb=catLabel(b.category||'other');
      if(ca!==cb)return ca.localeCompare(cb,'zh-CN');
    }
    return (a.name||'').localeCompare(b.name||'');
  });
  _lastRenderedSkillNames=filtered.map(s=>s.name);

  const catCounts={};
  skills.forEach(s=>{const c=s.category||'other';catCounts[c]=(catCounts[c]||0)+1});
  const catEntries=Object.entries(catCounts).sort((a,b)=>b[1]-a[1]);
  const allActive=!_skillCatFilter||_skillCatFilter.size===0;
  const catChips=`<span class="skill-cat-chip is-all${allActive?' active':''}" style="cursor:pointer" onclick="clearCatFilter()">全部 ${skills.length}</span>`
    +catEntries.slice(0,10).map(([c,n])=>{
      const active=_skillCatFilter&&_skillCatFilter.has(c);
      return `<span class="skill-cat-chip${active?' active':''}" style="--cat-c:${CAT_COLORS[c]||'var(--indigo)'};cursor:pointer" onclick="event.stopPropagation();toggleCatFilter('${esc(c)}')" title="点击筛选${active?' (已选中，点击取消)':''}">${catLabel(c)} ${n}</span>`;
    }).join('');

  const selCount=selectedSkills.size;
  const visibleNames=_lastRenderedSkillNames;
  const allChecked=visibleNames.length>0&&visibleNames.every(n=>selectedSkills.has(n));
  const someChecked=visibleNames.some(n=>selectedSkills.has(n));

  let html=`<div class="skills-meta-bar">
    <div class="skills-cat-strip">${catChips}</div>
    ${(_skillCatFilter||q)?`<button class="btn btn-sm" onclick="clearFilters()">清除筛选</button>`:''}
    <label style="font-size:11px;color:var(--text-dim);display:inline-flex;align-items:center;gap:4px;cursor:pointer;user-select:none;white-space:nowrap">
      <input type="checkbox" id="select-all" onchange="toggleSelectAll()" ${allChecked?'checked':''} style="cursor:pointer"> 全选 (${filtered.length})
    </label>
  </div>`;

  if(selCount>0){
    html+=`<div class="skills-batch-bar">
      <span>已选中 <strong>${selCount}</strong> 个 skill</span>
      <span style="flex:1"></span>
      <button class="btn btn-sm" onclick="batchExport()">⬇ 批量导出 (${selCount})</button>
      <button class="btn btn-sm btn-danger" onclick="batchDelete()">删除 (${selCount})</button>
      <button class="btn btn-sm" onclick="selectedSkills.clear();renderSkillsList()">取消选择</button>
    </div>`;
  }

  const curDir=_currentTargetObj().path||'';
  const fallbackHtml=(rawQ.length>=2&&_skillsGlobalData&&!_skillsGlobalData.error)
    ?_renderCrossDirGroupsHtml(_skillsGlobalData,{fallback:true,excludeDir:curDir})
    :'';

  if(!filtered.length){
    const emptyMsg=(q||_skillCatFilter)
      ?`当前目录无匹配结果${rawQ.length>=2&&!fallbackHtml?'，可切换「全部目录」或按 ⌘K 搜索':''}`
      :'此目录下暂无 skill，点「＋ 安装」添加';
    listEl.innerHTML=html+`<div class="empty">${emptyMsg}</div>`+fallbackHtml;
    if(someChecked&&!allChecked){const cb=$('select-all');if(cb)cb.indeterminate=true;}
    return;
  }

  const activeName=_activeDrawerSkill&&(!_activeDrawerSkill.dir||_activeDrawerSkill.dir===curDir)?_activeDrawerSkill.name:'';

  if(_skillsViewMode==='list'){
    html+=`<div class="skill-list-wrap">`;
    filtered.forEach(s=>{
      const cat=s.category||'other';
      const catColor=CAT_COLORS[cat]||'var(--indigo)';
      const issues=getSkillIssueTags(s.name);
      const kindLabel=s.kind==='symlink'?'🔗 软链':s.kind==='broken_symlink'?'损坏':'📦 实体';
      const kindCls=s.kind==='symlink'?'is-symlink':s.kind==='broken_symlink'?'is-broken':'is-entity';
      const desc=s.description||s.understanding?.summary_zh||'';
      const isSel=selectedSkills.has(s.name);
      const isAct=activeName===s.name;
      html+=`<div class="skill-list-row${isSel?' selected':''}${isAct?' active-drawer':''}" onclick="if(event.target.type!=='checkbox'&&!event.target.closest('button'))showSkill('${esc(s.name)}')">
        <input type="checkbox" class="skill-check" ${isSel?'checked':''} onclick="event.stopPropagation()" onchange="toggleSkillSelect('${esc(s.name)}')">
        <span class="skill-list-name" title="${esc(s.name)}">${escapeHtml(s.name)}</span>
        <span class="skill-list-desc" title="${esc(desc)}">${desc?escapeHtml(desc):'<span style="color:var(--text-muted)">暂无描述</span>'}</span>
        <span class="skill-list-meta">
          <span class="skill-cat-chip" style="--cat-c:${catColor};cursor:pointer" onclick="event.stopPropagation();toggleCatFilter('${esc(cat)}')">${catLabel(cat)}</span>
          ${kindLabel?`<span class="kind-pill ${kindCls}">${kindLabel}</span>`:''}
          ${issues.map(t=>`<span style="font-size:10px;color:${t.color}" title="${esc(t.title)}">${t.icon}</span>`).join('')}
        </span>
        <button class="skill-card-export" onclick="event.stopPropagation();exportOneSkill('${esc(s.name)}')" title="导出为 zip">⬇</button>
      </div>`;
    });
    html+=`</div>`;
  }else{
    html+=`<div class="skill-card-grid">`;
    filtered.forEach(s=>{
      const cat=s.category||'other';
      const catColor=CAT_COLORS[cat]||'var(--indigo)';
      const issues=getSkillIssueTags(s.name);
      const kindLabel=s.kind==='symlink'?'🔗 软链':s.kind==='broken_symlink'?'损坏':'📦 实体';
      const kindCls=s.kind==='symlink'?'is-symlink':s.kind==='broken_symlink'?'is-broken':'is-entity';
      const desc=s.description||s.understanding?.summary_zh||'';
      const isSel=selectedSkills.has(s.name);
      const isAct=activeName===s.name;
      html+=`<div class="skill-card${isSel?' selected':''}${isAct?' active-drawer':''}" onclick="if(event.target.type!=='checkbox'&&!event.target.closest('button'))showSkill('${esc(s.name)}')">
        <div class="skill-card-top">
          <input type="checkbox" class="skill-check" ${isSel?'checked':''} onclick="event.stopPropagation()" onchange="toggleSkillSelect('${esc(s.name)}')">
          <span class="skill-card-name" title="${esc(s.name)}">${escapeHtml(s.name)}</span>
          ${kindLabel?`<span class="kind-pill ${kindCls}">${kindLabel}</span>`:''}
          ${issues.map(t=>`<span style="font-size:10px;color:${t.color}" title="${esc(t.title)}">${t.icon}</span>`).join('')}
        </div>
        <div class="skill-card-desc${desc?'':' empty-desc'}" title="${esc(desc)}">${desc?escapeHtml(desc):'暂无描述，点击查看 SKILL.md'}</div>
        <div class="skill-card-foot">
          <span class="skill-cat-chip" style="--cat-c:${catColor};cursor:pointer" onclick="event.stopPropagation();toggleCatFilter('${esc(cat)}')" title="点击只显示此类">${catLabel(cat)}</span>
          <div class="skill-card-actions">
            <button class="skill-card-export" onclick="event.stopPropagation();exportOneSkill('${esc(s.name)}')" title="导出为 zip">⬇ 导出</button>
          </div>
        </div>
      </div>`;
    });
    html+=`</div>`;
  }

  listEl.innerHTML=html+fallbackHtml;
  if(someChecked&&!allChecked){const cb=$('select-all');if(cb)cb.indeterminate=true;}
}

// ── Category filter & batch ops ──
function toggleCatFilter(cat){
  if(!_skillCatFilter)_skillCatFilter=new Set();
  if(_skillCatFilter.has(cat))_skillCatFilter.delete(cat);
  else _skillCatFilter.add(cat);
  if(_skillCatFilter.size===0)_skillCatFilter=null;
  renderSkillsList();
}
function clearCatFilter(){
  _skillCatFilter=null;
  renderSkillsList();
}
function clearFilters(){
  _skillCatFilter=null;
  const inp=$('search');
  if(inp)inp.value='';
  _skillsGlobalQuery='';
  _skillsGlobalData=null;
  renderSkillsList();
}
function exportOneSkill(name){
  const a=document.createElement('a');
  a.href=`/api/skill/${encodeURIComponent(name)}/export`;
  a.download=`${name}.zip`;
  a.click();
  toast(`正在导出 ${name}.zip`);
}
function batchExport(){
  const names=[...selectedSkills];
  if(!names.length)return toast('请先勾选 skill','error');
  fetch('/api/skill/export-batch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({names})})
    .then(r=>{if(!r.ok)throw new Error('导出失败');return r.blob()})
    .then(blob=>{
      const url=URL.createObjectURL(blob);
      const a=document.createElement('a');a.href=url;a.download=`skills-${names.length}.zip`;a.click();
      URL.revokeObjectURL(url);
      toast(`已导出 ${names.length} 个 skill`);
    }).catch(e=>toast(e.message,'error'));
}
function toggleSkillSelect(name){
  if(selectedSkills.has(name))selectedSkills.delete(name);else selectedSkills.add(name);
  renderSkillsList();
}
function toggleSelectAll(){
  const checked=$('select-all')?.checked;
  const visible=_lastRenderedSkillNames;
  if(checked){visible.forEach(n=>selectedSkills.add(n))}else{visible.forEach(n=>selectedSkills.delete(n))}
  renderSkillsList();
}
function updateBatchUI(){}
async function batchDelete(){
  const names=[...selectedSkills];
  if(!names.length)return;
  if(!confirm(`确认删除 ${names.length} 个 skill？\n\n${names.join(', ')}`))return;
  let ok=0,fail=0;
  for(const name of names){
    try{const r=await fetch(`/api/skill/${name}`,{method:'DELETE'});const d=await r.json();d.ok?ok++:fail++}
    catch{fail++}
  }
  selectedSkills.clear();
  toast(`已删除 ${ok} 个${fail?`，${fail} 个失败`:''}`);
  invalidateTargetsCache();
  clearGlobalSearchCache();
  await loadData();
}
function exportAllSkills(){
  if(!skills.length)return toast('无 skill 可导出','error');
  if(!confirm(`确认导出当前目录全部 ${skills.length} 个 skill？\n\n这会把每个 skill 的整个目录打包成一个 zip 文件。\n\n如果只想导出部分 skill，请先勾选再点批量导出。`))return;
  const names=skills.map(s=>s.name);
  fetch('/api/skill/export-batch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({names})})
    .then(r=>{if(!r.ok)throw new Error('导出失败');return r.blob()})
    .then(blob=>{
      const url=URL.createObjectURL(blob);
      const a=document.createElement('a');a.href=url;a.download=`skills-${names.length}.zip`;a.click();
      URL.revokeObjectURL(url);
      toast(`已导出 ${names.length} 个 skill`);
    }).catch(e=>toast(e.message,'error'));
}

/* ── Right-side Detail Drawer Helpers ── */
function setActiveDrawerSkill(name,dir){
  _activeDrawerSkill=name?{name,dir:dir||''}:null;
  _updateDrawerNavButtons();
  if($('view-skills')?.classList.contains('active'))renderSkillsList();
}
function _updateDrawerNavButtons(){
  const prevBtn=$('drawer-prev'),nextBtn=$('drawer-next');
  if(!prevBtn||!nextBtn)return;
  const curDir=_currentTargetObj().path||'';
  const inLocalList=_activeDrawerSkill&&(!_activeDrawerSkill.dir||_activeDrawerSkill.dir===curDir)&&_lastRenderedSkillNames.length>1;
  const idx=inLocalList?_lastRenderedSkillNames.indexOf(_activeDrawerSkill.name):-1;
  prevBtn.style.display=idx>=0?'':'none';
  nextBtn.style.display=idx>=0?'':'none';
  prevBtn.disabled=idx<=0;
  nextBtn.disabled=idx<0||idx>=_lastRenderedSkillNames.length-1;
}
function navigateDrawerSkill(delta){
  if(!_activeDrawerSkill||!_lastRenderedSkillNames.length)return;
  const idx=_lastRenderedSkillNames.indexOf(_activeDrawerSkill.name);
  if(idx<0)return;
  const nextIdx=idx+delta;
  if(nextIdx<0||nextIdx>=_lastRenderedSkillNames.length)return;
  showSkill(_lastRenderedSkillNames[nextIdx]);
}
function closeSkillDrawer(){
  const ov=$('skill-drawer-overlay');
  if(ov)ov.classList.add('hidden');
  setActiveDrawerSkill(null,'');
}

/* ── Global ⌘K Command Palette ── */
let _cmdkItems=[];
let _cmdkActiveIdx=0;
let _cmdkQuery='';
let _cmdkTimer=null;
let _cmdkRemoteData=null;
let _cmdkRemoteLoading=false;

function openCmdPalette(){
  const ov=$('cmdk-overlay');
  if(!ov)return;
  ov.classList.remove('hidden');
  const inp=$('cmdk-input');
  if(inp){
    inp.value=_cmdkQuery;
    inp.focus();
    try{inp.select()}catch(e){}
  }
  _cmdkActiveIdx=0;
  _renderCmdPalette();
}
function closeCmdPalette(){
  const ov=$('cmdk-overlay');
  if(ov)ov.classList.add('hidden');
}
function onCmdPaletteInput(val){
  _cmdkQuery=String(val||'');
  _cmdkActiveIdx=0;
  clearTimeout(_cmdkTimer);
  const q=_cmdkQuery.trim();
  if(q.length>=2){
    _cmdkRemoteLoading=true;
    _cmdkTimer=setTimeout(async()=>{
      try{
        const d=await _fetchGlobalSkillsCached(q,40);
        if(_cmdkQuery.trim()!==q)return;
        _cmdkRemoteData=d;
      }catch(e){
        _cmdkRemoteData={error:'搜索失败',groups:[]};
      }finally{
        if(_cmdkQuery.trim()===q){
          _cmdkRemoteLoading=false;
          _renderCmdPalette();
        }
      }
    },180);
  }else{
    _cmdkRemoteData=null;
    _cmdkRemoteLoading=false;
  }
  _renderCmdPalette();
}
function _renderCmdPalette(){
  const box=$('cmdk-results');
  if(!box)return;
  const rawQ=_cmdkQuery.trim();
  const q=rawQ.toLowerCase();
  const cur=_currentTargetObj();
  const localMatches=skills
    .filter(s=>!q||skillUnderstandingText(s).includes(q))
    .slice(0,q?12:15)
    .map(s=>({name:s.name,dir:'',rel:cur.rel||cur.name,desc:s.description||'',agent:cur.name||'当前目录',isLocal:true,cat:s.category||'other'}));

  const remoteGroups=[];
  if(rawQ.length>=2&&_cmdkRemoteData&&!_cmdkRemoteData.error){
    (_cmdkRemoteData.groups||[]).forEach(g=>{
      const items=(g.skills||[])
        .filter(s=>s.dir!==cur.path)
        .map(s=>({name:s.name,dir:s.dir,rel:s.rel,desc:s.description||'',agent:g.agent,isLocal:false}));
      if(items.length)remoteGroups.push({agent:g.agent,items});
    });
  }

  _cmdkItems=[];
  let html='';
  if(localMatches.length){
    html+=`<div class="cmdk-group-label">当前目录 · ${escapeHtml(cur.name||'')} (${localMatches.length})</div>`;
    localMatches.forEach(item=>{
      const idx=_cmdkItems.length;
      _cmdkItems.push(item);
      html+=`<div class="cmdk-item${idx===_cmdkActiveIdx?' active':''}" data-idx="${idx}" onmouseenter="_cmdkSetActive(${idx})" onclick="pickCmdPaletteItem(${idx})">
        <div class="cmdk-item-main">
          <div class="cmdk-item-title">
            <span class="cmdk-item-name">${escapeHtml(item.name)}</span>
            <span class="skill-cat-chip" style="--cat-c:${CAT_COLORS[item.cat]||'var(--indigo)'}">${catLabel(item.cat)}</span>
          </div>
          ${item.desc?`<div class="cmdk-item-sub">${escapeHtml(item.desc)}</div>`:''}
        </div>
      </div>`;
    });
  }
  remoteGroups.forEach(g=>{
    html+=`<div class="cmdk-group-label">${escapeHtml(g.agent)} (${g.items.length})</div>`;
    g.items.forEach(item=>{
      const idx=_cmdkItems.length;
      _cmdkItems.push(item);
      html+=`<div class="cmdk-item${idx===_cmdkActiveIdx?' active':''}" data-idx="${idx}" onmouseenter="_cmdkSetActive(${idx})" onclick="pickCmdPaletteItem(${idx})">
        <div class="cmdk-item-main">
          <div class="cmdk-item-title"><span class="cmdk-item-name">${escapeHtml(item.name)}</span></div>
          <div class="cmdk-item-sub">${item.desc?escapeHtml(item.desc)+' · ':''}${escapeHtml(item.rel)}</div>
        </div>
        <div class="cmdk-item-actions">
          <button class="btn btn-sm" onclick="event.stopPropagation();closeCmdPalette();switchAndShow('${esc(item.dir)}','${esc(item.name)}')">切目录</button>
        </div>
      </div>`;
    });
  });

  if(_cmdkRemoteLoading&&rawQ.length>=2){
    html+=`<div class="cmdk-empty" style="padding:12px">正在搜索其他目录…</div>`;
  }else if(!_cmdkItems.length){
    html=`<div class="cmdk-empty">${rawQ?'未找到匹配的 skill':'当前目录暂无 skill，输入关键词可搜索全部目录'}</div>`;
  }
  box.innerHTML=html;
}
function _cmdkSetActive(idx){
  _cmdkActiveIdx=idx;
  const box=$('cmdk-results');
  if(!box)return;
  box.querySelectorAll('.cmdk-item').forEach(el=>{
    el.classList.toggle('active',Number(el.dataset.idx)===idx);
  });
}
function pickCmdPaletteItem(idx){
  const item=_cmdkItems[idx];
  if(!item)return;
  closeCmdPalette();
  showSkill(item.name,item.dir||undefined);
}
function onCmdPaletteKeydown(e){
  if(e.key==='ArrowDown'){
    e.preventDefault();
    if(_cmdkItems.length){
      _cmdkActiveIdx=(_cmdkActiveIdx+1)%_cmdkItems.length;
      _cmdkSetActive(_cmdkActiveIdx);
      const active=$('cmdk-results')?.querySelector('.cmdk-item.active');
      if(active&&active.scrollIntoView)active.scrollIntoView({block:'nearest'});
    }
  }else if(e.key==='ArrowUp'){
    e.preventDefault();
    if(_cmdkItems.length){
      _cmdkActiveIdx=(_cmdkActiveIdx-1+_cmdkItems.length)%_cmdkItems.length;
      _cmdkSetActive(_cmdkActiveIdx);
      const active=$('cmdk-results')?.querySelector('.cmdk-item.active');
      if(active&&active.scrollIntoView)active.scrollIntoView({block:'nearest'});
    }
  }else if(e.key==='Enter'){
    e.preventDefault();
    pickCmdPaletteItem(_cmdkActiveIdx);
  }else if(e.key==='Escape'){
    e.preventDefault();
    closeCmdPalette();
  }
}

document.addEventListener('keydown',e=>{
  if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){
    e.preventDefault();
    const ov=$('cmdk-overlay');
    if(ov&&!ov.classList.contains('hidden'))closeCmdPalette();
    else openCmdPalette();
    return;
  }
  const tag=(e.target?.tagName||'').toUpperCase();
  const inInput=tag==='INPUT'||tag==='TEXTAREA'||tag==='SELECT'||e.target?.isContentEditable;
  if(e.key==='Escape'){
    const cmdk=$('cmdk-overlay');
    if(cmdk&&!cmdk.classList.contains('hidden')){closeCmdPalette();return;}
    const drw=$('skill-drawer-overlay');
    if(drw&&!drw.classList.contains('hidden')){closeSkillDrawer();return;}
    const mod=$('modal');
    if(mod&&!mod.classList.contains('hidden')){mod.classList.add('hidden');return;}
  }
  if(!inInput&&e.key==='/'){
    const cmdk=$('cmdk-overlay');
    const drw=$('skill-drawer-overlay');
    const mod=$('modal');
    const anyOpen=(cmdk&&!cmdk.classList.contains('hidden'))||(drw&&!drw.classList.contains('hidden'))||(mod&&!mod.classList.contains('hidden'));
    if(!anyOpen){e.preventDefault();openCmdPalette();}
    return;
  }
  if(!inInput&&(e.key==='ArrowUp'||e.key==='ArrowDown')){
    const drw=$('skill-drawer-overlay');
    if(drw&&!drw.classList.contains('hidden')){
      e.preventDefault();
      navigateDrawerSkill(e.key==='ArrowUp'?-1:1);
    }
  }
});
