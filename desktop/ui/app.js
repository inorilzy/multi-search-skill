import { pages } from './pages.js';
import { managementApi, normalizeError } from './api.js';
import { createUsageAutoRefresh } from './usage-auto-refresh.js';

const RUNTIME_MISSING = '此页面需要在 Multi Search 桌面应用中打开。';
const MOUNT_FAILED = '页面加载失败';
export const APP_TITLE = 'Multi Search';

/// After a page mounts, keyboard and screen-reader users land on its heading and the window
/// title names the page. The initial load keeps focus where the browser put it.
export function announcePage(root, page, { moveFocus = true } = {}) {
  root.ownerDocument.title = `${page.label} · ${APP_TITLE}`;
  const heading = root.querySelector('h1');
  if (!heading) return;
  if (!heading.id) heading.id = `page-title-${page.id}`;
  root.setAttribute('aria-labelledby', heading.id);
  if (!heading.hasAttribute('tabindex')) heading.setAttribute('tabindex', '-1');
  if (moveFocus) heading.focus();
}

/** @param {ReturnType<typeof createUsageAutoRefresh>} [usageRefresh] */
export function createNavigation(root, nav, invoke, pageList = pages, usageRefresh = null) {
  const doc = root.ownerDocument;
  const api = usageRefresh?.api || (invoke ? managementApi(invoke) : null);
  if (usageRefresh) void usageRefresh.start();
  let generation = 0;
  let currentId = null;
  let mounted = null;
  let controller = null;
  /** @type {((proceed: () => void, trigger: HTMLElement | null) => boolean) | null} */
  let canLeave = null;

  function markCurrent(id) {
    for (const button of nav.children) button.setAttribute('aria-current', button.dataset.page === id ? 'page' : 'false');
  }

  function safeDispose(instance) {
    try { instance?.dispose?.(); } catch { /* a page must not break navigation */ }
  }

  function showMessage(message) {
    const section = doc.createElement('section');
    section.className = 'page-error panel';
    section.setAttribute('role', 'alert');
    const text = doc.createElement('p');
    text.textContent = message;
    section.append(text);
    root.replaceChildren(section);
  }

  function showMountFailure(page, error, retry) {
    controller?.abort();
    const section = doc.createElement('section');
    section.className = 'page-error panel';
    section.setAttribute('role', 'alert');
    const heading = doc.createElement('h2');
    heading.textContent = MOUNT_FAILED;
    const message = doc.createElement('p');
    message.textContent = `${page.label}无法显示：${normalizeError(error, '未知错误').message}`;
    const button = doc.createElement('button');
    button.type = 'button';
    button.className = 'primary';
    button.dataset.action = 'retry';
    button.textContent = '重新加载';
    button.addEventListener('click', retry);
    section.append(heading, message, button);
    root.replaceChildren(section);
  }

  async function select(page, { moveFocus = true, trigger = null } = {}) {
    if (canLeave && page.id === currentId) return;
    const previous = generation;
    const proceed = () => {
      if (previous === generation) return mountPage(page, moveFocus);
    };
    if (canLeave && !canLeave(proceed, trigger)) return;
    await proceed();
  }

  async function mountPage(page, moveFocus) {
    const token = ++generation;
    currentId = page.id;
    canLeave = null;
    controller?.abort();
    controller = new AbortController();
    safeDispose(mounted);
    mounted = null;
    markCurrent(page.id);
    if (!invoke) {
      showMessage(RUNTIME_MISSING);
      doc.title = APP_TITLE;
      return;
    }
    // Each navigation owns a detached container until it wins the race. A stale mount can
    // therefore write all it wants without replacing the page the user is looking at.
    const container = doc.createElement('div');
    container.className = 'page-view';
    container.dataset.page = page.id;
    root.replaceChildren(container);
    try {
      const instance = await page.mount(container, api, {
        number: page.number, signal: controller.signal, usageRefresh,
        setLeaveGuard: guard => {
          if (token === generation) canLeave = guard;
        },
        navigate: id => {
          if (token !== generation) return;
          const target = pageList.find(item => item.id === id);
          if (target) void select(target);
        },
      });
      if (token !== generation) {
        safeDispose(instance);
        return;
      }
      mounted = instance;
      const keepFocus = canLeave && container.contains(doc.activeElement);
      announcePage(root, page, { moveFocus: moveFocus && !keepFocus });
    } catch (error) {
      if (token !== generation) return;
      currentId = null;
      canLeave = null;
      showMountFailure(page, error, () => { void select(page); });
    }
  }

  for (const page of pageList) {
    const button = doc.createElement('button');
    button.type = 'button';
    button.dataset.page = page.id;
    const number = doc.createElement('span');
    number.textContent = page.number;
    number.setAttribute('aria-hidden', 'true');
    button.append(number, doc.createTextNode(page.label));
    button.addEventListener('click', () => { void select(page, { trigger: button }); });
    nav.append(button);
  }

  return {
    select,
    dispose() {
      generation += 1;
      currentId = null;
      canLeave = null;
      usageRefresh?.dispose();
      controller?.abort();
      safeDispose(mounted);
      mounted = null;
    },
  };
}

/// Alias kept for callers written against the accessibility branch's name.
export const createApp = createNavigation;

/// Sidebar footer version line, e.g. "v0.1.0 · CLI 0.4.1.dev3". Best effort: a failed read
/// leaves the line empty instead of blocking navigation.
export async function showVersion(target, api) {
  if (!target) return;
  try {
    const info = await api.appInfo();
    const cli = info.bundled_cli_version ? ` · CLI ${info.bundled_cli_version}` : '';
    target.textContent = `v${info.app_version}${cli}`;
    target.title = `桌面应用 ${info.app_version}${info.bundled_cli_version ? `，内置 CLI ${info.bundled_cli_version}` : '，未内置 CLI'}`;
  } catch {
    target.textContent = '';
  }
}

export async function start(root = document.querySelector('#page'), nav = document.querySelector('[data-navigation]')) {
  // withGlobalTauri is off: no global Tauri API object is injected. Only the IPC bridge Tauri always
  // injects is used, and the capability file limits it to this app's own typed commands.
  const bridge = /** @type {any} */ (window).__TAURI_INTERNALS__;
  const invoke = typeof bridge?.invoke === 'function' ? (cmd, args) => bridge.invoke(cmd, args) : null;
  const usageRefresh = invoke ? createUsageAutoRefresh(managementApi(invoke), {
    document: root.ownerDocument, window: root.ownerDocument.defaultView,
    schedule: (callback, delay) => root.ownerDocument.defaultView.setTimeout(callback, delay),
    cancel: timer => root.ownerDocument.defaultView.clearTimeout(timer),
  }) : null;
  const navigation = createNavigation(root, nav, invoke, pages, usageRefresh);
  if (invoke) void showVersion(document.querySelector('[data-app-version]'), managementApi(invoke));
  await navigation.select(pages[0], { moveFocus: false });
  return navigation;
}

// Importing this module in a DOM test must not boot the application.
if (typeof document !== 'undefined' && typeof window !== 'undefined') await start();
