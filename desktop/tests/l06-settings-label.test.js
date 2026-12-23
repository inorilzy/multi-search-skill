import test from 'node:test';
import assert from 'node:assert/strict';
import { Window } from 'happy-dom';
import { mountSearchFlow } from '../ui/search-flow.js';
import { pages } from '../ui/pages.js';

test('L06c: the per-site limit hint names the search settings page as the sidebar does, without a number', t => {
  const window = new Window();
  const host = window.document.createElement('section');
  window.document.body.append(host);
  const flow = mountSearchFlow(host, { reducedMotion: () => true });
  t.after(() => { flow.dispose(); window.close(); });
  flow.update([
    { event: 'query_plan', t_ms: 0, primary_query: 'l06', executed_queries: ['l06'] },
    { event: 'rerank', t_ms: 10, elapsed_ms: 5, mode_used: 'rrf_model', model: 'm', candidate_count: 1, scored_count: 1,
      moves: [{ key: 'a', rrf_rank: 1, rank: 1, relevance_score: 0.9, title: 'A', url: 'https://a.example/' }] },
    { event: 'final_order', t_ms: 11, keys: ['a'], max_results_per_site: 3 },
    { event: 'search_response', t_ms: 12, outcome: 'success', result_count: 1 },
  ], false);
  const hint = host.querySelector('.flow-rerank-cap').textContent;
  const named = hint.match(/上限可在「([^」]+)」里调整。$/)?.[1];
  assert.equal(named, pages.find(page => page.id === 'settings').label);
});
