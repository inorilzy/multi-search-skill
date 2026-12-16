import { ROUTES, SEARCH_SOURCES, sourceLabel, isAllowedSource, needsExplicitSearchSelection } from './catalog.js';
import { normalizeError, showError } from './api.js';
import { mountSearchFlow } from './search-flow.js';
import { createHistory } from './search-history.js';

const statusLabels = { ready: '可调用', missing: '未发现', not_executable: '不可执行', version_failed: '版本检查失败', unavailable: '不可用' };
const routeOptions = ROUTES.map(({ name, label }) => `<option value="${name}">${label} / ${name}</option>`).join('');
const sourceOptions = [
  '<option value="">按路由配置</option>',
  ...SEARCH_SOURCES.map(source => `<option value="${source.name}">${source.label}${needsExplicitSearchSelection(source.name) ? '（按需，可能计费）' : source.keyed ? '' : '（无需 API Key）'}</option>`),
].join('');
/** @param {any} root page container (untyped DOM queries, as in the other pages) @param {any} api @param {{ pollInterval?: number, signal?: AbortSignal, number?: string, storage?: any }} [options] */
export async function mountDiagnostics(root, api, { pollInterval = 150, signal, number = '01', storage } = {}) {
  root.innerHTML = `<section class="heading"><p class="eyebrow">${number} / LOCAL RUNTIME</p><h1 tabindex="-1">搜索，从本机开始。</h1><p>桌面应用只负责管理。搜索由独立 CLI 按需执行，关闭窗口后仍可使用。</p></section>
    <section class="runtime panel"><div class="section-title"><h2>CLI 概览</h2><button type="button" data-action="refresh">重新检测</button></div>
      <p class="note">测试搜索使用 <strong data-status="execution-cli">检测中</strong><span data-info="execution-cli"></span></p>
      <div class="discovery-grid"><article><span class="eyebrow">APP INVOCATION</span><h3>应用调用</h3><strong data-status="app">检测中</strong><p data-info="app"></p></article><article><span class="eyebrow">FRESH USER ENVIRONMENT</span><h3>用户命令发现</h3><strong data-status="user">检测中</strong><p data-info="user"></p></article></div>
      <p data-info="restart" class="note"></p><p data-info="error" role="alert"></p></section>
    <section class="panel test-search"><div class="section-title"><h2>一次测试搜索</h2><span class="eyebrow">ON DEMAND / NO SERVICE</span></div>
      <form data-search-form><label>搜索词<input data-field="query" required maxlength="2000" placeholder="例如：Python SQLite 缓存"></label>
      <div class="search-history" data-history hidden><span class="search-history-label" id="search-history-label">最近搜索</span><ul data-history-list aria-labelledby="search-history-label"></ul><button type="button" class="search-history-clear" data-action="history-clear">清空</button></div>
      <div class="search-options"><label>路由<select data-field="route">${routeOptions}</select></label><label>搜索源<select data-field="sources">${sourceOptions}</select></label><label>检索超时 / 秒<input data-field="timeout" required type="number" min="1" max="90" value="15"></label></div>
      <div class="run-controls"><button type="submit" data-action="search" class="primary" disabled>开始测试</button><button type="button" data-action="cancel" disabled>取消本次执行</button><strong data-status="execution" aria-live="polite">等待测试</strong></div></form>
      <p data-execution-error role="alert"></p><section data-flow class="search-flow" aria-label="搜索过程" hidden></section><div data-results class="search-results" tabindex="0" role="region" aria-label="搜索结果"><p class="search-results-empty">结果会显示在这里。</p></div></section>`;
  let appReady = false, activeId = null, timer = null, disposed = false, starting = false, cancelling = false, cancelIntent = false;
  // Cancel failures keep the execution id and mark the cancel as unconfirmed until a real terminal state arrives.
  // pollSeq invalidates polls that were already in flight when a cancel started.
  // cancelSeq does the same for cancel replies, so an older attempt cannot confirm or unlock a newer one.
  let cancelUnconfirmed = false, pollSeq = 0, cancelSeq = 0;
  // One search round at a time owns `starting` and `cancelIntent`. Each submit numbers itself, and a
  // round that ends releases those flags. runSeq only moves on when the next round starts, so the
  // cleanup of an older round can never run against a newer one and hand it back a stale flag.
  let runSeq = 0, ownerRun = null;
  function startRound() { runSeq += 1; ownerRun = runSeq; return runSeq; }
  // Retiring the current round releases the flags it held. finishRound is refused once a newer round
  // has been numbered; a late reply of the old round is also dropped by the activeId / pollSeq /
  // cancelSeq checks above.
  function finishRound(run) {
    if (run !== runSeq) return false;
    ownerRun = null; starting = false; cancelIntent = false;
    return true;
  }
  const UNCONFIRMED_NOTE = '执行可能仍在运行，可再次取消或等待状态更新；未重新开始搜索。';
  const search = root.querySelector('[data-action="search"]');
  const cancel = root.querySelector('[data-action="cancel"]');
  const executionError = root.querySelector('[data-execution-error]');
  const flow = mountSearchFlow(root.querySelector('[data-flow]'));
  // Storage is injectable for tests; the page falls back to no history when the webview has none.
  let historyStorage = storage;
  if (historyStorage === undefined) { try { historyStorage = root.ownerDocument.defaultView?.localStorage; } catch { historyStorage = null; } }
  const history = createHistory(historyStorage);
  let pendingHistory = null;
  const field = name => root.querySelector(`[data-field="${name}"]`);
  const routeField = field('route'), sourceField = field('sources'), timeoutField = field('timeout');
  let routeView = null, timeoutOverridden = false, checkingHistory = false, replay = false;
  let displayedHistory = [];
  const hasSettings = typeof api.settingsView === 'function';
  const selected = () => routeField.selectedIndex >= 0 && sourceField.selectedIndex >= 0;
  function destinations(route, sources) {
    if (!routeView || routeView.read_source === 'cli_env') return null;
    const members = sources.length ? sources : routeView.routes[route]?.sources;
    return members?.filter(name => !routeView.disabled_sources?.includes(name)) ?? null;
  }
  function syncTimeout() {
    if (timeoutOverridden || !routeView) return;
    const id = routeField.value;
    const seconds = routeView.effective_timeouts?.[id] ?? routeView.routes[id]?.timeout
      ?? (id === routeView.route ? routeView.effective_timeout : null);
    if (Number.isFinite(seconds)) timeoutField.value = String(seconds);
  }
  const editTimeout = () => { timeoutOverridden = timeoutField.value !== ''; };
  timeoutField.addEventListener('input', editTimeout);
  timeoutField.addEventListener('change', editTimeout);
  function confirmDestinations(message) {
    const names = sourceField.value ? [sourceField.value] : destinations(routeField.value, []);
    const preview = names ? `当前搜索源：${names.map(sourceLabel).join('、') || '无可用来源'}。` : '无法核对当前分组，请明确选择搜索源。';
    root.querySelector('[data-status="execution"]').textContent = '尚未发送';
    setExecutionError(`${message}${preview}确认后点击“开始测试”。`);
  }
  function selectionChanged() {
    if (replay && selected() && !starting && activeId === null) {
      confirmDestinations('');
      controls(false);
    }
  }
  routeField.addEventListener('change', () => { syncTimeout(); selectionChanged(); });
  sourceField.addEventListener('change', selectionChanged);
  function renderHistory(items = history.list()) {
    displayedHistory = items;
    const box = root.querySelector('[data-history]');
    const list = root.querySelector('[data-history-list]');
    list.replaceChildren();
    box.hidden = items.length === 0;
    items.forEach((item, index) => {
      const row = root.ownerDocument.createElement('li');
      const run = root.ownerDocument.createElement('button');
      run.type = 'button'; run.className = 'search-history-run'; run.dataset.historyIndex = String(index);
      run.textContent = item.query;
      const where = [item.route !== 'default' ? item.route : '', item.sources?.join('、')].filter(Boolean).join(' · ');
      if (where) { const tag = root.ownerDocument.createElement('small'); tag.textContent = where; run.append(tag); }
      run.title = `再搜一次：${item.query}${where ? `（${where}）` : ''}`;
      const remove = root.ownerDocument.createElement('button');
      remove.type = 'button'; remove.className = 'search-history-remove'; remove.dataset.historyRemove = String(index);
      remove.textContent = '×';
      remove.setAttribute('aria-label', `删除历史：${item.query}`);
      row.append(run, remove);
      list.append(row);
    });
    for (const button of list.querySelectorAll('.search-history-run')) {
      button.disabled = !appReady || activeId !== null || starting || cancelling || checkingHistory;
    }
  }
  renderHistory();
  root.querySelector('[data-history]').addEventListener('click', async event => {
    const target = event.target.closest('button');
    if (!target) return;
    if (target.dataset.action === 'history-clear') {
      pendingHistory = null;
      renderHistory(history.clear());
      return;
    }
    if (target.dataset.historyRemove !== undefined) { renderHistory(history.remove(Number(target.dataset.historyRemove))); return; }
    // Use the displayed row even if another window has reordered local storage.
    const item = displayedHistory[Number(target.dataset.historyIndex)];
    if (!item || activeId !== null || starting || cancelling || checkingHistory || !appReady) return;
    replay = true;
    field('query').value = item.query;
    if (hasSettings) {
      // Settings may have changed while this page was open. No submit (even Enter)
      // or input change may race the fresh snapshot.
      checkingHistory = true;
      controls(false);
      await loadRoutes();
      if (disposed) return;
      checkingHistory = false;
    }
    const knownRoute = [...routeField.options].some(option => option.value === item.route);
    const knownSource = item.sources && item.sources.length <= 1 && item.sources.every(name =>
      [...sourceField.options].some(option => option.value === name && !option.disabled));
    const current = knownRoute && knownSource ? destinations(item.route, item.sources) : null;
    if (!current?.length || !current.every(isAllowedSource)) {
      // A blank selector requires an explicit choice, including to reselect the
      // previous default. Never leave an unrelated valid target ready for Enter.
      const verified = routeView && routeView.read_source !== 'cli_env';
      if (verified && knownRoute && !knownSource) routeField.value = item.route;
      else routeField.selectedIndex = -1;
      sourceField.selectedIndex = verified && knownSource && !item.sources.length ? 0 : -1;
      timeoutOverridden = false;
      syncTimeout();
      root.querySelector('[data-status="execution"]').textContent = '尚未发送';
      const reason = !verified ? '无法核对当前配置' : !knownRoute ? '原路由已不存在' : '原搜索源不可用';
      const missing = [routeField.selectedIndex < 0 && '路由', sourceField.selectedIndex < 0 && '搜索源'].filter(Boolean);
      setExecutionError(`${reason}，请重新选择${missing.join('和')}。`);
      controls(false);
      (routeField.selectedIndex < 0 ? routeField : sourceField).focus();
      return;
    }
    routeField.value = item.route;
    sourceField.value = item.sources.join(',');
    timeoutOverridden = item.timeoutOverridden && item.timeout !== null;
    if (timeoutOverridden) timeoutField.value = String(item.timeout);
    else syncTimeout();
    controls(false);
    const previous = item.destinations ?? (item.sources.length ? item.sources : null);
    if (!previous || previous.length !== current.length || current.some(name => !previous.includes(name))) {
      confirmDestinations(previous ? '搜索源已变化。' : '历史记录未确认当时的搜索源。');
      return;
    }
    root.querySelector('[data-search-form]').requestSubmit();
  });
  function controls(running) {
    const locked = running || !appReady || cancelling || checkingHistory;
    search.disabled = locked || !selected();
    cancel.disabled = !running || cancelling;
    root.querySelector('[data-action="refresh"]').disabled = running || checkingHistory;
    for (const input of [routeField, sourceField, timeoutField, field('query')]) input.disabled = checkingHistory;
    for (const button of root.querySelectorAll('.search-history-run')) button.disabled = locked;
  }
  function setExecutionError(message) { executionError.textContent = message; }
  const statusLabel = (labels, value) => labels[value] || `未知状态（${value ?? '无'}）`;
  // Results are a readable list. Provider text is set with textContent/createElement only; the
  // machine payload stays available in a collapsed details block for support.
  function renderResults(payload) {
    const container = root.querySelector('[data-results]');
    container.replaceChildren();
    if (!payload || typeof payload !== 'object') {
      const empty = root.ownerDocument.createElement('p');
      empty.className = 'search-results-empty';
      empty.textContent = '结果会显示在这里。';
      container.append(empty);
      return;
    }
    const results = Array.isArray(payload.results) ? payload.results : [];
    const errors = Array.isArray(payload.errors) ? payload.errors : [];
    if (!results.length && !errors.length) {
      const empty = root.ownerDocument.createElement('p');
      empty.className = 'search-results-empty';
      empty.textContent = '本次搜索没有结果。';
      container.append(empty);
    }
    if (results.length) {
      const list = root.ownerDocument.createElement('ol');
      list.className = 'search-result-list';
      for (const item of results) {
        const row = root.ownerDocument.createElement('li');
        const title = root.ownerDocument.createElement('strong');
        title.textContent = item?.title || '(无标题)';
        row.append(title);
        if (typeof item?.url === 'string' && /^https?:\/\//i.test(item.url)) {
          const link = root.ownerDocument.createElement('a');
          link.href = item.url;
          link.textContent = item.url;
          link.rel = 'noreferrer noopener';
          link.target = '_blank';
          row.append(' ', link);
        }
        if (item?.snippet) {
          const snippet = root.ownerDocument.createElement('p');
          snippet.textContent = item.snippet;
          row.append(snippet);
        }
        if (item?.source) {
          const source = root.ownerDocument.createElement('span');
          source.className = 'search-result-source';
          source.textContent = item.source;
          row.append(source);
        }
        list.append(row);
      }
      container.append(list);
    }
    if (errors.length) {
      const list = root.ownerDocument.createElement('ul');
      list.className = 'search-error-list';
      for (const item of errors) {
        const row = root.ownerDocument.createElement('li');
        const source = item?.source ? `${item.source}：` : '';
        row.textContent = `${source}${item?.error || '来源失败'}`;
        list.append(row);
      }
      container.append(list);
    }
    if (payload.answer) {
      const answer = root.ownerDocument.createElement('p');
      answer.className = 'search-answer';
      answer.textContent = String(payload.answer);
      container.append(answer);
    }
    {
      const details = root.ownerDocument.createElement('details');
      details.className = 'search-raw';
      const summary = root.ownerDocument.createElement('summary');
      summary.textContent = '原始 JSON';
      const pre = root.ownerDocument.createElement('pre');
      pre.textContent = JSON.stringify(payload, null, 2);
      details.append(summary, pre);
      container.append(details);
    }
  }
  function renderExecution(status) {
    const labels = { running: '正在执行', success: '搜索成功', empty: '没有结果', partial: '部分来源失败', failed: '执行失败', cancelled: '已取消', timed_out: '执行超时' };
    if (status.status !== 'running') cancelUnconfirmed = false;
    root.querySelector('[data-status="execution"]').textContent = cancelUnconfirmed ? '取消未确认' : statusLabel(labels, status.status);
    setExecutionError(cancelUnconfirmed ? `取消未确认，${UNCONFIRMED_NOTE}` : (status.error || ''));
    if (status.payload) renderResults(status.payload);
    // An older CLI sends no progress; the diagram then stays hidden.
    flow.update(Array.isArray(status.progress) ? status.progress : [], status.status === 'running');
    controls(status.status === 'running');
  }
  function rememberTerminal(status) {
    const entry = pendingHistory;
    if (!entry || status.status === 'running') return;
    pendingHistory = null;
    // A route preview can be stale. Only the CLI's own terminal plan or an
    // explicit user selection may attest to this history entry's destinations.
    const reported = status.payload?.diagnostics?.active_sources;
    const names = Array.isArray(reported) && reported.every(name => typeof name === 'string' && isAllowedSource(name));
    const destinations = names ? [...new Set(reported)] : (entry.sources.length ? entry.sources : null);
    renderHistory(history.add({ ...entry, destinations }));
  }
  async function poll(id = activeId, run = ownerRun) {
    if (disposed || id === null || id !== activeId) return;
    const seq = pollSeq;
    try {
      const state = await api.poll(id);
      if (disposed || activeId !== id || seq !== pollSeq) return;
      rememberTerminal(state);
      renderExecution(state);
      if (state.status === 'running') timer = setTimeout(() => void poll(id, run), pollInterval); else activeId = null;
    } catch (error) {
      if (!disposed && activeId === id && seq === pollSeq) {
        showError(executionError, error, '无法读取执行状态，请稍后重试或取消本次执行。');
        cancel.disabled = false;
      }
    }
  }
  // A cancel click while `start` is still pending is recorded, not dropped. The execution id is
  // unknown until start returns, so the submit handler cancels that id as soon as it arrives.
  function requestCancel() {
    if (disposed || cancelling) return;
    if (activeId === null) {
      if (!starting || cancelIntent) return;
      cancelIntent = true;
      cancel.disabled = true;
      search.disabled = true;
      root.querySelector('[data-status="execution"]').textContent = '等待启动完成后取消';
      return;
    }
    void sendCancel(activeId, ownerRun);
  }
  async function sendCancel(id, run = ownerRun) {
    cancelling = true;
    pollSeq += 1;
    const seq = cancelSeq += 1;
    root.querySelector('[data-status="execution"]').textContent = '正在取消';
    clearTimeout(timer);
    cancel.disabled = true;
    search.disabled = true;
    try {
      const state = await api.cancel(id);
      if (disposed || seq !== cancelSeq) return;
      // A late response belongs to the execution the user just left behind.
      if (activeId !== id) return;
      activeId = null;
      finishRound(run);
      rememberTerminal(state);
      renderExecution(state);
    } catch (error) {
      if (disposed || seq !== cancelSeq) return;
      // The backend may still run this execution, so keep its id: search stays blocked, cancel can be
      // retried, and polling resumes to pick up the real terminal state.
      if (activeId !== id) return;
      cancelUnconfirmed = true;
      const reason = showError(executionError, error, '取消请求失败。').message;
      root.querySelector('[data-status="execution"]').textContent = '取消未确认';
      setExecutionError(`取消未确认：${reason}。${UNCONFIRMED_NOTE}`);
      timer = setTimeout(() => void poll(id, run), pollInterval);
    } finally {
      if (!disposed && seq === cancelSeq) {
        cancelling = false;
        controls(activeId !== null);
      }
    }
  }
  root.querySelector('[data-search-form]').addEventListener('submit', async event => {
    event.preventDefault(); if (!appReady || activeId !== null || starting || cancelling || checkingHistory || !selected()) return;
    const options = { query: field('query').value, route: routeField.value, sources: sourceField.value ? [sourceField.value] : [], timeout: Number(timeoutField.value) };
    const targets = destinations(options.route, options.sources);
    if (replay && !options.sources.length && !targets?.length) {
      confirmDestinations('');
      return;
    }
    // Pin reviewed history sources so the CLI cannot expand a different group after
    // another process edits it. Store the group selection separately in history.
    const request = replay && !options.sources.length ? { ...options, sources: targets } : options;
    const run = startRound();
    pendingHistory = { ...options, timeoutOverridden };
    starting = true; cancelIntent = false; cancelUnconfirmed = false; controls(true); root.querySelector('[data-results]').textContent = ''; flow.reset();
    renderExecution({ status: 'running' });
    try {
      const id = await api.start(request);
      if (disposed) { await Promise.resolve(api.cancel(id)).catch(() => {}); return; }
      replay = false;
      activeId = id;
      if (cancelIntent) {
        // The user already clicked cancel: cancel this execution before showing it as running.
        cancelIntent = false;
        starting = false;
        await sendCancel(id, run);
        return;
      }
      await poll(id, run);
    } catch (error) {
      if (disposed) return;
      activeId = null;
      pendingHistory = null;
      renderExecution({ status: 'failed', error: `${showError(executionError, error, '启动失败，请检查 CLI 与搜索参数后重试。').message}` });
    } finally { if (run === runSeq) { starting = false; cancelIntent = false; } }
  });
  cancel.addEventListener('click', () => { void requestCancel(); });
  async function detect() {
    const button = root.querySelector('[data-action="refresh"]'); button.disabled = true;
    try {
      const status = await api.detect();
      if (disposed) return;
      // Ready means exactly what the backend will run: the managed install first, then PATH.
      const execution = status.execution || { status: 'missing' };
      const app = status.app ?? { status: 'unavailable' };
      const user = status.user ?? { status: 'unavailable' };
      appReady = execution.status === 'ready'; controls(activeId !== null);
      root.querySelector('[data-status="execution-cli"]').textContent = execution.status === 'ready'
        ? (status.managed ? '受管安装的 CLI' : 'PATH 中发现的 CLI')
        : `无可用 CLI（${statusLabel(statusLabels, execution.status)}）`;
      root.querySelector('[data-info="execution-cli"]').textContent = execution.path ? `：${execution.path}` : '';
      for (const [scope, row] of [['app', app], ['user', user]]) {
        root.querySelector(`[data-status="${scope}"]`).textContent = statusLabel(statusLabels, row.status);
        root.querySelector(`[data-status="${scope}"]`).dataset.kind = row.status;
        root.querySelector(`[data-info="${scope}"]`).textContent = [row.version && `v${row.version}`, row.path, row.reason].filter(Boolean).join('\n');
      }
      const reasons = [app.status, user.status];
      root.querySelector('[data-info="restart"]').textContent = status.restart_required
        ? '用户环境已可发现 CLI；本次测试可直接使用新路径。应用继承的旧 PATH 未改变，请重启终端或 Agent 宿主。'
        : reasons.includes('version_failed')
          ? '已找到 CLI，但版本检测未通过。请更新 CLI 后点击“重新检测”；已有 uv 安装需通过 uv 更新，桌面安装不会覆盖它。'
          : reasons.includes('not_executable') || reasons.includes('unavailable')
            ? 'CLI 未通过执行检测。请先按上方原因检查文件权限或运行时，或在“安装”页重新安装受管 CLI，再重新检测。'
            : user.status === 'missing'
              ? '用户环境未发现 CLI。请检查用户 PATH；更新后重启终端或 Agent 宿主。'
              : '新终端可以发现 CLI。已打开的终端或 Agent 宿主如仍不可用，请重启后重试。';
      root.querySelector('[data-info="error"]').textContent = '';
    } catch (error) {
      if (disposed) return;
      appReady = false; controls(false);
      showError(root.querySelector('[data-info="error"]'), error, '检测失败，请重新检测。');
    } finally { if (!disposed) button.disabled = false; }
  }
  // Route groups are configurable (settings page owns them), so the test search offers exactly the
  // configured routes when a snapshot is readable. A settings failure keeps the catalog defaults
  // instead of blocking a test search.
  async function loadRoutes() {
    if (!hasSettings) return;
    routeView = null;
    try {
      const view = await api.settingsView();
      if (disposed || !view?.routes || view.status === 'config_unreadable') return;
      const entries = Object.entries(view.routes);
      if (!entries.length) return;
      routeField.replaceChildren();
      for (const [id, route] of entries) {
        const option = root.ownerDocument.createElement('option');
        option.value = id;
        option.textContent = `${route.label} / ${id}`;
        routeField.append(option);
      }
      routeField.value = view.route;
      routeView = view;
      for (const option of sourceField.options) {
        option.disabled = !!view.disabled_sources?.includes(option.value);
      }
      if (!checkingHistory) syncTimeout();
    } catch { /* catalog defaults stay in place */ }
  }
  await loadRoutes();
  root.querySelector('[data-action="refresh"]').addEventListener('click', detect);
  function dispose() {
    if (disposed) return;
    disposed = true;
    clearTimeout(timer);
    flow.dispose();
    const id = activeId;
    activeId = null;
    signal?.removeEventListener('abort', dispose);
    // A user cancel already in flight for this id owns the cancel: sending another would duplicate it.
    if (id !== null && !cancelling) {
      try { Promise.resolve(api.cancel(id)).catch(() => {}); } catch { /* page is already gone */ }
    }
  }
  signal?.addEventListener('abort', dispose, { once: true });
  await detect();
  return { dispose };
}
