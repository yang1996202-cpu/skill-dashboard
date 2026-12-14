'use strict';

const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const assert = require('node:assert/strict');

const ROOT = path.resolve(__dirname, '..');
const STATIC_DIR = path.join(ROOT, 'static');
const INDEX_HTML = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');

// Extract exact script load order from index.html so test never drifts from production.
const SCRIPT_FILES = [...INDEX_HTML.matchAll(/<script\s+src="\/static\/([^"]+)"/g)].map(m => m[1]);
const COMBINED_JS = SCRIPT_FILES
  .map(name => `// === ${name} ===\n` + fs.readFileSync(path.join(STATIC_DIR, name), 'utf8'))
  .join('\n');

function makeElement(id = '') {
  const classes = new Set();
  const attrs = {};
  const style = {};
  return {
    id,
    innerHTML: '',
    textContent: '',
    value: '',
    disabled: false,
    hidden: false,
    style,
    dataset: {},
    className: '',
    classList: {
      add(...cs) { cs.forEach(c => classes.add(c)); },
      remove(...cs) { cs.forEach(c => classes.delete(c)); },
      toggle(c, force) {
        if (force === undefined) {
          if (classes.has(c)) { classes.delete(c); return false; }
          classes.add(c); return true;
        }
        if (force) classes.add(c); else classes.delete(c);
        return !!force;
      },
      contains(c) { return classes.has(c); },
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] ?? null; },
    removeAttribute(k) { delete attrs[k]; },
    addEventListener() {},
    removeEventListener() {},
    appendChild() {},
    focus() {},
    scrollIntoView() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
    closest() { return null; },
  };
}

function makeFixtures(opts = {}) {
  const schemaVersion = opts.scanSchemaVersion ?? 5;
  const compactTargets = {
    compact: true,
    targets: [
      {
        name: 'Claude Code',
        path: '/Users/test/.claude/skills',
        rel: '~/.claude/skills',
        count: 12,
        is_current: true,
        category: 'user',
        runtime_state: 'user-root',
        type: 'skills',
      },
      {
        name: 'Claude Code',
        path: '/Users/test/.claude/plugins/marketplaces/demo',
        rel: '~/.claude/plugins/marketplaces/demo',
        count: 8,
        is_current: false,
        category: 'marketplace',
        runtime_state: 'catalog',
        type: 'skills',
      },
      {
        name: 'Codex',
        path: '/Users/test/.codex/skills',
        rel: '~/.codex/skills',
        count: 5,
        is_current: false,
        category: 'user',
        runtime_state: 'user-root',
        type: 'skills',
      },
    ],
    groups: [
      {
        agent: 'Claude Code',
        dir_indices: [0, 1],
        total_skills: 20,
        readiness: 'ready',
        readiness_label: '已就绪',
      },
      {
        agent: 'Codex',
        dir_indices: [2],
        total_skills: 5,
        readiness: 'ready',
        readiness_label: '已就绪',
      },
    ],
  };

  return {
    '/api/fast-scan': {
      target: { label: 'Claude Code', path: '/Users/test/.claude/skills' },
      installed: [
        { name: 'alpha-skill', description: 'Alpha helper skill', category: 'dev', path: '/Users/test/.claude/skills/alpha-skill' },
        { name: 'beta-skill', description: 'Beta design skill', category: 'design', path: '/Users/test/.claude/skills/beta-skill' },
      ],
      duration_ms: 4,
    },
    '/api/targets': compactTargets,
    '/api/global-stats': {
      total_skills: 25,
      unique_skills: 17,
      total_dirs: 3,
      active_dirs: 2,
      agent_count: 2,
    },
    '/api/scan-result': {
      scan_schema_version: schemaVersion,
      scanned_at: '2026-12-10T10:00:00Z',
      upstream_sources: [{ name: 'alpha-skill', status: 'current' }],
      content_changes: { modified: [], added: [], removed: [] },
      structure_issues: [],
      source_status: [],
      duplicates_same_name: [],
      duplicates_identical: [],
    },
    '/api/installed-plugins': { installed: [], enabled: [], marketplaces: [] },
    '/api/mcp-inventory': { agents: [] },
    '/api/trash/stats': { count: 0, total_deleted: 0 },
    '/api/operation-stats': { total: 0, recent: [] },
    '/api/governance-stats': { total_cleaned: 0, total_restored: 0 },
    '/api/cleanup-plan': { actions: [], summary: { total: 0 } },
    '/api/source-aggregations': { owners: [] },
    '/api/recent-skills': { scope: 'active', days: 30, total: 1, returned: 1, counts: { d1: 1, d7: 1, d30: 1, all: 1 }, agents: [{ agent: 'Claude Code', count: 1 }], skills: [] },
    '/api/history': [],
  };
}

function createSandbox(opts = {}) {
  const fixtures = makeFixtures(opts);
  const storage = new Map(Object.entries(opts.initialStorage || {}));
  const nodes = {};
  const getEl = id => (nodes[id] ||= makeElement(id));
  const docEl = makeElement('html');
  const fetchCalls = [];
  const pendingTimers = [];
  const rafCallbacks = [];

  const localStorage = {
    getItem(k) { return storage.has(k) ? storage.get(k) : null; },
    setItem(k, v) { storage.set(String(k), String(v)); },
    removeItem(k) { storage.delete(k); },
    clear() { storage.clear(); },
  };

  const document = {
    documentElement: docEl,
    body: makeElement('body'),
    getElementById: getEl,
    querySelector() { return null; },
    querySelectorAll() { return []; },
    createElement: tag => makeElement(tag),
    addEventListener() {},
  };

  const fetchImpl = async (url, init) => {
    fetchCalls.push({ url: String(url), init: init || null });
    if (opts.onFetch) {
      const custom = await opts.onFetch(String(url), init);
      if (custom !== undefined) return custom;
    }
    const basePath = String(url).split('?')[0];
    const body = fixtures[basePath] ?? {};
    return {
      ok: true,
      status: 200,
      async json() { return structuredClone(body); },
      async text() { return JSON.stringify(body); },
    };
  };

  let timerId = 1;
  const ctx = {
    console,
    Date,
    Math,
    JSON,
    Set,
    Map,
    Array,
    Object,
    Promise,
    Number,
    String,
    Boolean,
    RegExp,
    Error,
    URLSearchParams,
    encodeURIComponent,
    decodeURIComponent,
    parseInt,
    parseFloat,
    isNaN,
    document,
    localStorage,
    fetch: fetchImpl,
    navigator: { clipboard: { writeText: async () => {} } },
    confirm: () => true,
    setTimeout(fn, ms) {
      const id = timerId++;
      pendingTimers.push({ id, fn, ms, cleared: false });
      return id;
    },
    clearTimeout(id) {
      const t = pendingTimers.find(x => x.id === id);
      if (t) t.cleared = true;
    },
    requestAnimationFrame(fn) {
      rafCallbacks.push(fn);
      return rafCallbacks.length;
    },
  };
  ctx.window = ctx;
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(COMBINED_JS, ctx, { filename: 'skill-dashboard-bundle.js' });

  async function flushMicrotasks(rounds = 8) {
    for (let i = 0; i < rounds; i++) {
      await new Promise(resolve => setImmediate(resolve));
      while (rafCallbacks.length) {
        const fn = rafCallbacks.shift();
        fn();
      }
    }
  }

  function flushTimers() {
    while (pendingTimers.length) {
      const t = pendingTimers.shift();
      if (!t.cleared) t.fn();
    }
  }

  return { ctx, nodes, storage, fetchCalls, flushMicrotasks, flushTimers };
}

test('index.html loads all 9 static JS files in order and boots cleanly with zero errors', async () => {
  assert.equal(SCRIPT_FILES.length, 9);
  const { ctx, nodes, fetchCalls, flushMicrotasks } = createSandbox();
  await flushMicrotasks();

  // Parallel boot: /api/targets MUST be fetched exactly once (no duplicate thundering herd)
  const targetCalls = fetchCalls.filter(c => c.url.startsWith('/api/targets'));
  assert.equal(targetCalls.length, 1, `expected 1 /api/targets call on boot, got ${targetCalls.length}`);

  // Sidebar summary populated cleanly
  assert.equal(nodes['t-name'].textContent, 'Claude Code');
  assert.equal(nodes['t-count'].textContent, 12);
  assert.equal(nodes['badge-sources'].textContent, 2);

  // Key rendered views do not contain literal 'undefined' or 'NaN'
  assert.ok(!nodes['dash-current'].innerHTML.includes('undefined'));
  assert.ok(!nodes['dash-current'].innerHTML.includes('NaN'));

  // Dead legacy modal functions were removed
  const deadFns = ['showStealDialog', 'doSteal', 'showNpxDialog', 'doNpxProbe'];
  for (const fn of deadFns) {
    assert.equal(vm.runInContext(`typeof ${fn}`, ctx), 'undefined', `${fn} should be removed`);
  }
});

test('SCAN_SCHEMA_VERSION === 5 accepts v5 scan-result and rejects v4', async () => {
  const v5 = createSandbox({ scanSchemaVersion: 5 });
  await v5.flushMicrotasks();
  assert.equal(vm.runInContext('SCAN_SCHEMA_VERSION', v5.ctx), 5);
  assert.equal(vm.runInContext('scanResult && scanResult.scan_schema_version', v5.ctx), 5);
  assert.ok(vm.runInContext('health !== null && globalOverlap !== null', v5.ctx));

  const v4 = createSandbox({ scanSchemaVersion: 4 });
  await v4.flushMicrotasks();
  assert.equal(vm.runInContext('scanResult', v4.ctx), null);
  assert.equal(vm.runInContext('health', v4.ctx), null);
  assert.equal(vm.runInContext('globalOverlap', v4.ctx), null);
});

test('hydrateTargetsPayload hydrates compact dir_indices and stays compatible with legacy full dirs', async () => {
  const { ctx, flushMicrotasks } = createSandbox();
  await flushMicrotasks();

  // Compact payload hydration
  const compactResult = vm.runInContext(`
    hydrateTargetsPayload({
      compact: true,
      targets: [{ path: '/a', name: 'A', count: 3 }, { path: '/b', name: 'B', count: 7 }],
      groups: [{ agent: 'A', dir_indices: [1, 0], total_skills: 10 }]
    })
  `, ctx);
  assert.equal(compactResult.groups[0].dirs.length, 2);
  assert.equal(compactResult.groups[0].dirs[0].path, '/b');
  assert.equal(compactResult.groups[0].dirs[1].path, '/a');

  // Legacy full payload passthrough
  const legacyResult = vm.runInContext(`
    hydrateTargetsPayload({
      targets: [{ path: '/a', name: 'A', count: 3 }],
      groups: [{ agent: 'A', dirs: [{ path: '/a', name: 'A', count: 3 }], total_skills: 3 }]
    })
  `, ctx);
  assert.equal(legacyResult.groups[0].dirs.length, 1);
  assert.equal(legacyResult.groups[0].dirs[0].path, '/a');
});

test('fetchTargets() deduplicates 5 concurrent in-flight requests into 1 HTTP call', async () => {
  let releaseTargets;
  const gate = new Promise(resolve => { releaseTargets = resolve; });
  const fixtures = makeFixtures();

  const { ctx, fetchCalls, flushMicrotasks } = createSandbox({
    onFetch: async url => {
      if (url.startsWith('/api/targets')) {
        await gate;
        return { ok: true, status: 200, async json() { return structuredClone(fixtures['/api/targets']); } };
      }
      return undefined;
    },
  });

  // Boot already kicked off 1 fetchTargets(); invalidate and fire 5 simultaneous calls
  releaseTargets();
  await flushMicrotasks();

  const callsBefore = fetchCalls.filter(c => c.url.startsWith('/api/targets')).length;
  let releaseBatch;
  const batchGate = new Promise(resolve => { releaseBatch = resolve; });
  ctx.fetch = async url => {
    fetchCalls.push({ url: String(url), init: null });
    await batchGate;
    return { ok: true, status: 200, async json() { return structuredClone(fixtures['/api/targets']); } };
  };

  vm.runInContext('invalidateTargetsCache()', ctx);
  const pAll = vm.runInContext(
    'Promise.all([fetchTargets(), fetchTargets(), fetchTargets(), fetchTargets(), fetchTargets()])',
    ctx,
  );
  releaseBatch();
  const results = await pAll;

  const callsAfter = fetchCalls.filter(c => c.url.startsWith('/api/targets')).length;
  assert.equal(callsAfter - callsBefore, 1, '5 concurrent fetchTargets() must issue exactly 1 HTTP request');
  assert.equal(results.length, 5);
  assert.strictEqual(results[0], results[4]);
  assert.equal(results[0].groups[0].dirs.length, 2);
});

test('localStorage SWR boot cache hydrates synchronously before network resolves', async () => {
  // First boot: populate and flush SWR cache
  const first = createSandbox();
  await first.flushMicrotasks();
  first.flushTimers();
  const savedRaw = first.storage.get('sd-swr-boot-v1');
  assert.ok(savedRaw, 'SWR snapshot should be persisted to localStorage');
  const saved = JSON.parse(savedRaw);
  assert.equal(saved.schema, 5);
  assert.equal(saved.targets.compact, true);
  assert.equal(saved.targets.groups[0].dirs, undefined, 'SWR snapshot should store dehydrated dir_indices');

  // Second boot: block all network requests forever and verify instant synchronous hydration
  const second = createSandbox({
    initialStorage: { 'sd-swr-boot-v1': savedRaw },
    onFetch: () => new Promise(() => {}),
  });

  assert.equal(second.nodes['t-name'].textContent, 'Claude Code');
  assert.equal(second.nodes['t-count'].textContent, 12);
  assert.equal(vm.runInContext('skills.length', second.ctx), 2);
  assert.equal(vm.runInContext('targetGroups[0].dirs.length', second.ctx), 2);
});

test('#target-dropdown is lazy-rendered only on first open and filters active vs marketplace', async () => {
  const { ctx, nodes, flushMicrotasks } = createSandbox();
  await flushMicrotasks();

  // Before opening, dropdown DOM is untouched (lazy)
  assert.equal(nodes['target-dropdown'].innerHTML, '');

  // Open dropdown -> renders active targets first + "show all" toggle for hidden marketplace target
  vm.runInContext('toggleTargetDropdown()', ctx);
  assert.ok(nodes['target-dropdown'].classList.contains('open'));
  assert.ok(nodes['target-dropdown'].innerHTML.includes('target-dropdown-search'));
  assert.ok(nodes['target-dropdown'].innerHTML.includes('~/.claude/skills'));
  assert.ok(nodes['target-dropdown'].innerHTML.includes('显示全部 3 个目录'));

  // Click show-all -> reveals marketplace directory
  vm.runInContext('showAllTargetDropdown()', ctx);
  assert.ok(nodes['target-dropdown'].innerHTML.includes('~/.claude/plugins/marketplaces/demo'));
});
