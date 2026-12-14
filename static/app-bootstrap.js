/* ── Target selector (custom dropdown, lazy-rendered) ── */
let targets=[];
let targetGroups=[];
let _targetDropdownRendered=false;
let _targetDropdownQuery='';
let _targetDropdownShowAll=false;

function applyTargetsSummaryToSidebar(){
  const cur=targets.find(t=>t.is_current)||targets[0];
  if(cur){
    const tn=$('t-name');if(tn)tn.textContent=cur.name;
    const tc=$('t-count');if(tc)tc.textContent=cur.count;
  }
  const bs=$('badge-sources');
  if(bs)bs.textContent=targetGroups.length||targets.length;
  _targetDropdownRendered=false;
  const dd=$('target-dropdown');
  if(dd&&dd.classList.contains('open')){
    renderTargetDropdown();
  }
}

function toggleTargetDropdown(){
  const dd=$('target-dropdown');
  if(!dd)return;
  const opening=!dd.classList.contains('open');
  dd.classList.toggle('open');
  if(opening&&!_targetDropdownRendered){
    renderTargetDropdown();
  }
}
document.addEventListener('click',e=>{
  if(!e.target.closest('.target-bar')){
    const dd=$('target-dropdown');
    if(dd)dd.classList.remove('open');
  }
});

function onTargetDropdownSearch(val){
  _targetDropdownQuery=String(val||'');
  renderTargetDropdown({keepFocus:true});
}

function showAllTargetDropdown(ev){
  if(ev)ev.stopPropagation();
  _targetDropdownShowAll=true;
  renderTargetDropdown();
}

function renderTargetDropdown(opts={}){
  const dd=$('target-dropdown');
  if(!dd)return;
  _targetDropdownRendered=true;
  const q=_targetDropdownQuery.trim().toLowerCase();
  const allGroups=sortGroupsByCurrentAndSize(filterGroupsByView(targetGroups,'all'));
  const activeGroups=sortGroupsByCurrentAndSize(filterGroupsByView(targetGroups,'active'));
  let displayGroups;
  let hiddenCount=0;
  if(q){
    displayGroups=allGroups.map(g=>{
      const agentMatch=(g.agent||'').toLowerCase().includes(q);
      const dirs=agentMatch?g.dirs:g.dirs.filter(t=>((t.rel||t.path||'')+' '+(t.name||'')).toLowerCase().includes(q));
      return dirs.length?{...g,dirs}:null;
    }).filter(Boolean);
  }else if(_targetDropdownShowAll||!activeGroups.length){
    displayGroups=allGroups;
  }else{
    displayGroups=activeGroups;
    const activeDirCount=activeGroups.reduce((n,g)=>n+g.dirs.length,0);
    hiddenCount=Math.max(0,targets.length-activeDirCount);
  }
  const escFn=typeof escapeHtml==='function'?escapeHtml:(s=>String(s||''));
  const escAttr=typeof esc==='function'?esc:escFn;
  const groupsHtml=displayGroups.length?displayGroups.map(g=>{
    const isCurGroup=g.dirs.some(t=>t.is_current);
    const expanded=isCurGroup||!!q;
    const visibleDirs=[...g.dirs].sort((a,b)=>{
      const aCur=a.is_current?1:0;
      const bCur=b.is_current?1:0;
      if(aCur!==bCur)return bCur-aCur;
      return (b.count||0)-(a.count||0);
    });
    const gId='tg-'+g.agent.replace(/[^a-zA-Z0-9]/g,'');
    return`<div class="tg-wrap${isCurGroup?' tg-active':''}" style="border-bottom:1px solid var(--border-subtle)">
      <div class="target-opt" onclick="event.stopPropagation();toggleTgSub('${gId}',this)" style="padding:8px 10px">
        <span style="font-size:11px;transition:transform .15s" id="${gId}-arrow">${expanded?'▼':'▶'}</span>
        <div style="flex:1;min-width:0">
          <div style="font-weight:600;font-size:12px;display:flex;align-items:center;gap:5px">${escFn(g.agent)}${isCurGroup?'<span style="font-size:9px;color:var(--accent);font-weight:400">当前</span>':''}</div>
          <div style="font-size:10px;color:var(--text-muted)">${g.dirs.length} 个目录 · ${g.total_skills} skills</div>
        </div>
      </div>
      <div id="${gId}" style="display:${expanded?'block':'none'};background:var(--bg-card-alt)">
        ${visibleDirs.map(t=>{
          return`<div class="target-opt${t.is_current?' active':''}" onclick="event.stopPropagation();switchTarget('${escAttr(t.path)}')" style="padding:6px 10px 6px 14px" title="${escAttr(t.rel||t.path)}">
            <span style="flex:1;font-size:11px">${escFn(t.rel||t.path)}</span>
            <span class="to-count" style="font-size:10px">${t.count}</span>
          </div>`;
        }).join('')}
      </div>
    </div>`;
  }).join(''):`<div style="padding:14px 12px;font-size:11px;color:var(--text-muted);text-align:center">无匹配目录</div>`;

  const moreHtml=(!q&&hiddenCount>0)
    ?`<div class="target-dropdown-more" onclick="showAllTargetDropdown(event)">显示全部 ${targets.length} 个目录（含 ${hiddenCount} 个市场/缓存）</div>`
    :'';

  const searchBar=dd.querySelector('.target-dropdown-search');
  const listEl=dd.querySelector('.target-dropdown-list');
  if(opts.keepFocus&&searchBar&&listEl){
    listEl.innerHTML=groupsHtml+moreHtml;
    return;
  }
  dd.innerHTML=`<div class="target-dropdown-search-wrap" onclick="event.stopPropagation()">
    <input class="target-dropdown-search" type="text" value="${escAttr(_targetDropdownQuery)}" placeholder="搜索应用或目录（共 ${targets.length} 个）..." oninput="onTargetDropdownSearch(this.value)">
  </div><div class="target-dropdown-list">${groupsHtml}${moreHtml}</div>`;
}

async function updateTargetSelector(force=false,scope='full'){
  let data;
  try{data=await fetchTargets(force)}catch{return}
  if(!data)return;
  targets=data.targets||data;
  targetGroups=data.groups||[];
  applyTargetsSummaryToSidebar();
  if(scope==='dropdown') return;
  scheduleDashboardRender();
  if(scope==='full'&&typeof renderSources==='function') renderSources();
}

function toggleTgSub(id,head){
  const sub=$(id);
  const arrow=$(id+'-arrow');
  if(!sub)return;
  const isOpen=sub.style.display!=='none';
  sub.style.display=isOpen?'none':'block';
  if(arrow)arrow.textContent=isOpen?'▶':'▼';
}

async function switchTarget(path){
  $('target-dropdown').classList.remove('open');
  if(!path)return;
  selectedSkills.clear();_issueSelected.clear();srcSelectedSkills.clear();
  try{
    const r=await fetch('/api/target',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({target:path})});
    const d=await r.json();
    if(d.error){toast(d.error,'error');return}
    scan=d;skills=d?.installed||[];
    skills.forEach(s=>{if(s.description)s.description=safeDesc(s.description)});
    loadCategoryOverrides();
    skills.forEach(s=>{
      if(categoryOverrides[s.name]){s.category=categoryOverrides[s.name];s.categorySource='user'}
      else if(!s.category||s.category===''||!CAT_NAMES[s.category]){
        s.category=classifySkillJS(s.name,s.description);s.categorySource='keyword'
      }else{s.categorySource='frontmatter'}
    });
    // Optimistically mark the new current target and sync the cache so dropdown stays correct
    targets.forEach(t=>{t.is_current=(t.path===path)});
    if(_targetsCache&&_targetsCache.targets){
      _targetsCache.targets.forEach(t=>{t.is_current=(t.path===path)});
    }
    render({skipTargetFetch:true});
    applyTargetsSummaryToSidebar();
    if(typeof invalidateRecentCache==='function'){
      invalidateRecentCache();
      if($('view-recent')?.classList.contains('active')&&typeof renderRecentView==='function')renderRecentView(true);
    }
    saveSwrSnapshot({fastScan:d,targets:_targetsCache});
    toast(`已切换 (${d.duration_ms}ms)`);
    // Refresh global stats asynchronously
    fetch('/api/global-stats').then(r=>r.json()).catch(()=>null).then(gs=>{
      if(gs){globalStats=gs;saveSwrSnapshot({globalStats:gs});scheduleDashboardRender({categories:true})}
    });
  }catch(e){toast('切换失败: '+e.message,'error')}
}

loadData();

/* — footer copy-to-clipboard — */
function copyChip(el,text,label){
  navigator.clipboard.writeText(text).then(function(){
    el.classList.add('copied');
    var orig=el.querySelector('span').textContent;
    el.querySelector('span').textContent='已复制';
    showCopyToast('✓ 已复制'+label+'：'+text);
    setTimeout(function(){
      el.classList.remove('copied');
      el.querySelector('span').textContent=orig;
    },1800);
  });
}
function showCopyToast(msg){
  var t=document.querySelector('.copy-toast');
  if(!t){t=document.createElement('div');t.className='copy-toast';document.body.appendChild(t);}
  t.textContent=msg;t.classList.add('show');
  setTimeout(function(){t.classList.remove('show');},2200);
}

/* ── Operation history ── */
const HISTORY_OP_LABELS={
  move_to_trash:'移入垃圾站',
  empty_trash:'清空垃圾站',
  delete:'永久删除',
  restore:'恢复',
  switch_target:'切换目标目录',
  install:'安装 skill',
  copy:'复制 skill',
  update:'更新 skill',
  fix:'修复 skill',
  add_source:'添加路径',
  remove_source:'移除路径',
  rehash:'确认内容变更'
};
const HISTORY_STATUS_LABELS={
  ok:'成功',
  partial:'部分成功',
  failed:'失败',
  blocked:'被阻止'
};
let _historyHideSwitch=true;
async function loadHistory(){
  const list=$('history-list');
  if(!list)return;
  list.innerHTML='<div class="empty" style="padding:30px 0">加载中...</div>';
  try{
    const rows=await fetch(`/api/history?limit=200${_historyHideSwitch?'&hide=switch_target':''}`).then(r=>r.json()).catch(()=>[]);
    if(!rows||!rows.length){
      list.innerHTML='<div class="empty" style="padding:30px 0">暂无操作记录</div>';
      return;
    }
    const html=rows.slice().reverse().map(row=>{
      const op=HISTORY_OP_LABELS[row.op]||row.op;
      const status=HISTORY_STATUS_LABELS[row.status]||row.status;
      const statusColor=row.status==='ok'?'var(--green)':row.status==='partial'?'var(--amber)':'var(--red)';
      const paths=(row.paths||[]).map(p=>`<div style="font-family:monospace;font-size:11px;color:var(--text-dim);line-height:1.5;padding:2px 0;word-break:break-all">${escapeHtml(p)}</div>`).join('');
      const detail=row.detail?`<details style="margin-top:6px"><summary style="font-size:11px;color:var(--text-muted);cursor:pointer">详情</summary><pre style="font-size:10px;color:var(--text-dim);background:var(--bg-card-alt);padding:8px;border-radius:6px;margin-top:6px;overflow:auto;max-height:200px">${escapeHtml(JSON.stringify(row.detail,null,2))}</pre></details>`:'';
      return `<div class="card" style="margin-bottom:10px">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px">
          <span style="font-size:12px;font-weight:600;color:var(--text)">${escapeHtml(op)}</span>
          <span style="font-size:11px;color:${statusColor};font-weight:500">${escapeHtml(status)}</span>
          <span style="font-size:11px;color:var(--text-muted)">${row.count||0} 项</span>
          <span style="font-size:11px;color:var(--text-muted);margin-left:auto">${escapeHtml(row.ts||'')}</span>
        </div>
        <div style="margin-top:4px">${paths}</div>
        ${detail}
      </div>`;
    }).join('');
    list.innerHTML=`<div style="margin-bottom:12px;font-size:12px;color:var(--text-muted);display:flex;align-items:center;gap:8px;flex-wrap:wrap"><span>最近 ${rows.length} 条${_historyHideSwitch?' · 已隐藏切目录':''}</span><button class="btn btn-sm" onclick="_historyHideSwitch=${!_historyHideSwitch};loadHistory()">${_historyHideSwitch?'显示切目录':'隐藏切目录'}</button></div>${html}`;
  }catch(e){
    list.innerHTML='<div class="empty" style="padding:30px 0;color:var(--red)">加载失败：'+escapeHtml(e.message)+'</div>';
  }
}
