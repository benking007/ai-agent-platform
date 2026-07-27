/**
 * fin-data 财经数据后台 — SPA 入口
 *
 * 2026-05-08：从独立 SPA 改为 dashboard 内嵌模块。
 * - DOM 容器：dashboard 主页面里 `<div class="fd-scope">` 包裹 fin-data 全部
 *   layout，所有 query / event / id 都限定到该容器内。
 * - CSS：embedded.css 把 :root 变量及全部 selector 都加 `.fd-scope` 前缀，
 *   不污染 dashboard 主区域。
 * - 鉴权：fetch 都走 `/api/findata/*`，dashboard cookie 自动带（同 doc，
 *   同 origin），dashboard 反代再注入 X-Fin-Data-Token。
 * - 入口：删除自动 DOMContentLoaded init，导出 window.FD.init() 由
 *   dashboard 在切换到 fin-data page 时主动调用。
 */

/* ===== 工具函数 ===== */

// 所有 DOM 查询都限定到 .fd-scope 容器（fin-data DOM 的根）。这样 fin-data
// 内的 id 即使跟 dashboard 主区域重名（page-dashboard / sidebar-nav 等）
// 也不会互相影响。fallback 到 document 是为了 .fd-scope 还没 inject 时
// 不挂掉。
const FD_ROOT = () => document.querySelector('.fd-scope') || document;
const $ = (id) => FD_ROOT().querySelector('#' + id);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'className') {
      node.className = v;
    } else if (k === 'style' && typeof v === 'object') {
      Object.assign(node.style, v);
    } else if (k.startsWith('on') && typeof v === 'function') {
      node.addEventListener(k.slice(2).toLowerCase(), v);
    } else if (k === 'dataset' && typeof v === 'object') {
      for (const [dk, dv] of Object.entries(v)) node.dataset[dk] = dv;
    } else {
      node.setAttribute(k, v);
    }
  }
  for (const child of children) {
    if (child == null || child === false) continue;
    node.append(typeof child === 'string' ? document.createTextNode(child) : child);
  }
  return node;
}

async function api(path, options = {}) {
  // 2026-05-08 起，本前端被 dashboard 反向代理（/api/findata/* → :8000）。
  // 所有相对 fin-data 后端的请求统一走这个 prefix；fin-data 自身已不再
  // serve /、/static，浏览器永远不直接打 :8000。
  const FD_PREFIX = '/api/findata';
  let url;
  if (path.startsWith('http')) {
    url = path;
  } else if (path.startsWith(FD_PREFIX + '/')) {
    url = path; // already prefixed
  } else if (path.startsWith('/api/')) {
    url = FD_PREFIX + path;
  } else if (path === '/health' || path.startsWith('/health?')) {
    url = FD_PREFIX + path;
  } else if (path.startsWith('/flash')) {
    url = FD_PREFIX + path;
  } else {
    url = `${FD_PREFIX}/api/v1/${path.replace(/^\//, '')}`;
  }
  // options.headers 不能被对象展开顺序覆盖掉 Content-Type
  // credentials: 'include' 显式声明 — same-origin iframe 在某些浏览器/扩展下
  // 默认值不够稳，显式 include 保证 dashboard cookie 一定带上。
  const finalOptions = Object.assign({ credentials: 'include' }, options, {
    headers: Object.assign(
      { 'Content-Type': 'application/json' },
      options.headers || {},
    ),
  });
  const resp = await fetch(url, finalOptions);
  if (!resp.ok) {
    let body = '';
    let detail = '';
    try {
      const text = await resp.text();
      body = text;
      try {
        const j = JSON.parse(text);
        detail = j.detail || j.error || '';
      } catch (_) { /* not JSON */ }
    } catch (_) { /* network */ }
    const err = new Error(`API ${resp.status}: ${detail || body || resp.statusText}`);
    err.status = resp.status;
    err.body = body;
    throw err;
  }
  const ct = resp.headers.get('content-type') || '';
  return ct.includes('application/json') ? resp.json() : resp.text();
}

/* ===================================================================
 * 管理密码（定时任务等写操作）
 * 密码通过 X-Admin-Password 头发送；服务端对比环境变量 FIN_DATA_ADMIN_PASSWORD。
 * 本 tab 会话缓存在 sessionStorage（关闭标签页即失效）。
 * ================================================================= */

const ADMIN_PWD_KEY = 'fd_admin_pwd';

function promptAdminPassword(message) {
  return new Promise((resolve) => {
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop show';

    const input = document.createElement('input');
    input.type = 'password';
    input.autocomplete = 'current-password';
    input.className = 'form-input';
    input.placeholder = '管理密码';

    const hint = document.createElement('div');
    hint.className = 'text-muted';
    hint.style.cssText = 'margin-top:8px; font-size:12px';
    hint.textContent = message || '定时任务操作受保护，请输入环境变量 FIN_DATA_ADMIN_PASSWORD 对应的密码';

    const okBtn = document.createElement('button');
    okBtn.className = 'btn btn-primary';
    okBtn.textContent = '确定';

    const cancelBtn = document.createElement('button');
    cancelBtn.className = 'btn btn-secondary';
    cancelBtn.textContent = '取消';

    const footer = document.createElement('div');
    footer.className = 'modal-footer';
    footer.append(cancelBtn, okBtn);

    const header = document.createElement('div');
    header.className = 'modal-header';
    const title = document.createElement('h3');
    title.style.fontFamily = 'var(--font-serif)';
    title.style.fontSize = '18px';
    title.textContent = '🔒 管理密码';
    header.append(title);

    const modal = document.createElement('div');
    modal.className = 'modal';
    modal.style.maxWidth = '420px';
    modal.append(header, input, hint, footer);
    backdrop.append(modal);

    function close(result) {
      if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
      resolve(result);
    }
    okBtn.addEventListener('click', () => close(input.value || null));
    cancelBtn.addEventListener('click', () => close(null));
    backdrop.addEventListener('click', (e) => { if (e.target === backdrop) close(null); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); close(input.value || null); }
      if (e.key === 'Escape') { e.preventDefault(); close(null); }
    });

    document.body.append(backdrop);
    setTimeout(() => input.focus(), 50);
  });
}

async function ensureAdminPassword(message) {
  let pwd = sessionStorage.getItem(ADMIN_PWD_KEY) || '';
  if (pwd) return pwd;
  pwd = await promptAdminPassword(message);
  if (!pwd) return null;
  sessionStorage.setItem(ADMIN_PWD_KEY, pwd);
  return pwd;
}

function clearAdminPassword() {
  sessionStorage.removeItem(ADMIN_PWD_KEY);
}

async function apiAdmin(path, options = {}) {
  let pwd = await ensureAdminPassword();
  if (!pwd) { const e = new Error('已取消'); e.cancelled = true; throw e; }

  const call = (p) => api(path, Object.assign({}, options, {
    headers: Object.assign({}, options.headers || {}, { 'X-Admin-Password': p }),
  }));

  try {
    return await call(pwd);
  } catch (err) {
    if (err && err.status === 401) {
      clearAdminPassword();
      pwd = await promptAdminPassword('密码错误，请重新输入');
      if (!pwd) { const e = new Error('已取消'); e.cancelled = true; throw e; }
      sessionStorage.setItem(ADMIN_PWD_KEY, pwd);
      return await call(pwd);
    }
    if (err && err.status === 503) {
      // 服务端未配置环境变量时，清缓存并原样抛出
      clearAdminPassword();
    }
    throw err;
  }
}

function formatNumber(n, decimals = 2) {
  if (n == null || isNaN(n)) return '--';
  return Number(n).toLocaleString('zh-CN', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

function formatPercent(n) {
  if (n == null || isNaN(n)) return { text: '--', className: '' };
  const v = Number(n);
  const text = (v >= 0 ? '+' : '') + (v * 100).toFixed(2) + '%';
  const className = v > 0 ? 'text-up' : v < 0 ? 'text-down' : 'text-flat';
  return { text, className };
}

// 值本身就是百分比数值（如 17.34 表示 17.34%）时使用
function formatPctValue(n) {
  if (n == null || isNaN(n)) return { text: '--', className: '' };
  const v = Number(n);
  const text = (v >= 0 ? '+' : '') + v.toFixed(2) + '%';
  const className = v > 0 ? 'text-up' : v < 0 ? 'text-down' : 'text-flat';
  return { text, className };
}

function formatDate(dateStr) {
  if (!dateStr) return '--';
  const d = new Date(dateStr);
  if (isNaN(d)) return String(dateStr);
  return d.toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' });
}

function formatTime(dateStr) {
  if (!dateStr) return '--';
  const d = new Date(typeof dateStr === 'number' ? dateStr * 1000 : dateStr);
  if (isNaN(d)) return String(dateStr);
  return d.toLocaleString('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
    hour12: false,
  });
}

function showLoading(container) {
  const target = typeof container === 'string' ? $(container) : container;
  if (!target) return;
  target.innerHTML = '';
  target.append(
    el('div', { className: 'state-loading' },
      el('span', { className: 'spinner' }),
      el('span', {}, '加载中…'),
    ),
  );
}

function showEmpty(container, message = '暂无数据') {
  const target = typeof container === 'string' ? $(container) : container;
  if (!target) return;
  target.innerHTML = '';
  target.append(el('div', { className: 'state-empty' }, message));
}

function showError(container, message = '加载失败') {
  const target = typeof container === 'string' ? $(container) : container;
  if (!target) return;
  target.innerHTML = '';
  target.append(el('div', { className: 'state-error' }, message));
}

function renderTable(container, columns, data, options = {}) {
  const target = typeof container === 'string' ? $(container) : container;
  if (!target) return;
  target.innerHTML = '';

  if (!data || data.length === 0) {
    showEmpty(target, options.emptyText || '暂无数据');
    return;
  }

  const table = el('table', { className: `data-table ${options.className || ''}` });

  const thead = el('thead', {},
    el('tr', {},
      ...columns.map((col) =>
        el('th', {
          style: {
            width: col.width || 'auto',
            textAlign: col.align || 'left',
          },
        }, col.label),
      ),
    ),
  );
  table.append(thead);

  const tbody = el('tbody', {});
  data.forEach((row, rowIdx) => {
    const tr = el('tr', { className: rowIdx % 2 === 1 ? 'row-stripe' : '' },
      ...columns.map((col) => {
        const raw = row[col.key];
        const content = col.render ? col.render(raw, row, rowIdx) : (raw ?? '');
        const td = el('td', { style: { textAlign: col.align || 'left' } });
        if (content instanceof HTMLElement) {
          td.append(content);
        } else {
          td.textContent = String(content);
        }
        return td;
      }),
    );
    if (options.onRowClick) {
      tr.style.cursor = 'pointer';
      tr.addEventListener('click', () => options.onRowClick(row, rowIdx));
    }
    tbody.append(tr);
  });
  table.append(tbody);
  target.append(table);
}

/* ===== 导出全局工具 ===== */

// Today as YYYY-MM-DD in local time. Used by strategy/search/trade/conditions
// pages — was 4 separate definitions; now single source.
function todayStr() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

window.FD = {
  $, el, api, apiAdmin, promptAdminPassword, clearAdminPassword,
  formatNumber, formatPercent, formatPctValue, formatDate, formatTime,
  showLoading, showEmpty, showError, renderTable,
  todayStr,
};

/* ===== 导航配置 ===== */

const NAV_ITEMS = [
  { key: 'dashboard',  label: '总览',     icon: '📊', shortLabel: '总览' },
  { key: 'search',     label: '检索',     icon: '🔍', shortLabel: '检索' },
  { key: 'aspd',       label: 'ASPD 直连', icon: '🔌', shortLabel: 'ASPD' },
  { key: 'strategy',   label: '策略',     icon: '📈', shortLabel: '策略' },
  { key: 'conditions', label: '条件选股', icon: '🎯', shortLabel: '选股' },
  { key: 'leaders',    label: '龙头',     icon: '🏆', shortLabel: '龙头' },
  { key: 'trade',      label: '交易',     icon: '💰', shortLabel: '交易' },
  { key: 'precious',   label: '贵金属',   icon: '🥇', shortLabel: '贵金属' },
  { key: 'resonance', label: '国家队监控', icon: '🛡️', shortLabel: 'ETF' },
  { key: 'system',     label: '系统',     icon: '⚙️', shortLabel: '系统' },
];

const DEFAULT_PAGE = 'dashboard';

/* ===== 页面初始化钩子 ===== */

const PAGE_INIT = {
  dashboard: null,
  search: null,
  aspd: null,
  strategy: null,
  conditions: null,
  leaders: null,
  trade: null,
  precious: null,
  resonance: null,
  system: null,
};

const _pageInitialized = {};
const _pageCleanup = {};
let _activePage = null;

function cleanupPage(page) {
  const cleanup = _pageCleanup[page];
  if (typeof cleanup !== 'function') return;
  delete _pageCleanup[page];
  _pageInitialized[page] = false;
  try {
    cleanup();
  } catch (err) {
    console.error(`[fin-data] page cleanup error (${page}):`, err);
  }
}

function initPage(page) {
  if (!PAGE_INIT[page] || _pageInitialized[page]) return;
  _pageInitialized[page] = true;
  try {
    const cleanup = PAGE_INIT[page]();
    if (typeof cleanup === 'function') {
      _pageCleanup[page] = cleanup;
    }
  } catch (err) {
    _pageInitialized[page] = false;
    console.error(`[fin-data] page init error (${page}):`, err);
  }
}

/* ===== 主题切换 ===== */

function initTheme() {
  const stored = localStorage.getItem('theme');
  let theme;
  if (stored === 'light' || stored === 'dark') {
    theme = stored;
  } else {
    theme = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }
  applyTheme(theme);
}

function applyTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme);
  const btn = $('theme-toggle');
  if (btn) btn.textContent = theme === 'dark' ? '☀️' : '🌙';
}

function toggleTheme() {
  const current = document.documentElement.getAttribute('data-theme');
  const next = current === 'dark' ? 'light' : 'dark';
  applyTheme(next);
  localStorage.setItem('theme', next);
}

/* ===== SPA 路由 ===== */

function getHashPage() {
  const hash = location.hash.replace('#', '').split('?')[0];
  return NAV_ITEMS.some((n) => n.key === hash) ? hash : DEFAULT_PAGE;
}

function navigateTo(page) {
  if (location.hash !== `#${page}`) {
    location.hash = `#${page}`;
  } else {
    activatePage(page);
  }
}

function activatePage(page) {
  if (_activePage && _activePage !== page) {
    cleanupPage(_activePage);
  }
  _activePage = page;

  FD_ROOT().querySelectorAll('.page').forEach((sec) => {
    sec.classList.toggle('page-active', sec.id === `page-${page}`);
  });

  FD_ROOT().querySelectorAll('.nav-item').forEach((item) => {
    item.classList.toggle('active', item.dataset.page === page);
  });

  updateTopbarTitle(page);
  closeMobileSidebar();

  initPage(page);
}

function onHashChange() {
  activatePage(getHashPage());
}

/* ===== 侧边导航 / 底部导航渲染 ===== */

function renderSidebar() {
  const sidebar = $('sidebar-nav');
  if (!sidebar) return;
  sidebar.innerHTML = '';

  NAV_ITEMS.forEach((item) => {
    const btn = el('button', {
      className: 'nav-item',
      dataset: { page: item.key },
      type: 'button',
    },
      el('span', { className: 'nav-icon' }, item.icon),
      el('span', { className: 'nav-label' }, item.label),
    );
    btn.addEventListener('click', () => navigateTo(item.key));
    sidebar.append(btn);
  });
}

function renderBottomNav() {
  const nav = $('bottom-nav');
  if (!nav) return;
  nav.innerHTML = '';

  NAV_ITEMS.forEach((item) => {
    const btn = el('button', {
      className: 'nav-item',
      dataset: { page: item.key },
      type: 'button',
    },
      el('span', { className: 'nav-icon' }, item.icon),
      el('span', { className: 'nav-short-label' }, item.shortLabel),
    );
    btn.addEventListener('click', () => navigateTo(item.key));
    nav.append(btn);
  });
}

/* ===== Topbar title + sidebar status ===== */

function updateTopbarTitle(page) {
  const t = $('topbar-title');
  if (!t) return;
  const item = NAV_ITEMS.find((n) => n.key === page);
  if (item) t.textContent = item.label;
}

async function refreshHealthStatus() {
  const wrap = $('sidebar-status');
  if (!wrap) return;
  const dot = wrap.querySelector('.status-dot');
  const label = wrap.querySelector('span:last-child');
  try {
    const data = await api('/health');
    const ok = data && (data.status === 'ok' || data.status === 'healthy');
    if (dot) dot.className = 'status-dot ' + (ok ? 'ok' : 'warn');
    if (label) label.textContent = ok ? '运行正常' : '降级运行';
  } catch (e) {
    if (dot) dot.className = 'status-dot err';
    if (label) label.textContent = '离线';
  }
}

/* ===== Mobile sidebar toggle ===== */

function toggleMobileSidebar() {
  const sb = FD_ROOT().querySelector('.sidebar');
  if (sb) sb.classList.toggle('open');
}

function closeMobileSidebar() {
  const sb = FD_ROOT().querySelector('.sidebar');
  if (sb) sb.classList.remove('open');
}

/* ===== 初始化 ===== */

function init() {
  initTheme();

  // .fd-scope 容器在 dashboard index.html 里固定带 'embedded' class（horizontal
  // sub-nav 默认布局），不再走 query-param 检测。

  const themeBtn = $('theme-toggle');
  if (themeBtn) themeBtn.addEventListener('click', toggleTheme);

  const menuBtn = $('mobile-menu-btn');
  if (menuBtn) menuBtn.addEventListener('click', toggleMobileSidebar);

  renderSidebar();
  renderBottomNav();

  window.addEventListener('hashchange', onHashChange);

  const startPage = getHashPage();
  updateTopbarTitle(startPage);
  if (location.hash !== `#${startPage}`) {
    location.hash = `#${startPage}`;
  } else {
    activatePage(startPage);
  }

  refreshHealthStatus();
  setInterval(refreshHealthStatus, 60 * 1000);
}

/* 注册入口，供子页面脚本注册初始化函数 */
window.FD.registerPage = function (page, initFn) {
  if (PAGE_INIT.hasOwnProperty(page)) {
    PAGE_INIT[page] = initFn;
    if (!_pageInitialized[page]) {
      const current = getHashPage();
      if (current === page) {
        initPage(page);
      }
    }
  }
};

// 不再自动 init —— dashboard 在切到 fin-data page 时调 window.FD.init()。
// 保留 idempotent 标志，多次调用只生效一次。
window.FD.init = function () {
  if (window.FD._initialized) return;
  window.FD._initialized = true;
  init();
};
