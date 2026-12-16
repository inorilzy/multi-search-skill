import test from 'node:test';
import assert from 'node:assert/strict';
import { Window } from 'happy-dom';
import { createHistory, HISTORY_LIMIT } from '../ui/search-history.js';
import { mountDiagnostics } from '../ui/diagnostics.js';

function memoryStorage(initial = {}) {
  const data = { ...initial };
  return {
    data,
    getItem: key => (key in data ? data[key] : null),
    setItem: (key, value) => { data[key] = String(value); },
    removeItem: key => { delete data[key]; },
  };
}

test('history keeps newest first, moves repeats to the front and stays bounded', () => {
  const history = createHistory(memoryStorage());
  history.add({ query: 'a', route: 'default', sources: [], timeout: 15 });
  history.add({ query: 'b', route: 'dev', sources: [], timeout: 15 });
  const list = history.add({ query: 'a', route: 'default', sources: [], timeout: 30 });
  assert.deepEqual(list.map(item => item.query), ['a', 'b']);
  assert.equal(list[0].timeout, 30, 'the repeat keeps its newest options');
  for (let i = 0; i < HISTORY_LIMIT + 3; i += 1) history.add({ query: `q${i}`, route: 'default', sources: [] });
  assert.equal(history.list().length, HISTORY_LIMIT);
  assert.equal(history.list()[0].query, `q${HISTORY_LIMIT + 2}`);
});

test('a broken or missing storage never throws', () => {
  const broken = { getItem: () => '{not json', setItem: () => { throw new Error('full'); }, removeItem: () => { throw new Error('x'); } };
  const history = createHistory(broken);
  assert.deepEqual(history.list(), []);
  assert.doesNotThrow(() => history.add({ query: 'x', route: 'default', sources: [] }));
  assert.deepEqual(createHistory(null).list(), []);
  assert.deepEqual(createHistory(null).clear(), []);
});

const ready = { status: 'ready', path: '/x/multi-search', version: '0.4.1', reason: '' };

const settings = () => ({
  route: 'default', effective_timeout: 60, effective_timeouts: { default: 60, dev: 5 },
  routes: { default: { label: '默认', sources: ['brave'] }, dev: { label: '开发', sources: ['hackernews'] } },
  disabled_sources: [],
});
const tick = () => new Promise(resolve => setTimeout(resolve, 0));

async function mountPage(storage, starts, settingsView = settings, activeSources = options =>
  options.sources.length ? options.sources : settings().routes[options.route]?.sources) {
  const window = new Window();
  const root = window.document.createElement('main');
  window.document.body.append(root);
  const api = {
    settingsView,
    detect: async () => ({ app: ready, user: ready, restart_required: false, execution: ready, managed: false }),
    start: async options => { starts.push(options); return starts.length; },
    poll: async id => ({ id, status: 'success', exit_code: 0, payload: {
      outcome: 'success', results: [], errors: [], diagnostics: { active_sources: await activeSources(starts[id - 1]) },
    }, error: '', progress: [] }),
    cancel: async () => ({ status: 'cancelled' }),
  };
  const page = await mountDiagnostics(root, api, { pollInterval: 1, storage });
  return { window, root, page };
}

test('a started search is remembered and one tap runs it again with the same options', async () => {
  const storage = memoryStorage();
  const starts = [];
  const { window, root, page } = await mountPage(storage, starts);
  assert.equal(root.querySelector('[data-history]').hidden, true, 'no history yet');

  root.querySelector('[data-field="query"]').value = 'PLC 报警代码';
  root.querySelector('[data-field="route"]').value = 'dev';
  root.querySelector('[data-field="route"]').dispatchEvent(new window.Event('change'));
  root.querySelector('[data-search-form]').requestSubmit();
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(root.querySelector('[data-history]').hidden, false);
  const chip = root.querySelector('.search-history-run');
  assert.match(chip.textContent, /PLC 报警代码/);
  assert.match(chip.textContent, /dev/);

  root.querySelector('[data-field="query"]').value = '';
  root.querySelector('[data-field="route"]').value = 'default';
  chip.click();
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(starts.length, 2);
  assert.deepEqual(starts[0].sources, [], 'plain searches still let the CLI resolve the group');
  assert.deepEqual(starts[1], { ...starts[0], sources: ['hackernews'] }, 'the replay pins the same active sources');
  assert.equal(root.querySelectorAll('.search-history-run').length, 1, 'a repeat does not add a second chip');
  page.dispose();

  // History survives a new page (same storage), can be removed one by one, and cleared.
  const again = await mountPage(storage, []);
  assert.equal(again.root.querySelectorAll('.search-history-run').length, 1);
  again.root.querySelector('[data-history-remove="0"]').click();
  assert.equal(again.root.querySelector('[data-history]').hidden, true);
  again.page.dispose();
  window.close();
  again.window.close();
});

test('history text is rendered as text and clear removes everything', async () => {
  const storage = memoryStorage({
    'multi-search.test-search-history': JSON.stringify([{ query: '<img src=x onerror=alert(1)>', route: 'default', sources: [] }, { query: 'b', route: 'default', sources: [] }]),
  });
  const { window, root, page } = await mountPage(storage, []);
  assert.equal(root.querySelector('[data-history] img'), null);
  assert.match(root.querySelector('.search-history-run').textContent, /<img/);
  root.querySelector('[data-action="history-clear"]').click();
  assert.equal(root.querySelector('[data-history]').hidden, true);
  assert.equal(storage.data['multi-search.test-search-history'], undefined);
  page.dispose();
  window.close();
});

async function historyPage(t, row, settingsView = settings) {
  const storage = memoryStorage();
  createHistory(storage).add({ query: 'local test', route: 'dev', sources: [], timeout: 60, ...row });
  const starts = [];
  const { window, root, page } = await mountPage(storage, starts, settingsView);
  t.after(() => { page.dispose(); window.close(); });
  const field = name => root.querySelector(`[data-field="${name}"]`);
  const select = (name, value) => {
    field(name).value = value;
    field(name).dispatchEvent(new window.Event('change'));
  };
  const replay = async () => { root.querySelector('.search-history-run').click(); await tick(); };
  const submit = async () => { root.querySelector('[data-search-form]').requestSubmit(); await tick(); };
  return { starts, storage, root, field, select, replay, submit };
}

test('deleted route: replay only fills the query, and even Enter waits for explicit reselection', async t => {
  const prior = settings();
  prior.routes.old_group = { label: 'Old', sources: ['exa'] };
  let view = prior;
  const { starts, root, field, select, replay, submit } = await historyPage(t, { route: 'old_group' }, () => view);
  view = settings(); // deleted while the page was open
  await replay();
  assert.equal(field('query').value, 'local test');
  assert.match(root.querySelector('[data-execution-error]').textContent, /原路由.*重新选择/);
  assert.equal(root.querySelector('[data-action="search"]').disabled, true);
  await submit();
  assert.deepEqual(starts, []);
  select('route', 'dev');
  assert.match(root.textContent, /当前搜索源：Hacker News/);
  assert.equal(starts.length, 0);
  await submit();
  assert.deepEqual(starts, [{ query: 'local test', route: 'dev', sources: ['hackernews'], timeout: 5 }]);
});

test('unavailable, disabled, malformed and unrepresentable source selections cannot broaden to the route', async t => {
  const view = settings();
  view.disabled_sources = ['exa'];
  for (const sources of [['retired'], ['exa'], [42], ['brave', 'tavily'], null]) {
    const { starts, root, select, replay, submit } = await historyPage(t, { sources }, () => view);
    await replay();
    await submit();
    assert.deepEqual(starts, []);
    assert.match(root.textContent, /重新选择搜索源/);
    select('sources', 'hackernews');
    await submit();
    assert.deepEqual(starts[0].sources, ['hackernews']);
  }
});

test('changed groups and legacy group history require confirmation and show only active destinations', async t => {
  const view = settings();
  view.routes.dev.sources = ['hackernews', 'exa', 'brave'];
  view.disabled_sources = ['brave'];
  for (const destinations of [null, ['hackernews']]) {
    const { starts, root, replay, submit, storage } = await historyPage(t, { destinations }, () => structuredClone(view));
    await replay();
    const message = root.querySelector('[data-execution-error]').textContent;
    assert.match(message, destinations ? /已变化/ : /历史记录未确认/);
    assert.match(message, /Hacker News、Exa/);
    assert.doesNotMatch(message, /Brave/);
    assert.deepEqual(starts, []);
    assert.deepEqual(createHistory(storage).list()[0].destinations, destinations, 'preview does not rewrite history');
    await submit();
    assert.deepEqual(starts[0].sources, ['hackernews', 'exa']);
    assert.deepEqual(createHistory(storage).list()[0].sources, [], 'group mode survives the explicit CLI arguments');
    await replay();
    assert.deepEqual(starts[1], starts[0], 'confirmed group now has a comparable snapshot');
  }
});

test('Enter cannot race a pending history check and an unreadable view cannot authorize replay', async t => {
  let reject;
  let first = true;
  const view = () => {
    if (first) { first = false; return settings(); }
    return new Promise((_, fail) => { reject = fail; });
  };
  const { starts, root, replay, submit } = await historyPage(t, { destinations: ['hackernews'] }, view);
  await replay();
  await submit();
  assert.deepEqual(starts, []);
  reject(new Error('unreadable'));
  await tick();
  await submit();
  assert.deepEqual(starts, []);
  assert.match(root.textContent, /无法核对当前配置/);
});

test('route changes refresh retrieval timeout, preserving a manual override through replay', async t => {
  const { starts, field, select, replay, submit } = await historyPage(t, {});
  assert.equal(field('timeout').value, '60');
  field('query').value = 'timing test';
  select('route', 'dev');
  assert.equal(field('timeout').value, '5');
  await submit();
  assert.equal(starts[0].timeout, 5);
  select('timeout', '19');
  select('route', 'default');
  assert.equal(field('timeout').value, '19');
  await submit();
  select('timeout', '12');
  await replay();
  assert.equal(starts[2].timeout, 19);
  select('timeout', '');
  select('route', 'dev');
  assert.equal(field('timeout').value, '5');
});

test('history records the CLI destinations, not an outdated settings preview for the same route', async t => {
  const storage = memoryStorage();
  const starts = [];
  // External settings change after the page's initial snapshot, before CLI execution.
  let members = ['hackernews'];
  const view = () => ({
    ...settings(), routes: { default: { label: '默认', sources: [...members] } },
  });
  const { window, root, page } = await mountPage(storage, starts, view, () => [...members]);
  t.after(() => { page.dispose(); window.close(); });
  members = ['exa'];
  root.querySelector('[data-field="query"]').value = 'group change';
  root.querySelector('[data-search-form]').requestSubmit();
  await tick();
  assert.deepEqual(starts[0].sources, []);
  assert.deepEqual(createHistory(storage).list()[0].destinations, ['exa']);
  members = ['hackernews'];
  root.querySelector('.search-history-run').click();
  await tick();
  assert.equal(starts.length, 1, 'no request to a destination absent from the last run');
  assert.match(root.querySelector('[data-execution-error]').textContent, /搜索源已变化。当前搜索源：Hacker News/);
  root.querySelector('[data-action="search"]').click();
  await tick();
  assert.deepEqual(starts[1].sources, ['hackernews'], 'confirmation pins the displayed destinations');
});

test('missing or malformed CLI destinations never authorize replay, except a known explicit source', async t => {
  const storage = memoryStorage();
  const starts = [];
  let reported;
  const { window, root, page } = await mountPage(storage, starts, settings, () => reported);
  t.after(() => { page.dispose(); window.close(); });
  const history = createHistory(storage);
  const query = root.querySelector('[data-field="query"]');
  const form = root.querySelector('[data-search-form]');
  for (const [i, value] of [undefined, ['brave', null]].entries()) {
    reported = value;
    query.value = `unknown ${i}`;
    form.requestSubmit();
    await tick();
    assert.equal(history.list()[0].destinations, null);
    const before = starts.length;
    root.querySelector('.search-history-run').click();
    await tick();
    assert.equal(starts.length, before);
    assert.match(root.querySelector('[data-execution-error]').textContent, /历史记录未确认/);
    form.requestSubmit();
    await tick();
    assert.deepEqual(starts[starts.length - 1].sources, ['brave']);
    assert.equal(history.list()[0].destinations, null, 'a pinned replay is not terminal evidence');
  }
  root.querySelector('[data-field="sources"]').value = 'hackernews';
  query.value = 'explicit';
  form.requestSubmit();
  await tick();
  assert.deepEqual(history.list()[0].destinations, ['hackernews']);
  const before = starts.length;
  root.querySelector('.search-history-run').click();
  await tick();
  assert.deepEqual(starts[before].sources, ['hackernews']);
});

test('a late terminal response cannot restore cleared history', async t => {
  const storage = memoryStorage();
  createHistory(storage).add({ query: 'first', route: 'default', sources: [] });
  let finish;
  const { window, root, page } = await mountPage(storage, [], settings,
    () => new Promise(resolve => { finish = resolve; }));
  t.after(() => { page.dispose(); window.close(); });
  root.querySelector('[data-field="query"]').value = 'pending';
  root.querySelector('[data-search-form]').requestSubmit();
  await tick();
  root.querySelector('[data-action="history-clear"]').click();
  finish(['brave']);
  await tick();
  assert.deepEqual(createHistory(storage).list(), []);
  assert.equal(root.querySelector('[data-history]').hidden, true);
});
