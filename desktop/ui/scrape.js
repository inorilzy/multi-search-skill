import { confirmInline, pageRoot, disposePage } from './dom.js';
import { showError } from './api.js';
import { toMessage } from './errors.js';
import { createChainSorter } from './scrape-sort.js';
// 抓取设置：持久化 fallback 链（settings JSON 的 scrape_backends）与站点记忆只读/写操作。
// 后端列表由 SettingsView.scrape_backend_options 提供，页面不复制后端表。

const cloneChain = chain => (chain || []).map(String);


// Mirrors Python ScrapeBackendSpec.key_required, NOT search-provider key requirements.
// Jina and Firecrawl can scrape anonymously. Runtime cooldown is not a config error.
// 只能用 Key 的通道，以及它们对应的凭据源（Key 通道读同一个服务商的 Key）。
const REQUIRED_KEY_BACKENDS = ['jina_key', 'exa', 'tavily', 'firecrawl_key'];
const CHANNEL_PROVIDER = { jina_key: 'jina', jina_anon: 'jina', exa: 'exa', tavily: 'tavily', firecrawl_key: 'firecrawl', firecrawl_anon: 'firecrawl' };
const providerOf = name => CHANNEL_PROVIDER[name] || name;
// 旧版本按服务商记下的站点记忆行（拆分通道之前），仍按服务商显示。
const LEGACY_LABELS = { jina: 'Jina Reader（旧记录）', firecrawl: 'Firecrawl（旧记录）' };

// Core's effective_source says where the key comes from, `usable` whether that source holds a
// valid key (absent in older payloads, which keep the source-only answer). `env` is Core's highest
// priority, so a set variable counts as usable even when the store is empty, unsupported
// or unreadable. Payloads without the field keep the legacy local answer. An unavailable
// source stays unavailable (fail-closed), and a source this page does not recognize stays
// unconfirmed instead of being reported as configured.
export function credentialStateOf(view) {
  switch (view.effective_source) {
    // Configured: Core's environment variable, the credential store entry, the legacy
    // file, or the local-only `sqlite` answer.
    case 'env':
    case 'credential_store':
    case 'file':
    case 'sqlite':
      return view.usable === false ? 'unusable' : 'present';
    // Core found no key from any source.
    case 'none':
      return 'absent';
    // Core selected a source that cannot be used. An existing store entry does not make it usable.
    case 'unavailable':
      return 'unreadable';
    case undefined:
    case null:
    case '':
      return view.store.state;
    default:
      return 'unknown';
  }
}

/**
 * @param {any} root
 * @param {any} api
 * @param {{ number?: string, setLeaveGuard?: (guard: (proceed: () => void, trigger: HTMLElement | null) => boolean) => void }} [options]
 */
export async function mountScrape(root, api, { number = '06', setLeaveGuard } = {}) {
  root = pageRoot(root);
  const doc = root.ownerDocument;
  root.classList.add('settings-page', 'scrape-page');
  root.innerHTML = `<section class="heading settings-head scrape-page-head"><div><p class="eyebrow">${number} / SCRAPING</p><h1 tabindex="-1">抓取设置</h1><p>拖动左侧手柄即可调整抓取顺序，改动保存后才会生效。</p></div><button type="button" data-action="refresh-chain">刷新</button></section>
    <form data-scrape-form>
      <section class="panel scrape-chain-panel"><div class="section-title"><div><p class="eyebrow">SCRAPE CHAIN</p><h2>抓取优先级</h2></div><span class="scrape-count" data-chain-count></span><span class="draft-badge" data-dirty hidden>有未保存修改</span></div>
        <p class="route-help scrape-intro">按顺序尝试，成功后即停止。拖动左侧手柄调整优先级。</p>
        <details class="config-details"><summary>说明</summary><p class="route-help">按顺序尝试，第一个失败才用下一个；最后一个也失败时返回错误。这份顺序只对通用网页抓取生效；Twitter/X 按域名固定使用专用抓取器，不受影响。</p></details>
        <p class="sr-only" id="scrape-sort-instructions" data-sort-instructions>聚焦手柄后按空格或回车拿起，方向键或 Home / End 调整顺序，回车放下，Escape 取消。</p>
        <p class="sr-only" role="status" aria-live="polite" data-sort-status></p>
        <p class="error-message settings-warning scrape-notice" data-info="chain-warning" data-kind="warning" hidden></p>
        <p class="error-message settings-warning scrape-notice" data-info="saved-chain-warning" data-kind="warning" hidden></p>
        <p data-info="error" class="error-message"></p>
        <div data-chain-list class="route-list scrape-sort-list" role="list" aria-label="抓取后端顺序"></div>
        <div class="scrape-empty" data-info="chain-empty" hidden><p>全部后端已停用，至少保留一个后端才能保存。从下方把后端加回链尾。</p></div>
        <div class="scrape-disabled scrape-inactive"><p class="route-help scrape-inactive-title">未启用（点击加入链尾）：</p><div class="route-chips" data-chain-inactive></div></div>
        <div class="run-controls scrape-chain-actions"><button type="button" data-action="restore-chain">恢复默认顺序</button><div data-restore-confirm></div></div>
      </section>
      <div class="settings-savebar scrape-savebar"><div class="scrape-save-copy"><strong class="status-text" data-status="save" aria-live="polite"></strong><small class="status-text" data-status="draft">尚未读取设置</small></div><button type="submit" class="primary" data-action="save" disabled>保存抓取设置</button></div>
    </form>

    <section class="panel scrape-timeout-panel"><div class="section-title"><div><p class="eyebrow">TIMEOUT</p><h2>单个后端时限</h2></div></div>
      <p class="route-help">一个后端一次调用最多等多少秒，超时就换下一个后端，避免一个卡住的后端用完整个页面的抓取时间。默认 10 秒；整次搜索的抓取总时限不变。</p>
      <div class="run-controls"><label>秒数<input data-field="backend-timeout" type="number" step="1" inputmode="numeric" disabled></label><button type="button" data-action="save-backend-timeout" disabled>保存时限</button></div>
      <p class="note" data-status="backend-timeout" role="status"></p>
      <p class="error-message" data-info="backend-timeout-error"></p>
    </section>

    <section class="panel scrape-memory-panel"><div class="section-title"><div><p class="eyebrow">SITE MEMORY</p><h2>站点记忆</h2></div><div class="route-actions"><button type="button" data-action="refresh-memory">刷新</button></div></div>
      <p class="route-help">记录每个站点上各后端的成功/失败、冷却与手动偏好。手动固定的后端会排到该站点最前；自动冷却只会让失败后端靠后。</p>
      <p data-info="memory-error" class="error-message"></p>
      <div class="scrape-memory-toolbar"><label>筛选站点<input data-field="site-filter" type="search" autocomplete="off" spellcheck="false" placeholder="输入域名子串，例如 github"></label></div>
      <div data-memory-table class="scrape-table" aria-label="站点抓取记忆"></div>
      <p class="sources-empty" data-memory-empty hidden>还没有抓取记录，执行几次搜索或抓取后这里会出现数据。</p>
    </section>`;

  const q = selector => root.querySelector(selector);
  const text = (selector, value) => { const node = q(selector); if (node) node.textContent = value; };
  let loadedView = null;
  let credentialStates = new Map();
  let chain = [];
  let builtinChain = [];
  let options = new Map();
  let optionOrder = [];
  let dirty = false;
  let chainReadOnly = true;
  let saving = false;
  let refreshing = false;
  let refreshTicket = 0;
  let disposed = false;
  let memory = { available: false, path: null, reason: '', rows: [] };
  let memoryBusy = false;
  let memoryError = '';
  let filter = '';
  let confirmState = null; // { kind: 'pin'|'reset', site, scraper, token }
  let sorter = null;
  let timeoutBusy = false;
  let timeoutBounds = [1, 60];

  const labelOf = name => options.get(name) || LEGACY_LABELS[name] || name;
  const PROVIDER_MARKS = { jina: 'J', exa: 'E', tavily: 'T', firecrawl: 'F' };
  const providerMark = name => PROVIDER_MARKS[providerOf(name)] || (labelOf(name).trim()[0] || name[0] || '?').toUpperCase();

  function announceSort(message) {
    const node = q('[data-sort-status]');
    if (node) node.textContent = message;
  }

  function chainKeyState(name) {
    if (!REQUIRED_KEY_BACKENDS.includes(name)) {
      return { kind: 'ready', text: '可匿名使用' };
    }
    const state = credentialStates.get(providerOf(name));
    if (state === 'present') return { kind: 'ready', text: 'Key 已配置' };
    if (state === 'unusable') return { kind: 'warning', text: 'Key 无效' };
    if (state === 'absent' || state === 'unreadable') return { kind: 'warning', text: '待配置 Key' };
    return { kind: 'unknown', text: '状态待确认' };
  }

  function setEnabled(enabled) {
    // 链内行与加入链尾按钮的禁用由 chainReadOnly 通过 renderChain 派生；
    // 这里只处理不随链重建的控件。
    for (const node of root.querySelectorAll('[data-action="restore-chain"], [data-action="save"], [data-action="refresh-chain"]')) {
      node.disabled = !enabled || saving;
    }
  }

  // 只读状态由 fillChain 写入 chainReadOnly，所有链内按钮的禁用状态都在
  // renderChain 里从它派生，避免重建按钮后丢失禁用。
  function chainDisabled() {
    return chainReadOnly || saving || refreshing;
  }

  // 以“已保存的链”为准（而不是草稿）：pin 只会重排当前链内的后端。
  function savedChainMembers() {
    return new Set((loadedView?.scrape_backends || []).map(String));
  }

  function pinBlockedReason(name) {
    if (!savedChainMembers().has(String(name))) return '该后端未在抓取链中，先加入链并保存';
    return '';
  }

  function updateDraftIndicator(message) {
    q('[data-dirty]').hidden = !dirty;
    text('[data-status="draft"]', message || (dirty ? '草稿尚未保存' : '当前显示已保存设置'));
    text('[data-status="save"]', '');
  }

  function setDirty(message = '抓取顺序尚未保存') {
    dirty = true;
    updateDraftIndicator(message);
  }

  function confirmLeave(proceed, trigger) {
    if (!dirty) return true;
    if (saving) {
      text('[data-status="save"]', '正在保存，完成后即可切换页面。');
      return false;
    }
    const holder = q('[data-restore-confirm]');
    const panel = doc.createElement('div');
    panel.className = 'inline-confirm';
    panel.innerHTML = '<p>离开会丢弃未保存的抓取顺序草稿。确定继续吗？</p><div class="run-controls"><button type="button" class="danger" data-action="confirm-leave-chain">丢弃并离开</button><button type="button" data-action="cancel-leave-chain">取消</button></div>';
    holder.replaceChildren(panel);
    const close = () => { panel.remove(); restore(); };
    const restore = confirmInline(panel, close, trigger ?? undefined);
    panel.querySelector('[data-action="cancel-leave-chain"]').addEventListener('click', close);
    panel.querySelector('[data-action="confirm-leave-chain"]').addEventListener('click', () => {
      if (panel.parentElement !== holder) return;
      close();
      proceed();
    });
    return false;
  }

  function inactive() {
    return optionOrder.filter(name => !chain.includes(name));
  }

  function renderChain() {
    // 链被重建时（按钮移动、停用、恢复、加入、只读切换）未放下的拖动已失效：
    // 结束它并丢弃预览 DOM，之后的指针/键盘事件不再作用于旧行。
    sorter?.cancel('列表已更新，未完成的拖动已结束');
    const list = q('[data-chain-list]');
    list.replaceChildren();
    const disabled = chainDisabled();
    const count = q('[data-chain-count]');
    if (count) count.textContent = chain.length ? `${chain.length} 个后端` : '';
    chain.forEach((name, index) => {
      const label = labelOf(name);
      const row = doc.createElement('article');
      row.className = 'scrape-chain-row';
      row.setAttribute('data-chain-row', name);
      row.setAttribute('role', 'listitem');
      const order = doc.createElement('span');
      order.className = 'scrape-order';
      order.textContent = String(index + 1).padStart(2, '0');
      const handle = doc.createElement('button');
      handle.type = 'button';
      handle.className = 'scrape-drag-handle';
      handle.setAttribute('data-chain-action', 'drag');
      handle.setAttribute('aria-label', `拖动调整 ${label} 的顺序`);
      handle.setAttribute('aria-describedby', 'scrape-sort-instructions');
      handle.setAttribute('aria-pressed', 'false');
      handle.disabled = disabled;
      const grip = doc.createElement('span');
      grip.setAttribute('aria-hidden', 'true');
      grip.textContent = '⋮⋮';
      handle.append(grip);
      const mark = doc.createElement('span');
      mark.className = 'scrape-provider-mark';
      mark.setAttribute('aria-hidden', 'true');
      mark.textContent = providerMark(name);
      const body = doc.createElement('div');
      body.className = 'route-main scrape-backend-main';
      const title = doc.createElement('div');
      title.className = 'route-title scrape-backend-title';
      const heading = doc.createElement('strong');
      heading.textContent = label;
      const code = doc.createElement('code');
      code.textContent = name;
      title.append(heading, code);
      if (index === 0) {
        const badge = doc.createElement('span');
        badge.className = 'current-badge scrape-primary-badge';
        badge.textContent = '优先';
        title.append(badge);
      }
      body.append(title);
      const detail = doc.createElement('p');
      detail.className = 'scrape-muted scrape-backend-detail';
      detail.textContent = index === 0 ? '最先尝试，成功后即停止。' : `第 ${index + 1} 位，前一个失败时才使用。`;
      body.append(detail);
      const state = chainKeyState(name);
      const stateNode = doc.createElement('span');
      stateNode.className = 'scrape-backend-state';
      stateNode.setAttribute('data-kind', state.kind);
      stateNode.textContent = state.text;
      body.append(stateNode);
      const actions = doc.createElement('div');
      actions.className = 'route-row-actions scrape-row-actions';
      const up = doc.createElement('button');
      up.type = 'button'; up.setAttribute('data-chain-action', 'up');
      up.setAttribute('aria-label', `上移 ${label}`);
      const upIcon = doc.createElement('span');
      upIcon.setAttribute('aria-hidden', 'true'); upIcon.textContent = '↑';
      const upText = doc.createElement('span');
      upText.className = 'sr-only'; upText.textContent = '上移';
      up.append(upIcon, upText);
      up.disabled = disabled || index === 0;
      up.addEventListener('click', () => move(name, -1));
      const down = doc.createElement('button');
      down.type = 'button'; down.setAttribute('data-chain-action', 'down');
      down.setAttribute('aria-label', `下移 ${label}`);
      const downIcon = doc.createElement('span');
      downIcon.setAttribute('aria-hidden', 'true'); downIcon.textContent = '↓';
      const downText = doc.createElement('span');
      downText.className = 'sr-only'; downText.textContent = '下移';
      down.append(downIcon, downText);
      down.disabled = disabled || index === chain.length - 1;
      down.addEventListener('click', () => move(name, 1));
      const off = doc.createElement('button');
      off.type = 'button'; off.textContent = '停用'; off.setAttribute('data-chain-action', 'disable');
      off.setAttribute('aria-label', `停用 ${label}`);
      off.disabled = disabled;
      off.addEventListener('click', () => disable(name));
      actions.append(up, down, off);
      row.append(order, handle, mark, body, actions);
      list.append(row);
    });
    const holder = q('[data-chain-inactive]');
    holder.replaceChildren();
    const rest = inactive();
    for (const name of rest) {
      const chip = doc.createElement('button');
      chip.type = 'button';
      chip.className = 'route-chip scrape-add-chip';
      chip.setAttribute('data-add-backend', name);
      chip.textContent = `+ ${labelOf(name)}`;
      chip.disabled = disabled;
      chip.addEventListener('click', () => {
        if (chainDisabled()) return;
        chain.push(name);
        setDirty(`${labelOf(name)} 已加入链尾，尚未保存`);
        renderChain();
        validateChain();
      });
      holder.append(chip);
    }
    if (!rest.length) {
      const note = doc.createElement('span');
      note.className = 'route-help';
      note.textContent = '所有后端均已启用。';
      holder.append(note);
    }
    q('[data-info="chain-empty"]').hidden = chain.length > 0;
    validateChain();
  }

  async function readCredentialStates() {
    const providers = [...new Set(REQUIRED_KEY_BACKENDS.map(providerOf))];
    return new Map(await Promise.all(providers.map(async name => {
      try {
        const view = await api.credentialStatus(name);
        return /** @type {[string, string]} */ ([name, credentialStateOf(view)]);
      } catch {
        return /** @type {[string, string]} */ ([name, 'unknown']);
      }
    })));
  }

  function chainAvailability(names) {
    const required = names.filter(name => REQUIRED_KEY_BACKENDS.includes(name));
    const stateOf = name => credentialStates.get(providerOf(name));
    const missing = required.filter(name => ['absent', 'unreadable', 'unusable'].includes(stateOf(name)));
    const unknown = required.filter(name => !['present', 'absent', 'unreadable', 'unusable'].includes(stateOf(name)));
    const blocked = names.length > 0 && missing.length === names.length;
    let warning = missing.length
      ? `${missing.map(labelOf).join('、')} 缺少可用 Key（未配置或已保存的条目无效）。${blocked ? '整条链无法运行，不能保存；请在数据源配置 Key，或加入匿名通道「Jina Reader（匿名）」或「Firecrawl（匿名）」。' : '这些后端将无法抓取，请配置 Key 或使用链中其他后端。'}`
      : '';
    if (unknown.length) warning += `${unknown.map(labelOf).join('、')} 的凭据状态暂时无法确认，请刷新重试；这不代表永久配置错误。`;
    return { blocked, warning };
  }

  function validateChain() {
    const empty = chain.length === 0;
    const availability = chainAvailability(chain);
    const draftWarning = empty ? '全部抓取后端都已停用，抓取不会运行。请至少启用一个后端后再保存。' : availability.warning;
    const draftNode = q('[data-info="chain-warning"]');
    const savedNode = q('[data-info="saved-chain-warning"]');
    const savedWarning = chainAvailability(cloneChain(loadedView?.scrape_backends)).warning;
    const savedText = loadedView?.scrape_backends_invalid
      ? '已保存的抓取链无效，CLI 抓取将报配置错误；请调整后重新保存。'
      : savedWarning ? `已保存的抓取链：${savedWarning}` : '';
    // 草稿 == 已保存且提示相同时只显示一处，另一节点隐藏但保留文案（避免重复朗读）。
    const sameChain = chain.join(',') === cloneChain(loadedView?.scrape_backends).join(',');
    const duplicate = Boolean(!empty && draftWarning && sameChain && !loadedView?.scrape_backends_invalid && draftWarning === savedWarning);
    if (draftNode) {
      draftNode.textContent = draftWarning;
      draftNode.hidden = duplicate || !draftWarning;
    }
    if (savedNode) {
      savedNode.textContent = savedText;
      savedNode.hidden = !savedText;
    }
    const save = q('[data-action="save"]');
    save.disabled = saving || refreshing || empty || availability.blocked || !loadedView || loadedView.status === 'config_unreadable';
    return !empty && !availability.blocked;
  }

  // 按后端名解析当前下标：渲染时捕获的下标在拖动预览或上次移动后可能已过期。
  // 先结束未放下的拖动，让按钮只作用于已提交的草稿顺序。
  function move(name, delta) {
    if (chainDisabled()) return;
    sorter?.cancel('已结束未完成的拖动，按钮已按草稿顺序移动');
    const index = chain.indexOf(name);
    const target = index + delta;
    if (index < 0 || target < 0 || target >= chain.length) return;
    [chain[index], chain[target]] = [chain[target], chain[index]];
    setDirty('抓取顺序已在草稿中调整');
    renderChain();
  }

  // 拖放提交：from/to 是移除源行后的目标下标（由 scrape-sort 计算）。
  function reorder(from, to, name) {
    if (chainDisabled()) return;
    if (from === to || from < 0 || from >= chain.length) return;
    const [moved] = chain.splice(from, 1);
    chain.splice(Math.min(to, chain.length), 0, moved);
    setDirty('抓取顺序已在草稿中调整');
    renderChain();
    // 重新渲染后把焦点还给该后端的新手柄。焦点只是增强：浏览器拒绝聚焦或
    // 测试环境没有焦点实现时，不能打断排序提交与屏幕阅读器播报。
    if (name) {
      const next = q(`[data-chain-row="${name}"] .scrape-drag-handle`);
      try { next?.focus?.(); } catch { /* 保留当前焦点，继续播报 */ }
    }
    announceSort(`${labelOf(moved)} 已移到第 ${to + 1} 位，尚未保存`);
  }

  function disable(name) {
    if (chainDisabled()) return;
    chain = chain.filter(entry => entry !== name);
    setDirty(`${labelOf(name)} 已从链路停用，尚未保存`);
    renderChain();
  }

  function openRestoreConfirm() {
    if (chainDisabled()) return;
    const holder = q('[data-restore-confirm]');
    holder.replaceChildren();
    const panel = doc.createElement('div');
    panel.className = 'inline-confirm restore-confirm';
    panel.innerHTML = '<p>恢复会把抓取顺序重置为出厂链并填入草稿；仍需保存才会写入配置。</p><div class="run-controls"><button type="button" class="primary" data-action="confirm-restore-chain">确认恢复</button><button type="button" data-action="cancel-restore-chain">取消</button></div>';
    holder.append(panel);
    panel.querySelector('[data-action="cancel-restore-chain"]').addEventListener('click', () => holder.replaceChildren());
    panel.querySelector('[data-action="confirm-restore-chain"]').addEventListener('click', () => {
      if (chainDisabled()) return;
      chain = cloneChain(builtinChain);
      holder.replaceChildren();
      setDirty('已恢复默认抓取顺序，尚未保存');
      renderChain();
    });
  }

  function renderBackendTimeout() {
    const field = q('[data-field="backend-timeout"]');
    const off = timeoutBusy || !loadedView || loadedView.status === 'config_unreadable';
    field.disabled = off;
    q('[data-action="save-backend-timeout"]').disabled = off;
  }

  function fillBackendTimeout(view) {
    timeoutBounds = [Number(view.scrape_backend_timeout_min ?? 1), Number(view.scrape_backend_timeout_max ?? 60)];
    const field = q('[data-field="backend-timeout"]');
    field.min = String(timeoutBounds[0]);
    field.max = String(timeoutBounds[1]);
    field.value = String(view.scrape_backend_timeout ?? 10);
    text('[data-status="backend-timeout"]', view.scrape_backend_timeout_invalid
      ? `已保存的时限无效，当前按默认 ${view.scrape_backend_timeout ?? 10} 秒显示；重新保存可修复。` : '');
    renderBackendTimeout();
  }

  // 时限单独、立即保存：只改 scrape_backend_timeout，不进入也不打断抓取顺序草稿。
  async function saveBackendTimeout() {
    if (timeoutBusy) return;
    const raw = q('[data-field="backend-timeout"]').value.trim();
    const seconds = Number(raw);
    const [min, max] = timeoutBounds;
    text('[data-info="backend-timeout-error"]', '');
    if (!raw || !Number.isInteger(seconds) || seconds < min || seconds > max) {
      text('[data-info="backend-timeout-error"]', `时限需为 ${min} 到 ${max} 秒之间的整数。`);
      return;
    }
    timeoutBusy = true;
    renderBackendTimeout();
    try {
      const view = await api.scrapeBackendTimeoutSave(seconds);
      if (disposed) return;
      fillBackendTimeout(view);
      if (loadedView) loadedView = { ...loadedView, scrape_backend_timeout: view.scrape_backend_timeout, scrape_backend_timeout_invalid: view.scrape_backend_timeout_invalid };
      text('[data-status="backend-timeout"]', `已保存：单个后端最多等 ${view.scrape_backend_timeout} 秒。`);
    } catch (error) {
      if (!disposed) showError(q('[data-info="backend-timeout-error"]'), error, '单个后端时限保存失败，原设置未改变。');
    } finally {
      timeoutBusy = false;
      if (!disposed) renderBackendTimeout();
    }
  }

  function fillChain(view) {
    loadedView = view;
    fillBackendTimeout(view);
    options = new Map((view.scrape_backend_options || []).map(option => [option.name, option.label]));
    optionOrder = (view.scrape_backend_options || []).map(option => option.name);
    chain = cloneChain(view.scrape_backends).filter(name => options.has(name));
    builtinChain = cloneChain(view.builtin_scrape_backends).filter(name => options.has(name));
    if (!chain.length && options.size) chain = cloneChain(builtinChain);
    if (!optionOrder.length) {
      optionOrder = [...options.keys()];
    }
    dirty = false;
    chainReadOnly = view.status === 'config_unreadable';
    updateDraftIndicator(view.status === 'config_unreadable' ? '配置不可读，保存已禁用' : undefined);
    text('[data-info="error"]', view.status === 'config_unreadable' ? view.message || '现有配置无法读取，保存已被阻止。' : '');
    renderChain();
    setEnabled(!chainReadOnly);
    // pin 资格取决于已保存的链；链刷新后同步重绘记忆表。
    if (memory.rows.length) renderMemory();
    validateChain();
  }

  async function refreshChain(force = false) {
    if (saving) { text('[data-info="error"]', '正在保存设置，完成后再刷新。'); return; }
    if (refreshing) return;
    sorter?.cancel('刷新前已取消未放下的拖动');
    // 用户确认丢弃后由 force 跳过确认；草稿标记只在成功读回新设置后清除，
    // 刷新失败时草稿仍是未保存状态。
    if (dirty && !force) {
      const holder = q('[data-restore-confirm]');
      holder.replaceChildren();
      const panel = doc.createElement('div');
      panel.className = 'inline-confirm';
      panel.innerHTML = '<p>刷新会丢弃未保存的抓取顺序草稿。确定继续吗？</p><div class="run-controls"><button type="button" class="danger" data-action="confirm-refresh-chain">丢弃并刷新</button><button type="button" data-action="cancel-refresh-chain">取消</button></div>';
      holder.append(panel);
      panel.querySelector('[data-action="cancel-refresh-chain"]').addEventListener('click', () => holder.replaceChildren());
      panel.querySelector('[data-action="confirm-refresh-chain"]').addEventListener('click', () => { holder.replaceChildren(); void refreshChain(true); });
      return;
    }
    const ticket = ++refreshTicket;
    refreshing = true;
    q('[data-action="refresh-chain"]').disabled = true;
    validateChain();
    try {
      // 设置是本地读取，很快；凭据状态要等 CLI 的 doctor，较慢。先用设置画出链，
      // Key 状态先显示「状态待确认」，两者都返回后再整体更新（保存仍在两者都返回后才放开）。
      const statesPromise = readCredentialStates();
      const view = await api.settingsView();
      if (!disposed && ticket === refreshTicket && (force || !dirty) && !loadedView) {
        fillChain(view);
        renderChain();
      }
      const states = await statesPromise;
      // force 路径已由用户确认丢弃草稿；否则迟到的响应不能覆盖更新的草稿。
      if (!disposed && ticket === refreshTicket && (force || !dirty)) {
        credentialStates = states;
        refreshing = false;
        fillChain(view);
      }
    } catch (error) {
      if (!disposed && ticket === refreshTicket) {
        if (loadedView) showError(q('[data-info="error"]'), error, '刷新失败，当前草稿和已加载设置保持不变，请重试。');
        else {
          showError(q('[data-info="error"]'), error, '无法读取抓取设置，请重试。');
          chain = [];
          chainReadOnly = true;
          q('[data-chain-list]').replaceChildren();
          q('[data-chain-inactive]').replaceChildren();
          setEnabled(false);
          validateChain();
        }
      }
    } finally {
      if (!disposed && ticket === refreshTicket) {
        refreshing = false;
        q('[data-action="refresh-chain"]').disabled = false;
        validateChain();
      }
    }
  }

  async function saveDraft() {
    if (saving || refreshing || !loadedView || loadedView.status === 'config_unreadable') return;
    if (!chain.length) { text('[data-info="error"]', '抓取顺序至少要保留一个后端。'); return; }
    sorter?.cancel('保存前已取消未放下的拖动');
    const backends = [...chain];
    saving = true;
    q('[data-restore-confirm]').replaceChildren();
    renderChain();
    setEnabled(!chainReadOnly);
    validateChain();
    q('[data-action="refresh-chain"]').disabled = true;
    text('[data-status="save"]', '保存中…');
    text('[data-info="error"]', '');
    try {
      // Recheck metadata immediately before saving: a key may have been removed
      // since mount. Never retrieve secret values or probe a paid provider here.
      credentialStates = await readCredentialStates();
      if (disposed) return;
      const valid = validateChain();
      const submitted = chainAvailability(backends);
      if (!valid || submitted.blocked) {
        text('[data-status="save"]', '未保存。');
        text('[data-info="error"]', submitted.warning || '请修正抓取链后再保存。');
        return;
      }
      const saved = await api.scrapeSettingsSave(backends);
      if (disposed) return;
      fillChain(saved);
      text('[data-status="save"]', '已保存。');
    } catch (error) {
      if (!disposed) {
        text('[data-status="save"]', '');
        showError(q('[data-info="error"]'), error, '保存失败，原配置未改变。');
        validateChain();
      }
    } finally {
      saving = false;
      if (!disposed) {
        renderChain();
        setEnabled(!chainReadOnly);
        q('[data-action="refresh-chain"]').disabled = false;
        validateChain();
      }
    }
  }

  // ---- 站点记忆 ------------------------------------------------------
  function visibleRows() {
    const needle = filter.trim().toLowerCase();
    return memory.rows.filter(row => !needle || row.site.toLowerCase().includes(needle));
  }

  function removeConfirm() {
    confirmState = null;
    q('[data-memory-confirm]')?.remove();
  }

  function memoryWritable() {
    return memory.available && !memoryBusy;
  }

  function renderMemory() {
    const table = q('[data-memory-table]');
    table.replaceChildren();
    const error = q('[data-info="memory-error"]');
    error.textContent = memoryError || (memory.available ? '' : memory.reason || '尚无抓取状态数据');
    const rows = visibleRows();
    q('[data-memory-empty]').hidden = !memory.available || rows.length > 0;
    if (!memory.available) {
      text('[data-memory-empty]', '');
    } else if (!rows.length) {
      text('[data-memory-empty]', memory.rows.length
        ? '没有匹配该站点的抓取记录，请调整筛选条件。'
        : '还没有抓取记录，执行几次搜索或抓取后这里会出现数据。');
    }
    if (!rows.length) {
      removeConfirm();
      return;
    }
    const head = doc.createElement('div');
    head.className = 'scrape-table-head';
    for (const label of ['站点', '后端', '成功 / 失败 / 拦截 / 超时', '平均正文长度', '最近成功', '冷却', '固定', '操作']) {
      const cell = doc.createElement('span');
      cell.textContent = label;
      head.append(cell);
    }
    table.append(head);
    for (const row of rows) {
      const line = doc.createElement('article');
      line.className = 'scrape-table-row';
      line.setAttribute('data-memory-row', `${row.site}|${row.scraper}`);
      const add = (className, value) => {
        const cell = doc.createElement('span');
        if (className) cell.className = className;
        cell.textContent = value;
        line.append(cell);
        return cell;
      };
      add('scrape-site', row.site);
      add('scrape-backend', labelOf(row.scraper));
      add('scrape-counts', `${row.success_count} / ${row.failure_count} / ${row.blocked_count} / ${row.timeout_count}`);
      add('scrape-muted', row.avg_content_length == null ? '—' : `${row.avg_content_length} 字符`);
      add('scrape-muted', row.last_success_at || '—');
      add('scrape-muted', row.in_cooldown
        ? `冷却至 ${row.cooldown_until || '未知时间'}`
        : row.cooldown_until ? `已到期（${row.cooldown_until}）` : '正常');
      add('scrape-muted', row.manually_pinned
        ? `手动固定${row.manual_priority == null ? '' : ` · ${row.manual_priority}`}`
        : '自动排序');
      const actions = doc.createElement('div');
      actions.className = 'route-row-actions';
      if (!options.has(row.scraper)) {
        // 平台专用抓取器（twitter 等）按域名分派，不参与通用链重排；拆分通道前的旧记录
        // 仍会作用于对应服务商的两个通道，但固定要在新通道上重新设置。
        const note = doc.createElement('span');
        note.className = 'scrape-muted';
        note.setAttribute('data-memory-pin-note', row.scraper);
        note.textContent = LEGACY_LABELS[row.scraper] ? '旧记录，按服务商作用于两个通道' : '平台抓取，按域名分派';
        actions.append(note);
      } else {
        const blocked = pinBlockedReason(row.scraper);
        const pin = doc.createElement('button');
        pin.type = 'button'; pin.textContent = '优先使用此后端';
        pin.setAttribute('data-memory-action', 'pin');
        pin.disabled = !memoryWritable() || Boolean(blocked);
        if (blocked) pin.title = blocked;
        pin.addEventListener('click', () => openConfirm(line, 'pin', row));
        actions.append(pin);
        if (blocked) {
          const hint = doc.createElement('span');
          hint.className = 'scrape-muted';
          hint.setAttribute('data-memory-pin-hint', row.scraper);
          hint.textContent = blocked;
          actions.append(hint);
        }
      }
      const reset = doc.createElement('button');
      reset.type = 'button'; reset.textContent = '清除此站点记忆';
      reset.setAttribute('data-memory-action', 'reset');
      reset.disabled = !memoryWritable();
      reset.addEventListener('click', () => openConfirm(line, 'reset', row));
      actions.append(reset);
      line.append(actions);
      table.append(line);
    }
    if (confirmState && !rows.some(row => row.site === confirmState.site && row.scraper === confirmState.scraper)) {
      removeConfirm();
    }
  }

  function openConfirm(line, kind, row) {
    removeConfirm();
    const token = (confirmState?.token || 0) + 1;
    confirmState = { kind, site: row.site, scraper: row.scraper, token };
    const confirm = doc.createElement('div');
    confirm.className = 'inline-confirm';
    confirm.setAttribute('data-memory-confirm', kind);
    const message = doc.createElement('p');
    message.textContent = kind === 'pin'
      ? `将 ${labelOf(row.scraper)} 固定为 ${row.site} 的首选后端。该写入会立即保存到本机抓取记忆。`
      : `清除 ${row.site} 的全部抓取记忆（含所有后端与尝试记录）。该操作不可撤销。`;
    const actions = doc.createElement('div');
    actions.className = 'run-controls';
    const yes = doc.createElement('button');
    yes.type = 'button'; yes.className = kind === 'reset' ? 'danger' : 'primary';
    yes.textContent = kind === 'pin' ? '确认优先' : '确认清除';
    yes.setAttribute('data-action', 'confirm-memory');
    const no = doc.createElement('button');
    no.type = 'button'; no.textContent = '取消'; no.setAttribute('data-action', 'cancel-memory');
    actions.append(yes, no);
    confirm.append(message, actions);
    line.append(confirm);
    no.addEventListener('click', removeConfirm);
    yes.addEventListener('click', () => {
      if (!confirmState || confirmState.token !== token) return;
      void runMemory(kind, row);
    });
  }

  async function runMemory(kind, row) {
    if (!memoryWritable()) return;
    memoryBusy = true;
    memoryError = '';
    text('[data-info="memory-error"]', kind === 'pin' ? '正在固定后端…' : '正在清除站点记忆…');
    try {
      const view = kind === 'pin'
        ? await api.scrapeMemoryPin(row.site, row.scraper)
        : await api.scrapeMemoryReset(row.site);
      if (disposed) return;
      memory = view;
      removeConfirm();
      renderMemory();
      text('[data-info="memory-error"]', view.available ? '' : view.reason || '尚无抓取状态数据');
    } catch (error) {
      if (!disposed) {
        memoryError = toMessage(error, kind === 'pin' ? '固定后端失败，请重试。' : '清除站点记忆失败，请重试。');
        removeConfirm();
      }
    } finally {
      memoryBusy = false;
      if (!disposed) renderMemory();
    }
  }

  async function refreshMemory() {
    if (memoryBusy) return;
    memoryBusy = true;
    memoryError = '';
    removeConfirm();
    q('[data-action="refresh-memory"]').disabled = true;
    text('[data-info="memory-error"]', '正在读取站点记忆…');
    try {
      const view = await api.scrapeMemoryView(null);
      if (!disposed) {
        memory = view;
        renderMemory();
      }
    } catch (error) {
      if (!disposed) {
        memory = { available: false, path: null, reason: '', rows: [] };
        renderMemory();
        showError(q('[data-info="memory-error"]'), error, '无法读取站点抓取记忆，请重试。');
      }
    } finally {
      memoryBusy = false;
      if (!disposed) {
        q('[data-action="refresh-memory"]').disabled = false;
        renderMemory();
      }
    }
  }

  sorter = createChainSorter({
    list: q('[data-chain-list]'),
    doc,
    isEnabled: () => !chainDisabled(),
    onCommit: reorder,
    announce: announceSort,
  });

  q('[data-action="save-backend-timeout"]').addEventListener('click', () => { void saveBackendTimeout(); });
  q('[data-action="restore-chain"]').addEventListener('click', openRestoreConfirm);
  q('[data-action="refresh-chain"]').addEventListener('click', () => { void refreshChain(); });
  q('[data-action="refresh-memory"]').addEventListener('click', () => { void refreshMemory(); });
  q('[data-field="site-filter"]').addEventListener('input', event => {
    filter = event.target.value;
    renderMemory();
  });
  q('[data-scrape-form]').addEventListener('submit', event => { event.preventDefault(); void saveDraft(); });

  // The chain can become editable while the site-memory request is still in flight.
  setLeaveGuard?.(confirmLeave);
  await Promise.all([refreshChain(true), refreshMemory()]);
  return {
    dispose() { disposePage(root);
      sorter?.dispose();
      sorter = null;
      disposed = true;
      refreshTicket += 1;
      root.classList.remove('settings-page', 'scrape-page');
    },
    get saved() { return loadedView; },
    get dirty() { return dirty; },
    get memory() { return memory; },
  };
}
