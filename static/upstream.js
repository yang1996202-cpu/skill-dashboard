// ── 上游检测视图(从「健康检测」独立出来的一级菜单) ──
// 集中两件事:① 上游检测(查上游新版本,消耗 GitHub API)② 可补来源(用户根内三信号全空的 skill,补上游)。
// 数据复用全局 health/scanResult(由 runScan 填充),后端接口不变。
// 旧入口(issues 页 upstream/recover tab、sources 页补来源 badge)已删,只留本视图。
let _upstreamTab='upstream'; // 'upstream' | 'recover'
let _upShowAll=false;        // 上游 tab「基线未知/检测失败」列表截断
let _upRecoverShowAll=false; // recover tab 目录截断
const _rcGroupData={};       // recover 目录卡懒展开数据(renderUpstreamView 填)
let _upstreamBatchState=null;  // {running,total,done,ok,failed,warnings,deduped,failures}
let _upstreamBatchResult=null; // 上一次批量更新汇总,保留到下次检测/批量更新

// 按真实 skill 目录去重；fallback 必须带 name，不能只用父目录，
// 否则同一 skills 根下的多个 skill 会被错误合并成一个更新任务。
function collectUniqueOutdatedUpstreams(upstreamAll){
  return collectUniqueUpstreamRows(upstreamAll).filter(s=>s.status==='outdated'&&s.installed_commit&&isDashboardManagedUpstreamRow(s));
}

function isRecoveryActionableRow(row){
  const target=typeof _dirTarget==='function'?_dirTarget(row?.dir):null;
  if(target&&(target.package_role==='buddy-user-root'||target.layer==='app-embedded'||target.is_symlink_farm))return false;
  if(typeof row?.recovery_actionable==='boolean')return row.recovery_actionable;
  // 兼容升级前的 scan-result 缓存：用已加载的 targets 在前端重算，避免用户
  // 必须先重扫才能把项目集、应用资源和临时目录从 200+ 待办里移出去。
  return !!target&&sourceCapabilityBucket(target)==='active-user'&&!target.is_symlink_farm;
}

function upstreamBatchProgressHtml(){
  const s=_upstreamBatchState;
  if(!s?.running)return '';
  const pct=s.total?Math.round(s.done*100/s.total):0;
  return `<div id="upstream-batch-progress" style="padding:10px 12px;margin-bottom:10px;border:1px solid var(--border);border-radius:8px;background:var(--bg-card-alt)">
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:7px;font-size:11px"><b style="color:var(--text)">批量更新中</b><span id="upstream-batch-count">${s.done} / ${s.total}</span><span id="upstream-batch-summary" style="color:var(--text-muted)">成功 ${s.ok} · 失败 ${s.failed}</span></div>
    <div style="height:6px;border-radius:999px;background:var(--border);overflow:hidden"><div id="upstream-batch-bar" style="height:100%;width:${pct}%;background:var(--accent);transition:width .2s"></div></div>
  </div>`;
}

function upstreamBatchResultHtml(){
  const r=_upstreamBatchResult;
  if(!r)return '';
  const failures=r.failures||[];
  const shown=failures.slice(0,8).map(x=>x.name);
  const remaining=Math.max(0,failures.length-shown.length);
  const details=failures.length?`<details style="margin-top:8px"><summary style="cursor:pointer;color:var(--red)">查看 ${failures.length} 项完整失败原因</summary><div style="margin-top:6px;display:grid;gap:4px">${failures.map(x=>`<div style="font-size:10px;color:var(--text-muted)"><b style="color:var(--text)">${escapeHtml(x.name||'未知 skill')}</b>${x.target?` <span style="font-family:var(--mono)">${escapeHtml(String(x.target).replace(/^\/Users\/[^/]+/,'~'))}</span>`:''} · ${escapeHtml(x.error||'更新失败')}</div>`).join('')}</div></details>`:'';
  return `<div class="notice-line" style="display:block;margin-bottom:10px"><div style="display:flex;align-items:center;gap:8px"><span style="flex:1">批量更新完成：成功 ${r.ok}/${r.total}${r.failed?` · 失败 ${r.failed}`:''}${r.warnings?` · 状态同步警告 ${r.warnings}`:''}${r.repositories?` · 合并为 ${r.repositories} 次仓库下载`:''}${r.deduped?` · 合并 ${r.deduped} 个软链接副本`:''}${shown.length?` · 失败项 ${shown.map(esc).join('、')}${remaining?`，另 ${remaining} 项`:''}`:''}</span><button class="btn btn-sm" onclick="_upstreamBatchResult=null;renderUpstreamView()">关闭</button></div>${details}</div>`;
}

function updateUpstreamBatchProgressDom(){
  const s=_upstreamBatchState;if(!s)return;
  const count=$('upstream-batch-count');if(count)count.textContent=`${s.done} / ${s.total}`;
  const summary=$('upstream-batch-summary');if(summary)summary.textContent=`成功 ${s.ok} · 失败 ${s.failed}`;
  const bar=$('upstream-batch-bar');if(bar)bar.style.width=`${s.total?Math.round(s.done*100/s.total):0}%`;
  const btn=$('upstream-update-all-btn');if(btn)btn.textContent=`更新中 ${s.done}/${s.total}`;
}

// 新视图永远跑 upstream 检测;附加 issues 页 _scanChecks 的 same-name/content-changes
// 保持 scanResult 完整(切去 issues 页数据还在,不污染)。runScan deferRender 跳过 renderIssues。
async function runUpstreamScan(opts={}){
  if(_upstreamBatchState?.running){toast('批量更新进行中，请完成后再检测','error');return}
  const checks=[...new Set([...(_scanChecks||[]),'upstream'])];
  const btn=$('upstream-scan-btn');
  const oldText=btn?btn.textContent:'';
  if(btn){btn.disabled=true;btn.textContent='⏳ 检测中(打 GitHub API,可能几十秒)...';}
  try{
    await runScan(null,{...opts,checks,deferRender:true,preserveIssueView:true});
    _upstreamBatchResult=null;
    renderUpstreamView();
    updateDiagBadges();
  }catch(e){
    if(btn){btn.disabled=false;btn.textContent=oldText;}
    throw e;
  }
}

// 扫描配置区:scope 复用全局 _scanScope(与 issues 页共享);upstream 固定跑(本视图主功能)。
function renderUpstreamScanConfig(){
  const scopeLabelMap={current:'当前目录',active:'当前可用',inventory:'来源库存',review:'待复核',all:'全部目录'};
  const scopeLabel=scanResult?(scopeLabelMap[scanResult.scope]||scanResult.scope||'当前可用'):'';
  const tokenOk=scanResult?.github_token_configured;
  const est=scanResult?.upstream_api_estimate||0;
  const rl=scanResult?.github_rate_limit||{};
  let apiHint='';
  if(scanResult&&est>0){
    const quota=tokenOk?'5000 次/小时':'60 次/小时';
    apiHint=`<span style="color:var(--amber);margin-left:8px" title="upstream 检测对每个 skill 调 GitHub API">上游检测: ${est} 个 skill ≈ ${est} 次 API(${quota})</span>`;
    if(rl.limited){
      apiHint+=`<span style="color:var(--red);margin-left:8px" title="已触发 GitHub 限流">限流中,约 ${rl.reset_in_sec?Math.ceil(rl.reset_in_sec/60):0} 分钟后重置</span>`;
    }
  }
  const scopeBtn=(scope,label,title)=>{
    const active=_scanScope.has(scope);
    const check=active?'<span style="display:inline-block;width:10px;height:10px;border:1.5px solid currentColor;border-radius:2px;position:relative;vertical-align:-1px;margin-right:3px"><span style="position:absolute;left:1px;top:-2px;font-size:9px;line-height:1">✓</span></span>':'<span style="display:inline-block;width:10px;height:10px;border:1.5px solid var(--text-muted);border-radius:2px;vertical-align:-1px;margin-right:3px"></span>';
    return `<button class="btn btn-sm ${active?'btn-primary':''}" onclick="setScanScope('${scope}');renderUpstreamView()" title="${esc(title)}" style="${active?'':'background:var(--bg-card-alt);color:var(--text-muted)'}">${check}${label}</button>`;
  };
  let statusHtml='';
  if(scanResult){
    statusHtml=`<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 0;font-size:11px;color:var(--text-muted)">
      <span>上次扫描:${scopeLabel} · ${scanResult.scanned_dirs} 目录 · ${(scanResult.duration_ms/1000).toFixed(1)}s</span>
      ${tokenOk?`<span style="color:var(--green);margin-left:8px" title="已配置 GITHUB_TOKEN,额度 5000 次/小时">🔐 Token 已配置</span>`:`<span style="color:var(--amber);margin-left:8px" title="未配置 GITHUB_TOKEN,GitHub API 未认证额度 60 次/小时">⚠ 未配置 Token</span>`}
      ${apiHint}
    </div>`;
  }
  return `<div class="card" style="border-left:3px solid var(--accent);margin-bottom:12px">
    <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:8px">
      <button class="btn btn-primary" id="upstream-scan-btn" onclick="runUpstreamScan()" ${_upstreamBatchState?.running?'disabled':''} title="扫描选中范围,检测上游新版本 + 列出可补来源">🔍 开始上游检测</button>
      <button class="btn btn-sm" onclick="clearUpstreamCache()" ${_upstreamBatchState?.running?'disabled':''} title="清空上游检测缓存(24h 短路缓存),下次检测每个 skill 都走真实 GitHub API。已检测过没变的 skill 默认不烧 API,缓存可强制重查">🗑 清缓存</button>
      <span style="font-size:11px;color:var(--text-muted)">扫描选中范围,检测上游新版本 + 列出用户技能根内可补来源的 skill。项目集、应用资源和临时目录不计入待办。已检测过、SKILL.md 没变的成功结果 24h 内不重复烧 API。</span>
      <div style="display:flex;gap:4px;align-items:center;margin-left:auto" title="扫描范围跟能力来源页视图映照">
        ${scopeBtn('current','当前目录','只扫当前 target 目录')}
        ${scopeBtn('active','当前可用','映照「能力来源 → 当前可用」')}
        ${scopeBtn('inventory','来源库存','映照「能力来源 → 来源库存」')}
        ${scopeBtn('review','待复核','映照「能力来源 → 待复核」')}
      </div>
    </div>
    <div style="font-size:11px;color:var(--text-muted)">扫描范围: ${getSelectedScanScopeTargets().length} 目录(多选 toggle,再点取消)</div>
    ${statusHtml}
  </div>`;
}

function renderUpstreamView(){
  const list=$('upstream-list');
  if(!list)return;
  const upstreams=health?.upstream_sources||[];
  const upstreamAll=upstreams.filter(s=>s.repo);
  const uniqueUpstreamCount=collectUniqueUpstreamRows(upstreamAll).length;
  const unknownSourceRows=(health?.source_status||[]).filter(s=>s.source==='unknown');
  const recoverDirs=unknownSourceRows.filter(isRecoveryActionableRow);
  const ignoredRecoverCount=Math.max(0,unknownSourceRows.length-recoverDirs.length);
  const tabs=[
    {key:'upstream',emoji:'🔗',label:'上游检测',title:'按真实 skill 目录去重；多个 Agent 指向同一目录只算一项',count:uniqueUpstreamCount},
    {key:'recover',emoji:'◆',label:'可补来源',title:`用户技能根内没有任何上游来源留痕的 skill；项目集等目录级来源不计入待办${ignoredRecoverCount?`，已排除 ${ignoredRecoverCount} 项`:''}`,count:recoverDirs.length},
  ];
  const curDef=tabs.find(t=>t.key===_upstreamTab)||tabs[0];
  _upstreamTab=curDef.key;
  const tabBtn=(t)=>`<button class="issue-tab ${_upstreamTab===t.key?'active':''}" onclick="_upstreamTab='${t.key}';_upShowAll=false;_upRecoverShowAll=false;renderUpstreamView()" title="${esc(t.title||'')}"><span>${t.emoji}</span><span>${t.label}</span>${t.count?`<b>${t.count}</b>`:''}</button>`;

  let h=`<div style="margin-bottom:8px;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
    <h3 style="font-size:15px;font-weight:600">🔗 上游检测</h3>
    <span style="font-size:11px;color:var(--text-muted)">追踪 skill 上游仓库新版本 + 补齐缺失来源</span>
  </div>`;
  h+=renderUpstreamScanConfig();

  // 未扫描且无数据 → 空状态
  if(!scanResult&&(!health||(!upstreams.length&&!recoverDirs.length))){
    h+=`<div class="empty" style="padding:30px 0">点击「🔍 开始上游检测」扫描目录,查看上游新版本与待补来源 skill。</div>`;
    list.innerHTML=h;
    return;
  }

  h+='<div class="issue-tabs">'+tabs.map(tabBtn).join('')+'</div>';

  const LIMIT=12;
  if(_upstreamTab==='upstream'){
    h+=renderUpstreamTab(upstreamAll,LIMIT);
  }else{
    h+=renderRecoverTab(recoverDirs,LIMIT,ignoredRecoverCount);
  }
  list.innerHTML=h;
}

// ── 上游检测 tab：过时 / 基线未知 / 检测失败 / 已最新 ──
function renderUpstreamTab(upstreamAll,LIMIT){
  if(!upstreamAll.length){
    return `<div class="empty" style="padding:30px 0">✅ 没有检测到带上游仓库的 skill(未配置 Token 时也只列已识别来源的;点「开始上游检测」刷新)。</div>`;
  }
  const uniqueAll=collectUniqueUpstreamRows(upstreamAll);
  const confirmedOutdated=uniqueAll.filter(s=>s.status==='outdated'&&s.installed_commit);
  const uniqueOutdated=confirmedOutdated.filter(isDashboardManagedUpstreamRow);
  const hostManagedOutdated=confirmedOutdated.filter(s=>!isDashboardManagedUpstreamRow(s));
  const baselineUnknown=uniqueAll.filter(s=>s.status==='baseline_unknown');
  const detectionFailed=uniqueAll.filter(s=>s.status==='unknown');
  const current=uniqueAll.filter(s=>s.status==='current');
  const duplicateCopies=Math.max(0,upstreamAll.length-uniqueAll.length);
  const headTag=[
    `${uniqueAll.length} 项`,
    duplicateCopies&&`${duplicateCopies} 个目录副本`,
    uniqueOutdated.length&&`${uniqueOutdated.length} 个过时`,
    hostManagedOutdated.length&&`${hostManagedOutdated.length} 个宿主管理`,
    baselineUnknown.length&&`${baselineUnknown.length} 个基线未知`,
    detectionFailed.length&&`${detectionFailed.length} 个未完成检测`,
    current.length&&`${current.length} 个已最新`,
  ].filter(Boolean).join(' · ');
  const SOURCE_LABEL={
    'steal-meta':['来源留痕','通过 Dashboard 安装或后来补登记的 GitHub 来源'],
    'git-remote':['Git仓库','目录本身是一个 Git 仓库,可 git pull'],
    'vercel-lock':['NPX/Vercel','通过 npx skills add 安装,记录在 ~/.agents/.skill-lock.json'],
    'unknown':['未知','无法识别上游来源']
  };
  const batchRunning=_upstreamBatchState?.running;
  let h=`<section class="issue-section"><div class="issue-section-head"><div><h3>🔗 上游追踪</h3><p>只有“已确认过时”才可更新；基线未知与检测失败不会进入一键更新。</p></div><div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;justify-content:flex-end"><span>${headTag}</span>${uniqueOutdated.length?`<button class="btn btn-sm btn-primary" id="upstream-update-all-btn" onclick="updateAllOutdatedUpstreams()" ${batchRunning?'disabled':''} title="更新当前检测结果中的全部已确认过时 skill；按真实目录去重，最多并发 3 个">${batchRunning?`更新中 ${_upstreamBatchState.done}/${_upstreamBatchState.total}`:`⚡ 一键更新 (${uniqueOutdated.length})`}</button>`:''}</div></div>`;
  h+=`<div class="card issue-list-card">`;
  h+=upstreamBatchProgressHtml()+upstreamBatchResultHtml();

  if(uniqueOutdated.length){
    const upByAgent={};
    uniqueOutdated.forEach(s=>{
      const agent=_dirCategory(s.dir);
      (upByAgent[agent]=upByAgent[agent]||[]).push(s);
    });
    h+=`<div class="issue-card-grid">`;
    Object.entries(upByAgent).forEach(([agent,skills])=>{
      const cm=CAT_META[agent]||CAT_META.unknown;
      h+=`<div style="border:1px solid var(--border-subtle);border-radius:8px;overflow:hidden">
        <div style="display:flex;align-items:center;gap:8px;padding:8px 12px;background:var(--bg-card-alt);cursor:pointer" onclick="var b=this.parentElement.querySelector('.up-body');var on=b.style.display==='none';b.style.display=on?'block':'none';this.querySelector('.up-arrow').textContent=on?'▼':'▶'">
          <span class="up-arrow" style="font-size:10px;color:var(--text-muted)">▶</span>
          <span style="font-size:13px;font-weight:600">${cm?.name||agent}</span>
          <span style="font-size:11px;color:var(--red);background:var(--bg-card);padding:1px 6px;border-radius:999px">${skills.length} 个过时</span>
        </div>
        <div class="up-body" style="display:none;padding:6px 12px 10px">
          ${skills.map(s=>{
            const [sourceLabel,sourceTitle]=SOURCE_LABEL[s.source||'unknown']||SOURCE_LABEL.unknown;
            const canonical=s.canonical_dir||s.dir;
            const updateLabel=s.source==='vercel-lock'?'NPX 更新':s.source==='git-remote'?'Git 更新':'更新';
            const copyCount=s.copies.length;
            const copyHint=copyCount>1?`&#10;共 ${copyCount} 个副本: ${s.copies.map(c=>(c.dir||'').replace(/^\/Users\/[^/]+/,'~')).join(', ')}`:'';
            return `<div class="issue-row">
              ${issueDirBadge(s.dir)}
              <div style="flex:1;min-width:0"><div style="display:flex;align-items:center;gap:6px"><span style="font-size:13px;font-weight:500">${s.name}</span>${copyCount>1?`<span style="font-size:10px;color:var(--text-muted);background:var(--bg-card-alt);padding:1px 5px;border-radius:999px" title="${esc(copyHint)}">+${copyCount-1} 副本</span>`:''}</div><div style="font-size:11px;color:var(--text-muted)">${s.repo}</div><div style="font-size:10px;color:var(--text-muted);font-family:monospace" title="当前版本 → 上游最新版本">${s.installed_commit.slice(0,8)} → ${(s.latest_commit||'?').slice(0,8)}</div>${renderIssuePath(canonical)}</div>
              <span style="font-size:11px;color:var(--red)">⚠ 过时</span>
              <span style="font-size:10px;color:var(--text-muted);white-space:nowrap" title="${esc(sourceTitle)}${copyHint}">${sourceLabel}</span>
              <button class="btn btn-sm" onclick="updateUpstream('${esc(s.name)}',{target:this},'${esc(canonical)}')" ${batchRunning?'disabled':''}>${updateLabel}</button>
            </div>`;
          }).join('')}
        </div>
      </div>`;
    });
    h+=`</div>`;
  }
  if(hostManagedOutdated.length){
    h+=`<div style="display:flex;align-items:center;gap:8px;margin-top:10px;padding:9px 12px;border:1px solid var(--border-subtle);border-radius:8px;background:var(--bg-card-alt)"><span style="font-size:13px;font-weight:600;color:var(--text-muted)">宿主/插件管理</span><span style="font-size:11px;color:var(--text-muted);background:var(--bg-card);padding:1px 6px;border-radius:999px">${hostManagedOutdated.length} 个上游变化</span><span style="font-size:10px;color:var(--text-muted)">仅展示检测结论，不由 Dashboard 覆盖更新</span></div>`;
  }

  const renderReviewGroup=(rows,title,color,description,kind)=>{
    if(!rows.length)return '';
    const shown=_upShowAll?rows:rows.slice(0,LIMIT);
    let out=`<div style="border:1px solid var(--border-subtle);border-radius:8px;overflow:hidden;margin-top:10px">
      <div style="display:flex;align-items:center;gap:8px;padding:8px 12px;background:var(--bg-card-alt)">
        <span style="font-size:13px;font-weight:600;color:${color}">${title}</span>
        <span style="font-size:11px;color:var(--text-muted);background:var(--bg-card);padding:1px 6px;border-radius:999px">${rows.length} 个</span>
        <span style="font-size:10px;color:var(--text-muted)">${description}</span>
      </div><div style="padding:6px 12px 10px">`;
    shown.forEach(s=>{
      const canonical=s.canonical_dir||s.dir;
      const copyCount=s.copies.length;
      const action=kind==='baseline'?`<button class="btn btn-sm" onclick="establishUpstreamBaseline('${esc(canonical)}',this)" ${batchRunning?'disabled':''}>建立基线</button>`:'';
      const failureLabel={access:'权限不足','upstream-path-missing':'上游路径失效',network:'网络失败','rate-limit':'API 限流',query:'检测失败'}[s.error_kind]||'检测失败';
      out+=`<div class="issue-row">${issueDirBadge(s.dir)}<div style="flex:1;min-width:0"><div style="display:flex;align-items:center;gap:6px"><span style="font-size:13px;font-weight:500">${s.name}</span>${copyCount>1?`<span style="font-size:10px;color:var(--text-muted)">+${copyCount-1} 副本</span>`:''}</div><div style="font-size:11px;color:var(--text-muted)">${s.repo}</div><div style="font-size:10px;color:${color}">${esc(s.error||(kind==='baseline'?'已记录来源，但没有本地安装 commit':'无法查询上游最新版本'))}</div>${renderIssuePath(canonical)}</div><span style="font-size:11px;color:${color}">${kind==='baseline'?'基线未知':failureLabel}</span>${action}</div>`;
    });
    if(rows.length>LIMIT){
      out+=_upShowAll
        ?`<div class="notice-line"><span>显示全部 ${rows.length} 个</span><button class="btn btn-sm" onclick="_upShowAll=false;renderUpstreamView()">只看前 ${LIMIT}</button></div>`
        :`<div class="notice-line"><span>显示前 ${LIMIT} / 共 ${rows.length} 个</span><button class="btn btn-sm btn-primary" onclick="_upShowAll=true;renderUpstreamView()">显示全部</button></div>`;
    }
    return out+`</div></div>`;
  };
  h+=renderReviewGroup(baselineUnknown,'基线未知','var(--amber)','有来源，但不知道本地对应哪个 commit；先确认内容或覆盖安装。','baseline');
  h+=renderReviewGroup(detectionFailed,'未完成检测','var(--red)','来源和本地基线均已知，但上游查询未完成；每项会区分权限、网络、限流或路径失效。','failed');
  if(current.length){
    h+=`<div style="display:flex;align-items:center;gap:8px;margin-top:10px;padding:9px 12px;border:1px solid var(--border-subtle);border-radius:8px;background:var(--bg-card-alt)"><span style="font-size:13px;font-weight:600;color:var(--green)">✓ 已最新</span><span style="font-size:11px;color:var(--text-muted);background:var(--bg-card);padding:1px 6px;border-radius:999px">${current.length} 个</span><span style="font-size:10px;color:var(--text-muted)">无需操作，不展开明细</span></div>`;
  }
  h+=`</div></section>`;
  return h;
}

function trackedSourceUrl(repo,ref='main',subdir=''){
  let url=`https://github.com/${repo}`;
  if(subdir)url+=`/tree/${ref||'main'}/${subdir}`;
  return url;
}

// 旧 skill 后补来源时可能只有 repo、没有 installed_commit。先 clone+hash：
// 内容一致就只补 commit；不一致则经用户确认后复用单项更新（自动快照）覆盖安装。
async function establishUpstreamBaseline(canonical,btn){
  const row=collectUniqueUpstreamRows(health?.upstream_sources||[]).find(s=>(s.canonical_dir||s.dir)===canonical);
  if(!row)return toast('找不到这条上游记录，请重新检测','error');
  const old=btn?.textContent||'建立基线';
  if(btn){btn.disabled=true;btn.textContent='校验中...';}
  try{
    const probeUrl=row.url||trackedSourceUrl(row.repo,row.ref,row.subdir);
    const p=await fetch('/api/probe-source',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:probeUrl,skill_dir:canonical})}).then(r=>r.json());
    if(!p.ok)throw new Error(p.error||'来源校验失败');
    const skills=p.skills||[];
    const pick=(row.subdir&&skills.find(s=>s.subdir===row.subdir))||skills.find(s=>s.match)||skills.find(s=>s.name===row.name)||skills[0];
    if(!pick)throw new Error('仓库里没有找到对应的 SKILL.md');
    if(pick.match&&!p.commit)throw new Error('内容一致，但没有取得仓库 commit，未写入基线');
    const ref=p.ref||row.ref||'main';
    const url=trackedSourceUrl(p.repo||row.repo,ref,pick.subdir||'');
    if(!pick.match){
      const overwrite=confirm(`“${row.name}”本地内容与上游不一致。\n\n确定覆盖安装并建立基线吗？\n更新前会自动保留快照；取消则不改文件也不改来源记录。`);
      if(!overwrite)return;
    }
    const attach=await fetch('/api/attach-source',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
      skill_dir:canonical,repo:p.repo||row.repo,subdir:pick.subdir||'',ref,url,
      installed_commit:pick.match?p.commit:'',
    })}).then(r=>r.json());
    if(!attach.ok)throw new Error(attach.error||'来源记录失败');
    if(pick.match){
      await loadCachedScanResult();
      renderUpstreamView();
      updateDiagBadges();
      toast(`已建立基线：${row.name} @ ${p.commit.slice(0,8)}`);
      return;
    }
    if(btn)btn.textContent='覆盖安装中...';
    const updated=await requestUpstreamUpdate(row.name,canonical);
    await loadCachedScanResult();
    renderUpstreamView();
    updateDiagBadges();
    if(!updated.ok)throw new Error(`来源已登记，但覆盖安装失败：${updated.error||'未知错误'}`);
    toast(`已覆盖安装并建立基线：${row.name}`);
  }catch(e){
    toast(e.message||'建立基线失败','error');
  }finally{
    if(btn?.isConnected){btn.disabled=false;btn.textContent=old;}
  }
}

async function requestUpstreamBatchUpdate(items){
  const response=await fetch('/api/upstream/batch-update',{
    method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({items:items.map(s=>({name:s.name,target:s.canonical_dir||s.dir}))}),
  });
  try{return await response.json()}
  catch{return{ok:false,error:`批量更新接口返回异常 (${response.status})`,results:[]}}
}

// 当前扫描结果已明确哪些 skill 过时；批量更新只消费这份列表，不重新跑 upstream scan。
// 同一 repo@ref 合并为一次后端请求，后端只 clone 一次并复用到不同目标目录；
// 仓库下载失败会自动重试一次，且不影响其他仓库组继续更新。
async function updateAllOutdatedUpstreams(){
  if(_upstreamBatchState?.running)return;
  const raw=(health?.upstream_sources||[]).filter(s=>normalizedUpstreamStatus(s)==='outdated'&&s.installed_commit);
  const items=collectUniqueOutdatedUpstreams(raw);
  if(!items.length){toast('当前没有需要更新的 skill');return}
  const sourceCounts={};
  items.forEach(s=>{sourceCounts[s.source||'unknown']=(sourceCounts[s.source||'unknown']||0)+1});
  const sourceLabel={'steal-meta':'来源留痕','git-remote':'Git','vercel-lock':'NPX/Vercel','unknown':'未知来源'};
  const sourceText=Object.entries(sourceCounts).map(([k,n])=>`${sourceLabel[k]||k} ${n}`).join(' · ');
  const deduped=Math.max(0,raw.length-items.length);
  const groups=Object.values(items.reduce((acc,item)=>{
    const key=`${item.repo||''}@${item.ref||'main'}`;
    (acc[key]=acc[key]||[]).push(item);
    return acc;
  },{}));
  const preview=items.slice(0,10).map(s=>s.name).join('、')+(items.length>10?` 等 ${items.length} 个`:``);
  const ok=confirm(`确认一键更新 ${items.length} 个过时 skill？\n\n${sourceText}${deduped?`\n已合并 ${deduped} 个指向同一真实目录的副本。`:''}\n将合并为 ${groups.length} 次仓库下载。\n\n${preview}\n\n每项更新前会保留快照；仓库下载失败自动重试一次，单个仓库失败不会中断整批。`);
  if(!ok)return;

  _upstreamBatchResult=null;
  _upstreamBatchState={running:true,total:items.length,done:0,ok:0,failed:0,warnings:0,deduped,repositories:groups.length,failures:[]};
  renderUpstreamView();
  let cursor=0;
  const worker=async()=>{
    while(true){
      const index=cursor++;
      if(index>=groups.length)return;
      const group=groups[index];
      try{
        const response=await requestUpstreamBatchUpdate(group);
        const rows=Array.isArray(response.results)&&response.results.length
          ?response.results
          :group.map(item=>({name:item.name,ok:false,error:response.error||'批量更新失败'}));
        rows.forEach(row=>{
          if(row.ok){
            _upstreamBatchState.ok++;
            if(row.cache_synced===false)_upstreamBatchState.warnings++;
          }else{
            _upstreamBatchState.failed++;
            _upstreamBatchState.failures.push({name:row.name,target:row.target,error:row.error||'更新失败'});
          }
          _upstreamBatchState.done++;
        });
      }catch(e){
        group.forEach(item=>{
          _upstreamBatchState.failed++;
          _upstreamBatchState.done++;
          _upstreamBatchState.failures.push({name:item.name,target:item.canonical_dir||item.dir,error:e.message||'请求失败'});
        });
      }
      updateUpstreamBatchProgressDom();
    }
  };
  await Promise.all(Array.from({length:Math.min(2,groups.length)},()=>worker()));
  const completed={..._upstreamBatchState,running:false};
  _upstreamBatchResult=completed;
  invalidateTargetsCache();
  await loadData();
  await loadCachedScanResult();
  _upstreamBatchState=null;
  renderUpstreamView();
  updateDiagBadges();
  toast(`批量更新完成：成功 ${completed.ok}/${completed.total}${completed.failed?`，失败 ${completed.failed}`:''}${completed.warnings?`，状态同步警告 ${completed.warnings}`:''}`);
}

// ── 可补来源 tab:按目录分组,卡内 skill 懒展开 ──
function renderRecoverTab(recoverDirs,LIMIT,ignoredCount=0){
  if(!recoverDirs.length){
    return `<div class="empty" style="padding:30px 0">✅ 用户技能根内没有待补来源的 skill${ignoredCount?`；另有 ${ignoredCount} 个项目集/应用资源项按目录管理，未计入待办`:''}。点「开始上游检测」刷新。</div>`;
  }
  const recoverGroups={};
  recoverDirs.forEach(s=>{(recoverGroups[s.dir]=recoverGroups[s.dir]||[]).push(s);});
  const recoverGroupList=Object.entries(recoverGroups)
    .map(([dir,skills])=>({dir,skills}))
    .sort((a,b)=>b.skills.length-a.skills.length);
  let h=`<section class="issue-section"><div class="issue-section-head"><div><h3 style="color:var(--amber)">◆ 可补来源</h3><p>只列用户技能根内三种来源信号全空的 skill。项目集、应用资源、临时目录由外层目录管理，不要求逐个补来源${ignoredCount?`，本次已排除 ${ignoredCount} 项`:''}。</p></div><span>${recoverDirs.length} skill · ${recoverGroupList.length} 目录</span></div>`;
  h+=`<div class="issue-card-grid">`;
  const gLim=_upRecoverShowAll?recoverGroupList.length:Math.min(LIMIT,recoverGroupList.length);
  recoverGroupList.slice(0,gLim).forEach((g,i)=>{
    const gid='rc'+i+'-'+Math.random().toString(36).slice(2,6);
    _rcGroupData[gid]=g.skills;
    const shortDir=(g.dir||'').replace(/^\/Users\/[^/]+/,'~');
    h+=`<div style="border:1px solid var(--border-subtle);border-radius:8px;overflow:hidden">
      <div style="display:flex;align-items:center;gap:8px;padding:8px 12px;background:var(--bg-card-alt);cursor:pointer" onclick="toggleRecoverGroup('${gid}',this)">
        <span class="rc-arrow" style="font-size:10px;color:var(--text-muted)">▶</span>
        ${issueDirBadge(g.dir)}
        <span style="flex:1;min-width:0;font-size:12px;font-weight:600;font-family:var(--mono);overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(g.dir)}">${esc(shortDir)}</span>
        <span style="font-size:11px;color:var(--text-muted);flex-shrink:0">${g.skills.length} skill</span>
      </div>
      <div id="rcbody-${gid}" class="issue-group-body" style="display:none;padding:6px 12px 10px"></div>
    </div>`;
  });
  h+=`</div></section>`;
  if(recoverGroupList.length>LIMIT){
    h+=_upRecoverShowAll
      ?`<div class="notice-line"><span>显示全部 ${recoverGroupList.length} 个目录</span><button class="btn btn-sm" onclick="_upRecoverShowAll=false;renderUpstreamView()">只看前 ${LIMIT}</button></div>`
      :`<div class="notice-line"><span>显示前 ${LIMIT} / 共 ${recoverGroupList.length} 个目录(${recoverDirs.length} skill)</span><button class="btn btn-sm btn-primary" onclick="_upRecoverShowAll=true;renderUpstreamView()">显示全部</button></div>`;
  }
  return h;
}

// recover 目录卡懒展开:点卡头才渲染该目录的 skill 行,避免几百 skill 全量进 DOM 卡死浏览器。
function toggleRecoverGroup(gid,headerEl){
  const body=document.getElementById('rcbody-'+gid);
  if(!body)return;
  const arrow=headerEl.querySelector('.rc-arrow');
  const on=body.style.display==='none';
  body.style.display=on?'block':'none';
  if(arrow)arrow.textContent=on?'▼':'▶';
  if(on&&!body.dataset.filled){
    body.dataset.filled='1';
    const skills=_rcGroupData[gid]||[];
    body.innerHTML=skills.map(s=>`<div style="display:flex;align-items:center;gap:6px;padding:5px 0;border-bottom:1px solid var(--border-subtle)">
      <span style="flex:1;min-width:0;font-size:12px;font-weight:500;color:var(--indigo);cursor:pointer;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(s.name)}" onclick="showSkill('${esc(s.name)}','${esc(s.dir)}')">${escapeHtml(s.name)}</span>
      <button class="btn btn-sm" onclick="showSkill('${esc(s.name)}','${esc(s.dir)}',{autoExpandRecovery:true})" title="按 SKILL.md 内容搜回上游来源" style="font-size:9px;padding:2px 6px;color:var(--amber);border-color:var(--amber)">补来源</button>
    </div>`).join('');
  }
}

// 强制清空 upstream hash 缓存(内存 + 落盘),下次「开始上游检测」每个 skill 都走真实 GitHub API。
async function clearUpstreamCache(){
  if(!confirm('清空上游检测缓存?\n\n下次「开始上游检测」会对每个 skill 走真实 GitHub API(不受 24h 短路),消耗 API 额度。\n\n用于:怀疑缓存结果过期、或上游已更新但本地缓存还显示"已最新"时强制重查。'))return;
  try{
    const r=await fetch('/api/upstream-cache/clear',{method:'POST'}).then(r=>r.json());
    if(r.ok){toast('上游检测缓存已清空,下次检测走真实 API');}
    else{toast(r.error||'清缓存失败','error');}
  }catch(e){toast('清缓存失败: '+e.message,'error');}
}
