// Core owns the authorized Chrome login and keeps credentials out of the frontend.
// Search keys stay editable through the existing credential editor; Brave/Exa logins only query
// usage while X refreshes its own session card.
import { showError } from './api.js';
import { SOURCE_CATALOG } from './source-catalog.js';

const sanitizeLoginMessage = value => typeof value === 'string'
  ? value
    .replace(/[\u0000-\u001f\u007f]+/g, ' ')
    .replace(/(^|[^a-z0-9_-])(auth_token|ct0|cookie|access_token|refresh_token|api_key|session_token|id_token|twid)=([^\s;,"')\]}。，；（）]+)/gi, '$1$2=[REDACTED]')
    .replace(/(^|[^a-z0-9_-])(authorization|set-cookie|cookie):\s*(?:bearer\s+)?([^\s;,"')\]}。，；（）]+)/gi, '$1$2: [REDACTED]')
    .replace(/(^|[^a-z0-9_-])(bearer)\s+([^\s;,"')\]}。，；（）]+)/gi, '$1$2 [REDACTED]')
    .trim()
  : '';

/** Normalize structured DashboardLoginResult and legacy boolean payloads. */
function normalizeDashboardOutcome(raw) {
  if (typeof raw === 'boolean') {
    return { completed: raw, path_conflict: false, message: '', effective_source: null };
  }
  if (raw && typeof raw === 'object') {
    const effectiveSource = typeof raw.effective_source === 'string' && raw.effective_source.trim()
      ? raw.effective_source.trim()
      : null;
    const pathConflict = raw.path_conflict === true
      || effectiveSource === 'env'
      || effectiveSource === 'settings';
    return {
      completed: Boolean(raw.completed),
      path_conflict: pathConflict,
      message: sanitizeLoginMessage(raw.message),
      effective_source: effectiveSource,
    };
  }
  return { completed: false, path_conflict: false, message: '', effective_source: null };
}

function twitterConflictStatus(effectiveSource) {
  if (effectiveSource === 'env') {
    return 'Chrome 登录已保存到 keys.json，但未切换当前生效账号（当前生效来源：环境变量 TWITTER_COOKIES_PATH）。';
  }
  if (effectiveSource === 'settings') {
    return 'Chrome 登录已保存到 keys.json，但未切换当前生效账号（当前生效来源：设置中的 Cookie 文件路径）。';
  }
  return 'Chrome 登录已保存到 keys.json，但未切换当前生效账号（当前生效来源：Cookie 文件路径优先）。';
}

function twitterConflictWarning(outcome) {
  if (outcome.message) return `路径冲突提醒：${outcome.message}`;
  if (outcome.effective_source === 'env') {
    return '路径冲突提醒：环境变量 TWITTER_COOKIES_PATH 优先于 keys.json，取消该环境变量后本次登录才会生效。';
  }
  if (outcome.effective_source === 'settings') {
    return '路径冲突提醒：设置中的 Cookie 文件路径优先于 keys.json，清空该配置路径后本次登录才会生效。';
  }
  return '路径冲突提醒：存在优先级更高的 Cookie 文件路径，清空该路径后本次登录才会生效。';
}

function twitterUpdatedStatus(outcome) {
  const prefix = outcome.effective_source === 'keys_file'
    ? '登录完成，X 会话已更新（当前生效来源：keys.json）。'
    : '登录完成，X 会话已更新。';
  return outcome.message ? `${prefix}${outcome.message}` : prefix;
}

export function dashboardMethodForSource(source) {
  const plugin = SOURCE_CATALOG.plugins.find(item => item.id === source
    || item.search_sources?.includes(source) || item.scrape_channels?.includes(source));
  return plugin?.auth_methods?.some(method => method.type === 'web') ? plugin : null;
}

/** @param {HTMLElement} root @param {any} api @param {{source?: string, onComplete?: (outcome?: any) => Promise<void>|void}} [options] */
export async function mountDashboardLogin(root, api, { source, onComplete } = {}) {
  const plugin = dashboardMethodForSource(source);
  if (!plugin || typeof api?.dashboardLogin !== 'function' || typeof api?.dashboardLoginCancel !== 'function') {
    root.hidden = true;
    return { dispose() {} };
  }
  root.hidden = false;
  const twitter = plugin.id === 'twitter';
  const description = twitter
    ? '复用 Chrome 中已登录的 X 会话，用于搜索和读取帖子。'
    : '复用 Chrome 现有登录，仅查询此服务商额度。';
  root.innerHTML = `<section class="oauth-login" data-dashboard-login>
    <div class="oauth-login-head"><div><h3>Chrome 登录</h3><p class="oauth-login-sub">${description}</p></div>
    <div class="oauth-login-actions"><button type="button" class="primary" data-dashboard-start>用 Chrome 登录</button><button type="button" data-dashboard-cancel hidden>取消登录</button></div></div>
    <p class="oauth-login-status" data-dashboard-status role="status" aria-live="polite"></p>
    <p class="error-message settings-warning" data-dashboard-warning data-kind="warning" role="alert" hidden></p>
    <p class="error-message" data-dashboard-error role="alert"></p></section>`;
  const section = /** @type {HTMLElement} */ (root.querySelector('[data-dashboard-login]'));
  const start = /** @type {HTMLButtonElement} */ (root.querySelector('[data-dashboard-start]'));
  const cancel = /** @type {HTMLButtonElement} */ (root.querySelector('[data-dashboard-cancel]'));
  const status = root.querySelector('[data-dashboard-status]');
  const warning = /** @type {HTMLElement} */ (root.querySelector('[data-dashboard-warning]'));
  const errorSlot = root.querySelector('[data-dashboard-error]');
  const view = root.ownerDocument.defaultView;
  let disposed = false, active = false, cancelling = false;
  function clearWarning() {
    warning.textContent = '';
    warning.hidden = true;
    section.dataset.outcome = '';
    section.dataset.effectiveSource = '';
  }
  function render() {
    start.hidden = active;
    start.disabled = active;
    cancel.hidden = !active;
    cancel.disabled = cancelling;
    root.setAttribute('aria-busy', String(active));
  }
  async function cancelLogin() {
    if (!active || cancelling || disposed) return;
    cancelling = true; render();
    try { await api.dashboardLoginCancel(plugin.id); }
    catch (error) { if (!disposed) showError(errorSlot, error, '取消登录失败，请重试。'); }
    finally { cancelling = false; if (!disposed) render(); }
  }
  start.addEventListener('click', async () => {
    if (active || disposed) return;
    active = true; render();
    errorSlot.textContent = ''; errorSlot.removeAttribute('title');
    clearWarning();
    status.textContent = '等待 Chrome 连接授权或页面登录…';
    try {
      const outcome = normalizeDashboardOutcome(await api.dashboardLogin(plugin.id));
      if (disposed) return;
      if (!outcome.completed) { status.textContent = '已取消登录。'; return; }
      if (twitter) {
        // X has no balance endpoint; a completed login refreshes the session card instead.
        status.textContent = outcome.path_conflict
          ? 'Chrome 登录已保存到 keys.json，正在刷新当前 X 会话状态…'
          : '登录已保存，正在刷新 X 会话…';
        const applyTwitterOutcome = () => {
          section.dataset.outcome = outcome.path_conflict ? 'conflict' : 'complete';
          section.dataset.effectiveSource = outcome.effective_source || '';
          if (outcome.path_conflict) {
            status.textContent = twitterConflictStatus(outcome.effective_source);
            warning.textContent = twitterConflictWarning(outcome);
            warning.hidden = false;
          } else {
            status.textContent = twitterUpdatedStatus(outcome);
            warning.textContent = '';
            warning.hidden = true;
          }
        };
        try {
          await onComplete?.(outcome);
          if (!disposed) applyTwitterOutcome();
        } catch (error) {
          if (!disposed) {
            if (outcome.path_conflict) applyTwitterOutcome();
            showError(errorSlot, error, '登录已保存，但 X 会话刷新失败，请重试。');
          }
        }
        return;
      }
      status.textContent = '登录已保存，正在读取用量…';
      // Force one fresh observation after a new login, even if a local estimate
      // is still within its TTL. Normal refreshes keep provider rate limits.
      try {
        const balance = await api.balanceView?.(plugin.id, true);
        await onComplete?.();
        const issue = balance?.providers.flatMap(provider => provider.reports).find(report => report.status !== 'ok');
        if (!disposed) {
          status.textContent = issue ? '登录已保存。' : '登录完成，用量已刷新。';
          if (issue) errorSlot.textContent = issue.error_kind === 'rate_limit'
            ? '额度接口暂时限流，请稍后刷新。' : issue.message || '用量暂时不可用，请稍后刷新。';
        }
      } catch (error) {
        if (!disposed) {
          status.textContent = '登录已保存。';
          showError(errorSlot, error, '登录已保存，但用量读取失败，请手动刷新。');
        }
      }
    } catch (error) {
      if (!disposed) { status.textContent = ''; showError(errorSlot, error, 'Chrome 登录失败，请重试。'); }
    } finally { active = false; if (!disposed) render(); }
  });
  cancel.addEventListener('click', () => void cancelLogin());
  function dispose() {
    if (disposed) return;
    disposed = true;
    view?.removeEventListener('pagehide', dispose);
    if (active) void api.dashboardLoginCancel(plugin.id).catch(() => {});
    root.replaceChildren();
  }
  view?.addEventListener('pagehide', dispose);
  return { dispose };
}
