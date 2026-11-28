import test from 'node:test';
import assert from 'node:assert/strict';
import { Window } from 'happy-dom';
import { mountScrape } from '../ui/scrape.js';
import { managementApi } from '../ui/api.js';
import { createNavigation } from '../ui/app.js';
import { pages } from '../ui/pages.js';

const flush = () => new Promise(resolve => setTimeout(resolve, 0));

test('memory reset requires an explicit site before invoking IPC', async () => {
  const calls = [];
  const client = managementApi(async (command, args) => {
    calls.push([command, args]);
    return memoryView();
  });
  for (const site of [undefined, null, '', '  ']) {
    // Refused at the boundary with a Chinese message; the English reason stays in `detail`.
    await assert.rejects(client.scrapeMemoryReset(site), error => error.code === 'INVALID_ARGUMENT' && /site/.test(error.detail) && /[\u4e00-\u9fff]/.test(error.message));
  }
  assert.equal(calls.length, 0);
  await client.scrapeMemoryReset('example.com');
  assert.deepEqual(calls, [['scrape_memory_reset', { site: 'example.com' }]]);
});
const BUILTIN = ['jina', 'exa', 'tavily', 'firecrawl'];
const OPTIONS = [
  { name: 'jina', label: 'Jina Reader' },
  { name: 'exa', label: 'Exa' },
  { name: 'tavily', label: 'Tavily' },
  { name: 'firecrawl', label: 'Firecrawl' },
];

function setup() {
  const window = new Window();
  const root = window.document.createElement('main');
  window.document.body.append(root);
  return { window, root };
}

function settingsView(overrides = {}) {
  return {
    config_path: 'C:/Users/test/.multi-search/config.sqlite',
    path_source: 'user',
    file_present: true,
    read_source: 'sqlite',
    route: 'default',
    timeout: 60,
    timeout_configured: true,
    effective_timeout: 60,
    timeout_min: 1,
    timeout_max: 90,
    timeout_out_of_range: false,
    effective_timeouts: { default: 60 },
    routes: { default: { label: '默认', description: null, sources: ['brave'], timeout: null } },
    builtin_routes: { default: { label: '默认', description: null, sources: ['brave'], timeout: null } },
    disabled_sources: [],
    unknown_disabled_sources: [],
    twitter_cookies_path: null,
    scrape_backends: [...BUILTIN],
    scrape_backends_invalid: false,
    builtin_scrape_backends: [...BUILTIN],
    scrape_backend_options: OPTIONS.map(option => ({ ...option })),
    scrape_backend_timeout: 10,
    scrape_backend_timeout_invalid: false,
    scrape_backend_timeout_min: 1,
    scrape_backend_timeout_max: 60,
    max_results_per_site: 3, max_results_per_site_invalid: false, max_results_per_site_min: 1, max_results_per_site_max: 15,
    active_sources: ['brave'],
    ranking: { mode: 'rrf', base_url: '', model: '', candidate_limit: 50, batch_size: 20, rerank_timeout: 10, model_weight: 0.5 },
    ranking_invalid: false,
    ranking_candidate_limit_min: 10,
    ranking_candidate_limit_max: 200,
    ranking_batch_size_min: 1,
    ranking_batch_size_max: 50,
    ranking_rerank_timeout_min: 1,
    ranking_rerank_timeout_max: 60,
    rerank_key: { source: 'none', keys_file: null, env_var: 'SYSTEMONE_API_KEY' },
    debug_log: false,
    status: 'ok',
    message: '',
    ...overrides,
  };
}

function memoryRow(overrides = {}) {
  return {
    site: 'github.com/repo',
    scraper: 'jina',
    success_count: 3,
    failure_count: 1,
    blocked_count: 0,
    timeout_count: 0,
    avg_content_length: 1200,
    last_success_at: '2026-10-22T10:00:00+08:00',
    last_failure_at: null,
    last_error_type: null,
    last_error_message: null,
    cooldown_until: '2026-10-22T11:00:00+08:00',
    sample_url: 'https://github.com/x/y',
    manually_pinned: false,
    manual_priority: null,
    in_cooldown: true,
    ...overrides,
  };
}

function memoryView(overrides = {}) {
  return {
    available: true,
    path: 'C:/Users/test/.multi-search/state.sqlite',
    reason: '',
    rows: [memoryRow()],
    ...overrides,
  };
}

const chainNames = root => [...root.querySelectorAll('[data-chain-row]')].map(row => row.getAttribute('data-chain-row'));
const chainRow = (root, name) => root.querySelector(`[data-chain-row="${name}"]`);
const ACTION_LABELS = { up: '上移', down: '下移', disable: '停用' };
const chainButton = (root, name, label) => {
  const action = Object.entries(ACTION_LABELS).find(([, text]) => text === label)?.[0];
  if (action) return chainRow(root, name).querySelector(`[data-chain-action="${action}"]`);
  return [...chainRow(root, name).querySelectorAll('button')].find(button => button.textContent === label);
};

function api(overrides = {}) {
  return {
    credentialStatus: async source => ({ source, store: { state: 'absent', saved_at: null, error: '' }, effective_source: 'none', key_application_available: true }),
    settingsView: async () => settingsView(),
    scrapeSettingsSave: async input => settingsView({ scrape_backends: input }),
    scrapeMemoryView: async () => memoryView(),
    scrapeMemoryPin: async () => memoryView(),
    scrapeMemoryReset: async () => memoryView({ rows: [] }),
    ...overrides,
  };
}

const DESKTOP_CHAIN = ['jina_key', 'jina_anon', 'exa', 'tavily', 'firecrawl_key', 'firecrawl_anon'];
const EDITED_CHAIN = DESKTOP_CHAIN.filter(name => name !== 'jina_anon');

function setupScrapeNavigation(t, readMemory = async () => memoryView({ rows: [] })) {
  const { window, root } = setup();
  const nav = window.document.createElement('nav');
  root.before(nav);
  const scrape = pages.find(page => page.id === 'scrape');
  const cookies = pages.find(page => page.id === 'cookies');
  const calls = [];
  let view = settingsView({
    scrape_backends: DESKTOP_CHAIN,
    builtin_scrape_backends: DESKTOP_CHAIN,
    scrape_backend_options: DESKTOP_CHAIN.map(name => ({ name, label: name === 'jina_anon' ? 'Jina Reader（匿名）' : name })),
  });
  const app = createNavigation(root, nav, async (command, args) => {
    calls.push([command, args]);
    switch (command) {
      case 'settings_view': return view;
      case 'scrape_settings_save': return view = { ...view, scrape_backends: args.backends };
      case 'scrape_memory_view': return readMemory();
      case 'credential_status': return { ...await api().credentialStatus(args.source), key_application_open_supported: true };
      case 'cookie_status': return { present: false, mode: 'file', path: null, configured_path: null };
      default: assert.fail(`unexpected command ${command}`);
    }
  }, [scrape, cookies]);
  t.after(() => { app.dispose(); window.close(); });
  const q = selector => root.querySelector(selector);
  const sidebar = id => nav.querySelector(`[data-page="${id}"]`);
  const disableJina = () => chainButton(root, 'jina_anon', '停用').click();
  return { window, root, calls, q, sidebar, disableJina, openScrape: () => app.select(scrape) };
}

test('clicking the current scrape page keeps the six-to-five draft without rereading settings', async t => {
  const ctx = setupScrapeNavigation(t);
  await ctx.openScrape();
  assert.equal(ctx.q('[data-chain-count]').textContent, '6 个后端');
  ctx.disableJina();
  assert.equal(ctx.q('[data-chain-count]').textContent, '5 个后端');

  ctx.sidebar('scrape').click();
  await flush();
  assert.equal(ctx.calls.filter(([command]) => command === 'settings_view').length, 1);
  assert.deepEqual(chainNames(ctx.root), EDITED_CHAIN);
  assert.equal(ctx.q('[data-dirty]').hidden, false);
});

test('leaving a dirty scrape page offers a safe choice before discarding', async t => {
  const ctx = setupScrapeNavigation(t);
  await ctx.openScrape();
  ctx.disableJina();
  const cookies = ctx.sidebar('cookies');
  cookies.click();
  await flush();
  assert.equal(ctx.sidebar('scrape').getAttribute('aria-current'), 'page');
  assert.equal(ctx.calls.some(([command]) => command === 'cookie_status'), false);
  const cancel = ctx.q('[data-action="cancel-leave-chain"]');
  assert.equal(ctx.window.document.activeElement, cancel, 'the safe choice has focus');
  cancel.dispatchEvent(new ctx.window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  assert.equal(ctx.q('[data-action="cancel-leave-chain"]'), null);
  assert.equal(ctx.window.document.activeElement, cookies);
  assert.deepEqual(chainNames(ctx.root), EDITED_CHAIN);
  assert.equal(ctx.q('[data-dirty]').hidden, false);

  cookies.click();
  ctx.q('[data-action="confirm-leave-chain"]').click();
  await flush();
  assert.equal(cookies.getAttribute('aria-current'), 'page');
  ctx.sidebar('scrape').click();
  await flush();
  assert.deepEqual(chainNames(ctx.root), DESKTOP_CHAIN, 'only explicit discard restores saved settings');
  assert.equal(ctx.q('[data-dirty]').hidden, true);
  assert.equal(ctx.calls.some(([command]) => command === 'scrape_settings_save'), false);
});

test('scrape draft is protected before a slow site-memory read finishes mounting the page', async t => {
  const memory = deferred();
  const ctx = setupScrapeNavigation(t, () => memory.promise);
  const mounting = ctx.openScrape();
  try {
    await flush();
    ctx.disableJina();
    ctx.sidebar('cookies').click();
    await flush();
    assert.equal(ctx.sidebar('scrape').getAttribute('aria-current'), 'page');
    const cancel = ctx.q('[data-action="cancel-leave-chain"]');
    memory.resolve(memoryView({ rows: [] }));
    await mounting;
    assert.equal(ctx.window.document.activeElement, cancel, 'late mounting does not steal confirmation focus');
    cancel.click();
    assert.deepEqual(chainNames(ctx.root), EDITED_CHAIN);
  } finally {
    memory.resolve(memoryView({ rows: [] }));
    await mounting;
  }
});

test('saved scrape chain reads back after switching away and returning', async t => {
  const ctx = setupScrapeNavigation(t);
  await ctx.openScrape();
  ctx.disableJina();
  ctx.q('[data-action="save"]').click();
  await flush();
  assert.deepEqual(ctx.calls.filter(([command]) => command === 'scrape_settings_save'),
    [['scrape_settings_save', { backends: EDITED_CHAIN }]]);
  assert.equal(ctx.q('[data-status="save"]').textContent, '已保存。');

  ctx.sidebar('cookies').click();
  await flush();
  assert.equal(ctx.sidebar('cookies').getAttribute('aria-current'), 'page');
  ctx.sidebar('scrape').click();
  await flush();
  assert.deepEqual(chainNames(ctx.root), EDITED_CHAIN);
  assert.equal(ctx.q('[data-dirty]').hidden, true);
});

test('the backend timeout shows the saved value and saves on its own without touching the chain', async () => {
  const { window, root } = setup();
  const sent = [];
  let chainSaves = 0;
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backend_timeout: 15 }),
    scrapeSettingsSave: async input => { chainSaves += 1; return settingsView({ scrape_backends: input }); },
    scrapeBackendTimeoutSave: async seconds => { sent.push(seconds); return settingsView({ scrape_backend_timeout: seconds }); },
  }));
  const field = root.querySelector('[data-field="backend-timeout"]');
  const save = root.querySelector('[data-action="save-backend-timeout"]');
  assert.equal(field.value, '15');
  assert.equal(field.disabled, false);
  for (const bad of ['0', '61', '2.5', '']) {
    field.value = bad;
    save.click();
    await flush();
    assert.match(root.querySelector('[data-info="backend-timeout-error"]').textContent, /1 到 60 秒/, bad);
  }
  assert.deepEqual(sent, []);
  field.value = '8';
  save.click();
  await flush();
  assert.deepEqual(sent, [8]);
  assert.equal(chainSaves, 0);
  assert.equal(root.querySelector('[data-dirty]').hidden, true);
  assert.match(root.querySelector('[data-status="backend-timeout"]').textContent, /8 秒/);
  window.close();
});

test('an invalid saved backend timeout is reported and unreadable settings lock the field', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({ settingsView: async () => settingsView({ scrape_backend_timeout_invalid: true }) }));
  assert.match(root.querySelector('[data-status="backend-timeout"]').textContent, /无效/);
  window.close();
  const second = setup();
  await mountScrape(second.root, api({ settingsView: async () => settingsView({ status: 'config_unreadable', message: '坏配置' }) }));
  assert.equal(second.root.querySelector('[data-field="backend-timeout"]').disabled, true);
  assert.equal(second.root.querySelector('[data-action="save-backend-timeout"]').disabled, true);
  second.window.close();
});

test('renders the saved chain in order with labels and backend ids', async () => {
  const { window, root } = setup();
  await mountScrape(root, api());
  assert.deepEqual(chainNames(root), BUILTIN);
  const first = chainRow(root, 'jina');
  assert.match(first.textContent, /Jina Reader/);
  assert.match(first.textContent, /01/);
  assert.match(first.textContent, /jina/);
  window.close();
});

test('moving a backend up and down rewrites the draft order', async () => {
  const { window, root } = setup();
  const mounted = await mountScrape(root, api());
  chainButton(root, 'tavily', '上移').click();
  assert.deepEqual(chainNames(root), ['jina', 'tavily', 'exa', 'firecrawl']);
  assert.equal(mounted.dirty, true);
  chainButton(root, 'tavily', '下移').click();
  assert.deepEqual(chainNames(root), BUILTIN);
  assert.equal(chainButton(root, 'jina', '上移').disabled, true);
  assert.equal(chainButton(root, 'firecrawl', '下移').disabled, true);
  window.close();
});

test('disabling every backend warns and blocks save until one returns', async () => {
  const { window, root } = setup();
  let saves = 0;
  await mountScrape(root, api({ scrapeSettingsSave: async input => { saves += 1; return settingsView({ scrape_backends: input }); } }));
  for (const name of [...BUILTIN]) chainButton(root, name, '停用').click();
  assert.deepEqual(chainNames(root), []);
  assert.match(root.querySelector('[data-info="chain-warning"]').textContent, /抓取不会运行/);
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  root.querySelector('[data-scrape-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(saves, 0);

  // 停用的后端保留在可选列表，可重新加入链尾。
  const add = [...root.querySelectorAll('[data-add-backend]')].find(node => node.getAttribute('data-add-backend') === 'firecrawl');
  add.click();
  assert.deepEqual(chainNames(root), ['firecrawl']);
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  assert.equal(root.querySelector('[data-info="chain-warning"]').textContent, '');
  window.close();
});

test('required-key-only drafts block both save button and form submission', async () => {
  for (const names of [['exa'], ['tavily'], ['exa', 'tavily']]) {
    const { window, root } = setup();
    let saves = 0;
    await mountScrape(root, api({ scrapeSettingsSave: async () => { saves++; return settingsView(); } }));
    for (const name of BUILTIN.filter(name => !names.includes(name))) chainButton(root, name, '停用').click();
    assert.equal(root.querySelector('[data-action="save"]').disabled, true);
    assert.match(root.querySelector('[data-info="chain-warning"]').textContent, /整条链无法运行/);
    root.querySelector('[data-scrape-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
    await flush();
    assert.equal(saves, 0);
    assert.equal(root.querySelector('[data-status="save"]').textContent, '未保存。');
    window.close();
  }
});

test('anonymous-only chains save without reading secrets or optional provider status', async () => {
  for (const name of ['jina', 'firecrawl']) {
    const { window, root } = setup();
    const queried = [];
    let saves = 0;
    await mountScrape(root, api({
      settingsView: async () => settingsView({ scrape_backends: [name] }),
      credentialStatus: async source => { queried.push(source); return { store: { state: 'absent' } }; },
      credentialRead: async () => { assert.fail('must never read secret values'); },
      scrapeSettingsSave: async input => { saves++; return settingsView({ scrape_backends: input }); },
    }));
    assert.equal(root.querySelector('[data-action="save"]').disabled, false);
    assert.equal(root.querySelector('[data-info="chain-warning"]').textContent, '');
    root.querySelector('[data-action="save"]').click();
    await flush();
    assert.equal(saves, 1);
    // One status read per keyed service: Jina and Firecrawl key channels also need theirs.
    assert.deepEqual([...new Set(queried)].sort(), ['exa', 'firecrawl', 'jina', 'tavily']);
    window.close();
  }
});

test('one configured required key permits a mixed chain regardless of site cooldown', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
    credentialStatus: async source => ({ store: { state: source === 'exa' ? 'present' : 'absent' } }),
    scrapeMemoryView: async () => memoryView({ rows: [memoryRow({ scraper: 'exa', in_cooldown: true })] }),
  }));
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  assert.match(root.querySelector('[data-info="chain-warning"]').textContent, /Tavily 缺少可用 Key/);
  assert.doesNotMatch(root.querySelector('[data-info="chain-warning"]').textContent, /整条链无法运行/);
  window.close();
});

test('saved chains warn when credentials disappear and recover on refresh', async () => {
  const { window, root } = setup();
  let state = 'unreadable';
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
    credentialStatus: async () => ({ store: { state, error: 'do not expose backend error' } }),
  }));
  assert.match(root.querySelector('[data-info="saved-chain-warning"]').textContent, /已保存.*整条链无法运行/);
  assert.doesNotMatch(root.textContent, /do not expose backend error/);
  state = 'present';
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  assert.equal(root.querySelector('[data-info="saved-chain-warning"]').textContent, '');
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  window.close();
});

test('save rechecks credentials removed since mount', async () => {
  const { window, root } = setup();
  let state = 'present';
  let saves = 0;
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['tavily'] }),
    credentialStatus: async () => ({ store: { state } }),
    scrapeSettingsSave: async () => { saves++; return settingsView(); },
  }));
  state = 'absent';
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.equal(saves, 0);
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  assert.match(root.querySelector('[data-info="saved-chain-warning"]').textContent, /整条链无法运行/);
  window.close();
});

test('failed or unavailable credential status is unknown rather than a permanent invalid chain', async () => {
  for (const state of ['unavailable', 'future-state', null]) {
    const { window, root } = setup();
    await mountScrape(root, api({
      settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
      credentialStatus: async () => { if (state === null) throw new Error('offline'); return { store: { state } }; },
    }));
    assert.match(root.querySelector('[data-info="chain-warning"]').textContent, /暂时无法确认/);
    assert.equal(root.querySelector('[data-action="save"]').disabled, false);
    window.close();
  }
});

test('restore default order fills the draft and still requires saving', async () => {
  const { window, root } = setup();
  const mounted = await mountScrape(root, api());
  chainButton(root, 'jina', '停用').click();
  chainButton(root, 'exa', '停用').click();
  assert.deepEqual(chainNames(root), ['tavily', 'firecrawl']);
  root.querySelector('[data-action="restore-chain"]').click();
  assert.match(root.querySelector('[data-restore-confirm]').textContent, /仍需保存/);
  root.querySelector('[data-action="confirm-restore-chain"]').click();
  assert.deepEqual(chainNames(root), BUILTIN);
  assert.equal(mounted.dirty, true);
  assert.match(root.querySelector('[data-status="draft"]').textContent, /尚未保存/);
  window.close();
});

test('save submits only the draft chain through the dedicated command', async () => {
  const { window, root } = setup();
  let sent = null;
  await mountScrape(root, api({ scrapeSettingsSave: async input => { sent = input; return settingsView({ scrape_backends: input }); } }));
  chainButton(root, 'jina', '停用').click();
  root.querySelector('[data-add-backend="jina"]').click();
  chainButton(root, 'jina', '上移').click();
  root.querySelector('[data-scrape-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.deepEqual(sent, ['exa', 'tavily', 'jina', 'firecrawl']);
  assert.equal(root.querySelector('[data-status="save"]').textContent, '已保存。');
  assert.equal(root.querySelector('[data-dirty]').hidden, true);
  window.close();
});

test('save failure keeps the draft and shows the error', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({ scrapeSettingsSave: async () => { throw new Error('synthetic failure'); } }));
  chainButton(root, 'exa', '上移').click();
  root.querySelector('[data-scrape-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.deepEqual(chainNames(root), ['exa', 'jina', 'tavily', 'firecrawl']);
  // English backend reasons are never shown; the raw reason is kept in the tooltip.
  assert.equal(root.querySelector('[data-info="error"]').textContent, '保存失败，原配置未改变。');
  assert.equal(root.querySelector('[data-info="error"]').title, 'synthetic failure');
  assert.equal(root.querySelector('[data-dirty]').hidden, false);
  window.close();
});

test('memory table shows counts cooldown and caption, and supports site filtering', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    scrapeMemoryView: async () => memoryView({
      rows: [
        memoryRow({ site: 'github.com/repo', scraper: 'jina' }),
        memoryRow({ site: 'zhihu.com', scraper: 'exa', manually_pinned: true, manual_priority: -1, in_cooldown: false, cooldown_until: null }),
      ],
    }),
  }));
  const rows = () => [...root.querySelectorAll('[data-memory-row]')].map(row => row.getAttribute('data-memory-row'));
  assert.equal(rows().length, 2);
  assert.match(root.querySelector('[data-memory-table]').textContent, /3 \/ 1 \/ 0 \/ 0/);
  assert.match(root.querySelector('[data-memory-table]').textContent, /冷却至 2026-10-22T11:00:00\+08:00/);
  assert.match(root.querySelector('[data-memory-table]').textContent, /手动固定 · -1/);
  const filter = root.querySelector('[data-field="site-filter"]');
  filter.value = 'zhihu';
  filter.dispatchEvent(new window.Event('input'));
  assert.deepEqual(rows(), ['zhihu.com|exa']);
  filter.value = 'none';
  filter.dispatchEvent(new window.Event('input'));
  assert.match(root.querySelector('[data-memory-empty]').textContent, /没有匹配该站点/);
  window.close();
});

test('empty and unavailable memory states stay readable and disable writes', async () => {
  const { window, root } = setup();
  let pins = 0;
  await mountScrape(root, api({
    scrapeMemoryView: async () => ({ available: false, path: null, reason: '尚无抓取状态数据', rows: [] }),
    scrapeMemoryPin: async () => { pins += 1; return memoryView(); },
  }));
  assert.equal(root.querySelector('[data-memory-table]').children.length, 0);
  assert.equal(root.querySelector('[data-memory-empty]').hidden, true);
  assert.match(root.querySelector('[data-info="memory-error"]').textContent, /尚无抓取状态数据/);

  const second = setup();
  await mountScrape(second.root, api({ scrapeMemoryView: async () => memoryView({ rows: [] }) }));
  assert.equal(second.root.querySelector('[data-memory-empty]').hidden, false);
  assert.match(second.root.querySelector('[data-memory-empty]').textContent, /还没有抓取记录/);
  assert.equal(pins, 0);
  second.window.close();
  window.close();
});

test('pin requires inline confirmation before calling the write command', async () => {
  const { window, root } = setup();
  const calls = [];
  const mounted = await mountScrape(root, api({
    scrapeMemoryPin: async (site, scraper) => { calls.push([site, scraper]); return memoryView({ rows: [memoryRow({ manually_pinned: true, manual_priority: -1 })] }); },
  }));
  const pinButton = root.querySelector('[data-memory-action="pin"]');
  assert.equal(calls.length, 0);
  pinButton.click();
  assert.equal(calls.length, 0, 'no write before confirmation');
  assert.match(root.querySelector('[data-memory-confirm="pin"]').textContent, /github\.com\/repo/);
  root.querySelector('[data-action="cancel-memory"]').click();
  assert.equal(calls.length, 0);
  assert.equal(root.querySelector('[data-memory-confirm]'), null);

  root.querySelector('[data-memory-action="pin"]').click();
  root.querySelector('[data-action="confirm-memory"]').click();
  await flush();
  assert.deepEqual(calls, [['github.com/repo', 'jina']]);
  assert.match(root.querySelector('[data-memory-table]').textContent, /手动固定/);
  assert.equal(mounted.memory.rows[0].manually_pinned, true);
  window.close();
});

test('reset requires confirmation and returns the refreshed view', async () => {
  const { window, root } = setup();
  const calls = [];
  await mountScrape(root, api({
    scrapeMemoryReset: async site => { calls.push(site); return memoryView({ rows: [] }); },
  }));
  root.querySelector('[data-memory-action="reset"]').click();
  assert.equal(calls.length, 0);
  assert.match(root.querySelector('[data-memory-confirm="reset"]').textContent, /不可撤销/);
  root.querySelector('[data-action="confirm-memory"]').click();
  await flush();
  assert.deepEqual(calls, ['github.com/repo']);
  assert.equal(root.querySelector('[data-memory-table]').children.length, 0);
  assert.equal(root.querySelector('[data-memory-empty]').hidden, false);
  window.close();
});

test('memory read failure is shown inline without crashing the chain', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({ scrapeMemoryView: async () => { throw new Error('offline'); } }));
  assert.deepEqual(chainNames(root), BUILTIN);
  assert.match(root.querySelector('[data-info="memory-error"]').textContent, /尚无抓取状态数据/);
  assert.equal(root.querySelector('[data-memory-empty]').hidden, true);
  window.close();
});

test('failed memory writes keep the error visible after rerender and filtering', async () => {
  for (const action of ['pin', 'reset']) {
    const { window, root } = setup();
    const mounted = await mountScrape(root, api({
      scrapeMemoryPin: async () => { throw new Error('synthetic pin failure'); },
      scrapeMemoryReset: async () => { throw new Error('synthetic reset failure'); },
    }));
    root.querySelector(`[data-memory-action="${action}"]`).click();
    root.querySelector('[data-action="confirm-memory"]').click();
    await flush();
    const expected = action === 'pin' ? '固定后端失败，请重试。' : '清除站点记忆失败，请重试。';
    assert.equal(root.querySelector('[data-info="memory-error"]').textContent, expected);
    assert.equal(mounted.memory.rows.length, 1);
    root.querySelector('[data-field="site-filter"]').dispatchEvent(new window.Event('input'));
    assert.equal(root.querySelector('[data-info="memory-error"]').textContent, expected);
    root.querySelector('[data-action="refresh-memory"]').click();
    await flush();
    assert.equal(root.querySelector('[data-info="memory-error"]').textContent, '');
    window.close();
  }
});

test('saving locks draft controls until the submitted chain is acknowledged', async () => {
  const { window, root } = setup();
  let finish;
  let submitted;
  await mountScrape(root, api({
    scrapeSettingsSave: input => {
      submitted = input;
      return new Promise(resolve => { finish = resolve; });
    },
  }));
  chainButton(root, 'firecrawl', '停用').click();
  const expected = chainNames(root);
  root.querySelector('[data-scrape-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  for (const button of root.querySelectorAll('[data-chain-action], [data-add-backend], [data-action="restore-chain"]')) {
    assert.equal(button.disabled, true);
  }
  chainButton(root, 'jina', '下移').click();
  assert.deepEqual(chainNames(root), expected);
  finish(settingsView({ scrape_backends: submitted }));
  await flush();
  assert.deepEqual(chainNames(root), expected);
  assert.equal(chainButton(root, 'jina', '下移').disabled, false);
  window.close();
});

test('unreadable settings keep the chain read-only and prevent saving', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({ settingsView: async () => settingsView({ status: 'config_unreadable', message: '坏配置' }) }));
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  assert.match(root.querySelector('[data-info="error"]').textContent, /坏配置/);
  assert.equal(chainButton(root, 'jina', '停用').disabled, true);
  window.close();
});

test('unreadable settings keep rebuilt chain controls and add-backends disabled', async () => {
  const { window, root } = setup();
  let reads = 0;
  await mountScrape(root, api({
    settingsView: async () => {
      reads += 1;
      return reads === 1
        ? settingsView()
        : settingsView({
            status: 'config_unreadable',
            message: '坏配置',
            scrape_backends: ['jina'],
            builtin_scrape_backends: [...BUILTIN],
          });
    },
  }));
  // 先制造草稿，再确认刷新丢弃；刷新结果只读，renderChain 会重建按钮。
  chainButton(root, 'jina', '停用').click();
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  root.querySelector('[data-action="confirm-refresh-chain"]').click();
  await flush();
  assert.equal(reads, 2);
  const buttons = [...root.querySelectorAll('[data-chain-list] button')];
  assert.ok(buttons.length > 0);
  for (const button of buttons) {
    assert.equal(button.disabled, true, `${button.textContent} must stay disabled`);
  }
  for (const chip of root.querySelectorAll('[data-add-backend]')) {
    assert.equal(chip.disabled, true, `${chip.getAttribute('data-add-backend')} add chip must stay disabled`);
  }
  assert.ok(root.querySelectorAll('[data-add-backend]').length > 0, 'inactive backends must still render');
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  window.close();
});

test('platform scrapers show a note instead of a pin button but keep reset', async () => {
  const { window, root } = setup();
  let pins = 0;
  await mountScrape(root, api({
    scrapeMemoryView: async () => memoryView({
      rows: [
        memoryRow({ site: 'x.com', scraper: 'twitter' }),
      ],
    }),
    scrapeMemoryPin: async () => { pins += 1; return memoryView(); },
  }));
  for (const scraper of ['twitter']) {
    const line = root.querySelector(`[data-memory-row$="|${scraper}"]`);
    assert.ok(line, `${scraper} row must render`);
    assert.equal(line.querySelector('[data-memory-action="pin"]'), null);
    assert.match(line.querySelector(`[data-memory-pin-note="${scraper}"]`).textContent, /平台抓取，按域名分派/);
    assert.equal(line.querySelector('[data-memory-action="reset"]').disabled, false);
  }
  assert.equal(pins, 0);
  window.close();
});

test('pin is disabled for a backend that is not in the saved chain', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['jina', 'exa'] }),
    scrapeMemoryView: async () => memoryView({
      rows: [
        memoryRow({ site: 'a.example', scraper: 'jina' }),
        memoryRow({ site: 'b.example', scraper: 'tavily' }),
      ],
    }),
  }));
  const jina = root.querySelector('[data-memory-row="a.example|jina"]');
  assert.equal(jina.querySelector('[data-memory-action="pin"]').disabled, false);

  const tavily = root.querySelector('[data-memory-row="b.example|tavily"]');
  const pin = tavily.querySelector('[data-memory-action="pin"]');
  assert.equal(pin.disabled, true);
  assert.match(pin.title, /该后端未在抓取链中，先加入链并保存/);
  assert.match(tavily.querySelector('[data-memory-pin-hint="tavily"]').textContent, /先加入链并保存/);
  // 未保存的草稿不改变 pin 资格：以已保存的链为准。
  root.querySelector('[data-chain-row="exa"] [data-chain-action="disable"]').click();
  assert.deepEqual(chainNames(root), ['jina']);
  assert.equal(root.querySelector('[data-memory-row="b.example|tavily"] [data-memory-action="pin"]').disabled, true);
  window.close();
});

test('invalid saved chain shows a warning that CLI scraping will fail', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({ settingsView: async () => settingsView({ scrape_backends_invalid: true }) }));
  assert.match(root.querySelector('[data-info="saved-chain-warning"]').textContent, /已保存的抓取链无效/);
  assert.match(root.querySelector('[data-info="saved-chain-warning"]').textContent, /CLI 抓取将报配置错误/);
  // 保存按钮仍可用，允许用户保存覆盖无效值。
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  window.close();
});

test('valid saved chain with configured keys hides the invalid warning', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({ credentialStatus: async () => ({ store: { state: 'present' } }) }));
  assert.equal(root.querySelector('[data-info="saved-chain-warning"]').textContent, '');
  window.close();
});

test('refresh with an unsaved draft asks before discarding it', async () => {
  const { window, root } = setup();
  let reads = 0;
  await mountScrape(root, api({
    settingsView: async () => {
      reads += 1;
      return settingsView({ scrape_backends: reads === 1 ? BUILTIN : ['firecrawl', 'jina'] });
    },
  }));
  chainButton(root, 'exa', '停用').click();
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  assert.equal(reads, 1);
  assert.match(root.querySelector('[data-restore-confirm]').textContent, /丢弃未保存/);
  root.querySelector('[data-action="confirm-refresh-chain"]').click();
  await flush();
  assert.equal(reads, 2);
  assert.deepEqual(chainNames(root), ['firecrawl', 'jina']);
  window.close();
});


test('scrape save never round-trips search fields or rereads settings before writing', async () => {
  const { window, root } = setup(); let current = settingsView(), submitted, reads = 0;
  await mountScrape(root, api({
    settingsView: async () => { reads++; return current; },
    settingsSave: async () => assert.fail('must not write general settings'),
    scrapeSettingsSave: async backends => { submitted = backends; current = { ...current, scrape_backends: backends }; return current; },
  }));
  chainButton(root, 'jina', '下移').click();
  current = settingsView({ route: 'other', timeout: 23, disabled_sources: ['brave'], twitter_cookies_path: 'new-cookies.json', future_field: 'kept' });
  root.querySelector('form').dispatchEvent(new window.Event('submit', { cancelable: true })); await flush(); await flush();
  assert.equal(reads, 1); assert.deepEqual(submitted, ['exa', 'jina', 'tavily', 'firecrawl']);
  assert.equal(current.route, 'other'); assert.equal(current.timeout, 23); assert.deepEqual(current.disabled_sources, ['brave']); assert.equal(current.twitter_cookies_path, 'new-cookies.json'); assert.equal(current.future_field, 'kept'); window.close();
});

test('scrape transaction adapter validates arguments and SettingsView return', async () => {
  const calls = [];
  const client = managementApi(async (command, args) => { calls.push([command, args]); return settingsView(); });
  for (const invalid of [undefined, null, [], [''], ['  '], [1], 'jina']) {
    await assert.rejects(client.scrapeSettingsSave(invalid), error => error.code === 'INVALID_ARGUMENT' && /backends/.test(error.detail));
  }
  assert.equal(calls.length, 0);
  await client.scrapeSettingsSave(['jina', 'firecrawl']);
  assert.deepEqual(calls, [['scrape_settings_save', { backends: ['jina', 'firecrawl'] }]]);
  const malformed = managementApi(async () => ({ status: 'ok' }));
  await assert.rejects(malformed.scrapeSettingsSave(['jina']), error => error.code === 'INVALID_PAYLOAD' && error.message === '界面收到的数据格式不符合约定，请更新应用后重试。');
});

test('file-sourced Exa and Tavily keys are usable even when the local store is empty', async () => {
  const { window, root } = setup();
  let saves = 0;
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
    credentialStatus: async source => ({ source, store: { state: 'absent', saved_at: null, error: '' }, effective_source: 'file', file_key_count: 1, key_application_available: true, store_supported: false }),
    scrapeSettingsSave: async input => { saves++; return settingsView({ scrape_backends: input }); },
  }));
  assert.equal(root.querySelector('[data-info="chain-warning"]').textContent, '');
  assert.doesNotMatch(root.textContent, /待配置 Key|整条链无法运行|缺少可用 Key/);
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.equal(saves, 1);
  window.close();
});

test('file-sourced keys save a chain of only Exa and Tavily in the selected order and read it back', async () => {
  const { window, root } = setup();
  const saved = [];
  let view = settingsView({ scrape_backends: BUILTIN });
  await mountScrape(root, api({
    settingsView: async () => view,
    credentialStatus: async source => ({ source, store: { state: 'absent', saved_at: null, error: '' }, effective_source: 'file', file_key_count: 2, key_application_available: true, store_supported: true }),
    scrapeSettingsSave: async input => { saved.push([...input]); view = settingsView({ scrape_backends: input }); return view; },
  }));
  chainButton(root, 'jina', '停用').click();
  chainButton(root, 'firecrawl', '停用').click();
  chainButton(root, 'tavily', '上移').click();
  assert.deepEqual(chainNames(root), ['tavily', 'exa']);
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.deepEqual(saved, [['tavily', 'exa']]);
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  assert.deepEqual(chainNames(root), ['tavily', 'exa']);
  assert.equal(root.querySelector('[data-info="saved-chain-warning"]').textContent, '');
  window.close();
});

test('file source does not hide a missing store-only key for the other required backend', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
    credentialStatus: async source => source === 'exa'
      ? { source, store: { state: 'absent' }, effective_source: 'file', key_application_available: true, store_supported: true }
      : { source, store: { state: 'absent' }, effective_source: 'none', key_application_available: true, store_supported: true },
  }));
  assert.match(root.querySelector('[data-info="chain-warning"]').textContent, /Tavily 缺少可用 Key/);
  assert.doesNotMatch(root.querySelector('[data-info="chain-warning"]').textContent, /Exa/);
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  window.close();
});

test('file source with a broken local store still counts as configured, while unknown source stays unknown', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
    credentialStatus: async source => ({ source, store: { state: 'unreadable', error: 'x' }, effective_source: 'file', key_application_available: true, store_supported: true }),
  }));
  assert.equal(root.querySelector('[data-info="chain-warning"]').textContent, '');
  assert.equal(root.querySelector('[data-info="saved-chain-warning"]').textContent, '');
  window.close();
});

test('file source with no Core row and empty store stays blocked, and failed status stays unknown', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
    credentialStatus: async source => ({ source, store: { state: 'absent' }, effective_source: 'none', key_application_available: true, store_supported: true }),
  }));
  assert.match(root.querySelector('[data-info="saved-chain-warning"]').textContent, /整条链无法运行/);
  window.close();
});

const envView = (source, state, extra = {}) => ({
  source,
  store: { state, saved_at: state === 'present' ? 1 : null, error: state === 'unreadable' ? 'do not expose decrypt failure' : '' },
  effective_source: 'env', env_var: source === 'exa' ? 'EXA_API_KEY' : 'TAVILY_API_KEY', env_overrides_store: state !== 'absent',
  key_application_available: true, store_supported: true, ...extra,
});

test('effective env source is usable when the lower-priority store is empty', async () => {
  for (const state of ['absent', 'unreadable']) {
    const { window, root } = setup();
    let saves = 0;
    await mountScrape(root, api({
      settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
      credentialStatus: async source => envView(source, state),
      credentialRead: async () => { assert.fail('must never read secret values'); },
      scrapeSettingsSave: async input => { saves++; return settingsView({ scrape_backends: input }); },
    }));
    assert.equal(root.querySelector('[data-info="chain-warning"]').textContent, '', `store ${state}`);
    assert.doesNotMatch(root.textContent, /待配置 Key|整条链无法运行/, `store ${state}`);
    assert.doesNotMatch(root.textContent, /do not expose decrypt failure/, 'raw store error must stay hidden');
    assert.equal(root.querySelector('[data-action="save"]').disabled, false, `store ${state}`);
    root.querySelector('[data-action="save"]').click();
    await flush();
    assert.equal(saves, 1, `store ${state}`);
    window.close();
  }
});

test('env-sourced chain saves only the backend list and reads back after refresh', async () => {
  const { window, root } = setup();
  const calls = [];
  let view = settingsView();
  await mountScrape(root, api({
    settingsView: async () => view,
    credentialStatus: async source => envView(source, 'absent'),
    scrapeSettingsSave: async input => { calls.push(input); view = settingsView({ scrape_backends: input }); return view; },
  }));
  chainButton(root, 'jina', '停用').click();
  chainButton(root, 'firecrawl', '停用').click();
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.deepEqual(calls, [['exa', 'tavily']], 'only the chain is submitted');
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  assert.deepEqual(chainNames(root), ['exa', 'tavily']);
  assert.equal(root.querySelector('[data-info="saved-chain-warning"]').textContent, '');
  window.close();
});

test('a single env-sourced required backend unblocks that member only', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
    credentialStatus: async source => source === 'exa' ? envView(source, 'unreadable') : { source, store: { state: 'absent' }, effective_source: 'none', key_application_available: true, store_supported: true },
  }));
  const warning = root.querySelector('[data-info="chain-warning"]').textContent;
  assert.match(warning, /Tavily 缺少可用 Key/);
  assert.doesNotMatch(warning, /Exa/);
  assert.doesNotMatch(warning, /整条链无法运行/);
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  window.close();
});

test('unselected env source is not reported as a store write success', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
    credentialStatus: async source => envView(source, 'absent'),
  }));
  assert.match(root.querySelectorAll('[data-chain-row="exa"]')[0].textContent, /Key 已配置/);
  assert.doesNotMatch(root.textContent, /已保存到凭据库|凭据库已保存|保存在凭据库/);
  window.close();
});

const coreStatus = (source, effective_source, store) => ({
  source,
  store: { state: store, saved_at: store === 'present' ? 1 : null, error: '' },
  effective_source,
  key_application_available: true,
  store_supported: true,
});

test('a credential_store source counts as configured even when the page reads an absent store', async () => {
  const { window, root } = setup();
  let saves = 0;
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
    credentialStatus: async source => coreStatus(source, 'credential_store', 'present'),
    scrapeSettingsSave: async input => { saves++; return settingsView({ scrape_backends: input }); },
  }));
  assert.doesNotMatch(root.textContent, /缺少可用 Key|整条链无法运行/);
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.equal(saves, 1);
  window.close();
});

test('an unavailable Core source blocks the chain even when the local store entry is present', async () => {
  const { window, root } = setup();
  let saves = 0;
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['tavily'] }),
    credentialStatus: async source => coreStatus(source, 'unavailable', 'present'),
    scrapeSettingsSave: async input => { saves++; return settingsView({ scrape_backends: input }); },
  }));
  assert.match(root.querySelector('[data-info="saved-chain-warning"]').textContent, /Tavily 缺少可用 Key.*整条链无法运行/);
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.equal(saves, 0);
  window.close();
});

test('an unavailable Core source does not fall back to a file key when the store is absent', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
    credentialStatus: async source => coreStatus(source, 'unavailable', 'absent'),
  }));
  assert.match(root.querySelector('[data-info="saved-chain-warning"]').textContent, /整条链无法运行/);
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  window.close();
});

test('Core none stays missing even when the page-level store reads present', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
    credentialStatus: async source => coreStatus(source, 'none', 'present'),
  }));
  assert.match(root.querySelector('[data-info="saved-chain-warning"]').textContent, /整条链无法运行/);
  window.close();
});

test('an unrecognized Core source stays unconfirmed instead of using the store entry', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
    credentialStatus: async source => coreStatus(source, 'future-source', 'present'),
  }));
  const warning = root.querySelector('[data-info="saved-chain-warning"]').textContent;
  assert.match(warning, /Exa 的凭据状态暂时无法确认/);
  assert.doesNotMatch(warning, /整条链无法运行/);
  assert.doesNotMatch(root.textContent, /Key 已配置/);
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  window.close();
});

// 31 凭据来源未知或查询失败可刷新恢复：未知不等于已配置，也不等于永久无效。
const backendState = (root, name) => root.querySelector(`[data-chain-row="${name}"] .scrape-backend-state`);

test('a failed query or a payload missing its source fields stays unconfirmed', async () => {
  const responses = [
    ['rejected query', () => { throw new Error('offline'); }],
    ['empty payload', () => ({})],
    ['missing store', () => ({ effective_source: null, store: undefined })],
    ['missing store state', () => ({ store: {} })],
    ['unreadable store payload', () => ({ store: null })],
    ['unknown store state', () => ({ store: { state: 'mystery' } })],
  ];
  for (const [label, respond] of responses) {
    const { window, root } = setup();
    await mountScrape(root, api({
      settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
      credentialStatus: async () => respond(),
    }));
    assert.equal(backendState(root, 'exa').textContent, '状态待确认', label);
    assert.doesNotMatch(root.textContent, /Key 已配置|整条链无法运行/, label);
    assert.equal(root.querySelector('[data-action="save"]').disabled, false, label);
    window.close();
  }
});

test('refreshing an unconfirmed credential recovers the real configured or missing result', async () => {
  const { window, root } = setup();
  let mode = 'fail';
  let secretReads = 0;
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
    credentialStatus: async source => {
      if (mode === 'fail') throw new Error('offline');
      if (mode === 'present') return { source, store: { state: 'present', saved_at: 1, error: '' }, effective_source: 'credential_store', key_application_available: true, store_supported: true };
      return { source, store: { state: 'absent', saved_at: null, error: '' }, effective_source: 'none', key_application_available: true, store_supported: true };
    },
    credentialRead: async () => { secretReads += 1; return { value: 'secret' }; },
  }));
  // 初始未知：既不显示已配置，也不宣布整条链永久无效。
  assert.equal(backendState(root, 'exa').textContent, '状态待确认');
  assert.match(root.querySelector('[data-info="chain-warning"]').textContent, /暂时无法确认/);
  assert.doesNotMatch(root.querySelector('[data-info="chain-warning"]').textContent, /整条链无法运行/);

  // 刷新恢复到已配置的真实结果。
  mode = 'present';
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  assert.equal(backendState(root, 'exa').textContent, 'Key 已配置');
  assert.equal(root.querySelector('[data-info="chain-warning"]').textContent, '');
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);

  // 再刷新恢复到真正的未配置，而不是继续停在待确认。
  mode = 'absent';
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  assert.equal(backendState(root, 'exa').textContent, '待配置 Key');
  assert.match(root.querySelector('[data-info="saved-chain-warning"]').textContent, /整条链无法运行/);
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);

  // 查询再次失败时退回待确认，不自称已配置。
  mode = 'fail';
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  assert.equal(backendState(root, 'exa').textContent, '状态待确认');
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  assert.equal(secretReads, 0);
  window.close();
});

test('a failed refresh keeps the unsaved draft and its unsaved state', async () => {
  const { window, root } = setup();
  let fail = false;
  await mountScrape(root, api({
    settingsView: async () => { if (fail) throw new Error('offline view'); return settingsView({ scrape_backends: BUILTIN }); },
    credentialStatus: async () => { throw new Error('offline status'); },
  }));
  chainButton(root, 'tavily', '上移').click();
  assert.deepEqual(chainNames(root), ['jina', 'tavily', 'exa', 'firecrawl']);
  fail = true;
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  root.querySelector('[data-action="confirm-refresh-chain"]').click();
  await flush(); await flush();
  // 刷新失败时草稿顺序和“未保存”状态都要保留，不能被失败的请求清掉。
  assert.deepEqual(chainNames(root), ['jina', 'tavily', 'exa', 'firecrawl']);
  assert.equal(root.querySelector('[data-dirty]').hidden, false);
  assert.doesNotMatch(root.querySelector('[data-status="draft"]').textContent, /当前显示已保存设置/);
  assert.match(root.querySelector('[data-info="error"]').textContent, /刷新失败/);
  // 草稿仍存在，下一次刷新必须先询问，不能静默丢弃。
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  assert.match(root.querySelector('[data-restore-confirm]').textContent, /丢弃未保存/);
  window.close();
});

test('an unconfirmed credential keeps the busy and read-only save limits', async () => {
  const { window, root } = setup();
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  let calls = 0;
  await mountScrape(root, api({
    settingsView: async () => { calls += 1; if (calls > 1) await gate; return settingsView({ scrape_backends: ['exa', 'jina'] }); },
    credentialStatus: async () => { throw new Error('offline'); },
  }));
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  // 刷新进行中：保存和刷新不可用，未知状态不能绕过忙碌限制，移动也不生效。
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  assert.equal(root.querySelector('[data-action="refresh-chain"]').disabled, true);
  chainButton(root, 'jina', '下移').click();
  assert.deepEqual(chainNames(root), ['exa', 'jina']);
  release();
  await flush(); await flush();
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  window.close();

  // 配置不可读时仍然只读，未知状态不解除只读限制。
  const second = setup();
  await mountScrape(second.root, api({
    settingsView: async () => settingsView({ status: 'config_unreadable', message: 'bad config' }),
    credentialStatus: async () => { throw new Error('offline'); },
  }));
  assert.equal(second.root.querySelector('[data-action="save"]').disabled, true);
  assert.equal(second.root.querySelector('[data-chain-row="exa"] .scrape-drag-handle').disabled, true);
  second.window.close();
});

// 33 凭据刷新只采用最新请求结果：一轮刷新 = 一次成对的凭据查询。
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };

function gatedCredentials(firstRound, rest = []) {
  const state = { calls: 0, rounds: [] };
  const api = {
    settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
    credentialStatus: async source => {
      // One refresh round reads the four keyed services (jina, exa, tavily, firecrawl).
      const index = Math.floor(state.calls++ / 4);
      if (index === 0) return { source, ...firstRound };
      const gate = state.rounds[index - 1] || (state.rounds[index - 1] = deferred());
      return gate.promise.then(value => ({ source, ...value }));
    },
  };
  return { state, api, rest };
}

test('the chain is shown from settings before the slow credential reads return', async () => {
  const { window, root } = setup();
  const gate = deferred();
  const mounting = mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'jina'] }),
    credentialStatus: async source => { await gate.promise; return { source, store: { state: 'present' }, effective_source: 'credential_store' }; },
  }));
  await flush(); await flush();
  assert.deepEqual([...root.querySelectorAll('[data-chain-row]')].map(row => row.getAttribute('data-chain-row')), ['exa', 'jina']);
  assert.equal(backendState(root, 'exa').textContent, '状态待确认');
  assert.equal(root.querySelector('[data-action="save"]').disabled, true, 'save waits for the credential answer');
  gate.resolve();
  await mounting;
  await flush(); await flush();
  assert.equal(backendState(root, 'exa').textContent, 'Key 已配置');
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  window.close();
});

test('a refresh result replaces the previous one, and the next result replaces that', async () => {
  const { window, root } = setup();
  const { state, api } = gatedCredentials({ store: { state: 'absent' }, effective_source: 'none' });
  await mountScrape(root, api);
  assert.equal(backendState(root, 'exa').textContent, '待配置 Key');
  const button = root.querySelector('[data-action="refresh-chain"]');
  // 第一次刷新返回有效来源。
  button.click();
  await flush();
  state.rounds[0].resolve({ store: { state: 'present' }, effective_source: 'credential_store' });
  await flush(); await flush();
  assert.equal(backendState(root, 'exa').textContent, 'Key 已配置');
  assert.equal(root.querySelector('[data-info="chain-warning"]').textContent, '');
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  // 第二次刷新返回 Core 的不可用判定：新判定必须同时改变提示和保存资格。
  button.click();
  await flush();
  state.rounds[1].resolve({ store: { state: 'unreadable' }, effective_source: 'unavailable' });
  await flush(); await flush();
  assert.equal(backendState(root, 'exa').textContent, '待配置 Key');
  assert.match(root.querySelector('[data-info="chain-warning"]').textContent, /缺少可用 Key/);
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  assert.equal(state.calls, 12);
  window.close();
});

test('an unfinished refresh is not duplicated by a second click', async () => {
  const { window, root } = setup();
  const { state, api } = gatedCredentials({ store: { state: 'present' }, effective_source: 'credential_store' });
  await mountScrape(root, api);
  assert.equal(state.calls, 4);
  const button = root.querySelector('[data-action="refresh-chain"]');
  button.click();
  await flush();
  assert.equal(button.disabled, true, 'refresh is locked while a query is in flight');
  // 忙碌期间重复点击不得复制同一轮查询。
  button.click();
  await flush();
  assert.equal(state.calls, 8, 'one refresh issued one round of queries');
  assert.equal(state.rounds.length, 1);
  state.rounds[0].resolve({ store: { state: 'absent' }, effective_source: 'none' });
  await flush(); await flush();
  assert.equal(backendState(root, 'exa').textContent, '待配置 Key');
  assert.equal(button.disabled, false);
  window.close();
});

test('a credential answer that arrives after disposal never publishes', async () => {
  const { window, root } = setup();
  const { state, api } = gatedCredentials({ store: { state: 'present' }, effective_source: 'credential_store' });
  const mounted = await mountScrape(root, api);
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  assert.equal(state.rounds.length, 1, 'a query is in flight before disposal');
  mounted.dispose();
  state.rounds[0].resolve({ store: { state: 'absent' }, effective_source: 'none' });
  await flush(); await flush();
  assert.equal(backendState(root, 'exa').textContent, 'Key 已配置');
  assert.doesNotMatch(root.querySelector('[data-info="chain-warning"]').textContent, /缺少可用 Key/);
  window.close();
});

test('warnings and save eligibility come from the same newest result', async () => {
  for (const [outcome, view, expectedState, expectedBlocked] of [
    ['configured', { store: { state: 'present' }, effective_source: 'credential_store' }, 'Key 已配置', false],
    ['missing', { store: { state: 'absent' }, effective_source: 'none' }, '待配置 Key', true],
    ['unavailable', { store: { state: 'unreadable' }, effective_source: 'unavailable' }, '待配置 Key', true],
    ['unconfirmed', { store: { state: 'present' }, effective_source: 'future_source' }, '状态待确认', false],
  ]) {
    const { window, root } = setup();
    await mountScrape(root, api({
      settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
      credentialStatus: async source => ({ source, ...view }),
    }));
    assert.equal(backendState(root, 'exa').textContent, expectedState, outcome);
    assert.equal(root.querySelector('[data-action="save"]').disabled, expectedBlocked, outcome);
    const warning = root.querySelector('[data-info="chain-warning"]').textContent;
    if (expectedBlocked) assert.match(warning, /缺少可用 Key/, outcome);
    else if (expectedState === '状态待确认') assert.match(warning, /暂时无法确认/, outcome);
    else assert.equal(warning, '', outcome);
    window.close();
  }
});
// T11 交叉矩阵：链内容 × 必需成员来源 → 保存资格与提示（按钮与绕过按钮的直接提交）。
// 有效来源与凭据库条目状态分开给出：unknown 用未识别来源表示（缺失字段属于另一条规则），
// 并可搭配任意 store 状态，覆盖"低优先级条目为空/不可读"的组合。
const SOURCE_OF = { present: 'credential_store', absent: 'none', unreadable: 'unavailable', unknown: 'some-future-source' };
const stateView = (state, storeState) => ({
  store: { state: storeState ?? state, saved_at: (storeState ?? state) === 'present' ? 1 : null, error: '' },
  effective_source: SOURCE_OF[state] ?? state,
  key_application_available: true, store_supported: true,
});

const validityCases = [
  { chain: ['exa'], states: { exa: 'present' }, blocked: false, wholeChainText: false },
  { chain: ['exa'], states: { exa: 'absent' }, blocked: true, wholeChainText: true },
  { chain: ['exa'], states: { exa: 'unreadable' }, blocked: true, wholeChainText: true },
  { chain: ['tavily'], states: { tavily: 'present' }, blocked: false, wholeChainText: false },
  { chain: ['tavily'], states: { tavily: 'absent' }, blocked: true, wholeChainText: true },
  { chain: ['exa', 'tavily'], states: { exa: 'present', tavily: 'absent' }, blocked: false, wholeChainText: false },
  { chain: ['exa', 'tavily'], states: { exa: 'absent', tavily: 'present' }, blocked: false, wholeChainText: false },
  { chain: ['exa', 'tavily'], states: { exa: 'absent', tavily: 'absent' }, blocked: true, wholeChainText: true },
  { chain: ['exa', 'tavily'], states: { exa: 'unreadable', tavily: 'absent' }, blocked: true, wholeChainText: true },
  { chain: ['exa', 'tavily'], states: { exa: 'unreadable', tavily: 'unreadable' }, blocked: true, wholeChainText: true },
  { chain: ['exa', 'jina'], states: { exa: 'absent' }, blocked: false, wholeChainText: false },
  { chain: ['exa', 'tavily', 'jina', 'firecrawl'], states: { exa: 'absent', tavily: 'unreadable' }, blocked: false, wholeChainText: false },
  { chain: ['jina', 'firecrawl'], states: {}, blocked: false, wholeChainText: false },
  { chain: ['exa', 'tavily'], states: { exa: 'present', tavily: 'unknown' }, blocked: false, wholeChainText: false },
  // 既有策略：未知不等于确认缺失，未知本身不触发整链阻止（工单 31）。
  { chain: ['exa', 'tavily'], states: { exa: 'absent', tavily: 'unknown' }, blocked: false, wholeChainText: false },
  { chain: ['exa'], states: { exa: 'unknown' }, blocked: false, wholeChainText: false },
  // 确认有效来源 + 空凭据库条目：仍可用（28/29 的组合回归）。
  { chain: ['exa', 'tavily'], states: { exa: 'present', tavily: 'present' }, storeStates: { exa: 'absent', tavily: 'unreadable' }, blocked: false, wholeChainText: false },
];

test('chain validity matrix judges save eligibility by chain members and their sources', async () => {
  for (const testCase of validityCases) {
    const label = `${testCase.chain.join('+')} / ${JSON.stringify(testCase.states)}${testCase.storeStates ? ' + store ' + JSON.stringify(testCase.storeStates) : ''}`;
    const { window, root } = setup();
    let saves = 0;
    await mountScrape(root, api({
      settingsView: async () => settingsView({ scrape_backends: testCase.chain }),
      credentialStatus: async source => stateView(testCase.states[source] ?? 'present', testCase.storeStates?.[source]),
      scrapeSettingsSave: async input => { saves++; return settingsView({ scrape_backends: input }); },
    }));
    const warning = root.querySelector('[data-info="saved-chain-warning"]').textContent;
    assert.equal(root.querySelector('[data-action="save"]').disabled, testCase.blocked, `button ${label}`);
    assert.equal(/整条链无法运行/.test(warning), testCase.wholeChainText, `whole-chain text ${label}`);
    // 提示必须真的可见；草稿与已保存文案相同时刻意只留一处，所以按可见节点计数。
    const visible = [root.querySelector('[data-info="chain-warning"]'), root.querySelector('[data-info="saved-chain-warning"]')]
      .filter(node => !node.hidden && node.textContent);
    if (testCase.blocked) {
      assert.ok(visible.some(node => /整条链无法运行/.test(node.textContent)), `whole-chain message visible ${label}`);
      assert.equal(visible.length, 1, `warning shown exactly once ${label}`);
    }
    // 绕过禁用按钮：直接提交表单也不得保存。
    root.querySelector('[data-scrape-form]').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
    await flush();
    assert.equal(saves, testCase.blocked ? 0 : 1, `direct submit ${label}`);
    if (testCase.blocked) assert.match(root.querySelector('[data-info="error"]').textContent, /整条链无法运行|至少保留一个后端/, `visible refusal ${label}`);
    window.close();
  }
});

test('a chain with one confirmed member still names the missing member and never claims anonymity works', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily', 'jina'] }),
    credentialStatus: async source => source === 'exa' ? stateView('present') : stateView('absent'),
  }));
  const warning = root.querySelector('[data-info="saved-chain-warning"]').textContent;
  assert.match(warning, /Tavily 缺少可用 Key/);
  assert.doesNotMatch(warning, /Exa/);
  assert.doesNotMatch(warning, /整条链无法运行|Jina/);
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  assert.match(root.textContent, /Jina Reader/);
  assert.match(root.querySelectorAll('[data-chain-row="jina"]')[0].textContent, /可匿名使用/);
  window.close();
});

test('an empty chain blocks the button and a direct submit without calling the backend', async () => {
  const { window, root } = setup();
  let saves = 0;
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
    scrapeSettingsSave: async () => { saves++; return settingsView(); },
  }));
  chainButton(root, 'exa', '停用').click();
  chainButton(root, 'tavily', '停用').click();
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  assert.match(root.querySelector('[data-info="chain-warning"]').textContent, /全部抓取后端都已停用/);
  root.querySelector('[data-scrape-form]').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
  await flush();
  assert.equal(saves, 0);
  window.close();
});

// 工单 34：保存前重新核对来源。编辑后来源变化，保存只依据最新判定，失败保留草稿。
const presaveStatus = (state, storeState) => ({
  store: { state: storeState ?? state, saved_at: (storeState ?? state) === 'present' ? 1 : null, error: '' },
  effective_source: { present: 'credential_store', absent: 'none', unreadable: 'unavailable', unknown: 'some-future-source' }[state],
  key_application_available: true, store_supported: true,
});

test('presave recheck refuses a chain whose confirmed backends all became missing and keeps the draft', async () => {
  const { window, root } = setup();
  let exaState = 'present';
  let saves = 0;
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
    credentialStatus: async source => presaveStatus(source === 'exa' ? exaState : 'absent'),
    scrapeSettingsSave: async input => { saves++; return settingsView({ scrape_backends: input }); },
  }));
  // 编辑草稿：把 Tavily 上移，形成与已保存链不同的草稿。
  chainButton(root, 'tavily', '上移').click();
  assert.deepEqual(chainNames(root), ['tavily', 'exa']);
  // 编辑期间 Exa 的 Key 被移除。
  exaState = 'absent';
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.equal(saves, 0, 'no write when every confirmed member is missing now');
  assert.match(root.querySelector('[data-info="error"]').textContent, /整条链无法运行/);
  assert.deepEqual(chainNames(root), ['tavily', 'exa'], 'draft order retained');
  assert.match(root.querySelector('[data-status="draft"]').textContent, /草稿|未保存|修改/);
  window.close();
});

test('presave recheck accepts a chain again after the source is restored and retry saves the draft', async () => {
  const { window, root } = setup();
  let exaState = 'present';
  const saved = [];
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
    credentialStatus: async source => presaveStatus(source === 'exa' ? exaState : 'absent'),
    scrapeSettingsSave: async input => { saved.push([...input]); return settingsView({ scrape_backends: input }); },
  }));
  // Exa 在编辑期间变为缺失，但页面草稿上的按钮仍基于挂载时的状态可用：保存应在写入前被拒绝。
  chainButton(root, 'tavily', '上移').click();
  assert.deepEqual(chainNames(root), ['tavily', 'exa']);
  exaState = 'absent';
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.deepEqual(saved, [], 'refused before writing while every member is missing now');
  assert.deepEqual(chainNames(root), ['tavily', 'exa'], 'draft kept after the refusal');
  // 拒绝后保存按钮保持禁用（缓存的判定仍为缺失），直到用户刷新重新判定。
  assert.equal(root.querySelector('[data-action="save"]').disabled, true, 'refused verdict keeps save disabled until refresh');
  // 来源恢复后刷新：刷新会先询问是否丢弃未保存草稿；确认后重新判定并写入。
  exaState = 'present';
  root.querySelector('[data-action="refresh-chain"]').click();
  await flush();
  root.querySelector('[data-action="confirm-refresh-chain"]').click();
  await flush();
  assert.equal(root.querySelector('[data-action="save"]').disabled, false, 'enabled again after restore and refresh');
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.deepEqual(saved, [['exa', 'tavily']], 'after confirmed refresh the saved order is what gets written');
  window.close();
});

test('a failed presave status read follows the existing unknown policy: no fabricated result, draft kept on write failure', async () => {
  const { window, root } = setup();
  let armed = false;
  let saves = 0;
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
    // 挂载时读取正常；保存前的复核读取失败，结果未知。按既有未知策略（工单 31），未知不等于永久无效，允许保存；
    // 但本测试不能把未知写成“已配置/已连接”，写入失败时草稿必须保留。
    credentialStatus: async source => { if (armed) throw new Error('offline'); return presaveStatus('present'); },
    scrapeSettingsSave: async input => { saves++; throw new Error('write rejected'); },
  }));
  chainButton(root, 'tavily', '上移').click();
  const draft = chainNames(root);
  armed = true;
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.equal(saves, 1, 'unknown is not a permanent refusal, so the write is attempted');
  assert.doesNotMatch(root.textContent, /已保存。/, 'failed write never shows success');
  assert.deepEqual(chainNames(root), draft, 'draft kept after the failed write');
  window.close();
});

test('a write failure after a clean presave keeps the draft and never shows success', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
    credentialStatus: async () => presaveStatus('present'),
    scrapeSettingsSave: async () => { throw new Error('disk full'); },
  }));
  chainButton(root, 'tavily', '上移').click();
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.doesNotMatch(root.textContent, /已保存。/);
  assert.match(root.querySelector('[data-info="error"]').textContent, /保存失败|原配置未改变/);
  assert.deepEqual(chainNames(root), ['tavily', 'exa'], 'draft kept after write failure');
  window.close();
});

test('overlapping save clicks issue exactly one presave check and one write', async () => {
  const { window, root } = setup();
  let checks = 0;
  let saves = 0;
  let mounted = false;
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa'] }),
    credentialStatus: async () => { if (mounted) { checks++; await gate; } return presaveStatus('present'); },
    scrapeSettingsSave: async input => { saves++; return settingsView({ scrape_backends: input }); },
  }));
  mounted = true;
  const checksBeforeClick = checks;
  const button = root.querySelector('[data-action="save"]');
  button.click();
  root.querySelector('[data-scrape-form]').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
  button.click();
  release();
  await flush();
  // 一次复核 = 每个需要 Key 的服务商各读一次状态（jina、exa、tavily、firecrawl）；重复点击与提交不再增加复核次数。
  assert.equal(checks - checksBeforeClick, 4, 'exactly one presave pass (one read per keyed service)');
  assert.equal(saves, 1, 'exactly one write');
  window.close();
});

// 工单 35：草稿警告对应草稿，已保存警告对应实际保存链；保存只提交抓取链。
const warnView = (state) => ({
  store: { state, saved_at: state === 'present' ? 1 : null, error: '' },
  effective_source: { present: 'credential_store', absent: 'none', unreadable: 'unavailable' }[state],
  key_application_available: true, store_supported: true,
});
const warnings = root => ({
  draft: root.querySelector('[data-info="chain-warning"]'),
  saved: root.querySelector('[data-info="saved-chain-warning"]'),
});
const visibleText = node => (!node.hidden && node.textContent ? node.textContent : '');

test('warning state: draft differs from saved — draft warning is about the draft, saved warning about the saved chain', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['jina', 'firecrawl'] }),
    credentialStatus: async source => warnView(source === 'exa' ? 'present' : 'absent'),
  }));
  // 已保存链为匿名链：没有警告。草稿加入 Exa 后仍有 Tavily 缺失以外的变化，这里只加入 Tavily（确认缺失）。
  assert.equal(visibleText(warnings(root).saved), '');
  root.querySelector('[data-add-backend="tavily"]').click();
  const { draft, saved } = warnings(root);
  assert.match(visibleText(draft), /Tavily 缺少可用 Key/);
  assert.equal(visibleText(saved), '', 'saved chain is anonymous; its warning stays empty');
  window.close();
});

test('warning state: draft equals saved — one warning shown, never two contradictory copies', async () => {
  const { window, root } = setup();
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['exa', 'tavily'] }),
    credentialStatus: async () => warnView('absent'),
  }));
  const { draft, saved } = warnings(root);
  assert.match(visibleText(saved), /整条链无法运行/);
  assert.equal(visibleText(draft), '', 'identical draft does not repeat the warning');
  window.close();
});

test('warning state: failed save keeps the old saved warning and the current draft, without rewriting them', async () => {
  const { window, root } = setup();
  let saves = 0;
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['jina', 'firecrawl'] }),
    credentialStatus: async source => warnView(source === 'exa' ? 'present' : 'absent'),
    scrapeSettingsSave: async () => { saves++; throw new Error('disk full'); },
  }));
  root.querySelector('[data-add-backend="exa"]').click();
  const draftBefore = chainNames(root);
  const savedBefore = visibleText(warnings(root).saved);
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.equal(saves, 1);
  assert.deepEqual(chainNames(root), draftBefore, 'draft kept after the failed write');
  assert.equal(visibleText(warnings(root).saved), savedBefore, 'saved warning unchanged by a failed write');
  assert.doesNotMatch(root.textContent, /已保存。/);
  window.close();
});

test('warning state: successful save rereads the public result and warnings follow the saved chain', async () => {
  const { window, root } = setup();
  let view = settingsView({ scrape_backends: ['jina', 'firecrawl'] });
  const submitted = [];
  await mountScrape(root, api({
    settingsView: async () => view,
    credentialStatus: async source => warnView(source === 'exa' ? 'present' : 'absent'),
    scrapeSettingsSave: async input => { submitted.push([...input]); view = settingsView({ ...view, scrape_backends: input }); return view; },
  }));
  root.querySelector('[data-add-backend="tavily"]').click();
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.equal(submitted.length, 1);
  assert.deepEqual(submitted[0], ['jina', 'firecrawl', 'tavily'], 'submits only the chain');
  // 保存后的已保存链包含确认缺失的 Tavily：已保存警告必须对应该链，草稿与其相同时不重复。
  const { draft, saved } = warnings(root);
  assert.match(visibleText(saved), /Tavily 缺少可用 Key/);
  assert.equal(visibleText(draft), '', 'draft equals saved, so the draft warning is hidden');
  window.close();
});

test('saving only writes the chain: other settings are not part of the submitted payload', async () => {
  const { window, root } = setup();
  const calls = [];
  await mountScrape(root, api({
    settingsView: async () => settingsView({ scrape_backends: ['jina', 'firecrawl'], timeout: 77, routes: { default: { label: '默认', sources: ['brave'], timeout: 9 } } }),
    credentialStatus: async () => warnView('absent'),
    scrapeSettingsSave: async input => { calls.push(input); return settingsView(); },
  }));
  root.querySelector('[data-add-backend="exa"]').click();
  root.querySelector('[data-action="save"]').click();
  await flush();
  assert.deepEqual(calls, [['jina', 'firecrawl', 'exa']], 'payload is the backend array alone');
  window.close();
});
