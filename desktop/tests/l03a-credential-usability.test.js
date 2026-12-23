// L03a: a credential's source and its usability are separate; an invalid entry is never "configured".
import test from 'node:test';
import assert from 'node:assert/strict';
import { Window } from 'happy-dom';
import { check } from '../ui/payloads.js';
import { mountCredentialBody } from '../ui/credentials.js';
import { credentialStateOf, mountScrape } from '../ui/scrape.js';
import { mountSources } from '../ui/sources.js';

const view = (effective_source, state, extra = {}) => ({
  source: 'tavily', store: { state, saved_at: state === 'present' ? 1 : null, error: '' }, effective_source,
  key_application_available: false, key_application_open_supported: true, ...extra,
});
const brokenFile = view('file', 'unreadable', { usable: false, env_var: '', file_key_count: 1 });
const envOverride = view('env', 'unreadable', { usable: true, env_var: 'TAVILY_API_KEY', file_key_count: 1 });

function setup() {
  const window = new Window();
  const root = window.document.createElement('main');
  window.document.body.append(root);
  return { window, root };
}

test('the payload check accepts the usable flag, old payloads without it, and nothing but a boolean', () => {
  assert.equal(check('CredentialOverview', brokenFile), null);
  assert.equal(check('CredentialOverview', view('file', 'present')), null);
  assert.match(check('CredentialOverview', { ...brokenFile, usable: 'no' }), /"usable" expected bo/);
  assert.match(check('CredentialOverview', { ...brokenFile, usable: null }), /"usable" expected bo/);
});

test('scrape state separates an unusable source from a missing one and keeps legacy answers', () => {
  for (const [payload, expected] of [
    [brokenFile, 'unusable'],
    [view('env', 'present', { usable: false }), 'unusable'],
    [envOverride, 'present'],
    [view('file', 'present', { usable: true }), 'present'],
    [view('none', 'absent', { usable: false }), 'absent'],
    // Older payloads: no flag, including the retired source names.
    [view('file', 'present'), 'present'],
    [view('credential_store', 'present'), 'present'],
    [view('unavailable', 'present'), 'unreadable'],
    [view('future_store', 'present'), 'unknown'],
  ]) assert.equal(credentialStateOf(payload), expected, JSON.stringify(payload));
});

test('the scrape chain marks an unusable key and refuses a chain that has nothing else', async () => {
  for (const [payload, label, blocked] of [[brokenFile, 'Key 无效', true], [envOverride, 'Key 已配置', false]]) {
    const { window, root } = setup();
    await mountScrape(root, {
      settingsView: async () => ({
        status: 'ok', scrape_backends: ['tavily'], builtin_scrape_backends: ['tavily'], scrape_backends_invalid: false,
        scrape_backend_options: [{ name: 'tavily', label: 'Tavily' }], scrape_backend_timeout: 20,
      }),
      scrapeMemoryView: async () => ({ available: true, path: null, reason: '', rows: [] }),
      credentialStatus: async () => payload,
    });
    assert.equal(root.querySelector('[data-chain-row="tavily"] .scrape-backend-state').textContent, label);
    assert.equal(root.querySelector('[data-action="save"]').disabled, blocked);
    assert.equal(/Tavily 缺少可用 Key/.test(root.querySelector('[data-info="chain-warning"]').textContent), blocked);
    window.close();
  }
});

test('the provider list names the source of an unusable key without counting it as configured', async () => {
  for (const [payload, kind, label, count] of [
    [brokenFile, 'error', 'Key 文件中没有可用 Key', '无可用 Key'],
    [view('env', 'absent', { usable: false, env_var: 'TAVILY_API_KEY', file_key_count: 0 }), 'error', '环境变量中的 Key 无效', '1 个 Key'],
    [envOverride, 'configured', '环境变量生效', '2 个 Key'],
    [view('file', 'present', { file_key_count: 1 }), 'configured', 'Key 文件生效', '1 个 Key'],
  ]) {
    const { window, root } = setup();
    const page = await mountSources(root, {
      settingsView: async () => ({ route: 'default', timeout: 60, disabled_sources: [], twitter_cookies_path: null }),
      credentialStatus: async source => source === 'tavily' ? payload : view('none', 'absent', { usable: false }),
    });
    const row = root.querySelector('[data-source-row="tavily"]');
    const state = row.querySelector('[data-row-status]');
    assert.deepEqual([state.dataset.kind, state.textContent], [kind, label]);
    assert.equal(row.querySelector('[data-key-count]').textContent, count);
    // happy-dom renders a numeric 0 as empty text.
    assert.equal(Number(root.querySelector('[data-stat="configured"]').textContent), kind === 'configured' ? 1 : 0);
    assert.equal(/已配置/.test(row.querySelector('[data-key-summary-text]').textContent), kind === 'configured');
    page.dispose();
    window.close();
  }
});

test('the editor shows the file as source but says it holds no usable key', async () => {
  const { window, root } = setup();
  const editor = await mountCredentialBody(root, {
    credentialStatus: async () => brokenFile,
    credentialRead: async () => { throw new Error('已保存的 Key 格式无法识别'); },
  }, { source: 'tavily' });
  assert.equal(root.querySelector('[data-status="source"]').textContent, 'Key 文件（~/.multi-search/keys.json），没有可用 Key');
  assert.equal(root.querySelector('[data-status="store"]').textContent, '已保存条目格式无法识别');
  editor.dispose();
  window.close();
});
