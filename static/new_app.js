/**
 * fin-data 财经数据后台 — SPA 入口
 */

/* ===== 工具函数 ===== */

const $ = (id) => document.getElementById(id);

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
  let url;
  if (path.startsWith('http')) {
    url = path;
  } else if (path.startsWith('/api/')) {
    url = path;
  } else if (path === '/health' || path.startsWith('/health?')) {
    url = path;
  } else {
    url = `/api/v1/${path.replace(/^\//, '')}`;
  }
  const resp = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...options.headers },
    ...options,
  });
  if (!resp.ok) {
    const body = await resp.text().catch(() => '');
    throw new Error(`API ${resp.status}: ${body || resp.statusText}`);
  }
  const ct = resp.headers.get('content-type') || '';
  return ct.includes('application/json') ? resp.json() : resp.text();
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

window.FD = {
  $, el, api, formatNumber, formatPercent, formatPctValue, formatDate, formatTime,
  showLoading, showEmpty, showError, renderTable,
};

/* ===== 导航配置 ===== */

const NAV_ITEMS = [
  { key: 'dashboard', label: '总览',    icon: '📊', shortLabel: '总览' },
  { key: 'search',    label: '检索',    icon: '🔍', shortLabel: '检索' },
  { key: 'strategy',  label: '策略',    icon: '📈', shortLabel: '策略' },
  { key: 'leaders',   label: '龙头',    icon: '🏆', shortLabel: '龙头' },
  { key: 'trade',     label: '交易',    icon: '💰', shortLabel: '交易' },
  { key: 'precious',  label: '贵金属',  icon: '🥇', shortLabel: '贵金属' },
  { key: 'system',    label: '系统',    icon: '⚙️', shortLabel: '系统' },
];

const DEFAULT_PAGE = 'dashboard';

/* ===== 页面初始化钩子 ===== */

const PAGE_INIT = {
  dashboard: null,
  search: null,
  strategy: null,
  leaders: null,
  trade: null,
  precious: null,
  system: null,
};

const _pageInitialized = {};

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
  document.querySelectorAll('.page').forEach((sec) => {
    sec.classList.toggle('page-active', sec.id === `page-${page}`);
  });

  document.querySelectorAll('.nav-item').forEach((item) => {
    item.classList.toggle('active', item.dataset.page === page);
  });

  updateTopbarTitle(page);
  closeMobileSidebar();

  if (PAGE_INIT[page] && !_pageInitialized[page]) {
    _pageInitialized[page] = true;
    try {
      PAGE_INIT[page]();
    } catch (err) {
      console.error(`[fin-data] page init error (${page}):`, err);
    }
  }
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
  const sb = document.querySelector('.sidebar');
  if (sb) sb.classList.toggle('open');
}

function closeMobileSidebar() {
  const sb = document.querySelector('.sidebar');
  if (sb) sb.classList.remove('open');
}

/* ===== 初始化 ===== */

function init() {
  initTheme();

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
        _pageInitialized[page] = true;
        try { initFn(); } catch (e) { console.error(`[fin-data] page init error (${page}):`, e); }
      }
    }
  }
};

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
