import test from 'node:test';
import assert from 'node:assert/strict';
import { Window } from 'happy-dom';
import { mountSettings, SETTINGS_SOURCES } from '../ui/settings.js';

const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const BUILTINS = {
  default: { label: '默认（网页综合）', description: '默认使用；普通网页综合搜索。', sources: ['brave', 'parallel', 'tavily', 'exa', 'serpapi', 'firecrawl', 'baidu'], timeout: null },
  fast: { label: '快速', description: '需要快速出结果时使用；源较少、延迟较低。', sources: ['baidu', 'tavily', 'firecrawl', 'exa'], timeout: null },
  all: { label: '全部', description: '需要尽可能全面召回时使用；查询全部源，耗时最长。', sources: ['brave', 'parallel', 'tavily', 'exa', 'serpapi', 'baidu', 'firecrawl', 'twitter', 'stackoverflow', 'github_repos', 'hackernews', 'sov2ex'], timeout: null },
  social: { label: '社交（Twitter）', description: '查 Twitter / X 上的讨论和反馈时使用。', sources: ['twitter'], timeout: null },
  dev: { label: '开发者（Stack Overflow / GitHub / Hacker News）', description: '搜索开发项目、代码、技术问答和开发者讨论时使用（GitHub / Stack Overflow / Hacker News）。', sources: ['stackoverflow', 'github_repos', 'hackernews'], timeout: null },
};
const clone = value => JSON.parse(JSON.stringify(value));
const coded = (code, message = '') => JSON.stringify({ code, message });

let current = null;
function setup() {
  const window = new Window();
  const root = window.document.createElement('main');
  window.document.body.append(root);
  current = window;
  return { window, root };
}
test.afterEach(() => { try { current?.close(); } catch { /* already closed */ } current = null; });

const RANKING_DEFAULTS = { mode: 'rrf', base_url: '', model: '', candidate_limit: 50, batch_size: 20, rerank_timeout: 10, model_weight: 0.5 };
const KEY_NONE = { source: 'none', keys_file: '/home/u/.search-keys.json', env_var: 'SYSTEMONE_API_KEY' };
const RANKING_BOUNDS_FIELDS = {
  ranking_candidate_limit_min: 10,
  ranking_candidate_limit_max: 200,
  ranking_batch_size_min: 1,
  ranking_batch_size_max: 50,
  ranking_rerank_timeout_min: 1,
  ranking_rerank_timeout_max: 60,
};

function view(overrides = {}) {
  const routes = clone(overrides.routes || BUILTINS);
  const route = overrides.route || 'default';
  const timeout = overrides.timeout ?? 60;
  const selected = routes[route];
  const disabled = overrides.disabled_sources || [];
  return {
    config_path: 'C:/Users/test/.multi-search/config.sqlite',
    path_source: 'user',
    file_present: true,
    read_source: 'sqlite',
    route,
    timeout,
    timeout_configured: true,
    timeout_min: 1,
    timeout_max: 90,
    timeout_out_of_range: false,
    unknown_disabled_sources: [],
    effective_timeout: selected?.timeout ?? timeout,
    effective_timeouts: Object.fromEntries(Object.entries(routes).map(([id, item]) => [id, item.timeout ?? timeout])),
    routes,
    builtin_routes: clone(BUILTINS),
    disabled_sources: disabled,
    twitter_cookies_path: null,
    active_sources: selected?.sources.filter(source => !disabled.includes(source)) || [],
    ranking: clone(RANKING_DEFAULTS),
    ranking_invalid: false,
    ...RANKING_BOUNDS_FIELDS,
    rerank_key: clone(KEY_NONE),
    debug_log: false,
    scrape_backend_timeout: 10,
    scrape_backend_timeout_invalid: false,
    scrape_backend_timeout_min: 1,
    scrape_backend_timeout_max: 60,
    max_results_per_site: 3, max_results_per_site_invalid: false, max_results_per_site_min: 1, max_results_per_site_max: 15,
    status: 'ok',
    message: '',
    ...overrides,
  };
}

function savedView(input, overrides = {}) {
  const patch = Object.fromEntries(Object.entries(input).filter(([, value]) => value != null));
  return view({ ...patch, ...overrides });
}

const row = (root, id) => [...root.querySelectorAll('[data-route-row]')].find(node => node.getAttribute('data-route-row') === id);
const rowButton = (root, id, label) => [...row(root, id).querySelectorAll('button')].find(button => button.textContent === label);

async function openNew(root) {
  root.querySelector('[data-action="new-route"]').click();
  await flush();
  return root.querySelector('.route-editor');
}

function chooseSource(editor, source, checked = true) {
  const box = [...editor.querySelectorAll('[data-route-source]')].find(input => input.value === source);
  box.checked = checked;
  return box;
}

test('the CLI source list uses canonical underscore names', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view() }));
  const names = SETTINGS_SOURCES.map(source => source.source);
  assert.equal(names.length, 14);
  assert.ok(names.every(name => !name.includes('-')));
  assert.ok(names.includes('github_repos'));
  assert.ok(names.includes('github_code'));
  assert.equal(root.querySelectorAll('[data-route-row]').length, 5);
  window.close();
});

test('saving submits changed defaults only, not the route map or disabled list', async () => {
  const { window, root } = setup();
  let sent = null;
  await mountSettings(root, ({
    settingsView: async () => view({ disabled_sources: ['exa'] }),
    settingsSave: async input => { sent = input; return savedView(input); },
  }));
  root.querySelector('[data-field="route"]').value = 'fast';
  root.querySelector('[data-field="route"]').dispatchEvent(new window.Event('change'));
  root.querySelector('[data-field="timeout"]').value = '30';
  root.querySelector('[data-field="timeout"]').dispatchEvent(new window.Event('input'));
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent.route, 'fast');
  assert.equal(sent.timeout, 30);
  assert.equal(sent.disabled_sources, null);
  assert.equal(sent.routes, null);
  assert.equal(sent.twitter_cookies_path, null);
  assert.equal(root.querySelector('[data-status="save"]').textContent, '已保存。');
  window.close();
});

test('normal search-settings save leaves the custom scrape chain untouched', async () => {
  const { window, root } = setup();
  let sent = null;
  await mountSettings(root, ({
    settingsView: async () => view({ scrape_backends: ['firecrawl', 'jina'] }),
    settingsSave: async input => { sent = input; return savedView(input); },
  }));
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.ok(sent);
  assert.equal(Object.hasOwn(sent, 'scrape_backends'), false);
  window.close();
});

test('route editor prefills when-to-use description and keeps the trimmed edit after saving', async () => {
  const { window, root } = setup();
  const routes = clone(BUILTINS);
  routes.default.description = '普通网页搜索时使用。';
  let sent;
  await mountSettings(root, {
    settingsView: async () => view({ routes }),
    settingsSave: async input => { sent = input; return savedView(input); },
  });
  rowButton(root, 'default', '编辑').click();
  const editor = root.querySelector('.route-editor');
  const field = editor.querySelector('[data-edit="description"]');
  assert.ok(field, 'the route editor has a description input');
  assert.match(field.closest('label').textContent, /何时使用/);
  assert.equal(field.value, '普通网页搜索时使用。');
  field.value = '  查论文时使用。  ';
  field.dispatchEvent(new window.Event('input'));
  editor.querySelector('[data-action="apply-route"]').click();
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent.routes.default.description, '查论文时使用。');
  rowButton(root, 'default', '编辑').click();
  assert.equal(root.querySelector('[data-edit="description"]').value, '查论文时使用。');
  window.close();
});

test('new route description may be blank and saves as null', async () => {
  const { window, root } = setup();
  let sent;
  await mountSettings(root, {
    settingsView: async () => view(),
    settingsSave: async input => { sent = input; return savedView(input); },
  });
  const editor = await openNew(root);
  assert.equal(editor.querySelector('[data-edit="description"]').value, '');
  editor.querySelector('[data-edit="id"]').value = 'blank_description';
  editor.querySelector('[data-edit="label"]').value = '无描述';
  editor.querySelector('[data-edit="description"]').value = '  \t ';
  chooseSource(editor, 'brave');
  editor.querySelector('[data-action="apply-route"]').click();
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent.routes.blank_description.description, null);
  rowButton(root, 'blank_description', '编辑').click();
  assert.equal(root.querySelector('[data-edit="description"]').value, '');
  window.close();
});

test('copying a route retains its when-to-use description in the new route', async () => {
  const { window, root } = setup();
  const routes = clone(BUILTINS);
  routes.dev.description = '找开发项目时使用。';
  let sent;
  await mountSettings(root, {
    settingsView: async () => view({ routes }),
    settingsSave: async input => { sent = input; return savedView(input); },
  });
  rowButton(root, 'dev', '复制').click();
  const editor = root.querySelector('.route-editor');
  assert.equal(editor.querySelector('[data-edit="description"]').value, '找开发项目时使用。');
  editor.querySelector('[data-edit="id"]').value = 'dev_copy';
  editor.querySelector('[data-action="apply-route"]').click();
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent.routes.dev_copy.description, '找开发项目时使用。');
  assert.equal(sent.routes.dev.description, '找开发项目时使用。');
  window.close();
});

test('description over 120 Unicode characters shows an error and never submits', async () => {
  const { window, root } = setup();
  let sent = null;
  await mountSettings(root, {
    settingsView: async () => view(),
    settingsSave: async input => { sent = input; return savedView(input); },
  });
  const editor = await openNew(root);
  editor.querySelector('[data-edit="id"]').value = 'long_description';
  editor.querySelector('[data-edit="label"]').value = '描述校验';
  chooseSource(editor, 'brave');
  const description = editor.querySelector('[data-edit="description"]');
  description.value = '界'.repeat(121);
  description.dispatchEvent(new window.Event('input'));
  editor.querySelector('[data-action="apply-route"]').click();
  assert.match(editor.querySelector('[data-edit-error]').textContent, /何时使用.*120/);
  assert.equal(row(root, 'long_description'), undefined);
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent, null);

  description.value = `  ${'🌲'.repeat(120)}  `;
  description.dispatchEvent(new window.Event('input'));
  editor.querySelector('[data-action="apply-route"]').click();
  assert.ok(row(root, 'long_description'), '120 Unicode code points are accepted after trimming');
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent.routes.long_description.description, '🌲'.repeat(120));
  window.close();
});

test('dynamic list supports create edit copy and delete after switching current route', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view() }));
  let editor = await openNew(root);
  editor.querySelector('[data-edit="id"]').value = 'research';
  editor.querySelector('[data-edit="label"]').value = '研究组';
  editor.querySelector('[data-edit="timeout"]').value = '12';
  chooseSource(editor, 'github_repos');
  chooseSource(editor, 'hackernews');
  editor.querySelector('[data-action="apply-route"]').click();
  assert.ok(row(root, 'research'));
  assert.match(row(root, 'research').textContent, /独立超时 · 12 秒/);

  rowButton(root, 'research', '编辑').click();
  editor = root.querySelector('.route-editor');
  assert.equal(editor.querySelector('[data-edit="id"]').readOnly, true);
  editor.querySelector('[data-edit="label"]').value = '研究与社区';
  editor.querySelector('[data-edit="timeout"]').value = '';
  editor.querySelector('[data-action="apply-route"]').click();
  assert.match(row(root, 'research').textContent, /研究与社区/);
  assert.match(row(root, 'research').textContent, /继承全局/);

  rowButton(root, 'research', '复制').click();
  editor = root.querySelector('.route-editor');
  editor.querySelector('[data-edit="id"]').value = 'research_copy';
  editor.querySelector('[data-action="apply-route"]').click();
  assert.ok(row(root, 'research_copy'));

  const select = root.querySelector('[data-field="route"]');
  select.value = 'research';
  select.dispatchEvent(new window.Event('change'));
  assert.equal(rowButton(root, 'research', '删除').disabled, true);
  select.value = 'default';
  select.dispatchEvent(new window.Event('change'));
  rowButton(root, 'research', '删除').click();
  row(root, 'research').querySelector('[data-action="confirm-delete"]')?.click();
  assert.equal(row(root, 'research'), undefined);
  assert.ok(row(root, 'research_copy'));
  window.close();
});

test('route validation covers id label source timeout and duplicate ids', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view() }));
  const editor = await openNew(root);
  const apply = editor.querySelector('[data-action="apply-route"]');
  editor.querySelector('[data-edit="id"]').value = 'web';
  editor.querySelector('[data-edit="label"]').value = 'Name';
  chooseSource(editor, 'tavily');
  apply.click();
  assert.match(editor.querySelector('[data-edit-error]').textContent, /不能使用 web/);
  editor.querySelector('[data-edit="id"]').value = 'UPPER'; apply.click();
  assert.match(editor.querySelector('[data-edit-error]').textContent, /ASCII/);
  editor.querySelector('[data-edit="id"]').value = 'fast'; apply.click();
  assert.match(editor.querySelector('[data-edit-error]').textContent, /已存在/);
  editor.querySelector('[data-edit="id"]').value = 'valid';
  editor.querySelector('[data-edit="label"]').value = ' '.repeat(4); apply.click();
  assert.match(editor.querySelector('[data-edit-error]').textContent, /名称/);
  editor.querySelector('[data-edit="label"]').value = 'Valid';
  chooseSource(editor, 'tavily', false); apply.click();
  assert.match(editor.querySelector('[data-edit-error]').textContent, /至少选择/);
  chooseSource(editor, 'tavily');
  editor.querySelector('[data-edit="timeout"]').value = '91'; apply.click();
  assert.match(editor.querySelector('[data-edit-error]').textContent, /1–90/);
  window.close();
});

test('globally disabled route members are gray but remain selectable and are not removed', async () => {
  const { window, root } = setup();
  let sent;
  await mountSettings(root, ({
    settingsView: async () => view({ route: 'fast', disabled_sources: ['exa'] }),
    settingsSave: async input => { sent = input; return savedView(input); },
  }));
  assert.match(row(root, 'fast').textContent, /Exa全局停用/);
  rowButton(root, 'fast', '编辑').click();
  const exa = chooseSource(root.querySelector('.route-editor'), 'exa');
  assert.equal(exa.disabled, false, 'global off is execution state, not membership editing permission');
  assert.equal(exa.checked, true);
  root.querySelector('.route-editor [data-action="apply-route"]').click();
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent.routes, null, 'unchanged membership is not rewritten');
  assert.equal(sent.disabled_sources, null);
  window.close();
});

test('restore confirmation resets only five factory ids and keeps custom groups', async () => {
  const { window, root } = setup();
  const routes = clone(BUILTINS);
  routes.fast = { label: '改过的快速', sources: ['twitter'], timeout: 9 };
  delete routes.social;
  routes.custom = { label: '自定义', sources: ['sov2ex'], timeout: null };
  await mountSettings(root, ({ settingsView: async () => view({ routes }) }));
  root.querySelector('[data-action="restore"]').click();
  assert.match(root.querySelector('[data-restore-confirm]').textContent, /自定义分组不会改变/);
  root.querySelector('[data-action="confirm-restore"]').click();
  assert.match(row(root, 'fast').textContent, /快速/);
  assert.match(row(root, 'fast').textContent, /Baidu AI 搜索/);
  assert.ok(row(root, 'social'));
  assert.ok(row(root, 'custom'));
  assert.match(row(root, 'custom').textContent, /自定义/);
  window.close();
});

test('save failure keeps draft and repeated submit is ignored while saving', async () => {
  const { window, root } = setup();
  let calls = 0;
  let rejectSave;
  await mountSettings(root, ({
    settingsView: async () => view(),
    settingsSave: () => { calls += 1; return new Promise((_, reject) => { rejectSave = reject; }); },
  }));
  root.querySelector('[data-field="timeout"]').value = '29';
  root.querySelector('[data-field="timeout"]').dispatchEvent(new window.Event('input'));
  const form = root.querySelector('[data-settings-form]');
  form.dispatchEvent(new window.Event('submit', { cancelable: true }));
  form.dispatchEvent(new window.Event('submit', { cancelable: true }));
  assert.equal(calls, 1);
  rejectSave('synthetic failure');
  await flush();
  assert.equal(root.querySelector('[data-field="timeout"]').value, '29');
  assert.equal(root.querySelector('[data-info="error"]').textContent, '保存失败，原配置未改变。');
  assert.equal(root.querySelector('[data-info="error"]').title, 'synthetic failure', 'the raw reason stays available for support');
  assert.notEqual(root.querySelector('[data-status="save"]').textContent, '已保存。');
  window.close();
});

test('late save response never overwrites edits made while the request is in flight', async () => {
  const { window, root } = setup();
  let resolveSave;
  await mountSettings(root, ({
    settingsView: async () => view(),
    settingsSave: input => new Promise(resolve => { resolveSave = () => resolve(savedView(input)); }),
  }));
  const timeout = root.querySelector('[data-field="timeout"]');
  timeout.value = '20'; timeout.dispatchEvent(new window.Event('input'));
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  timeout.value = '21'; timeout.dispatchEvent(new window.Event('input'));
  resolveSave(); await flush();
  assert.equal(timeout.value, '21');
  assert.match(root.querySelector('[data-status="draft"]').textContent, /仍未保存/);
  window.close();
});

test('refresh requires inline confirmation when a draft would be lost', async () => {
  const { window, root } = setup();
  let reads = 0;
  await mountSettings(root, ({ settingsView: async () => { reads += 1; return view({ timeout: reads === 1 ? 60 : 18 }); } }));
  const timeout = root.querySelector('[data-field="timeout"]');
  timeout.value = '25'; timeout.dispatchEvent(new window.Event('input'));
  root.querySelector('[data-action="refresh"]').click();
  await flush();
  assert.equal(reads, 1);
  assert.match(root.querySelector('[data-refresh-confirm]').textContent, /丢弃未保存草稿/);
  root.querySelector('[data-action="confirm-refresh"]').click();
  await flush();
  assert.equal(reads, 2);
  assert.equal(timeout.value, '18');
  window.close();
});

test('late refresh response cannot overwrite edits or race a save', async () => {
  const { window, root } = setup();
  let reads = 0;
  let resolveRefresh;
  let saves = 0;
  await mountSettings(root, ({
    settingsView: async () => {
      reads += 1;
      if (reads === 1) return view();
      return new Promise(resolve => { resolveRefresh = resolve; });
    },
    settingsSave: async input => { saves += 1; return savedView(input); },
  }));
  root.querySelector('[data-action="refresh"]').click();
  await flush();
  const timeout = root.querySelector('[data-field="timeout"]');
  timeout.value = '25'; timeout.dispatchEvent(new window.Event('input'));
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  assert.equal(saves, 0, 'save is blocked while refresh is unresolved');
  resolveRefresh(view({ timeout: 18 }));
  await flush();
  assert.equal(timeout.value, '25', 'late refresh does not replace a newer draft');
  assert.match(root.querySelector('[data-info="error"]').textContent, /刷新结果未应用/);
  window.close();
});

test('rejected refresh preserves edits made while it was pending', async () => {
  const { window, root } = setup();
  let reads = 0;
  let rejectRefresh;
  await mountSettings(root, ({
    settingsView: async () => {
      reads += 1;
      if (reads === 1) return view();
      return new Promise((_, reject) => { rejectRefresh = reject; });
    },
  }));
  root.querySelector('[data-action="refresh"]').click();
  await flush();
  const timeout = root.querySelector('[data-field="timeout"]');
  timeout.value = '27'; timeout.dispatchEvent(new window.Event('input'));
  rejectRefresh(new Error('offline'));
  await flush();
  assert.equal(timeout.value, '27');
  assert.equal(root.querySelectorAll('[data-route-row]').length, 5);
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  assert.match(root.querySelector('[data-info="error"]').textContent, /草稿和已加载设置保持不变/);
  window.close();
});

test('first settings load failure leaves an empty disabled view', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => { throw new Error('offline'); } }));
  assert.equal(root.querySelectorAll('[data-route-row]').length, 0);
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  assert.equal(root.querySelector('[data-field="route"]').disabled, true);
  assert.match(root.querySelector('[data-info="error"]').textContent, /无法读取搜索设置/);
  window.close();
});

test('unapplied editor input blocks save and requires confirmation before discard', async () => {
  const { window, root } = setup();
  let saves = 0;
  const mounted = await mountSettings(root, ({ settingsView: async () => view(), settingsSave: async input => { saves += 1; return savedView(input); } }));
  const editor = await openNew(root);
  const id = editor.querySelector('[data-edit="id"]');
  id.value = 'draft_only'; id.dispatchEvent(new window.Event('input'));
  assert.equal(mounted.dirty, false, 'editor input is distinct from the applied route draft');
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  assert.equal(saves, 0);
  assert.match(root.querySelector('[data-info="error"]').textContent, /未应用输入/);

  root.querySelector('[data-action="refresh"]').click();
  assert.match(root.querySelector('[data-refresh-confirm]').textContent, /丢弃未保存草稿/);
  root.querySelector('[data-action="cancel-refresh"]').click();
  editor.querySelector('[data-action="close-editor"]').click();
  assert.ok(root.querySelector('[data-editor-discard]'));
  assert.ok(root.querySelector('.route-editor'), 'the editor remains until discard is confirmed');
  root.querySelector('[data-action="keep-editor"]').click();
  assert.ok(root.querySelector('.route-editor'));
  editor.querySelector('[data-action="close-editor"]').click();
  root.querySelector('[data-action="discard-editor"]').click();
  assert.equal(root.querySelector('.route-editor'), null);
  window.close();
});

test('unreadable settings do not fake defaults and disable editing', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view({ route: '', routes: {}, status: 'config_unreadable', message: '坏 routes' }) }));
  assert.equal(root.querySelectorAll('[data-route-row]').length, 0);
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  assert.match(root.querySelector('[data-info="error"]').textContent, /坏 routes/);
  window.close();
});

test('route names are rendered as text and __proto__ remains an own JSON route id', async () => {
  const { window, root } = setup();
  let sent;
  await mountSettings(root, ({ settingsView: async () => view(), settingsSave: async input => { sent = input; return savedView(input); } }));
  const editor = await openNew(root);
  editor.querySelector('[data-edit="id"]').value = '__proto__';
  editor.querySelector('[data-edit="label"]').value = '<img src=x onerror=attack()>';
  chooseSource(editor, 'tavily');
  editor.querySelector('[data-action="apply-route"]').click();
  assert.equal(row(root, '__proto__').querySelector('img'), null);
  assert.match(row(root, '__proto__').textContent, /<img src=x/);
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(Object.hasOwn(sent.routes, '__proto__'), true);
  assert.equal(sent.routes.__proto__.label, '<img src=x onerror=attack()>');
  window.close();
});

test('summary shows backend effective timeout when no global timeout exists yet', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view({ route: 'fast', timeout: 60, timeout_configured: false, effective_timeout: 45, effective_timeouts: { default: 60, fast: 45, all: 90, social: 60, dev: 60 } }) }));
  assert.equal(root.querySelector('[data-summary="effective-timeout"]').textContent, '45');
  assert.match(root.querySelector('[data-summary="timeout-kind"]').textContent, /CLI 内置值/);
  assert.match(row(root, 'fast').textContent, /当前配置 · 45 秒/);
  window.close();
});

test('SQLite is the only displayed configuration source and old sources are not promised an import path', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view({ config_path: 'D:/env/config.sqlite', path_source: 'env', read_source: 'sqlite', twitter_cookies_path: 'C:/cookies.json' }) }));
  const info = root.querySelector('[data-info="env"]').textContent;
  assert.match(root.querySelector('[data-status="path-source"]').textContent, /MULTI_SEARCH_CONFIG_DB/);
  assert.match(info, /SQLite 是唯一生效配置来源/);
  assert.match(info, /不会自动生效/);
  assert.doesNotMatch(info, /导入|迁移/);
  assert.equal(root.querySelector('[data-field="twitter"]').value, 'C:/cookies.json');
  window.close();
});

test('page uses its navigation number, a focusable heading, and no cookie panel', async () => {
  const { window, root } = setup();
  let cookieReads = 0;
  await mountSettings(root, { settingsView: async () => view(), cookieStatus: async () => { cookieReads += 1; return { present: false, mode: 'file', supported: true }; } }, { number: '05' });
  assert.match(root.querySelector('.eyebrow').textContent, /^05 \/ /);
  assert.equal(root.querySelector('h1').getAttribute('tabindex'), '-1');
  assert.equal(root.querySelector('[data-cookie-path]'), null, 'Cookie hosting lives on its own page');
  assert.equal(cookieReads, 0);
  window.close();
});

test('an untouched timeout is sent as null so the stored value is never rewritten', async () => {
  const { window, root } = setup();
  let sent = null;
  await mountSettings(root, {
    settingsView: async () => view({ timeout: 25, timeout_configured: false }),
    settingsSave: async input => { sent = input; return savedView(input); },
  });
  assert.match(root.querySelector('[data-info="env"]').textContent, /没有显式的全局超时/);
  root.querySelector('[data-field="route"]').value = 'dev';
  root.querySelector('[data-field="route"]').dispatchEvent(new window.Event('change'));
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent.timeout, null);
  assert.equal(sent.route, 'dev');
  window.close();
});

test('timeout bounds come from the backend and an out-of-range stored value is kept until edited', async () => {
  const { window, root } = setup();
  const sent = [];
  await mountSettings(root, {
    settingsView: async () => view({ timeout: 120, timeout_out_of_range: true, timeout_min: 1, timeout_max: 90 }),
    settingsSave: async input => { sent.push(input); return savedView({ ...input, timeout: input.timeout ?? 120 }, { timeout_out_of_range: input.timeout == null }); },
  });
  const field = root.querySelector('[data-field="timeout"]');
  assert.equal(field.max, '90');
  assert.match(root.querySelector('[data-info="env"]').textContent, /已保存的超时 120 秒超出 1 到 90 秒；不修改则原样保留/);
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent[0].timeout, null, 'an untouched out-of-range value is not rewritten');
  field.value = '95';
  field.dispatchEvent(new window.Event('input'));
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent.length, 1, 'an edited out-of-range value is refused locally');
  assert.match(root.querySelector('[data-info="error"]').textContent, /1 到 90 秒/);
  field.value = '80';
  field.dispatchEvent(new window.Event('input'));
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent[1].timeout, 80);
  window.close();
});

test('unknown disabled entries are explained and survive a save', async () => {
  const { window, root } = setup();
  let sent = null;
  await mountSettings(root, {
    settingsView: async () => view({ disabled_sources: ['exa'], unknown_disabled_sources: ['retired_engine'] }),
    settingsSave: async input => { sent = input; return savedView(input); },
  });
  assert.match(root.querySelector('[data-info="env"]').textContent, /无法识别的禁用项（retired_engine）/);
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent.disabled_sources, null, 'keep every stored name including unknown entries');
  window.close();
});

test('a coded read failure shows the mapped Chinese reason and refresh recovers', async () => {
  const { window, root } = setup();
  let fail = true;
  await mountSettings(root, { settingsView: async () => { if (fail) throw coded('settings_view_failed', 'Settings view worker failed'); return view(); } });
  assert.equal(root.querySelector('[data-info="error"]').textContent, '设置读取失败，请重新读取。');
  assert.equal(root.querySelector('[data-action="save"]').disabled, true);
  fail = false;
  root.querySelector('[data-action="refresh"]').click();
  await flush(); await flush();
  assert.equal(root.querySelector('[data-action="save"]').disabled, false);
  assert.equal(root.querySelector('[data-info="error"]').textContent, '');
  window.close();
});

test('the refresh-discard confirmation focuses the safe choice and Escape keeps the draft', async () => {
  const { window, root } = setup();
  let reads = 0;
  await mountSettings(root, { settingsView: async () => { reads += 1; return view(); } });
  const timeout = root.querySelector('[data-field="timeout"]');
  timeout.value = '33'; timeout.dispatchEvent(new window.Event('input'));
  const trigger = root.querySelector('[data-action="refresh"]');
  trigger.focus();
  trigger.click();
  const panel = root.querySelector('.refresh-confirm');
  assert.equal(panel.getAttribute('role'), 'group');
  assert.equal(window.document.activeElement, panel.querySelector('[data-action="cancel-refresh"]'));
  panel.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  assert.equal(root.querySelector('.refresh-confirm'), null);
  assert.equal(window.document.activeElement, trigger);
  assert.equal(timeout.value, '33');
  assert.equal(reads, 1);
  window.close();
});

test('bulk source buttons never opt in to DeepSeek and keep the applied-count honest', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view() }));
  const editor = await openNew(root);
  const boxes = () => [...editor.querySelectorAll('[data-route-source]')];
  const tool = name => editor.querySelector(`[data-source-action="${name}"]`);
  const count = () => editor.querySelector('[data-source-count]').textContent;
  assert.equal(count(), '已选 0 / 14');
  assert.equal(tool('none').disabled, true, 'nothing to clear yet');
  tool('all').click();
  assert.equal(boxes().filter(box => box.checked).length, 13);
  assert.equal(count(), '已选 13 / 14');
  assert.equal(tool('all').disabled, true, 'every bulk-eligible source is already selected');
  assert.equal(boxes().find(box => box.value === 'deepseek').checked, false);
  tool('none').click();
  assert.equal(boxes().filter(box => box.checked).length, 0);
  assert.equal(count(), '已选 0 / 14');
  tool('invert').click();
  assert.equal(boxes().filter(box => box.checked).length, 13);
  assert.equal(count(), '已选 13 / 14');
  const deepseek = boxes().find(box => box.value === 'deepseek');
  assert.equal(deepseek.checked, false, '反选 must not opt in either');
  deepseek.click();
  assert.equal(count(), '已选 14 / 14');
  window.close();
});

test('the group editor sits under its own card and keeps typed input across a rebuild', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view() }));
  rowButton(root, 'fast', '编辑').click();
  let editor = root.querySelector('.route-editor');
  assert.equal(row(root, 'fast').nextElementSibling, editor, 'the editor opens directly under its card');
  const label = editor.querySelector('[data-edit="label"]');
  label.value = '快一点';
  label.dispatchEvent(new window.Event('input'));
  const timeout = root.querySelector('[data-field="timeout"]');
  timeout.value = '45';
  timeout.dispatchEvent(new window.Event('input'));
  editor = root.querySelector('.route-editor');
  assert.ok(editor, 're-rendering the list never drops the open editor');
  assert.equal(editor.querySelector('[data-edit="label"]').value, '快一点', 'typed input survives the rebuild');
  assert.equal(row(root, 'fast').nextElementSibling, editor);
  root.querySelector('[data-action="close-editor"]').click();
  root.querySelector('[data-action="discard-editor"]').click();
  assert.equal(root.querySelector('.route-editor'), null, 'closing also removes it from the list');
  window.close();
});

test('a card folds long member lists but still reports every source', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view() }));
  const all = row(root, 'all');
  assert.equal(all.querySelectorAll('.route-chip').length, 9, 'eight chips plus one fold');
  assert.equal(all.textContent.includes('共 12 个搜索源'), true);
  const folded = all.querySelector('.route-chip-more');
  assert.equal(folded.textContent, '+4');
  assert.match(folded.title, /Stack Overflow/);
  assert.equal(row(root, 'fast').querySelector('.route-chip-more'), null, 'short lists are never folded');
  window.close();
});

test('ranking toggle is off by default and an untouched block stays absent', async () => {
  const { window, root } = setup();
  let sent = null;
  await mountSettings(root, ({
    settingsView: async () => view(),
    settingsSave: async input => { sent = input; return savedView(input); },
  }));
  const toggle = root.querySelector('[data-field="ranking-enabled"]');
  assert.equal(toggle.checked, false);
  assert.equal(root.querySelector('[data-ranking-advanced]').hidden, true);
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(sent.ranking, null);
  window.close();
});

const enable = (window, root, { baseUrl = 'http://127.0.0.1:3425/v1', model = 'group/jev' } = {}) => {
  const toggle = root.querySelector('[data-field="ranking-enabled"]');
  toggle.checked = true;
  toggle.dispatchEvent(new window.Event('change'));
  for (const [selector, value] of [['[data-field="rerank-base-url"]', baseUrl], ['[data-field="rerank-model"]', model]]) {
    const node = root.querySelector(selector);
    node.value = value;
    node.dispatchEvent(new window.Event('input'));
  }
};
const submit = (window, root) => root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));

test('enabling model rerank reveals Base URL, model, key and advanced fields and submits rrf_model', async () => {
  const { window, root } = setup();
  let sent = null;
  await mountSettings(root, ({
    settingsView: async () => view(),
    settingsSave: async input => { sent = input; return savedView(input); },
  }));
  enable(window, root, { baseUrl: ' http://127.0.0.1:3425/v1/ ' });
  assert.equal(root.querySelector('[data-ranking-advanced]').hidden, false);
  for (const selector of ['[data-field="rerank-base-url"]', '[data-field="rerank-model"]', '[data-field="rerank-api-key"]', '[data-field="candidate-limit"]']) {
    assert.equal(root.querySelector(selector).disabled, false, selector);
  }
  assert.equal(root.querySelector('[data-field="rerank-api-key"]').type, 'password');
  assert.match(root.querySelector('.ranking-panel').textContent, /\/systemone/);
  root.querySelector('[data-field="candidate-limit"]').value = '80';
  root.querySelector('[data-field="candidate-limit"]').dispatchEvent(new window.Event('input'));
  root.querySelector('[data-field="rerank-timeout"]').value = '9';
  root.querySelector('[data-field="rerank-timeout"]').dispatchEvent(new window.Event('input'));
  submit(window, root);
  await flush();
  assert.deepEqual(sent.ranking, {
    mode: 'rrf_model', base_url: 'http://127.0.0.1:3425/v1', model: 'group/jev',
    candidate_limit: 80, batch_size: 20, rerank_timeout: 9, model_weight: 0.5,
  });
  // The key is never part of the settings payload.
  assert.equal(JSON.stringify(sent).includes('api_key'), false);
  window.close();
});

test('the per-site cap is kept as stored unless edited, and an edit is bounded', async () => {
  const { window, root } = setup();
  const sent = [];
  await mountSettings(root, ({
    settingsView: async () => view(),
    settingsSave: async input => { sent.push(input); return savedView(input); },
  }));
  const field = root.querySelector('[data-field="max-per-site"]');
  assert.equal(field.value, '3');
  assert.equal(field.max, '15');
  assert.match(root.querySelector('[data-info="max-per-site"]').textContent, /15 表示不限/);
  submit(window, root);
  await flush();
  assert.equal(sent[0].max_results_per_site, null, 'untouched means keep the stored value');
  field.value = '16';
  field.dispatchEvent(new window.Event('input'));
  submit(window, root);
  await flush();
  assert.equal(sent.length, 1, 'an out-of-range cap is refused locally');
  assert.match(root.textContent, /同一网站最多条数必须是 1 到 15/);
  field.value = '6';
  field.dispatchEvent(new window.Event('input'));
  submit(window, root);
  await flush();
  assert.equal(sent[1].max_results_per_site, 6);
  window.close();
});

test('the Jev weight slider shows both shares and submits the chosen fraction', async () => {
  const { window, root } = setup();
  let sent = null;
  await mountSettings(root, ({
    settingsView: async () => view(),
    settingsSave: async input => { sent = input; return savedView(input); },
  }));
  enable(window, root, {});
  const slider = root.querySelector('[data-field="model-weight"]');
  assert.equal(slider.disabled, false);
  assert.equal(slider.value, '50');
  assert.equal(root.querySelector('[data-info="ranking-weight"]').textContent, 'Jev 50% · RRF 50%');
  assert.match(root.querySelector('.ranking-weight').textContent, /归一化/);
  slider.value = '70';
  slider.dispatchEvent(new window.Event('input'));
  assert.equal(root.querySelector('[data-info="ranking-weight"]').textContent, 'Jev 70% · RRF 30%');
  submit(window, root);
  await flush();
  assert.equal(sent.ranking.model_weight, 0.7);
  window.close();
});

test('enabling rerank without Base URL or model is refused locally', async () => {
  for (const [opts, message] of [
    [{ baseUrl: '' }, /需要填写 Base URL/],
    [{ model: '' }, /需要填写模型名/],
    [{ baseUrl: 'ftp://h/v1' }, /http\(s\)/],
    [{ baseUrl: 'http://h/v1?x=1' }, /不能带 \? 或 #/],
    [{ baseUrl: 'not a url' }, /完整的 http\(s\) 地址/],
  ]) {
    const { window, root } = setup();
    let saves = 0;
    await mountSettings(root, ({
      settingsView: async () => view(),
      settingsSave: async input => { saves += 1; return savedView(input); },
    }));
    enable(window, root, opts);
    submit(window, root);
    await flush();
    assert.equal(saves, 0, JSON.stringify(opts));
    assert.match(root.querySelector('[data-info="error"]').textContent, message);
    window.close();
  }
});

test('the API key is saved on its own, cleared from the field and never echoed', async () => {
  const { window, root } = setup();
  const keys = [];
  let settingsSaves = 0;
  await mountSettings(root, ({
    settingsView: async () => view(),
    settingsSave: async input => { settingsSaves += 1; return savedView(input); },
    rerankKeySave: async key => { keys.push(key); return view({ rerank_key: { ...KEY_NONE, source: key ? 'keys_file' : 'none' } }); },
  }));
  enable(window, root);
  const field = root.querySelector('[data-field="rerank-api-key"]');
  assert.equal(root.querySelector('[data-action="rerank-key-clear"]').disabled, true);
  root.querySelector('[data-action="rerank-key-save"]').click();
  await flush();
  assert.deepEqual(keys, []);
  assert.match(root.querySelector('[data-info="error"]').textContent, /请先粘贴/);
  field.value = '  sk-secret  ';
  root.querySelector('[data-action="rerank-key-save"]').click();
  await flush();
  assert.deepEqual(keys, ['sk-secret']);
  assert.equal(field.value, '');
  assert.match(root.querySelector('[data-status="rerank-key"]').textContent, /已保存/);
  assert.equal(root.textContent.includes('sk-secret'), false);
  assert.equal(settingsSaves, 0);
  assert.equal(root.querySelector('[data-action="rerank-key-clear"]').disabled, false);
  root.querySelector('[data-action="rerank-key-clear"]').click();
  await flush();
  assert.deepEqual(keys, ['sk-secret', '']);
  assert.match(root.querySelector('[data-status="rerank-key"]').textContent, /未设置/);
  window.close();
});

test('the search trace switch saves immediately and leaves the settings draft alone', async () => {
  const { window, root } = setup();
  const sent = [];
  let settingsSaves = 0;
  await mountSettings(root, ({
    settingsView: async () => view(),
    settingsSave: async input => { settingsSaves += 1; return savedView(input); },
    debugLogSave: async enabled => { sent.push(enabled); return view({ debug_log: enabled }); },
  }));
  const toggle = root.querySelector('[data-field="debug-log"]');
  assert.equal(toggle.checked, false, 'off by default');
  assert.equal(toggle.disabled, false);
  toggle.checked = true;
  toggle.dispatchEvent(new window.Event('change'));
  await flush();
  assert.deepEqual(sent, [true]);
  assert.equal(settingsSaves, 0);
  assert.equal(root.querySelector('[data-dirty]').hidden, true, 'no unsaved draft');
  assert.match(root.querySelector('[data-status="debug-log"]').textContent, /已开启/);
  toggle.checked = false;
  toggle.dispatchEvent(new window.Event('change'));
  await flush();
  assert.deepEqual(sent, [true, false]);
  assert.match(root.querySelector('[data-status="debug-log"]').textContent, /已关闭/);
  window.close();
});

test('a saved switch state is shown and a failed save keeps the stored value', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({
    settingsView: async () => view({ debug_log: true }),
    debugLogSave: async () => { throw coded('operation_failed', '保存失败，原设置未改变'); },
  }));
  const toggle = root.querySelector('[data-field="debug-log"]');
  assert.equal(toggle.checked, true);
  toggle.checked = false;
  toggle.dispatchEvent(new window.Event('change'));
  await flush();
  assert.equal(toggle.checked, true, 'reverts to the stored value');
  assert.match(root.querySelector('[data-info="error"]').textContent, /保存失败/);
  window.close();
});

test('the log page button starts the viewer and reports its address or the reason it failed', async () => {
  const { window, root } = setup();
  let opens = 0;
  let fail = false;
  await mountSettings(root, ({
    settingsView: async () => view(),
    logViewerOpen: async () => {
      opens += 1;
      if (fail) throw coded('operation_failed', '当前安装的 CLI 版本不支持日志页面，请先到「02 安装 CLI」更新。');
      return { url: 'http://127.0.0.1:50123/', reused: false };
    },
  }));
  const button = root.querySelector('[data-action="open-log-viewer"]');
  button.click();
  await flush();
  assert.equal(opens, 1);
  assert.match(root.querySelector('[data-status="debug-log"]').textContent, /http:\/\/127\.0\.0\.1:50123\//);
  assert.equal(button.disabled, false);
  fail = true;
  button.click();
  await flush();
  assert.match(root.querySelector('[data-info="error"]').textContent, /02 安装 CLI/);
  window.close();
});

test('key status reports an environment override and the keys file location', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view({
    ranking: { ...RANKING_DEFAULTS, mode: 'rrf_model', base_url: 'http://h/v1', model: 'm' },
    rerank_key: { ...KEY_NONE, source: 'env' },
  }) }));
  const status = root.querySelector('[data-status="rerank-key"]').textContent;
  assert.match(status, /环境变量/);
  assert.match(status, /\/home\/u\/\.search-keys\.json/);
  assert.match(status, /SYSTEMONE_API_KEY/);
  window.close();
});

test('a failed key save keeps a readable error', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({
    settingsView: async () => view(),
    rerankKeySave: async () => { throw new Error('密钥文件不是有效的 JSON 对象，未保存'); },
  }));
  enable(window, root);
  root.querySelector('[data-field="rerank-api-key"]').value = 'k';
  root.querySelector('[data-action="rerank-key-save"]').click();
  await flush();
  assert.match(root.querySelector('[data-info="error"]').textContent, /不是有效的 JSON/);
  assert.notEqual(root.querySelector('[data-status="save"]').textContent, '密钥已保存。');
  window.close();
});

test('a stored rrf_model ranking arrives with the toggle on', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view({ ranking: { ...RANKING_DEFAULTS, mode: 'rrf_model', base_url: 'http://h/v1', model: 'm', candidate_limit: 70 } }) }));
  assert.equal(root.querySelector('[data-field="ranking-enabled"]').checked, true);
  assert.equal(root.querySelector('[data-ranking-advanced]').hidden, false);
  assert.equal(root.querySelector('[data-field="candidate-limit"]').value, '70');
  assert.equal(root.querySelector('[data-field="rerank-base-url"]').value, 'http://h/v1');
  assert.equal(root.querySelector('[data-field="rerank-model"]').value, 'm');
  window.close();
});

test('invalid saved ranking is flagged and shown as a warning', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({ settingsView: async () => view({ ranking_invalid: true }) }));
  assert.equal(root.querySelector('[data-field="ranking-enabled"]').checked, false);
  assert.match(root.querySelector('[data-info="ranking-warning"]').textContent, /重排配置非法/);
  assert.match(root.querySelector('[data-info="env"]').textContent, /重排配置非法/);
  window.close();
});

test('out-of-range ranking edits are refused locally before save', async () => {
  const { window, root } = setup();
  let saves = 0;
  await mountSettings(root, ({
    settingsView: async () => view(),
    settingsSave: async input => { saves += 1; return savedView(input); },
  }));
  enable(window, root);
  const field = root.querySelector('[data-field="candidate-limit"]');
  field.value = '9';
  field.dispatchEvent(new window.Event('input'));
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(saves, 0);
  assert.match(root.querySelector('[data-info="error"]').textContent, /候选数必须是 10 到 200/);
  field.value = '60';
  field.dispatchEvent(new window.Event('input'));
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.equal(saves, 1);
  window.close();
});

test('ranking save failure surfaces a readable error instead of a false success', async () => {
  const { window, root } = setup();
  await mountSettings(root, ({
    settingsView: async () => view(),
    settingsSave: async () => { throw new Error('重排超时必须在 1 到 60 秒之间'); },
  }));
  enable(window, root);
  root.querySelector('[data-settings-form]').dispatchEvent(new window.Event('submit', { cancelable: true }));
  await flush();
  assert.match(root.querySelector('[data-info="error"]').textContent, /重排超时必须在 1 到 60 秒之间/);
  assert.notEqual(root.querySelector('[data-status="save"]').textContent, '已保存。');
  window.close();
});

test('timeout-only edit preserves first-import policy, including a non-slider weight', async () => {
  const { window, root } = setup();
  let sent;
  const original = view({
    read_source: 'user', route: 'dev', disabled_sources: ['brave'], twitter_cookies_path: '/old/path',
    ranking: { ...RANKING_DEFAULTS, mode: 'rrf_model', model: 'group/jev', base_url: 'https://example.test/v1/', model_weight: 0.357 },
  });
  await mountSettings(root, {
    settingsView: async () => original,
    settingsSave: async input => { sent = input; return { ...original, timeout: input.timeout }; },
  });
  assert.match(root.querySelector('[data-info="env"]').textContent, /multi-search-config\.json/);
  assert.equal(root.querySelector('[data-field="route"]').value, 'dev');
  const timeout = root.querySelector('[data-field="timeout"]');
  timeout.value = '20'; timeout.dispatchEvent(new window.Event('input'));
  submit(window, root); await flush();
  assert.deepEqual(Object.entries(sent).filter(([, v]) => v != null), [['timeout', 20]]);
  const path = root.querySelector('[data-field="twitter"]');
  path.value = ''; path.dispatchEvent(new window.Event('input'));
  submit(window, root); await flush();
  assert.equal(sent.twitter_cookies_path, '', 'explicit clear is distinct from null');
});

test('reverting while saving submits original values against the new receipt', async () => {
  const { window, root } = setup();
  let acknowledge;
  const sent = [];
  let persisted = view();
  await mountSettings(root, {
    settingsView: async () => persisted,
    settingsSave: input => new Promise(resolve => {
      sent.push(input);
      acknowledge = () => {
        persisted = savedView({ ...persisted, ...Object.fromEntries(Object.entries(input).filter(([, v]) => v != null)) });
        resolve(persisted);
      };
    }),
  });
  function change(field, value) {
    const node = root.querySelector('[data-field="' + field + '"]');
    node.value = value;
    node.dispatchEvent(new window.Event(field === 'route' ? 'change' : 'input'));
  }
  change('timeout', '20'); change('max-per-site', '5'); change('route', 'dev');
  submit(window, root);
  change('timeout', '60'); change('max-per-site', '3'); change('route', 'default');
  acknowledge(); await flush();
  assert.equal(persisted.timeout, 20);
  assert.equal(root.querySelector('[data-field="timeout"]').value, '60');
  assert.match(root.querySelector('[data-status="draft"]').textContent, /仍未保存/);
  submit(window, root);
  assert.equal(sent[1].timeout, 60);
  assert.equal(sent[1].max_results_per_site, 3);
  assert.equal(sent[1].route, 'default');
  acknowledge(); await flush();
  assert.equal(persisted.timeout, 60);
  assert.equal(persisted.max_results_per_site, 3);
  assert.equal(root.querySelector('[data-status="save"]').textContent, '已保存。');
});

test('a user can manually include DeepSeek in a new route without changing built-ins', async () => {
  const { window, root } = setup();
  let sent;
  await mountSettings(root, {
    settingsView: async () => view(),
    settingsSave: async input => { sent = input; return savedView(input); },
  });
  const editor = await openNew(root);
  editor.querySelector('[data-edit="id"]').value = 'research_ds';
  editor.querySelector('[data-edit="label"]').value = 'DeepSeek 专用';
  chooseSource(editor, 'deepseek');
  editor.querySelector('[data-action="apply-route"]').click();
  submit(window, root);
  await flush();
  assert.deepEqual(sent.routes.research_ds.sources, ['deepseek']);
  for (const id of Object.keys(BUILTINS)) assert.deepEqual(sent.routes[id], BUILTINS[id]);
});
