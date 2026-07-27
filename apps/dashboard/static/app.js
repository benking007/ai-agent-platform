/**
 * OpenClaw System Dashboard — Main App
 */

const PAGES = [
  { id: 'dashboard', icon: '📊', label: '总览' },
  { id: 'findata',   icon: '💹', label: 'fin-data' },
  { id: 'whitepig',  icon: '🐷', label: '白猪' },
  { id: 'agents',    icon: '🤖', label: 'Agent' },
  { id: 'cron',      icon: '⏰', label: '任务' },
  { id: 'sessions',  icon: '📋', label: '会话' },
  { id: 'bgjob',     icon: '🎯', label: '后台任务' },
  { id: 'subtasks',  icon: '📨', label: '子任务' },
  { id: 'skills',    icon: '🧩', label: '技能' },
  { id: 'docs',      icon: '📄', label: '文档' },
  { id: 'system',    icon: '⚙️', label: '系统' },
];

let currentPage = 'dashboard';

// ─── Init ────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  buildSidebar();
  initTheme();
  initMobileMenu();
  initClock();
  loadDashboard();
  switchPage('dashboard');

  // Auto-refresh every 60s
  // Check alerts every 2 minutes
  checkAlerts();
  setInterval(checkAlerts, 120000);

  setInterval(() => {
    if (currentPage === 'dashboard') loadDashboard();
  }, 60000);
});

// ─── Sidebar ─────────────────────────────────────────
function buildSidebar() {
  const nav = document.getElementById('sidebar-nav');
  nav.innerHTML = PAGES.map(p => `
    <button class="nav-item" data-page="${p.id}" onclick="switchPage('${p.id}')">
      <span class="nav-icon">${p.icon}</span>
      <span>${p.label}</span>
      ${p.badge ? `<span class="nav-badge">${p.badge}</span>` : ''}
    </button>
  `).join('');
}

function switchPage(pageId) {
  currentPage = pageId;
  document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));

  const pageEl = document.getElementById(`page-${pageId}`);
  if (pageEl) pageEl.classList.add('active');
  const navEl = document.querySelector(`.nav-item[data-page="${pageId}"]`);
  if (navEl) navEl.classList.add('active');

  const pageInfo = PAGES.find(p => p.id === pageId);
  document.getElementById('topbar-title').textContent = `${pageInfo.icon} ${pageInfo.label}`;

  // Log page navigation
  fetch('/api/audit/log?limit=1').catch(() => {});

  // Lazy load pages
  if (pageId === 'dashboard') loadDashboard();
  if (pageId === 'docs') loadDocs();
  if (pageId === 'whitepig') loadWhitePig();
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
function initTheme() {
  const toggle = document.getElementById('theme-toggle');
  const saved = localStorage.getItem('dashboard-theme');
  if (saved === 'dark') {
    document.documentElement.setAttribute('data-theme', 'dark');
    toggle.textContent = '☀️';
  }
  toggle.addEventListener('click', () => {
    const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
    document.documentElement.setAttribute('data-theme', isDark ? 'light' : 'dark');
    toggle.textContent = isDark ? '🌙' : '☀️';
    localStorage.setItem('dashboard-theme', isDark ? 'light' : 'dark');
  });
}

// ─── Mobile Menu ──────────────────────────────────────
function initMobileMenu() {
  document.getElementById('mobile-menu-btn').addEventListener('click', () => {
    document.getElementById('sidebar').classList.toggle('open');
  });
  document.querySelector('.page-container').addEventListener('click', () => {
    document.getElementById('sidebar').classList.remove('open');
  });
}

// ─── Clock ────────────────────────────────────────────
// ─── Refresh button ──────────────────────────────
function refreshCurrentPage() {
  const p = currentPage;
  if (p === 'dashboard') loadDashboard();
  else if (p === 'whitepig') loadWhitePig();
  else if (p === 'agents') loadAgents();
  else if (p === 'cron') loadCron();
  else if (p === 'sessions') loadSessionsMemory();
  else if (p === 'skills') loadSkills();
  else if (p === 'docs') loadDocs();
  else if (p === 'system') loadSystem();
}

function initClock() {
  const tick = () => {
    const now = new Date();
    document.getElementById('topbar-time').textContent = now.toLocaleString('zh-CN');
  };
  tick();
  setInterval(tick, 1000);
}

// ─── Alert System ──────────────────────────────────
let alertCount = 0;

async function checkAlerts() {
  try {
    const resp = await fetch('/api/alerts/check');
    const d = await resp.json();
    if (d.alertsCount > alertCount) {
      alertCount = d.alertsCount;
      const btn = document.getElementById('alert-btn');
      btn.style.display = 'flex';
      btn.innerHTML = `🔔 <span style="position:absolute;top:-2px;right:-2px;background:var(--danger);color:#fff;font-size:10px;border-radius:50%;width:16px;height:16px;display:flex;align-items:center;justify-content:center;font-weight:600">${d.alertsCount}</span>`;
      // Also show in sidebar footer
      const st = document.getElementById('status-text');
      if (st && !st.innerHTML.includes('⚠')) st.innerHTML = `⚠ ${d.alertsCount} 告警`;
    }
  } catch {}
}

function openAlerts() {
  const panel = document.getElementById('alerts-panel');
  const overlay = document.getElementById('alerts-overlay');
  panel.style.display = 'block';
  overlay.style.display = 'block';
  loadAlerts();
}

function closeAlerts() {
  document.getElementById('alerts-panel').style.display = 'none';
  document.getElementById('alerts-overlay').style.display = 'none';
}

async function loadAlerts() {
  const el = document.getElementById('alerts-list');
  try {
    const resp = await fetch('/api/alerts/list?limit=20');
    const d = await resp.json();
    if (!d.alerts?.length) {
      el.innerHTML = '<p style="color:var(--text-muted);padding:12px;text-align:center">暂无告警 ✅</p>';
      return;
    }
    el.innerHTML = d.alerts.slice().reverse().map(a => {
      const icon = a.level === 'critical' ? '🔴' : a.level === 'warning' ? '🟡' : '🔵';
      return `<div style="padding:8px 0;border-bottom:1px solid var(--border-soft)">
        <div style="display:flex;align-items:center;gap:6px">
          <span>${icon}</span>
          <span style="font-weight:600">${a.title}</span>
          ${a.acknowledged ? '<span class="badge" style="font-size:10px">已确认</span>' : ''}
        </div>
        <div style="margin-top:4px;font-size:12px;color:var(--text-soft)">${a.detail}</div>
        <div style="font-size:10px;color:var(--text-muted);margin-top:2px">${new Date(a.time).toLocaleString('zh-CN')}</div>
      </div>`;
    }).join('');
  } catch { el.innerHTML = '<p style="color:var(--danger);font-size:13px">加载失败</p>'; }
}

async function clearAlerts() {
  await fetch('/api/alerts/clear', { method: 'POST' });
  document.getElementById('alert-btn').style.display = 'none';
  loadAlerts();
}

// ─── Helpers ──────────────────────────────────────────
function renderLoading(targetId) {
  document.getElementById(targetId).innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';
}

function renderError(targetId, msg) {
  document.getElementById(targetId).innerHTML = `<div class="loading" style="color:var(--danger)">⚠️ ${msg}</div>`;
}

function renderBadge(status) {
  if (status === 'ok' || status === 'active') return '<span class="badge badge-ok">正常</span>';
  if (status === 'error') return '<span class="badge badge-error">异常</span>';
  if (status === 'warn') return '<span class="badge badge-warn">注意</span>';
  return `<span class="badge">${status}</span>`;
}


// ─── Sidebar Collapse ─────────────────────────────────
function toggleSidebar() {
  const sidebar = document.getElementById('sidebar');
  const collapsed = sidebar.classList.toggle('collapsed');
  localStorage.setItem('sidebar-collapsed', collapsed ? '1' : '0');
  // 图标旋转由 CSS .collapsed 状态自动处理
}

// Restore collapsed state on load
(function() {
  if (localStorage.getItem('sidebar-collapsed') === '1') {
    const sidebar = document.getElementById('sidebar');
    if (sidebar) sidebar.classList.add('collapsed');
    // 图标旋转由 CSS .collapsed 状态自动处理
  }
})();
