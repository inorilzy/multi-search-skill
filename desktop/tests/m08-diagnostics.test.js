import test from 'node:test';
import assert from 'node:assert/strict';
import { Window } from 'happy-dom';
import { mountDiagnostics } from '../ui/diagnostics.js';

test('M08: diagnostics clarifies that timeout controls the search stage while total execution covers rerank, fetch, and startup', async () => {
  const window = new Window();
  const root = window.document.createElement('main');
  window.document.body.append(root);
  const starts = [];
  const api = {
    detect: async () => ({ app: { status: 'ready' }, user: { status: 'ready' }, execution: { status: 'ready' } }),
    start: async options => { starts.push(options); return 1; },
    poll: async () => ({ id: 1, status: 'success', payload: { results: [], errors: [] }, error: '' }),
  };
  const page = await mountDiagnostics(root, api, { pollInterval: 1 });
  const timeoutInput = root.querySelector('[data-field="timeout"]');
  assert.match(timeoutInput.closest('label').textContent, /搜索超时/);
  const note = root.querySelector('[data-info="timeout-note"]');
  assert.ok(note, 'timeout explanation note is shown');
  assert.match(note.textContent, /重排/);
  assert.match(note.textContent, /正文抓取/);
  assert.match(note.textContent, /启动开销/);
  root.querySelector('[data-field="query"]').value = 'm08-ui';
  timeoutInput.value = '20';
  root.querySelector('[data-action="search"]').click();
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(starts.length, 1);
  assert.equal(starts[0].timeout, 20);
  page.dispose();
  window.close();
});
