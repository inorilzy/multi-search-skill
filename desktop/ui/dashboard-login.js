// Core owns the authorized Chrome login and keeps credentials out of the frontend.
// Search keys stay editable through the existing credential editor; Brave/Exa logins only query
// usage while X refreshes its own session card.
import { showError } from './api.js';
import { SOURCE_CATALOG } from './source-catalog.js';

export function dashboardMethodForSource(source) {
  const plugin = SOURCE_CATALOG.plugins.find(item => item.id === source
    || item.search_sources?.includes(source) || item.scrape_channels?.includes(source));
  return plugin?.auth_methods?.some(method => method.type === 'web') ? plugin : null;
}

/** @param {HTMLElement} root @param {any} api @param {{source?: string, onComplete?: () => Promise<void>|void}} [options] */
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
    <p class="error-message" data-dashboard-error role="alert"></p></section>`;
  const start = /** @type {HTMLButtonElement} */ (root.querySelector('[data-dashboard-start]'));
  const cancel = /** @type {HTMLButtonElement} */ (root.querySelector('[data-dashboard-cancel]'));
  const status = root.querySelector('[data-dashboard-status]');
  const errorSlot = root.querySelector('[data-dashboard-error]');
  const view = root.ownerDocument.defaultView;
  let disposed = false, active = false, cancelling = false;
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
    status.textContent = '等待 Chrome 连接授权或页面登录…';
    try {
      const completed = await api.dashboardLogin(plugin.id);
      if (disposed) return;
      if (!completed) { status.textContent = '已取消登录。'; return; }
      if (twitter) {
        // X has no balance endpoint; a completed login refreshes the session card instead.
        status.textContent = '登录已保存，正在刷新 X 会话…';
        try {
          await onComplete?.();
          if (!disposed) status.textContent = '登录完成，X 会话已更新。';
        } catch (error) {
          if (!disposed) showError(errorSlot, error, '登录已保存，但 X 会话刷新失败，请重试。');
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
