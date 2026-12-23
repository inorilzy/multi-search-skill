import test from 'node:test';
import assert from 'node:assert/strict';
import { Window } from 'happy-dom';
import { mountDiagnostics } from '../ui/diagnostics.js';

// Same fields as the CLI search hit built in multi_search_mcp/search/candidate.py.
function hit(id, fields = {}) {
  const url = `https://example.invalid/${id}`;
  return {
    source_id: id, title: `Title ${id}`, url, canonical_url: url, content: `摘要 ${id}`, content_kind: 'snippet',
    published_at: null, source: 'brave', providers: ['brave'], provider_ranks: [{ provider: 'brave', rank: 1 }],
    rrf_score: 0.01, body_available: false, content_ref: id, untrusted_content: true, relevance_score: null, ...fields,
  };
}

async function render(t, payload) {
  const window = new Window();
  const root = window.document.createElement('main');
  window.document.body.append(root);
  const ready = { status: 'ready' };
  const page = await mountDiagnostics(root, {
    detect: async () => ({ app: ready, user: ready, execution: ready }),
    start: async () => 1,
    poll: async () => ({ id: 1, status: 'success', payload, error: '' }),
  }, { pollInterval: 1 });
  t.after(() => { page.dispose(); window.close(); });
  root.querySelector('[data-field="query"]').value = 'l02';
  root.querySelector('[data-action="search"]').click();
  await new Promise(resolve => setTimeout(resolve, 10));
  return [...root.querySelectorAll('.search-result-list li')];
}
const summaries = row => [...row.querySelectorAll('p')].map(p => p.textContent);

test('L02: the CLI content field is shown as the summary and wins over the older snippet', async t => {
  const rows = await render(t, { results: [hit('a'), hit('b', { snippet: '旧摘要' })], errors: [] });
  assert.deepEqual(rows.map(summaries), [['摘要 a'], ['摘要 b']]);
});

test('L02: an older payload, or a blank content, falls back to snippet', async t => {
  const rows = await render(t, {
    results: [
      { title: 'old', url: 'https://example.invalid/old', snippet: '旧摘要', source: 'exa' },
      hit('blank', { content: ' \n', snippet: '备用摘要' }),
    ],
    errors: [],
  });
  assert.deepEqual(rows.map(summaries), [['旧摘要'], ['备用摘要']]);
});

test('L02: a missing summary stays empty and never borrows a page body or another result', async t => {
  const rows = await render(t, {
    results: [
      hit('a'),
      hit('empty', { content: '', body_available: true }),
      hit('null', { content: null }),
      hit('object', { content: { text: 'x' } }),
      null,
      hit('z'),
    ],
    scrapes: [{ source_id: 'empty', markdown: '正文全文' }, { source_id: 'a', markdown: '另一篇正文' }],
    errors: [],
  });
  assert.deepEqual(rows.map(summaries), [['摘要 a'], [], [], [], [], ['摘要 z']]);
  assert.ok(rows.every(row => !row.textContent.includes('正文')));
});

test('L02: special characters in either field are rendered as plain text', async t => {
  const text = '<img src=x onerror=attack()> <script>attack()</script> &amp; "引号" \u2028 😀\n第二行';
  const rows = await render(t, { results: [hit('a', { content: text }), { title: 'old', snippet: text }], errors: [] });
  for (const row of rows) {
    assert.deepEqual(summaries(row), [text]);
    assert.equal(row.querySelector('p').children.length, 0);
    assert.equal(row.querySelector('img, script'), null);
  }
});
