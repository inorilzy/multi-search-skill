// M07 regression: verify real-format CLI -> Rust -> UI login completion payloads for Parallel
// OAuth (`needs_search_key`) and X Chrome (`path_conflict`, safe message, `effective_source`),
// backward compatibility with legacy payloads/booleans, and credential redaction.
import test from 'node:test';
import assert from 'node:assert/strict';
import { managementApi } from '../ui/api.js';
import { check, expect } from '../ui/payloads.js';
import { mountOAuthLogin } from '../ui/oauth-login.js';
import { mountDashboardLogin } from '../ui/dashboard-login.js';

const flush = async () => { for (let i = 0; i < 6; i++) await new Promise(resolve => setTimeout(resolve, 0)); };

// Use happy-dom when node_modules is installed; fall back to a minimal DOM stub so pure Node
// environments without devDependencies still exercise the real UI modules.
let HappyWindow = null;
try {
  ({ Window: HappyWindow } = await import('happy-dom'));
} catch {
  HappyWindow = null;
}

class StubElement {
  constructor(tag, doc, attrs = {}) {
    this.tagName = tag.toUpperCase();
    this.ownerDocument = doc;
    this.attributes = new Map();
    this.dataset = {};
    this.hidden = false;
    this.disabled = false;
    this.title = '';
    this.children = [];
    this._text = '';
    this._listeners = new Map();
    for (const [k, v] of Object.entries(attrs)) this.setAttribute(k, v);
  }
  get textContent() {
    if (this.children.length === 0) return this._text;
    return this._text + this.children.map(c => c.textContent).join('');
  }
  set textContent(value) {
    this._text = String(value ?? '');
    this.children = [];
  }
  get childElementCount() { return this.children.length; }
  set innerHTML(html) {
    this._text = '';
    this.children = [];
    this._parse(String(html ?? ''));
  }
  _parse(html) {
    const stack = [this];
    const tokenRe = /<(\/?)([a-z0-9-]+)([^>]*)>|([^<]+)/gi;
    let m;
    while ((m = tokenRe.exec(html))) {
      const parent = stack[stack.length - 1];
      if (m[4] !== undefined) {
        if (parent.children.length === 0) parent._text += m[4];
        continue;
      }
      const closing = m[1] === '/';
      const tag = m[2];
      const attrStr = m[3] || '';
      if (closing) {
        if (stack.length > 1) stack.pop();
        continue;
      }
      const attrs = {};
      const attrRe = /([a-z0-9:-]+)(?:="([^"]*)")?/gi;
      let am;
      while ((am = attrRe.exec(attrStr))) attrs[am[1]] = am[2] ?? '';
      const el = new StubElement(tag, this.ownerDocument, attrs);
      parent.children.push(el);
      if (!attrStr.trim().endsWith('/')) stack.push(el);
    }
  }
  setAttribute(name, value) {
    this.attributes.set(name, String(value));
    if (name === 'hidden') this.hidden = true;
    if (name.startsWith('data-')) {
      const camel = name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      this.dataset[camel] = String(value);
    }
  }
  getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
  removeAttribute(name) {
    this.attributes.delete(name);
    if (name === 'hidden') this.hidden = false;
  }
  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, new Set());
    this._listeners.get(type).add(fn);
  }
  removeEventListener(type, fn) { this._listeners.get(type)?.delete(fn); }
  click() {
    for (const fn of this._listeners.get('click') || []) fn({ target: this });
  }
  replaceChildren() { this.children = []; this._text = ''; }
  _matches(selector) {
    const attrEq = selector.match(/^\[([a-z0-9-]+)="([^"]*)"\]$/i);
    if (attrEq) return this.attributes.get(attrEq[1]) === attrEq[2];
    const attrOnly = selector.match(/^\[([a-z0-9-]+)\]$/i);
    if (attrOnly) return this.attributes.has(attrOnly[1]);
    return this.tagName.toLowerCase() === selector.toLowerCase();
  }
  querySelector(selector) {
    for (const child of this.children) {
      if (child._matches(selector)) return child;
      const nested = child.querySelector(selector);
      if (nested) return nested;
    }
    return null;
  }
}

function createDom() {
  if (HappyWindow) {
    const window = new HappyWindow();
    const root = window.document.createElement('div');
    window.document.body.append(root);
    return { root, close: () => window.close() };
  }
  const view = {
    _listeners: new Map(),
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, new Set());
      this._listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) { this._listeners.get(type)?.delete(fn); },
  };
  const doc = { defaultView: view };
  const root = new StubElement('div', doc);
  return { root, close: () => {} };
}

test('M07 contracts: payloads.js and managementApi validate structured OAuthLoginStatus and DashboardLoginResult', async () => {
  // Real Rust wire shape for Parallel complete event with needs_search_key + notice.
  const parallelComplete = {
    id: 7,
    provider: 'parallel',
    phase: 'complete',
    url: 'https://platform.parallel.ai/device?user_code=ABCD-EFGH',
    user_code: 'ABCD-EFGH',
    message: '已登录，但自动创建搜索 Key 失败：missing scope',
    needs_search_key: true,
  };
  assert.equal(check('OAuthLoginStatus', parallelComplete), null);
  assert.equal(check('OAuthLoginStatus', { id: 7, provider: 'parallel', phase: 'complete' }), null);
  assert.match(
    check('OAuthLoginStatus', { id: 7, provider: 'parallel', phase: 'complete', needs_search_key: 'yes' }),
    /field "needs_search_key" expected bo/,
  );

  // Real Rust wire shapes for X Chrome completion (conflict, no conflict, cancelled, legacy).
  const xEnvConflict = {
    completed: true,
    path_conflict: true,
    message: '已从 Chrome 保存 X 登录会话：@alice。环境变量或设置中的 Cookie 文件路径优先于 keys.json，清空该路径后本次登录才会生效。',
    effective_source: 'env',
  };
  assert.equal(check('DashboardLoginResult', xEnvConflict), null);
  assert.equal(check('DashboardLoginResult', { completed: false }), null);
  assert.throws(() => expect('DashboardLoginResult', { completed: 'yes' }), /field "completed" expected b/);
  assert.throws(() => expect('DashboardLoginResult', { completed: true, path_conflict: 'yes' }), /field "path_conflict" expected bo/);

  const structuredApi = managementApi(async command => (
    command === 'oauth_login_poll' ? parallelComplete : xEnvConflict
  ));
  assert.deepEqual(await structuredApi.oauthLoginPoll(7), parallelComplete);
  assert.deepEqual(await structuredApi.dashboardLogin('twitter'), xEnvConflict);

  // Legacy boolean dashboard_login response remains accepted; arbitrary strings are rejected.
  const legacyApi = managementApi(async () => true);
  assert.equal(await legacyApi.dashboardLogin('twitter'), true);
  await assert.rejects(
    managementApi(async () => 'cookie=synthetic-secret').dashboardLogin('twitter'),
    { code: 'INVALID_PAYLOAD' },
  );
});

test('M07a UI: Parallel OAuth shows search-key hint, handles false/missing field, and scrubs secrets', async () => {
  for (const scenario of [
    {
      name: 'needs_search_key=true with notice',
      poll: {
        id: 1,
        provider: 'parallel',
        phase: 'complete',
        needs_search_key: true,
        message: '已登录，但自动创建搜索 Key 失败：Bearer synthetic-secret-token',
      },
      expectHint: true,
      expectNotice: /自动创建搜索 Key 失败：Bearer \[REDACTED\]/,
      forbid: /synthetic-secret-token/,
    },
    {
      name: 'needs_search_key=false',
      poll: { id: 2, provider: 'parallel', phase: 'complete', needs_search_key: false },
      expectHint: false,
    },
    {
      name: 'legacy missing needs_search_key',
      poll: { id: 3, provider: 'parallel', phase: 'complete' },
      expectHint: false,
    },
  ]) {
    const dom = createDom();
    const api = managementApi(async command => {
      if (command === 'oauth_login_start') return scenario.poll.id;
      if (command === 'oauth_login_poll') return scenario.poll;
      throw new Error(`unexpected command ${command}`);
    });
    let completed = null;
    const mounted = await mountOAuthLogin(dom.root, api, {
      source: 'parallel',
      pollInterval: 1,
      onComplete: status => { completed = status; },
    });
    dom.root.querySelector('[data-action="oauth-start"]').click();
    await flush();

    const statusText = dom.root.querySelector('[data-oauth-status]').textContent;
    const errorText = dom.root.querySelector('[data-info="oauth-error"]').textContent;
    if (scenario.expectHint) {
      assert.equal(statusText, '登录完成。请为这个账号添加搜索 Key', scenario.name);
      assert.equal(dom.root.querySelector('[data-oauth-login]').dataset.needsSearchKey, 'true');
    } else {
      assert.equal(statusText, '登录完成，凭据与余额已刷新。', scenario.name);
      assert.equal(dom.root.querySelector('[data-oauth-login]').dataset.needsSearchKey, 'false');
    }
    if (scenario.expectNotice) assert.match(errorText, scenario.expectNotice, scenario.name);
    if (scenario.forbid) assert.doesNotMatch(dom.root.textContent, scenario.forbid, scenario.name);
    assert.deepEqual(completed, scenario.poll, scenario.name);
    mounted.dispose();
    dom.close();
  }
});

test('M07b UI: X Chrome distinguishes settings conflict, env conflict, no conflict, and legacy events', async () => {
  const cases = [
    {
      name: 'settings path conflict',
      wire: {
        completed: true,
        path_conflict: true,
        effective_source: 'settings',
        message: '已从 Chrome 保存 X 登录会话：@alice。环境变量或设置中的 Cookie 文件路径优先于 keys.json，清空该路径后本次登录才会生效。',
      },
      conflict: true,
      statusMatch: /未切换当前生效账号.*设置中的 Cookie 文件路径/,
      statusForbid: /X 会话已更新/,
      warningMatch: /路径冲突提醒：.*@alice.*Cookie 文件路径优先于 keys\.json/,
    },
    {
      name: 'env path conflict',
      wire: {
        completed: true,
        path_conflict: true,
        effective_source: 'env',
        message: '已从 Chrome 保存 X 登录会话：@bob。环境变量或设置中的 Cookie 文件路径优先于 keys.json，清空该路径后本次登录才会生效。',
      },
      conflict: true,
      statusMatch: /未切换当前生效账号.*环境变量 TWITTER_COOKIES_PATH/,
      statusForbid: /X 会话已更新/,
      warningMatch: /路径冲突提醒：.*@bob/,
    },
    {
      name: 'conflict with missing message and source',
      wire: { completed: true, path_conflict: true },
      conflict: true,
      statusMatch: /未切换当前生效账号/,
      statusForbid: /X 会话已更新/,
      warningMatch: /路径冲突提醒：.*Cookie 文件路径/,
    },
    {
      name: 'no conflict with keys_file source',
      wire: {
        completed: true,
        path_conflict: false,
        effective_source: 'keys_file',
        message: '已从 Chrome 保存 X 登录会话：@carol',
      },
      conflict: false,
      statusMatch: /登录完成，X 会话已更新（当前生效来源：keys\.json）。已从 Chrome 保存 X 登录会话：@carol/,
    },
    {
      name: 'legacy boolean true',
      wire: true,
      conflict: false,
      statusMatch: /^登录完成，X 会话已更新。$/,
    },
  ];

  for (const item of cases) {
    const dom = createDom();
    const api = managementApi(async command => {
      if (command === 'dashboard_login') return item.wire;
      return null;
    });
    let refreshed = 0;
    const mounted = await mountDashboardLogin(dom.root, api, {
      source: 'twitter',
      onComplete: async () => { refreshed += 1; },
    });
    dom.root.querySelector('[data-dashboard-start]').click();
    await flush();

    assert.equal(refreshed, 1, item.name);
    const status = dom.root.querySelector('[data-dashboard-status]');
    const warning = dom.root.querySelector('[data-dashboard-warning]');
    const section = dom.root.querySelector('[data-dashboard-login]');
    assert.equal(status.getAttribute('role'), 'status');
    assert.equal(status.getAttribute('aria-live'), 'polite');
    assert.equal(warning.getAttribute('role'), 'alert');
    assert.match(status.textContent, item.statusMatch, item.name);
    if (item.statusForbid) assert.doesNotMatch(status.textContent, item.statusForbid, item.name);
    if (item.conflict) {
      assert.equal(warning.hidden, false, item.name);
      assert.match(warning.textContent, item.warningMatch, item.name);
      assert.equal(section.dataset.outcome, 'conflict', item.name);
    } else {
      assert.equal(warning.hidden, true, item.name);
      assert.equal(warning.textContent, '', item.name);
      assert.equal(section.dataset.outcome, 'complete', item.name);
    }
    assert.equal(dom.root.querySelector('[data-dashboard-start]').hidden, false, item.name);
    mounted.dispose();
    dom.close();
  }
});

test('M07b UI: X Chrome scrubs inline secrets and never renders raw HTML from CLI messages', async () => {
  const dom = createDom();
  const api = managementApi(async command => (
    command === 'dashboard_login'
      ? {
        completed: true,
        path_conflict: true,
        effective_source: 'env',
        message: '已从 Chrome 保存 X 登录会话：<b>@eve</b> auth_token=secret-auth-9999 ct0=secret-ct0-8888 cookie=secret-cookie-7777',
      }
      : null
  ));
  const mounted = await mountDashboardLogin(dom.root, api, { source: 'twitter' });
  dom.root.querySelector('[data-dashboard-start]').click();
  await flush();

  const warning = dom.root.querySelector('[data-dashboard-warning]');
  assert.equal(warning.hidden, false);
  assert.equal(warning.querySelector('b'), null, 'HTML tags in CLI message must stay plain text');
  assert.match(warning.textContent, /auth_token=\[REDACTED\]/);
  assert.match(warning.textContent, /ct0=\[REDACTED\]/);
  assert.match(warning.textContent, /cookie=\[REDACTED\]/);
  assert.doesNotMatch(dom.root.textContent, /secret-auth-9999|secret-ct0-8888|secret-cookie-7777/);
  mounted.dispose();
  dom.close();
});

test('M07b UI: cancellation and refresh failure after conflict keep accurate status and warning', async () => {
  for (const cancelledWire of [{ completed: false }, false]) {
    const dom = createDom();
    const api = managementApi(async command => (command === 'dashboard_login' ? cancelledWire : null));
    const mounted = await mountDashboardLogin(dom.root, api, {
      source: 'twitter',
      onComplete: () => assert.fail('cancelled login must not refresh session'),
    });
    dom.root.querySelector('[data-dashboard-start]').click();
    await flush();
    assert.equal(dom.root.querySelector('[data-dashboard-status]').textContent, '已取消登录。');
    assert.equal(dom.root.querySelector('[data-dashboard-warning]').hidden, true);
    mounted.dispose();
    dom.close();
  }

  const dom = createDom();
  const api = managementApi(async command => (
    command === 'dashboard_login'
      ? { completed: true, path_conflict: true, effective_source: 'settings', message: '已从 Chrome 保存 X 登录会话：@frank' }
      : null
  ));
  const mounted = await mountDashboardLogin(dom.root, api, {
    source: 'twitter',
    onComplete: async () => { throw new Error('refresh failed'); },
  });
  dom.root.querySelector('[data-dashboard-start]').click();
  await flush();
  assert.match(dom.root.querySelector('[data-dashboard-status]').textContent, /未切换当前生效账号.*设置中的 Cookie 文件路径/);
  assert.equal(dom.root.querySelector('[data-dashboard-warning]').hidden, false);
  assert.match(dom.root.querySelector('[data-dashboard-warning]').textContent, /路径冲突提醒：.*@frank/);
  assert.match(dom.root.querySelector('[data-dashboard-error]').textContent, /X 会话刷新失败/);
  mounted.dispose();
  dom.close();
});
