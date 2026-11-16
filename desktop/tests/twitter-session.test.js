import test from 'node:test';
import assert from 'node:assert/strict';
import { Window } from 'happy-dom';
import { managementApi } from '../ui/api.js';
import { mountDashboardLogin } from '../ui/dashboard-login.js';
import { mountTwitterSession } from '../ui/credentials.js';
import { mountSources } from '../ui/sources.js';

const flush = async () => { for (let i = 0; i < 6; i++) await new Promise(resolve => setTimeout(resolve, 0)); };
const base = () => ({
  configured: true,
  source: 'settings',
  path_display: '~/.multi-search/twitter-cookies.json',
  auth_token_fp: 'sha256:aaaa1111',
  ct0_fp: 'sha256:bbbb2222',
  screen_name: 'fixture_x',
  user_id: '42',
  name: 'Fixture X',
  auth_token_expires_at: null,
  verified_at: 1700000000,
  status: 'valid',
  session_source: 'chrome',
});
const missing = () => ({ ...base(), configured: false, source: 'none', path_display: null, auth_token_fp: null, ct0_fp: null, screen_name: null, user_id: null, name: null, verified_at: null, status: 'missing', session_source: undefined });
const setup = () => {
  const window = new Window();
  const root = window.document.createElement('div');
  window.document.body.append(root);
  return { window, root };
};
const dashboardApi = calls => ({
  dashboardLogin: async provider => { calls.push(['login', provider]); return true; },
  dashboardLoginCancel: async provider => { calls.push(['cancel', provider]); },
});

test('X session card renders account, source, fingerprints and times without cookie values', async () => {
  const { window, root } = setup();
  let calls = [];
  const planted = { ...base(), auth_token: 'synthetic-cookie-secret', ct0: 'synthetic-ct0-secret' };
  const mounted = await mountTwitterSession(root, {
    twitterSessionStatus: async verify => { calls.push(['status', verify]); return planted; },
    ...dashboardApi(calls),
  });
  assert.deepEqual(calls, [['status', false]]);
  assert.equal(root.querySelector('[data-x-session]').getAttribute('aria-labelledby'), 'x-session-title');
  assert.equal(root.querySelector('[data-x-session-badge]').getAttribute('role'), 'status');
  assert.equal(root.querySelector('[data-x-session-verify]').tagName, 'BUTTON');
  assert.equal(root.querySelector('[data-x-session-badge]').textContent, '有效');
  assert.equal(root.querySelector('[data-x-session-badge]').dataset.kind, 'valid');
  assert.equal(root.querySelector('[data-x-session-account]').textContent, '@fixture_x · Fixture X');
  assert.equal(root.querySelector('[data-x-session-source]').textContent, 'Chrome 登录');
  assert.equal(root.querySelector('[data-x-session-auth-token]').textContent, '…1111');
  assert.equal(root.querySelector('[data-x-session-ct0]').textContent, '…2222');
  assert.equal(root.querySelector('[data-x-session-expires]').textContent, '未知');
  assert.equal(root.querySelector('[data-x-session-verified]').textContent, '2023-11-14 22:13 UTC');
  assert.doesNotMatch(root.textContent, /synthetic-cookie-secret|synthetic-ct0-secret/);
  assert.equal(root.querySelector('.oauth-login-sub').textContent, '复用 Chrome 中已登录的 X 会话，用于搜索和读取帖子。');
  assert.equal(root.querySelector('[data-dashboard-start]').textContent, '用 Chrome 登录');
  mounted.dispose(); window.close();
});

test('every session state has a text badge, not colour alone', async () => {
  for (const [status, label] of [['valid', '有效'], ['invalid', '失效'], ['unverified', '未验证'], ['missing', '未配置'], ['error', '查询失败']]) {
    const { window, root } = setup();
    const view = status === 'missing' ? missing() : status === 'error'
      ? { ...base(), status, error: '网络暂时不可用' }
      : { ...base(), status, screen_name: status === 'unverified' ? null : 'fixture_x', session_source: status === 'unverified' ? undefined : 'chrome' };
    const mounted = await mountTwitterSession(root, {
      twitterSessionStatus: async () => view,
      ...dashboardApi([]),
    });
    assert.equal(root.querySelector('[data-x-session-badge]').textContent, label, status);
    assert.equal(root.querySelector('[data-x-session-badge]').dataset.kind, status, status);
    assert.equal(root.querySelector('[data-x-session]').dataset.state, status, status);
    if (status === 'error') assert.match(root.querySelector('[data-x-session-error]').textContent, /网络暂时不可用/);
    if (status === 'missing') assert.equal(root.querySelector('[data-x-session-source]').textContent, '未配置');
    mounted.dispose(); window.close();
  }
});

test('verify asks for a real verification and refreshes the card', async () => {
  const { window, root } = setup();
  const calls = [];
  let current = { ...base(), status: 'invalid', screen_name: null, session_source: undefined };
  const mounted = await mountTwitterSession(root, {
    twitterSessionStatus: async verify => {
      calls.push(['status', verify]);
      if (verify) current = base();
      return current;
    },
    ...dashboardApi(calls),
  });
  assert.equal(root.querySelector('[data-x-session-badge]').textContent, '失效');
  root.querySelector('[data-x-session-verify]').click();
  await flush();
  assert.deepEqual(calls.filter(([kind]) => kind === 'status'), [['status', false], ['status', true]]);
  assert.equal(root.querySelector('[data-x-session-badge]').textContent, '有效');
  assert.equal(root.querySelector('[data-x-session-account]').textContent, '@fixture_x · Fixture X');
  mounted.dispose(); window.close();
});

test('a completed Chrome login refreshes the session instead of querying balance', async () => {
  const { window, root } = setup();
  const calls = [];
  let current = { ...base(), status: 'unverified', screen_name: null, session_source: undefined };
  let finishLogin;
  const mounted = await mountTwitterSession(root, {
    twitterSessionStatus: async verify => { calls.push(['status', verify]); return current; },
    dashboardLogin: async provider => {
      calls.push(['login', provider]);
      await new Promise(resolve => { finishLogin = resolve; });
      return true;
    },
    dashboardLoginCancel: async () => {},
    balanceView: async () => assert.fail('X has no balance endpoint'),
  });
  root.querySelector('[data-dashboard-start]').click();
  await flush();
  assert.deepEqual(calls.filter(([kind]) => kind === 'login'), [['login', 'twitter']]);
  // The card refreshes only after the login has really completed.
  assert.equal(calls.filter(([kind]) => kind === 'status').length, 1);
  current = base();
  finishLogin(true);
  await flush();
  assert.equal(calls.filter(([kind]) => kind === 'status').length, 2);
  assert.equal(root.querySelector('[data-x-session-badge]').textContent, '有效');
  mounted.dispose(); window.close();
});

test('provider row subtitle shows the account only while the session is valid', async () => {
  const window = new Window();
  const root = window.document.createElement('main');
  window.document.body.append(root);
  const settings = { route: 'default', timeout: 60, disabled_sources: [], twitter_cookies_path: '~/.multi-search/twitter-cookies.json' };
  const status = { store: { state: 'present', saved_at: 1, error: '' }, effective_source: 'file', key_application_available: false };
  const mounted = await mountSources(root, {
    settingsView: async () => settings,
    credentialStatus: async () => status,
    twitterSessionStatus: async () => base(),
  });
  const row = root.querySelector('[data-source-row="twitter"]');
  assert.equal(row.querySelector('[data-row-status]').textContent, '@fixture_x · 有效');

  // Opening the provider mounts the same card; verification updates the list subtitle through it.
  row.querySelector('[data-pick]').click();
  await flush();
  const detail = row.querySelector('[data-source-detail]');
  assert.ok(detail.querySelector('[data-x-session]'));
  assert.equal(detail.querySelector('[data-x-session-badge]').textContent, '有效');
  mounted.dispose(); window.close();
});

test('invalid session keeps the existing Cookie subtitle', async () => {
  const window = new Window();
  const root = window.document.createElement('main');
  window.document.body.append(root);
  const mounted = await mountSources(root, {
    settingsView: async () => ({ route: 'default', timeout: 60, disabled_sources: [], twitter_cookies_path: 'C:/cookies.json' }),
    credentialStatus: async () => ({ store: { state: 'present', saved_at: 1, error: '' }, effective_source: 'file', key_application_available: false }),
    twitterSessionStatus: async () => ({ ...base(), status: 'invalid', screen_name: null }),
  });
  assert.equal(root.querySelector('[data-source-row="twitter"] [data-row-status]').textContent, 'Cookie 路径已配置');
  mounted.dispose(); window.close();
});

test('the IPC sends only the verification flag and validates the declared payload', async () => {
  const calls = [];
  const api = managementApi(async (command, args) => {
    calls.push([command, args]);
    return base();
  });
  const view = await api.twitterSessionStatus(true);
  assert.deepEqual(calls, [['twitter_session_status', { verify: true }]]);
  assert.equal(view.screen_name, 'fixture_x');
  await api.twitterSessionStatus();
  assert.deepEqual(calls[1], ['twitter_session_status', { verify: false }]);
  await assert.rejects(
    managementApi(async () => ({ ...base(), configured: 'yes' })).twitterSessionStatus(false),
    { code: 'INVALID_PAYLOAD' },
  );
});

test('the Chrome login copy for X names search and reading instead of quota', async () => {
  const window = new Window();
  const root = window.document.createElement('div');
  window.document.body.append(root);
  const mounted = await mountDashboardLogin(root, { dashboardLogin: async () => true, dashboardLoginCancel: async () => {} }, { source: 'twitter' });
  assert.equal(root.querySelector('.oauth-login-sub').textContent, '复用 Chrome 中已登录的 X 会话，用于搜索和读取帖子。');
  mounted.dispose(); window.close();
});
