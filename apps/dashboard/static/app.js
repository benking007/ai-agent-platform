/**
 * OpenClaw System Dashboard — Main App
 */

const PAGES = [
  { id: 'dashboard', icon: '📊', label: '总览' },
  { id: 'findata',   icon: '💹', label: 'fin-data' },
  { id: 'agents',    icon: '🤖', label: '策略Agent' },
  { id: 'cron',      icon: '⏰', label: '任务' },
  { id: 'skills',    icon: '🧩', label: '技能' },
  { id: 'docs',      icon: '📄', label: '文档' },
  { id: 'system',    icon: '⚙️', label: '系统' },
];

const FINDATA_DEEP_LINK_PAGES = new Set([
  'search',
  'aspd',
  'strategy',
  'conditions',
  'leaders',
  'onepage',
  'trade',
  'us-temp',
  'precious',
  'bond',
  'resonance',
  'us-query',
  'hk-query',
  'bond-query',
  'macro-query',
  'macro-board',
  'ifund',
  'jobs',
]);

let currentPage = 'dashboard';
const DASHBOARD_THEME_KEY = 'dashboard-theme';

function dashboardSidebar() {
  return document.querySelector('body > aside#sidebar');
}

function dashboardPageContainer() {
  return document.getElementById('dashboard-page-container');
}

function dashboardTopbarTitle() {
  return document.querySelector('#dashboard-main > .topbar #topbar-title');
}

function dashboardThemeToggle() {
  return document.querySelector('#dashboard-main > .topbar #theme-toggle');
}

function dashboardMobileMenuBtn() {
  return document.querySelector('#dashboard-main > .topbar #mobile-menu-btn');
}

function escHtml(value) {
  if (window.dash && typeof window.dash.esc === 'function') return window.dash.esc(value);
  return String(value == null ? '' : value).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);
}

async function fetchJson(url, options = {}, timeoutMs = 15000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(url, Object.assign({}, options, { signal: controller.signal }));
    if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${resp.statusText || '请求失败'}`);
    const ct = resp.headers.get('content-type') || '';
    return ct.includes('application/json') ? resp.json() : {};
  } catch (err) {
    if (err && err.name === 'AbortError') {
      throw new Error('请求超时，请检查网络或稍后重试');
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

// ─── Init ────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  buildSidebar();
  initDashboardTheme();
  initMobileMenu();
  initClock();
  switchPage(getInitialPageFromHash());

  // Auto-refresh every 60s
  // Check alerts every 2 minutes
  checkAlerts();
  setInterval(checkAlerts, 120000);

  setInterval(() => {
    if (currentPage === 'dashboard') loadDashboard();
  }, 60000);
});

function getInitialPageFromHash() {
  const hash = location.hash.replace(/^#/, '').split('?')[0];
  if (!hash) return 'dashboard';
  if (PAGES.some((p) => p.id === hash)) return hash;
  if (FINDATA_DEEP_LINK_PAGES.has(hash)) return 'findata';
  return 'dashboard';
}

// ─── Sidebar ─────────────────────────────────────────
function buildSidebar() {
  const sidebar = dashboardSidebar();
  const nav = sidebar ? sidebar.querySelector('#sidebar-nav') : null;
  if (!nav) return;
  nav.innerHTML = PAGES.map(p => `
    <button class="nav-item" data-page="${p.id}" onclick="switchPage('${p.id}')">
      <span class="nav-icon">${p.icon}</span>
      <span>${p.label}</span>
      ${p.badge ? `<span class="nav-badge">${p.badge}</span>` : ''}
    </button>
  `).join('');
}

function switchPage(pageId) {
  const pageInfo = PAGES.find(p => p.id === pageId);
  if (!pageInfo) {
    console.warn('[dashboard] unknown page:', pageId);
    return;
  }
  const previousPage = currentPage;
  currentPage = pageId;
  const pageContainer = dashboardPageContainer();
  const sidebar = dashboardSidebar();
  if (!pageContainer || !sidebar) return;

  if (previousPage === 'findata' && pageId !== 'findata' &&
      window.FD && typeof window.FD.suspend === 'function') {
    window.FD.suspend();
  }
  pageContainer.querySelectorAll(':scope > .page').forEach(p => p.classList.remove('active'));
  sidebar.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));

  const pageEl = document.getElementById(`page-${pageId}`);
  if (pageEl) pageEl.classList.add('active');
  const navEl = sidebar.querySelector(`.nav-item[data-page="${pageId}"]`);
  if (navEl) navEl.classList.add('active');

  const title = dashboardTopbarTitle();
  if (title) title.textContent = `${pageInfo.icon} ${pageInfo.label}`;
  syncDashboardThemeControls();

  // Log page navigation
  fetch('/api/audit/log?limit=1').catch(() => {});

  // Lazy load pages
  if (pageId === 'dashboard') loadDashboard();
  if (pageId === 'docs') loadDocs();
  if (pageId === 'agents') loadAgents();
  if (pageId === 'cron') loadCron();
  if (pageId === 'sessions') loadSessionsMemory();
  if (pageId === 'bgjob') loadBgjob();
  if (pageId === 'subtasks') loadSubtasks();
  if (pageId === 'skills') loadSkills();
  if (pageId === 'system') loadSystem();
  if (pageId === 'findata') loadFindata();
}

// ─── fin-data SPA inline init ──────────────────────
// fin-data 全部 layout / CSS / JS 已 inline 到 dashboard（参见 index.html 里
// <section id="page-findata"> 内的 .fd-scope 容器 + body 末尾加载的 new_app.js
// 等）。这里只负责切到 fin-data page 时触发 FD.init() 一次。
// FD.init 内部幂等（_initialized flag），多次调用安全。
function loadFindata() {
  if (typeof window.FD !== 'undefined' && typeof window.FD.init === 'function') {
    window.FD.init();
  }
}

// ─── Theme ────────────────────────────────────────────
function getStoredDashboardTheme() {
  const saved = localStorage.getItem(DASHBOARD_THEME_KEY);
  return saved === 'dark' || saved === 'light' ? saved : null;
}

function getCurrentDashboardTheme() {
  return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
}

function updateDashboardThemeToggle(theme) {
  const toggle = dashboardThemeToggle();
  if (toggle) toggle.textContent = theme === 'dark' ? '☀️' : '🌙';
}

function applyDashboardTheme(theme, options = {}) {
  const next = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', next);
  updateDashboardThemeToggle(next);
  if (options.persist) localStorage.setItem(DASHBOARD_THEME_KEY, next);
  if (window.FD && typeof window.FD.syncTheme === 'function') {
    window.FD.syncTheme(next);
  }
}

function syncDashboardThemeControls() {
  applyDashboardTheme(getStoredDashboardTheme() || getCurrentDashboardTheme());
}

window.DashboardTheme = {
  sync: syncDashboardThemeControls,
};

function initDashboardTheme() {
  syncDashboardThemeControls();
  const toggle = dashboardThemeToggle();
  if (!toggle) return;
  toggle.addEventListener('click', () => {
    const next = getCurrentDashboardTheme() === 'dark' ? 'light' : 'dark';
    applyDashboardTheme(next, { persist: true });
  });
}

// ─── Mobile Menu ──────────────────────────────────────
function initMobileMenu() {
  const menuBtn = dashboardMobileMenuBtn();
  const sidebar = dashboardSidebar();
  const pageContainer = dashboardPageContainer();
  if (!menuBtn || !sidebar || !pageContainer) return;
  menuBtn.addEventListener('click', () => {
    sidebar.classList.toggle('open');
  });
  pageContainer.addEventListener('click', () => {
    sidebar.classList.remove('open');
  });
}

// ─── Clock ────────────────────────────────────────────
// ─── Refresh button ──────────────────────────────
function refreshCurrentPage() {
  const p = currentPage;
  if (p === 'dashboard') loadDashboard();
  else if (p === 'agents') loadAgents();
  else if (p === 'cron') loadCron();
  else if (p === 'sessions') loadSessionsMemory();
  else if (p === 'skills') loadSkills();
  else if (p === 'docs') loadDocs();
  else if (p === 'system') loadSystem();
  else if (p === 'findata' && window.FD && typeof window.FD.refreshCurrentPage === 'function') window.FD.refreshCurrentPage();
}

function initClock() {
  const tick = () => {
    const now = new Date();
    const el = document.getElementById('topbar-time');
    if (el) el.textContent = now.toLocaleString('zh-CN');
  };
  tick();
  setInterval(tick, 1000);
}

// ─── Alert System ──────────────────────────────────
let alertCount = 0;

async function checkAlerts() {
  try {
    const d = await fetchJson('/api/alerts/check', {}, 12000);
    const nextCount = Number(d.alertsCount || 0);
    const btn = document.getElementById('alert-btn');
    if (!btn) return;
    alertCount = nextCount;
    if (nextCount > 0) {
      btn.style.display = 'flex';
      btn.innerHTML = `🔔 <span style="position:absolute;top:-2px;right:-2px;background:var(--danger);color:#fff;font-size:10px;border-radius:50%;width:16px;height:16px;display:flex;align-items:center;justify-content:center;font-weight:600">${nextCount}</span>`;
      // Also show in sidebar footer
      const st = document.getElementById('status-text');
      if (st) st.textContent = `⚠ ${nextCount} 告警`;
    } else {
      btn.style.display = 'none';
      const st = document.getElementById('status-text');
      if (st && st.textContent.includes('告警')) st.textContent = '运行中';
    }
  } catch (err) {
    console.warn('[dashboard] alert check failed:', err);
    const st = document.getElementById('status-text');
    if (st && !st.textContent.includes('告警')) st.textContent = '告警检查失败';
  }
}

function openAlerts() {
  const panel = document.getElementById('alerts-panel');
  const overlay = document.getElementById('alerts-overlay');
  if (!panel || !overlay) return;
  panel.style.display = 'block';
  overlay.style.display = 'block';
  loadAlerts();
}

function closeAlerts() {
  const panel = document.getElementById('alerts-panel');
  const overlay = document.getElementById('alerts-overlay');
  if (panel) panel.style.display = 'none';
  if (overlay) overlay.style.display = 'none';
}

async function loadAlerts() {
  const el = document.getElementById('alerts-list');
  if (!el) return;
  try {
    const d = await fetchJson('/api/alerts/list?limit=20', {}, 15000);
    if (!d.alerts?.length) {
      el.innerHTML = '<p style="color:var(--text-muted);padding:12px;text-align:center">暂无告警 ✅</p>';
      return;
    }
    el.innerHTML = d.alerts.slice().reverse().map(a => {
      const icon = a.level === 'critical' ? '🔴' : a.level === 'warning' ? '🟡' : '🔵';
      return `<div style="padding:8px 0;border-bottom:1px solid var(--border-soft)">
        <div style="display:flex;align-items:center;gap:6px">
          <span>${icon}</span>
          <span style="font-weight:600">${escHtml(a.title)}</span>
          ${a.acknowledged ? '<span class="badge" style="font-size:10px">已确认</span>' : ''}
        </div>
        <div style="margin-top:4px;font-size:12px;color:var(--text-soft)">${escHtml(a.detail)}</div>
        <div style="font-size:10px;color:var(--text-muted);margin-top:2px">${a.time ? new Date(a.time).toLocaleString('zh-CN') : '-'}</div>
      </div>`;
    }).join('');
  } catch (err) {
    el.innerHTML = `<p style="color:var(--danger);font-size:13px">加载失败：${escHtml(err.message || '未知错误')}</p>`;
  }
}

async function clearAlerts() {
  try {
    await fetchJson('/api/alerts/clear', { method: 'POST' }, 15000);
    alertCount = 0;
    const btn = document.getElementById('alert-btn');
    if (btn) btn.style.display = 'none';
    loadAlerts();
  } catch (err) {
    if (window.dash && typeof window.dash.toast === 'function') {
      window.dash.toast('清除告警失败：' + (err.message || '未知错误'));
    }
  }
}

// ─── Helpers ──────────────────────────────────────────
function renderLoading(targetId) {
  const target = document.getElementById(targetId);
  if (target) target.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';
}

function renderError(targetId, msg) {
  const target = document.getElementById(targetId);
  if (target) target.innerHTML = `<div class="loading" style="color:var(--danger)">⚠️ ${escHtml(msg)}</div>`;
}

function renderBadge(status) {
  if (status === 'ok' || status === 'active') return '<span class="badge badge-ok">正常</span>';
  if (status === 'error') return '<span class="badge badge-error">异常</span>';
  if (status === 'warn') return '<span class="badge badge-warn">注意</span>';
  return `<span class="badge">${escHtml(status)}</span>`;
}


// ─── Sidebar Collapse ─────────────────────────────────
function toggleSidebar() {
  const sidebar = dashboardSidebar();
  if (!sidebar) return;
  const collapsed = sidebar.classList.toggle('collapsed');
  localStorage.setItem('sidebar-collapsed', collapsed ? '1' : '0');
  // 图标旋转由 CSS .collapsed 状态自动处理
}

// Restore collapsed state on load
(function() {
  if (localStorage.getItem('sidebar-collapsed') === '1') {
    const sidebar = dashboardSidebar();
    if (sidebar) sidebar.classList.add('collapsed');
    // 图标旋转由 CSS .collapsed 状态自动处理
  }
})();
