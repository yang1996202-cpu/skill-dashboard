let scan=null,health=null,skills=[],installedPlugins=[],enabledPlugins=[],knownMarketplaces=[],mcpInventory=null,opStats=null,govStats=null;
const $=id=>document.getElementById(id);
let categoryOverrides={};
function loadCategoryOverrides(){
  try{categoryOverrides=JSON.parse(localStorage.getItem('sd-category-overrides')||'{}')}catch(e){categoryOverrides={}}
}
function saveCategoryOverrides(){localStorage.setItem('sd-category-overrides',JSON.stringify(categoryOverrides))}
function setCategory(name,cat){
  if(!cat||cat==='other'){delete categoryOverrides[name]}else{categoryOverrides[name]=cat}
  saveCategoryOverrides();
  skills.forEach(s=>{if(s.name===name){s.category=cat||classifySkillJS(name);s.categorySource=cat?'user':'keyword'}});
  render();toast(`已设置 "${name}" 分类为 ${cat||'其他'}`);
}
let selectedSkills=new Set();

/* ── Theme ── */
const ICON_SUN='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4.2"/><path d="M12 2v2.5M12 19.5V22M4.2 4.2l1.8 1.8M18 18l1.8 1.8M2 12h2.5M19.5 12H22M4.2 19.8l1.8-1.8M18 6l1.8-1.8"/></svg>';
const ICON_MOON='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>';
function getTheme(){return localStorage.getItem('sd-theme')||'light'}
function applyTheme(t){
  document.documentElement.setAttribute('data-theme',t);
  localStorage.setItem('sd-theme',t);
  $('theme-icon').innerHTML=t==='dark'?ICON_MOON:ICON_SUN;
}
function toggleTheme(){applyTheme(getTheme()==='light'?'dark':'light')}
applyTheme(getTheme());

/* ── Toast ── */
let toastTimer;
function toast(msg,type='success'){
  clearTimeout(toastTimer);
  const el=$('toast');el.textContent=msg;el.className='toast show '+type;
  toastTimer=setTimeout(()=>el.classList.remove('show'),3000);
}

/* ── View switching ── */
function switchView(v,el){
  document.querySelectorAll('.view').forEach(e=>e.classList.remove('active'));
  $('view-'+v).classList.add('active');
  document.querySelectorAll('.nav-item').forEach(e=>e.classList.remove('active'));
  if(el)el.classList.add('active');
  const titles={dashboard:'仪表盘',skills:'当前目录技能',install:'技能安装',sources:'能力来源',upstream:'上游检测',issues:'健康检测',trash:'垃圾站',history:'操作日志'};
  $('view-title').textContent=titles[v]||v;
  $('sidebar').classList.remove('open');
  if(v==='sources'){
    renderSources();
    updateTargetSelector(false,'full');
  }
  if(v==='install' && typeof renderInstallPage==='function'){
    renderInstallPage();
  }
  if(v==='upstream' && typeof renderUpstreamView==='function'){
    renderUpstreamView();
  }
}
function goView(v){
  switchView(v,document.querySelector(`.nav-item[onclick*="${v}"]`));
}

/* ── Data ── */
let globalStats=null;
let globalOverlap=null;
let deletedStats=null;
let _targetsCache=null;
let _targetsCacheTs=0;
let _targetsInFlight=null;
function invalidateTargetsCache(){_targetsCache=null;_targetsCacheTs=0;_targetsInFlight=null;}
const TARGETS_CACHE_TTL=3*60*1000; // 3 minutes, matching backend TTL
const SCAN_SCHEMA_VERSION=5; // MUST stay synced with backend skilldash/routes/scan.py
const SWR_CACHE_KEY='sd-swr-boot-v1';
const SWR_MAX_AGE_MS=24*60*60*1000;
let _swrSnapshot={};
let _swrSaveTimer=null;
let scanResult=null; // cached scan results from /api/scan-run
let cleanupPlan=null; // dry-run governance plan from /api/cleanup-plan
let executionPlan=null; // executable-shaped preview; does not run actions
let cleanupExcludedActions=new Set();
let _compareData={};
let _issueSelected=new Set(); // tracks "name|dir" keys for issue cards
let _issueShowAll=false;
let _sourcesShowAll=false;
let _globalSearchQuery='';
let _globalSearchResults=null;
let _globalSearchTimer=null;
let _globalSearchCache={};
const GLOBAL_SEARCH_CACHE_TTL=2*60*1000; // 2 minutes
function clearGlobalSearchCache(){_globalSearchCache={};}
let _sourceViewMode=(()=>{
  const raw=localStorage.getItem('sd-source-view');
  if(['active','inventory','review','all'].includes(raw)) return raw;
  if(raw==='mine') return 'active';
  if(raw==='source-market') return 'inventory';
  // migrate legacy values
  if(raw==='deep') return 'all';
  return 'active';
})(); // active | inventory | review | all
let _expandedSourceAgent=null;
// 分组轴:by-agent(默认,按 Agent 应用)/ by-author(按 GitHub 来源 owner→repo 聚合)。正交于 _sourceViewMode(筛选轴)。
let _sourceAxisMode=(localStorage.getItem('sd-source-axis')==='by-author'?'by-author':'by-agent');
function setSourceAxisMode(mode){
  _sourceAxisMode=mode==='by-author'?'by-author':'by-agent';
  localStorage.setItem('sd-source-axis',_sourceAxisMode);
  if($('view-sources')&&$('view-sources').classList.contains('active'))renderSources();
}

const CAPABILITY_META={
  'active-user':{color:'var(--accent)',label:'用户自建',desc:'用户全局技能根，通常会进入该 Agent 的基础能力面。'},
  'active-system':{color:'var(--indigo)',label:'系统内置',desc:'宿主内置技能，不是用户项目目录。'},
  'active-plugin':{color:'var(--green)',label:'已启用插件',desc:'宿主配置明确启用的插件包。'},
  'active-connector':{color:'var(--cyan)',label:'连接器包',desc:'由 app/connector 运行时按需暴露的能力包。'},
  'installed-disabled':{color:'var(--text-muted)',label:'已安装未启用',desc:'安装记录存在，但当前宿主未启用。'},
  'source-cache':{color:'var(--text-muted)',label:'仅缓存',desc:'本地缓存、旧包或备份，不等于当前上下文能力。'},
  'source-catalog':{color:'var(--amber)',label:'市场目录',desc:'marketplace/catalog 货架目录，只作为来源材料。'},
  'review-copy':{color:'var(--purple)',label:'导入/副本',desc:'跨 Agent 复制或导入目录，需要复核。'},
  'project-local':{color:'#4E7A8C',label:'项目集',desc:'按项目/工作流组织的技能目录，文件夹名即项目名。'},
  commands:{color:'#B89B3A',label:'命令',desc:'命令目录，和 skills 分开统计。'},
  unknown:{color:'var(--text-muted)',label:'未知',desc:'只确认文件存在，未识别运行态。'},
};

function sourceCapabilityBucket(t){
  if(!t)return 'unknown';
  if(t.type==='commands'){
    // 只留跟当前 target 同根的 commands(全局主)进 active,其他项目级归 review
    const cur=targets.find(x=>x.is_current);
    if(cur){
      const cmdRoot=(t.path||'').replace(/\/commands$/,'');
      const curRoot=(cur.path||'').replace(/\/(skills|commands)$/,'');
      if(cmdRoot===curRoot) return 'commands';
    }
    return 'project-local';
  }
  const state=t.runtime_state||'';
  if(state==='user-root')return 'active-user';
  if(state==='builtin')return 'active-system';
  if(state==='enabled'||state==='loaded')return 'active-plugin';
  if(state==='connector')return 'active-connector';
  if(state==='installed')return 'installed-disabled';
  if(['cache','orphaned','stale'].includes(state))return 'source-cache';
  if(state==='catalog')return 'source-catalog';
  if(t.category==='user')return 'active-user';
  if(t.layer==='vendor-bundled')return 'active-system';
  if(t.category==='cache')return 'source-cache';
  if(t.category==='marketplace')return 'source-catalog';
  if(t.category==='cross-copy')return 'review-copy';
  if(t.category==='project')return 'project-local';
  return 'unknown';
}

function capabilityMeta(key){return CAPABILITY_META[key]||CAPABILITY_META.unknown}

// 装到全局根(~/.<agent>/skills、~/.agents/skills)会广播到该 agent 所有项目,
// 易造成跨 agent 重复副本。装 skill 前用此判断,全局根需用户确认;项目级直接放行。
function isGlobalSkillRoot(target){
  if(!target) return false;
  return sourceCapabilityBucket(target)==='active-user';
}
async function confirmInstallGlobal(target){
  if(!isGlobalSkillRoot(target)) return true;
  return confirm('当前目录是全局技能根「'+(target.rel||target.path||'')+'」,\n装到这里该 agent 的所有项目都会加载,且容易在多个 agent 根产生重复副本。\n\n建议装到项目级目录(如 ~/projects/<项目>/.claude/skills)。\n\n确定装到全局?');
}

function summarizeCapabilityDirs(dirs){
  const s={
    dirs:(dirs||[]).length,
    inventorySkills:0,
    commandCount:0,
    activeSkills:0,
    activeDirs:0,
    userSkills:0,
    systemSkills:0,
    pluginSkills:0,
    pluginDirs:0,
    connectorSkills:0,
    connectorDirs:0,
    duplicateRuntimeSkills:0,
    duplicateRuntimeDirs:0,
    installedDirs:0,
    cacheSkills:0,
    cacheDirs:0,
    catalogSkills:0,
    catalogDirs:0,
    reviewSkills:0,
    reviewDirs:0,
  };
  (dirs||[]).forEach(t=>{
    const count=t.count||0;
    const bucket=sourceCapabilityBucket(t);
    if(bucket==='commands'){s.commandCount+=count;return}
    const duplicateRuntime=!!t.loaded_elsewhere&&(bucket==='active-connector'||bucket==='active-plugin');
    s.inventorySkills+=count;
    if(duplicateRuntime){
      s.duplicateRuntimeSkills+=count;s.duplicateRuntimeDirs+=1;
    }else if(['active-user','active-system','active-plugin','active-connector'].includes(bucket)){
      s.activeSkills+=count;s.activeDirs+=1;
    }
    if(bucket==='active-user')s.userSkills+=count;
    else if(bucket==='active-system')s.systemSkills+=count;
    else if(bucket==='active-plugin'){s.pluginSkills+=count;s.pluginDirs+=1}
    else if(bucket==='active-connector'){s.connectorSkills+=duplicateRuntime?0:count;s.connectorDirs+=1}
    else if(bucket==='installed-disabled')s.installedDirs+=1;
    else if(bucket==='source-cache'){s.cacheSkills+=count;s.cacheDirs+=1}
    else if(bucket==='source-catalog'){s.catalogSkills+=count;s.catalogDirs+=1}
    else if(bucket==='review-copy'||bucket==='project-local'||bucket==='unknown'){s.reviewSkills+=count;s.reviewDirs+=1}
  });
  s.sourceOnlySkills=s.cacheSkills+s.catalogSkills;
  s.sourceOnlyDirs=s.cacheDirs+s.catalogDirs;
  return s;
}

function currentAgentGroup(){
  const current=targets.find(t=>t.is_current);
  if(current){
    const group=targetGroups.find(g=>g.dirs.some(d=>d.path===current.path));
    if(group)return group;
  }
  const currentName=current?.name||scan?.target?.label;
  return targetGroups.find(g=>g.agent===currentName)||null;
}

// 按 group.agent 关键词匹配 mcpInventory 条目(claude/codex/cursor)。
// 仪表盘当前 Agent 计数 + 能力来源页各卡片内联 MCP 区块共用同一口径,
// 避免两份关键词列表漂移。
function findAgentMcpEntry(group){
  if(!mcpInventory||!mcpInventory.agents)return null;
  const cur=(group?.agent||'').toLowerCase();
  if(!cur)return null;
  let key='';
  if(cur.includes('claude'))key='claude';
  else if(cur.includes('codex'))key='codex';
  else if(cur.includes('cursor'))key='cursor';
  for(const b of mcpInventory.agents){
    const ba=b.agent.toLowerCase();
    if((key&&ba.includes(key))||ba===cur)return b;
  }
  return null;
}
function currentAgentMcpCount(){
  const b=findAgentMcpEntry(currentAgentGroup());
  if(!b)return 0;
  return b.sources.reduce((n,s)=>n+((s.servers||[]).length),0);
}
function currentCapabilitySummary(){
  const group=currentAgentGroup();
  const dirs=group?.dirs||targets;
  return {
    ...summarizeCapabilityDirs(dirs),
    agent:group?.agent||targets.find(t=>t.is_current)?.name||scan?.target?.label||'当前 Agent',
    profile:group?.profile_summary||null,
    mcpCount:currentAgentMcpCount(),
  };
}

function compactCapabilityParts(s){
  const parts=[];
  if(s.userSkills)parts.push(`用户 ${s.userSkills}`);
  if(s.systemSkills)parts.push(`系统 ${s.systemSkills}`);
  if(s.pluginDirs)parts.push(`插件 ${s.pluginDirs}`);
  if(s.connectorDirs)parts.push(`连接器 ${s.connectorDirs}`);
  if(s.mcpCount)parts.push(`MCP ${s.mcpCount}`);
  if(s.commandCount)parts.push(`commands ${s.commandCount}`);
  return parts.join(' · ')||'暂无运行态解释';
}

function formatHostProfileSummary(profile){
  if(!profile)return '';
  const parts=[];
  if(profile.family)parts.push(profile.family);
  if(profile.source_root_count)parts.push(`来源根 ${profile.source_root_count}`);
  if(profile.mcp_runtime_server_count)parts.push(`运行 MCP ${profile.mcp_runtime_server_count}`);
  if(profile.mcp_catalog_server_count)parts.push(`市场 MCP ${profile.mcp_catalog_server_count}`);
  else if(profile.mcp_server_count)parts.push(`MCP ${profile.mcp_server_count}`);
  return parts.join(' · ');
}

function hydrateTargetsPayload(data){
  if(!data||typeof data!=='object')return data;
  const ts=Array.isArray(data.targets)?data.targets:(Array.isArray(data)?data:[]);
  const groups=Array.isArray(data.groups)?data.groups:[];
  for(const g of groups){
    if(!Array.isArray(g.dirs)){
      g.dirs=Array.isArray(g.dir_indices)?g.dir_indices.map(i=>ts[i]).filter(Boolean):[];
    }
  }
  return Array.isArray(data)?{targets:ts,groups:[]}:{...data,targets:ts,groups};
}

function dehydrateTargetsForSwr(data){
  if(!data||!Array.isArray(data.targets))return null;
  const indexByPath=new Map();
  data.targets.forEach((t,i)=>{if(t&&t.path)indexByPath.set(t.path,i)});
  const groups=(data.groups||[]).map(g=>{
    const copy={...g};
    if(!Array.isArray(copy.dir_indices)&&Array.isArray(copy.dirs)){
      copy.dir_indices=copy.dirs.map(d=>indexByPath.get(d?.path)).filter(i=>i!==undefined);
    }
    delete copy.dirs;
    return copy;
  });
  return {compact:true,targets:data.targets,groups};
}

function _flushSwrSnapshot(){
  _swrSaveTimer=null;
  if(typeof localStorage==='undefined')return;
  const payload={schema:SCAN_SCHEMA_VERSION,ts:Date.now(),..._swrSnapshot};
  try{
    localStorage.setItem(SWR_CACHE_KEY,JSON.stringify(payload));
  }catch(e){
    // Quota exceeded: retry without targets so fastScan/globalStats/govStats still persist
    try{
      const slim={...payload};
      delete slim.targets;
      localStorage.setItem(SWR_CACHE_KEY,JSON.stringify(slim));
    }catch(_){}
  }
}

function saveSwrSnapshot(partial){
  if(!partial||typeof partial!=='object')return;
  if(partial.targets){
    const compact=dehydrateTargetsForSwr(partial.targets);
    if(compact)_swrSnapshot.targets=compact;
  }
  if(partial.fastScan)_swrSnapshot.fastScan=partial.fastScan;
  if(partial.globalStats)_swrSnapshot.globalStats=partial.globalStats;
  if(partial.govStats)_swrSnapshot.govStats=partial.govStats;
  if(_swrSaveTimer)return;
  _swrSaveTimer=setTimeout(_flushSwrSnapshot,80);
}

function _applyFastScanData(sr){
  scan=sr;skills=sr?.installed||[];
  const sanitize=typeof safeDesc==='function'?safeDesc:(d=>String(d||''));
  skills.forEach(s=>{if(s.description)s.description=sanitize(s.description)});
  loadCategoryOverrides();
  skills.forEach(s=>{
    if(categoryOverrides[s.name]){s.category=categoryOverrides[s.name];s.categorySource='user'}
    else if(!s.category||s.category===''||!CAT_NAMES[s.category]){
      s.category=classifySkillJS(s.name,s.description);s.categorySource='keyword'
    }else{s.categorySource='frontmatter'}
  });
}

function hydrateSwrCache(){
  if(typeof localStorage==='undefined')return false;
  try{
    const raw=localStorage.getItem(SWR_CACHE_KEY);
    if(!raw)return false;
    const snap=JSON.parse(raw);
    if(!snap||snap.schema!==SCAN_SCHEMA_VERSION)return false;
    if(!snap.ts||(Date.now()-snap.ts)>SWR_MAX_AGE_MS)return false;
    let hydrated=false;
    if(snap.fastScan){
      _applyFastScanData(snap.fastScan);
      _swrSnapshot.fastScan=snap.fastScan;
      hydrated=true;
    }
    if(snap.globalStats){
      globalStats=snap.globalStats;
      _swrSnapshot.globalStats=snap.globalStats;
      hydrated=true;
    }
    if(snap.govStats){
      govStats=snap.govStats;
      _swrSnapshot.govStats=snap.govStats;
      hydrated=true;
    }
    if(snap.targets&&typeof targets!=='undefined'&&typeof targetGroups!=='undefined'){
      const td=hydrateTargetsPayload(snap.targets);
      targets=td.targets||[];
      targetGroups=td.groups||[];
      _swrSnapshot.targets=snap.targets;
      if(scan&&!scan.sources?.length&&targets.length){
        scan.sources=targets.map(t=>({name:t.name,display_name:t.name,path:t.rel||t.path,count:t.count}));
      }
      if(typeof applyTargetsSummaryToSidebar==='function')applyTargetsSummaryToSidebar();
      hydrated=true;
    }
    if(hydrated){
      render({skipTargetFetch:true});
    }
    return hydrated;
  }catch(e){
    return false;
  }
}

let _dashRenderQueued=false;
let _dashRenderCats=false;
function scheduleDashboardRender(opts={}){
  if(opts.categories)_dashRenderCats=true;
  if(_dashRenderQueued)return;
  _dashRenderQueued=true;
  const flush=()=>{
    _dashRenderQueued=false;
    const doCats=_dashRenderCats;
    _dashRenderCats=false;
    renderStats();
    renderWorkbench();
    if(doCats)renderCategories();
  };
  if(typeof requestAnimationFrame==='function')requestAnimationFrame(flush);
  else Promise.resolve().then(flush);
}

async function fetchTargets(force=false){
  const now=Date.now();
  if(!force&&_targetsCache&&(now-_targetsCacheTs)<TARGETS_CACHE_TTL){
    return _targetsCache;
  }
  if(!force&&_targetsInFlight){
    return _targetsInFlight;
  }
  const req=fetch('/api/targets'+(force?'?refresh=1':''))
    .then(r=>r.json())
    .then(raw=>{
      const data=hydrateTargetsPayload(raw);
      _targetsCache=data;
      _targetsCacheTs=Date.now();
      saveSwrSnapshot({targets:data});
      return data;
    })
    .catch(()=>_targetsCache)
    .finally(()=>{
      if(_targetsInFlight===req)_targetsInFlight=null;
    });
  _targetsInFlight=req;
  return req;
}

async function loadCachedScanResult(){
  const r=await fetch('/api/scan-result').then(r=>r.json()).catch(()=>null);
  if(r&&!r.error&&r.scanned_at){
    if(r.scan_schema_version!==SCAN_SCHEMA_VERSION){
      scanResult=null;
      health=null;
      globalOverlap=null;
      if(typeof renderIssues==='function')renderIssues();
      scheduleDashboardRender();
      updateDiagBadges();
      return;
    }
    scanResult=r;
    // Map scan result into health/globalOverlap for renderIssues
    health={
      upstream_sources:r.upstream_sources||[],
      content_changes:r.content_changes,
      structure_issues:r.structure_issues||[],
      cleanup_candidates:[],
      source_status:r.source_status||[],
      generated_at:r.scanned_at,
    };
    globalOverlap={
      duplicates_same_name:r.duplicates_same_name||[],
      duplicates_identical:r.duplicates_identical||[],
      total_identical:(r.duplicates_identical||[]).length,
    };
    if(typeof renderIssues==='function')renderIssues();
    scheduleDashboardRender();
    updateDiagBadges();
  }
}
async function loadData(){
  // Instant repeat boot: paint last active snapshot from localStorage (<10ms) while revalidating
  if(!scan)hydrateSwrCache();

  // Launch boot requests in parallel (no serial await on fast-scan, no duplicate /api/targets)
  const fastScanP=fetch('/api/fast-scan').then(r=>r.json()).catch(()=>null).then(sr=>{
    if(sr){
      _applyFastScanData(sr);
      saveSwrSnapshot({fastScan:sr});
      if(!scan.sources?.length&&typeof targets!=='undefined'&&targets.length){
        scan.sources=targets.map(t=>({name:t.name,display_name:t.name,path:t.rel||t.path,count:t.count}));
      }
      render({skipTargetFetch:true});
    }
    return sr;
  });

  const targetsP=fetchTargets().then(td=>{
    const ts=td?.targets||(Array.isArray(td)?td:[]);
    if(ts?.length){
      targets=ts;targetGroups=td.groups||[];
      if(scan&&!scan.sources?.length){
        scan.sources=ts.map(t=>({name:t.name,display_name:t.name,path:t.rel||t.path,count:t.count}));
      }
      const onSources=$('view-sources')?.classList.contains('active');
      if(typeof applyTargetsSummaryToSidebar==='function')applyTargetsSummaryToSidebar();
      if(onSources&&typeof renderSources==='function')renderSources();
      scheduleDashboardRender({categories:true});
    }
    return td;
  }).catch(()=>null);

  fetch('/api/global-stats').then(r=>r.json()).catch(()=>null).then(gs=>{
    if(gs){globalStats=gs;saveSwrSnapshot({globalStats:gs});scheduleDashboardRender({categories:true})}
  });
  loadCachedScanResult();
  if(typeof loadTrash==='function')loadTrash();
  fetch('/api/trash/stats').then(r=>r.json()).catch(()=>null).then(d=>{if(d){deletedStats=d;scheduleDashboardRender();}});
  fetch('/api/installed-plugins').then(r=>r.json()).catch(()=>null).then(d=>{
    if(d){installedPlugins=d.plugins||[];enabledPlugins=d.enabled||[];knownMarketplaces=d.marketplaces||[];scheduleDashboardRender();}
  });
  fetch('/api/mcp-inventory').then(r=>r.json()).catch(()=>null).then(d=>{
    if(d){mcpInventory=d;scheduleDashboardRender();if($('view-sources')?.classList.contains('active')&&typeof renderSources==='function')renderSources();}
  });
  fetch('/api/operation-stats').then(r=>r.json()).catch(()=>null).then(d=>{if(d){opStats=d;scheduleDashboardRender();}});
  fetch('/api/governance-stats').then(r=>r.json()).catch(()=>null).then(d=>{if(d){govStats=d;saveSwrSnapshot({govStats:d});scheduleDashboardRender();}});

  await Promise.all([fastScanP,targetsP]);
}

// JS-side keyword classification (mirrors nlp.sh taxonomy)
const CAT_KW={
  'code-dev':['tdd','frontend','backend','api','debug','refactor','lint','ci','git','commit','pull-request','review','typescript','python','rust','react','vue','next','npm','pnpm','bun','代码','dev','ios','qa','fix','clean','deploy','benchmark','test','plan','eng','devex','guard','spec','code','ios-','sync','qa-only','learning','learn','handoff','交接','checkpoint','cleanup','session','skill-manager'],
  'content':['write','article','blog','copywriting','seo','newsletter','文章','写作','创作','选题','大纲','稿件','essay','writer','content','khazix','title','prd','explain','解释','洞察','insight','report'],
  'image-gen':['image','picture','photo','cover','banner','illustration','封面','配图','dalle','midjourney','flux','logo','glm-image','seedream','illustrator','picgo'],
  'video-audio':['video','audio','ffmpeg','remotion','mp4','podcast','subtitle','srt','tts','voice','视频','音频','字幕'],
  'data':['data','analytics','chart','csv','excel','dashboard','visualization','stats','metrics','sql','报告','报表','统计','analysis','笔记','知识库','note','knowledge'],
  'web-search':['search','web','browse','scrape','crawl','spider','搜索','抓取','爬虫','google','bing','perplexity','web-access','gstack'],
  'social':['小红书','xhs','twitter','weibo','公众号','wechat','instagram','tiktok','抖音','微博','linkedin','threads','youtube','bilibili','wechat-styler'],
  'doc':['pdf','docx','pptx','xlsx','notion','confluence','文档','readme','spec','make-pdf','document'],
  'comms':['email','mail','slack','feishu','lark','dingtalk','telegram','discord','飞书','邮件','钉钉'],
  'design':['figma','canvas','theme','brand','sketch','wireframe','prototype','tailwind','css','设计','design','design-html'],
  'translate':['translate','translation','i18n','l10n','locale','翻译','多语言'],
  'sysadmin':['server','docker','k8s','kubernetes','devops','ssh','linux','nginx','infra','terraform','aws','gcp','azure','运维','部署','deploy','setup','macos','sleep','caffeinate','pmset'],
  'persona':['personality','persona','mbti','sbti','character','role','人格','角色','蒸馏','elon','feynman','女娲','造人','skill'],
  'finance':['finance','invoice','receipt','stock','trade','accounting','发票','财务','金融'],
  'sales':['sales','crm','销售','线索','客户','lead','求职','岗位','面试','简历','boss','job','hiring']
};
function classifySkillJS(name,desc){
  const low=(name+' '+(desc||'')).toLowerCase();let best='other',bestScore=0;
  for(const[cat,kws]of Object.entries(CAT_KW)){
    const score=kws.filter(kw=>low.includes(kw)).length;
    if(score>bestScore){bestScore=score;best=cat}
  }
  return bestScore>0?best:'other';
}

function render(opts={}){
  renderTarget();renderStats();renderWorkbench();renderCategories();
  if(typeof renderIssues==='function')renderIssues();
  renderSkillsList();
  const onSources=$('view-sources')?.classList.contains('active');
  if(!opts.skipTargetFetch){
    if(onSources){
      if(typeof renderSources==='function')renderSources();
      if(typeof updateTargetSelector==='function')updateTargetSelector(false,'full');
    }else if(typeof updateTargetSelector==='function'){
      updateTargetSelector(false,'sidebar');
    }
  }else if(onSources&&typeof renderSources==='function'){
    renderSources();
  }
  const bs=$('badge-skills');if(bs)bs.textContent=skills.length;
  // badge-sources is maintained by updateTargetSelector / loadData targets fetch
  updateDiagBadges();
}

// 上游扫描会为同一真实 skill 返回多个 Agent 目录副本。所有数字和操作都按
// canonical_dir 去重；旧缓存里“空 installed_commit + outdated”在前端兜底
// 解释为 baseline_unknown，避免升级代码后仍把历史脏数据纳入一键更新。
function normalizedUpstreamStatus(row){
  if(row?.repo&&!row?.installed_commit)return 'baseline_unknown';
  return row?.status||'unknown';
}

function isDashboardManagedUpstreamRow(row){
  const target=typeof _dirTarget==='function'?_dirTarget(row?.dir):null;
  if(!target)return ['user','project'].includes(typeof _dirCategory==='function'?_dirCategory(row?.dir):'unknown');
  if(target.package_role==='buddy-user-root'||target.layer==='app-embedded')return false;
  const bucket=sourceCapabilityBucket(target);
  return bucket==='active-user'||bucket==='project-local';
}

function collectUniqueUpstreamRows(rows){
  const groups={};
  const rank={outdated:4,baseline_unknown:3,unknown:2,current:1};
  (rows||[]).filter(s=>s?.repo).forEach(s=>{
    const fallback=`${(s.dir||'').replace(/\/$/,'')}/${s.name||''}`;
    const key=s.canonical_dir||fallback;
    const status=normalizedUpstreamStatus(s);
    if(!groups[key])groups[key]={...s,status,canonical_dir:key,copies:[]};
    else if((rank[status]||0)>(rank[groups[key].status]||0)){
      const copies=groups[key].copies;
      groups[key]={...s,status,canonical_dir:key,copies};
    }
    groups[key].copies.push({dir:s.dir,is_symlink:s.is_symlink,link_target:s.link_target});
  });
  return Object.values(groups);
}

function getTriageMetrics(){
  const sameName=(globalOverlap?.duplicates_same_name||[]).length;
  const upstreams=health?.upstream_sources||[];
  const uniqueUpstreams=collectUniqueUpstreamRows(upstreams);
  const outdated=uniqueUpstreams.filter(s=>s.status==='outdated'&&isDashboardManagedUpstreamRow(s)).length;
  const changes=health?.content_changes?.changed?.length||0;
  // actionable 不含 outdated:上游过时已拆到「上游检测」菜单 + badge-upstream,不重复计入 issues badge。
  const actionable=sameName+changes;
  const observed=sameName+uniqueUpstreams.length+changes;
  return {
    sameName,upstreams:uniqueUpstreams,outdated,changes,
    actionable,observed,
    scannedDirs:scanResult?.scanned_dirs||globalStats?.targets_scanned||targetGroups.length||0,
    durationMs:scanResult?.duration_ms||0,
    scannedAt:scanResult?.scanned_at||health?.generated_at||null,
  };
}

function getCategoryActionCounts(){
  const counts={user:0,marketplace:0,cache:0,'cross-copy':0,project:0,unknown:0};
  const bump=(dir)=>{
    const c=_dirCategory(dir);
    counts[c]=(counts[c]||0)+1;
  };
  (globalOverlap?.duplicates_same_name||[]).forEach(dup=>{
    const cats=new Set((dup.locations||[]).map(l=>_dirCategory(l.dir)));
    cats.forEach(c=>{counts[c]=(counts[c]||0)+1});
  });
  collectUniqueUpstreamRows(health?.upstream_sources||[]).filter(s=>s.status==='outdated').forEach(s=>bump(s.dir));
  return counts;
}

function updateDiagBadges(){
  if(!scanResult&&!health){
    $('badge-health').textContent='-';
    $('badge-issues').textContent='—';
    const bu=$('badge-upstream');if(bu)bu.textContent='-';
    return;
  }
  const h=health;
  $('badge-health').textContent=h?.health_score?`${h.health_score.score}/100`:'-';
  const m=getTriageMetrics();
  $('badge-issues').textContent=m.actionable||'—';
  const bu=$('badge-upstream');if(bu)bu.textContent=m.outdated||'—';
}

function renderTarget(){
  const t=scan?.target;
  const ts=scan?.generated_at||health?.generated_at;
  if(ts)$('last-update').textContent=new Date(ts).toLocaleString('zh-CN');
}

function renderWorkbench(){
  const el=$('dash-current');
  if(!el)return;
  const m=getTriageMetrics();
  const cap=currentCapabilitySummary();
  const profileHint=formatHostProfileSummary(cap.profile);
  const scanMeta=scanResult
    ? `${m.scannedDirs} 个目录 · ${(m.durationMs/1000).toFixed(1)}s · ${new Date(m.scannedAt).toLocaleString('zh-CN')}`
    : health
    ? `最近诊断 · ${m.scannedDirs||'?'} 个目录 · ${m.scannedAt?new Date(m.scannedAt).toLocaleString('zh-CN'):''}`
    : `轻量模式 · ${globalStats?.targets_scanned||targetGroups.length||'?'} 个目录已发现`;
  const parts=compactCapabilityParts(cap);
  const chipHtml=parts?`<div class="cap-strip" onclick="goView('sources')" title="点击查看能力来源构成">${parts.split(' · ').map(p=>`<span class="cap-chip">${p}</span>`).join('')}</div>`:'';
  el.innerHTML=`<div class="card focus-panel dash-current-card">
    <div class="focus-head">
      <div>
        <div class="focus-kicker">当前目录</div>
        <div class="focus-title">${cap.agent}</div>
        <div class="focus-sub">${scanMeta}${profileHint?` · ${profileHint}`:''}</div>
      </div>
      <div class="focus-score"><div class="num">${cap.activeSkills??'--'}</div><div class="lbl">当前 skill</div></div>
    </div>
    ${chipHtml}
    <div class="workbench-actions">
      <button class="btn btn-primary" onclick="goView('sources')">能力来源</button>
      <button class="btn" onclick="goView('skills')">当前目录技能</button>
    </div>
  </div>`;
}

/* ── Stats (global strip) ── */
function renderStats(){
  const el=$('dash-global');
  if(!el)return;
  const gTargets=targetGroups.length||globalStats?.targets_scanned||0;
  const globalSkills=globalStats?.unique_skills||0;
  const g=govStats||{};
  const cbr=g.cleanup_by_reason||{};
  const sameName=cbr['same-name']||0,identical=cbr['identical']||0,uncategorized=cbr['uncategorized']||0;
  const cleanupTotal=g.cleanup_total||0;
  const broken=g.broken_total||0;  // 断链单独统计(不是删 skill,是清坏链接),不混进清理
  // label 在前、val 在后(根治旧版「值在前 label 在后」+裸标题「全局」造成的视觉错位)
  const item=(lbl,val,opts={})=>`<div class="gstat${opts.click?' clickable':''}"${opts.click?` onclick="${opts.click}"`:''} title="${opts.title||''}"><span class="gstat-lbl">${lbl}</span><span class="gstat-val"${opts.danger&&val>0?' style="color:var(--red)"':''}${opts.accent?' style="color:var(--accent)"':''}>${val}</span></div>`;
  // 清理 hover 只列 skill 删除的 reason(断链单独成项,不在这)
  const cleanupParts=[sameName&&`同名 ${sameName}`,identical&&`副本 ${identical}`,uncategorized&&`历史未分类 ${uncategorized}`].filter(Boolean);
  el.innerHTML=`<div class="card dash-global-strip">
    <span class="gstat-grouplabel">资产规模</span>${item('skill',globalSkills,{click:"goView('sources')",title:'当前可用来源的去重 skill 数(active-only,不含市场/缓存)'})}${item('应用',gTargets,{click:"goView('sources')",title:'已发现的 Agent/应用分组数(点击查看能力来源)'})}<span class="gstat-sep"></span><span class="gstat-grouplabel">治理成果</span>${item('清理',cleanupTotal,{click:"goView('trash')",accent:true,title:`累计删掉的 skill 数${cleanupParts.length?'\n'+cleanupParts.join('\n'):''}`})}${item('断链',broken,{click:"goView('trash')",title:'清掉的断链(symlink 坏链接)数——不是删 skill,是清残留垃圾'})}${item('更新上游',g.update_total||0,{title:'从上游拉取新版本的 skill 数(天然对应「上游过时」处理量)'})}${item('安装',g.install_total||0,{title:'steal / npx 安装的新 skill 数'})}${item('同步',g.copy_total||0,{title:'复制/同步到当前目录的 skill 数'})}${item('补来源',g.attach_total||0,{title:'给 unknown skill 补上游来源的次数'})}${item('健康检测',g.scan_total||0,{title:'点了多少次「开始检测」'})}
  </div>`;
}

/* ── Categories ── */

/* ── Categories ── */
const CAT_NAMES={'code-dev':'代码开发','content':'内容创作','image-gen':'图片生成','video-audio':'视频/音频','data':'数据分析','web-search':'搜索','social':'社交','doc':'文档','comms':'通讯','design':'设计','translate':'翻译','sysadmin':'系统','persona':'人格','finance':'财务','sales':'销售/求职','other':'其他','':'未分类'};
const CAT_COLORS={'code-dev':'var(--indigo)','content':'var(--green)','image-gen':'var(--purple)','video-audio':'var(--red)','data':'var(--cyan)','web-search':'var(--amber)','social':'#C0658C','doc':'#8B7355','comms':'#5E8CA0','design':'#A67C52','translate':'#4E7A8C','sysadmin':'#7E6B8E','persona':'#9E6B7E','finance':'#B89B3A','sales':'#C08800','other':'var(--text-muted)','':'var(--text-muted)'};
const CAT_ABBR={'code-dev':'CD','content':'CN','image-gen':'IG','video-audio':'AV','data':'DA','web-search':'SR','social':'SO','doc':'DC','comms':'CM','design':'DS','translate':'TR','sysadmin':'SY','persona':'PS','finance':'FN','sales':'SL','other':'OT','':'·'};
function catLabel(c){return CAT_NAMES[c]||c}
function catAbbr(c){return CAT_ABBR[c]||String(c||'?').replace(/[^a-z0-9]/gi,'').slice(0,2).toUpperCase()||'?'}

function renderCategories(){
  // Build current-target distribution
  const localCm={};skills.forEach(s=>{const c=s.category||'other';localCm[c]=(localCm[c]||0)+1});
  const localTotal=skills.length||1;
  const localCats=Object.entries(localCm).sort((a,b)=>b[1]-a[1]);
  const localMx=localCats[0]?.[1]||1;
  const curLabel=targets.find(t=>t.is_current)?.name||'当前目录技能';
  const rowHtml=(cats,total,mx)=>cats.map(([c,n])=>{
    const pct=(n/total*100).toFixed(1);
    const barW=(n/mx*100).toFixed(0);
    return`<div class="cat-row"><div class="cat-icon" style="--cat-c:${CAT_COLORS[c]||'var(--indigo)'}">${catAbbr(c)}</div><div class="cat-name">${catLabel(c)}</div><div class="cat-bar-wrap"><div class="cat-bar" style="width:${barW}%;background:${CAT_COLORS[c]||'var(--indigo)'}"></div></div><div class="cat-num">${n} <span class="cat-pct">${pct}%</span></div></div>`;
  }).join('');

  // Current target distribution (on top — what you're managing now)
  let html=`<div class="card"><div class="card-head"><h3>当前目录 · ${safeDesc(curLabel)}</h3><span class="sub">${localTotal} skills · ${localCats.length} 个分类</span></div>
  <div class="cat-grid">${rowHtml(localCats,localTotal,localMx)}</div></div>`;

  // Global distribution (below — active-only, mirrors _target_is_active)
  if(globalStats){
    const gd=globalStats.category_distribution||{};
    const cats=Object.entries(gd).sort((a,b)=>b[1]-a[1]);
    const mx=cats[0]?.[1]||1;
    const total=globalStats.unique_skills||0;
    html+=`<div class="card" style="margin-top:12px"><div class="card-head"><h3>全部目录（当前可用）</h3><span class="sub">${total} skills · ${globalStats.targets_scanned||'?'} 个目录 · ${cats.length} 个分类 · 仅当前可用来源</span></div>
    <div class="cat-grid">${rowHtml(cats,total,mx)}</div></div>`;
  }
  $('cat-card').innerHTML=html;
}

/* ── Skill issue tags for list view ── */
function getSkillIssueTags(name){
  const tags=[];
  if(!health)return tags;
  // Structure issues
  const issue=(health.structure_issues||[]).find(i=>i.name===name);
  if(issue){
    if(issue.kind==='broken_symlink')tags.push({icon:'🔴',title:'损坏链接',color:'var(--red)'});
    else if(issue.kind==='no_frontmatter')tags.push({icon:'📋',title:'缺 frontmatter',color:'var(--amber)'});
  }
  // Cleanup candidates
  const cleanup=health.cleanup_candidates||[];
  if(cleanup.includes(name)){
    const sk=skills.find(s=>s.name===name);
    if(sk){
      if(!sk.description)tags.push({icon:'📝',title:'缺描述',color:'var(--text-muted)'});
      if(sk.oversized)tags.push({icon:'📦',title:'过大',color:'var(--indigo)'});
    }
  }
  // Content changes
  const changed=(health.content_changes?.changed||[]).find(c=>c.name===name);
  if(changed)tags.push({icon:'🔄',title:'内容已变更',color:'var(--accent)'});
  return tags;
}

function understandingLabels(items,limit=3){
  return (items||[]).slice(0,limit).map(x=>x.label||x.key||String(x)).filter(Boolean);
}
function skillUnderstandingText(s){
  const u=s?.understanding||{};
  return [
    s?.name||'',
    s?.description||'',
    u.summary_zh||'',
    ...understandingLabels(u.scenarios,5),
    ...understandingLabels(u.capabilities,5),
    ...understandingLabels(u.risks,3),
  ].join(' ').toLowerCase();
}
function renderSkillMiniUnderstanding(s){
  const u=s?.understanding||{};
  const summary=safeDesc(u.summary_zh||s.description||'暂无中文理解，点击查看原文');
  const tags=[
    ...understandingLabels(u.scenarios,2),
    ...understandingLabels(u.capabilities,3),
  ].slice(0,4);
  const tagHtml=tags.length?`<div class="skill-tags">${tags.map(t=>`<span class="skill-tag">${escapeHtml(t)}</span>`).join('')}</div>`:'';
  return `<div class="skill-summary" title="${esc(summary)}"><span class="fm-key">description</span><span class="fm-val">${escapeHtml(summary)}</span></div>${tagHtml}`;
}
function renderUnderstandingPanel(u,opts={}){
  if(!u||u.error)return '';
  const compact=!!opts.compact;
  const chip=(text,kind='')=>`<span class="skill-tag" style="${kind==='risk'?'color:var(--amber);border-color:color-mix(in srgb,var(--amber) 35%,var(--border-subtle))':''}">${escapeHtml(text)}</span>`;
  const scenarios=understandingLabels(u.scenarios,compact?3:6);
  const caps=understandingLabels(u.capabilities,compact?4:8);
  const risks=understandingLabels(u.risks,compact?2:6);
  const users=understandingLabels(u.target_users,compact?2:4);
  const evidence=(u.evidence||[]).slice(0,compact?2:4);
  return `<div style="border:1px solid var(--border);border-radius:8px;background:var(--bg-card-alt);padding:12px;margin-bottom:12px">
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;flex-wrap:wrap">
      <div style="font-size:12px;font-weight:700;color:var(--text)">理解摘要</div>
      <span class="skill-tag">离线规则</span>
      <span class="skill-tag">不消耗 token</span>
      ${u.needs_ai_translation?'<span class="skill-tag" style="color:var(--amber)">待 AI 翻译</span>':''}
      <span class="skill-tag">可信度 ${escapeHtml(u.confidence||'low')}</span>
    </div>
    <div style="font-size:13px;line-height:1.6;color:var(--text);margin-bottom:8px">${escapeHtml(u.summary_zh||'暂无摘要')}</div>
    ${scenarios.length||caps.length||users.length?`<div class="skill-tags" style="margin-bottom:8px">
      ${scenarios.map(t=>chip(t)).join('')}
      ${caps.map(t=>chip(t)).join('')}
      ${users.map(t=>chip(t)).join('')}
    </div>`:''}
    ${risks.length?`<div class="skill-tags" style="margin-bottom:8px">${risks.map(t=>chip(t,'risk')).join('')}</div>`:''}
    ${!compact&&evidence.length?`<details style="margin-top:8px"><summary style="font-size:11px;color:var(--text-muted);cursor:pointer">查看判断依据</summary>
      <div style="margin-top:6px;display:grid;gap:5px">${evidence.map(e=>`<div style="font-size:11px;color:var(--text-muted);line-height:1.5;border-left:2px solid var(--border);padding-left:8px">${escapeHtml(e)}</div>`).join('')}</div>
    </details>`:''}
  </div>`;
}
function absolutePathLabel(path){
  return path||'';
}
function copyPath(path){
  if(!path)return;
  navigator.clipboard.writeText(path).then(()=>showCopyToast('✓ 已复制路径：'+path)).catch(()=>toast('复制失败','error'));
}
function renderIssuePath(path){
  const p=absolutePathLabel(path);
  if(!p)return '';
  return `<div style="display:flex;align-items:center;gap:6px;min-width:0;margin-top:2px">
    <code style="font-size:10px;color:var(--text-muted);background:var(--bg-card-alt);border:1px solid var(--border-subtle);border-radius:4px;padding:1px 4px;white-space:normal;word-break:break-all" title="${esc(p)}">${escapeHtml(p)}</code>
    <button class="btn btn-sm" onclick="event.stopPropagation();copyPath('${esc(p)}')" style="font-size:9px;padding:1px 5px">复制路径</button>
  </div>`;
}

/* ── Skills list: card grid layout ── */
let _skillCatFilter=null; // null=all, or Set of categories to show
function renderSkillsList(){
  const q=($('search').value||'').toLowerCase();
  let filtered=skills.filter(s=>!q||skillUnderstandingText(s).includes(q));
  // Category filter (OR logic: show skill if any of its categories match)
  if(_skillCatFilter&&_skillCatFilter.size>0){
    filtered=filtered.filter(s=>_skillCatFilter.has(s.category||'other'));
  }
  const total=filtered.length;
  const all=skills.length;
  const activeFilterLabel=_skillCatFilter&&_skillCatFilter.size>0
    ? [..._skillCatFilter].map(c=>catLabel(c)).join('、')
    : '';

  // ── Stats + batch bar ──
  const catCounts={};
  skills.forEach(s=>{const c=s.category||'other';catCounts[c]=(catCounts[c]||0)+1});
  const catChips=Object.entries(catCounts).sort((a,b)=>b[1]-a[1]).slice(0,8).map(([c,n])=>{
    const active=_skillCatFilter&&_skillCatFilter.has(c);
    return `<span class="skill-cat-chip${active?' active':''}" style="--cat-c:${CAT_COLORS[c]||'var(--indigo)'};cursor:pointer" onclick="event.stopPropagation();toggleCatFilter('${esc(c)}')" title="点击筛选${active?' (已选中，点击取消)':''}">${catLabel(c)} ${n}</span>`;
  }).join('');

  const selCount=selectedSkills.size;
  // Select-all state: checked if all visible selected, indeterminate if partial
  const visibleNames=filtered.map(s=>s.name);
  const allChecked=visibleNames.length>0&&visibleNames.every(n=>selectedSkills.has(n));
  const someChecked=visibleNames.some(n=>selectedSkills.has(n));
  const selectAllAttr=allChecked?'checked':'';

  let html=`<div style="margin-bottom:12px">
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px">
      <span style="font-size:13px;font-weight:600">${total} 个 skill</span>
      ${activeFilterLabel?`<span style="font-size:11px;color:var(--accent);font-weight:500">筛选: ${esc(activeFilterLabel)}</span>`:''}
      ${q?`<span style="font-size:11px;color:var(--text-muted)">匹配 "${esc(q)}" · 共 ${all} 个</span>`:''}
      <span style="flex:1"></span>
      <span style="font-size:12px;color:var(--text-muted);display:flex;gap:5px;flex-wrap:wrap;align-items:center">${catChips||'无分类'}</span>
    </div>
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <label style="font-size:11px;color:var(--text-dim);display:flex;align-items:center;gap:4px;cursor:pointer;user-select:none">
        <input type="checkbox" id="select-all" onchange="toggleSelectAll()" ${selectAllAttr} style="cursor:pointer"> 全选
      </label>
      ${selCount>0?`
        <button class="btn btn-sm btn-danger" onclick="batchDelete()">删除 (${selCount})</button>
        <button class="btn btn-sm" onclick="batchExport()">⬇ 导出 (${selCount})</button>
      `:''}
      ${(_skillCatFilter||q)?`<button class="btn btn-sm" onclick="clearFilters()">清除筛选</button>`:''}
    </div>
  </div>`;

  if(!filtered.length){
    html+='<div class="empty">'+(q||_skillCatFilter?'无匹配结果':'此目录下暂无 skill，点「＋ 安装」添加')+'</div>';
    $('skills-list').innerHTML=html;
    if(someChecked&&!allChecked){const cb=$('select-all');if(cb)cb.indeterminate=true;}
    return;
  }

  // ── Card grid ──
  html+=`<div class="skill-card-grid">`;
  filtered.forEach(s=>{
    const cat=s.category||'other';
    const catColor=CAT_COLORS[cat]||'var(--indigo)';
    const issues=getSkillIssueTags(s.name);
    const kindLabel=s.kind==='symlink'?'链接':s.kind==='broken_symlink'?'损坏':'';
    const kindCls=s.kind==='symlink'?'k-symlink':s.kind==='broken_symlink'?'k-broken':'';
    const desc=s.description||'';
    const checked=selectedSkills.has(s.name)?'checked':'';
    html+=`<div class="skill-card" onclick="if(event.target.type!=='checkbox'&&!event.target.closest('.skill-card-export'))showSkill('${esc(s.name)}')">
      <div class="skill-card-top">
        <input type="checkbox" class="skill-check" ${checked} onclick="event.stopPropagation()" onchange="toggleSkillSelect('${esc(s.name)}')">
        <span class="skill-card-name">${esc(s.name)}</span>
        <span style="flex:1"></span>
        <button class="skill-card-export" onclick="event.stopPropagation();exportOneSkill('${esc(s.name)}')" title="导出为 zip">⬇</button>
        ${kindLabel?`<span class="kind ${kindCls}">${kindLabel}</span>`:''}
      </div>
      ${desc?`<div class="skill-card-desc">${esc(desc)}</div>`:''}
      <div class="skill-card-foot">
        <span class="skill-cat-chip" style="--cat-c:${catColor};cursor:pointer" onclick="event.stopPropagation();toggleCatFilter('${esc(cat)}')" title="点击只显示此类">${catLabel(cat)}</span>
        ${issues.map(t=>`<span style="font-size:10px;color:${t.color}" title="${esc(t.title)}">${t.icon}</span>`).join('')}
      </div>
    </div>`;
  });
  html+=`</div>`;

  $('skills-list').innerHTML=html;
  // Restore indeterminate state after DOM re-render
  if(someChecked&&!allChecked){const cb=$('select-all');if(cb)cb.indeterminate=true;}
}

// ── Category filter ──
function toggleCatFilter(cat){
  if(!_skillCatFilter)_skillCatFilter=new Set();
  if(_skillCatFilter.has(cat))_skillCatFilter.delete(cat);
  else _skillCatFilter.add(cat);
  if(_skillCatFilter.size===0)_skillCatFilter=null;
  renderSkillsList();
}
function clearFilters(){
  _skillCatFilter=null;
  $('search').value='';
  renderSkillsList();
}

// ── Export ──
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
  const q=($('search').value||'').toLowerCase();
  const visible=skills.filter(s=>!q||skillUnderstandingText(s).includes(q)).map(s=>s.name);
  if(checked){visible.forEach(n=>selectedSkills.add(n))}else{visible.forEach(n=>selectedSkills.delete(n))}
  renderSkillsList();
}
function updateBatchUI(){
  // No-op: batch bar is now rendered inline in renderSkillsList
}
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

/* ── Export / Import ── */
function exportSkills(){
  const target=scan?.target?.path||'unknown';
  const lines=[
    '# Skill Dashboard Export',
    `# Target: ${target}`,
    `# Date: ${new Date().toLocaleString('zh-CN')}`,
    `# Count: ${skills.length}`,
    '',
    '## Installed Skills',
    ...skills.map(s=>`- ${s.name}${s.description?': '+safeDesc(s.description):''}`),
    '',
    '## GitHub Sources (paste these to import)',
    ...skills.map(s=>{
      const u=(health?.upstream_sources||[]).find(x=>x.name===s.name);
      return u?`- ${u.repo}`:`# ${s.name}: no source tracked`;
    }).filter(l=>!l.startsWith('#')),
    '',
    '## Import format (one per line)',
    '# https://github.com/user/repo',
    '# https://github.com/user/repo/tree/main/subdir',
  ];
  const blob=new Blob([lines.join('\n')],{type:'text/plain'});
  const url=URL.createObjectURL(blob);
  const a=document.createElement('a');a.href=url;a.download=`skills-${Date.now()}.txt`;a.click();
  URL.revokeObjectURL(url);
  toast(`已导出 ${skills.length} 个 skill`);
}
function showImportDialog(){
  $('modal-title').textContent='导入 Skills';
  $('modal-body').innerHTML=`<div style="font-family:-apple-system,sans-serif;font-size:13px;color:var(--text)">
    <div style="margin-bottom:12px;color:var(--text-muted)">粘贴 GitHub URL 列表，每行一个</div>
    <textarea id="import-text" placeholder='https://github.com/user/repo\nhttps://github.com/user/repo/tree/main/subdir' style="width:100%;height:140px;padding:8px 12px;border-radius:8px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);font-size:12px;font-family:'SF Mono',monospace;resize:vertical;margin-bottom:12px"></textarea>
    <div id="import-result" style="display:none;padding:10px;border-radius:8px;margin-bottom:8px;font-size:12px"></div>
    <div style="display:flex;gap:8px;justify-content:flex-end">
      <button class="btn" onclick="$('modal').classList.add('hidden')">取消</button>
      <button class="btn btn-primary" id="import-btn" onclick="doImport()">导入</button>
    </div>
  </div>`;
  $('modal').classList.remove('hidden');
}
async function doImport(){
  const btn=$('import-btn');const result=$('import-result');
  const text=$('import-text').value.trim();
  if(!text){toast('请输入内容','error');return}
  const sources=text.split('\n').map(l=>l.trim()).filter(l=>l&&!l.startsWith('#'));
  if(!sources.length){toast('未找到有效的 URL','error');return}
  btn.disabled=true;btn.textContent='安装中...';
  result.style.display='block';result.style.background='var(--bg-card-alt)';result.style.color='var(--text-muted)';
  let ok=0,fail=0,logs=[];
  for(const source of sources){
    try{
      const r=await fetch('/api/steal',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({source})});
      const d=await r.json();
      d.ok?(ok++):(fail++);logs.push(`${d.ok?'✅':'❌'} ${source.slice(0,50)}`);
      result.textContent=logs.slice(-5).join('\n');
    }catch(e){fail++;logs.push(`❌ ${source.slice(0,50)}: ${e.message}`)}
  }
  result.style.background=fail===0?'var(--green-bg)':'var(--red-bg)';
  result.style.color=fail===0?'var(--green)':'var(--red)';
  result.textContent=`完成: ${ok} 成功${fail?`, ${fail} 失败`:''}\n`+logs.join('\n');
  btn.disabled=false;btn.textContent='导入';
  toast(`导入完成: ${ok} 成功${fail?`, ${fail} 失败`:''}`);
  invalidateTargetsCache();
  clearGlobalSearchCache();
  await loadData();
}

function toggleGroup(el){el.classList.toggle('open');el.nextElementSibling.classList.toggle('open')}

/* ── Upstream update helper (used by issues view) ── */
async function requestUpstreamUpdate(name,dir){
  const url=dir?`/api/skill/${encodeURIComponent(name)}/update?target=${encodeURIComponent(dir)}`:`/api/skill/${encodeURIComponent(name)}/update`;
  const r=await fetch(url,{method:'PATCH'});
  try{return await r.json()}
  catch{return{ok:false,error:`更新接口返回异常 (${r.status})`}}
}

async function updateUpstream(name,ev,dir){
  const btn=ev.target;btn.disabled=true;
  const source=btn.dataset.source||'';
  btn.textContent='更新中...';
  try{
    const d=await requestUpstreamUpdate(name,dir);
    if(d.ok){
      invalidateTargetsCache();
      await loadData();
      await loadCachedScanResult();
      if(typeof renderUpstreamView==='function')renderUpstreamView();
      if(d.cache_synced===false)toast(`${name} 已更新，但上游状态缓存同步失败；请重新检测`,'error');
      else toast(`${name} 已更新`);
    }else toast(d.error||'更新失败','error')}
  catch(e){toast('更新失败: '+e.message,'error')}
  finally{btn.disabled=false;btn.textContent=source==='vercel-lock'?'NPX 更新':source==='git-remote'?'Git 更新':'更新'}
}

/* ── Switch to a directory and show skill detail ── */
async function switchAndShow(dirPath,skillName){
  await switchTarget(dirPath);
  setTimeout(()=>showSkill(skillName),300);
}

/* ── Preview skill from any directory (no switch) ── */
async function previewSkill(dirPath,name){
  try{
    const [d,u]=await Promise.all([
      fetch(`/api/preview?dir=${encodeURIComponent(dirPath)}&name=${encodeURIComponent(name)}`).then(r=>r.json()),
      fetch(`/api/understand?dir=${encodeURIComponent(dirPath)}&name=${encodeURIComponent(name)}`).then(r=>r.json()).catch(()=>null)
    ]);
    if(d.error){toast(d.error,'error');return}
    $('modal').classList.remove('hidden');
    $('modal-title').textContent=`${name} — ${d.agent}`;
    $('modal-body').innerHTML=`<div style="font-size:12px;color:var(--text-muted);margin-bottom:8px">${d.dir.replace(/^\/Users\/[^/]+/,'~')}</div>
      ${d.description?`<div style="font-size:13px;margin-bottom:10px;padding:6px 10px;background:var(--bg-card-alt);border-radius:6px">${esc(d.description)}</div>`:''}
      ${renderUnderstandingPanel(u)}
      <pre style="font-size:11px;line-height:1.5;white-space:pre-wrap;word-break:break-word;max-height:400px;overflow-y:auto;background:var(--bg-card-alt);padding:12px;border-radius:6px">${esc(d.preview)}</pre>
      <div style="font-size:10px;color:var(--text-muted);margin-top:8px">${d.size} bytes</div>`;
  }catch(e){toast('预览失败','error')}
}

/* ── Scan Config Panel ── */
