/**
 * Dashboard page — 系统总览
 */

const DASHBOARD_STRATEGY_AGENT_NAMES = new Set([
  'portfolio-tracker',
  'gold-tracker',
  'stock-tracker',
  'gold-intraday',
]);

const DASHBOARD_STATUS_URL = '/api/dashboard/status';

let dashboardShowCliAgents = false;
let dashboardRenderAgentsTable = null;

const DASHBOARD_SERVICE_META = {
  finData: { label: 'fin-data' },
  dashboard: { label: '面板' },
  agim: { label: 'agim' },
};

function escapeDashboardHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[ch]));
}

function dashboardIsObject(value) {
  return value != null && typeof value === 'object' && !Array.isArray(value);
}

function dashboardObject(value) {
  return dashboardIsObject(value) ? value : {};
}

function dashboardArray(value) {
  return Array.isArray(value) ? value : [];
}

function dashboardDisplayValue(value, fallback = '—') {
  return value == null || value === '' ? fallback : value;
}

function getDashboardAgentType(agent) {
  const isStrategy = DASHBOARD_STRATEGY_AGENT_NAMES.has(agent && agent.name) || Boolean(agent && agent.hasContext);
  return {
    isStrategy,
    label: isStrategy ? '策略Agent' : 'CLI 角色',
    badgeClass: isStrategy ? 'badge-ok' : 'badge-warn',
  };
}

function formatDashboardTime(value) {
  if (!value) return '-';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '-' : date.toLocaleString('zh-CN');
}

function formatDashboardClockTime(value) {
  if (!value) return '-';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '-' : date.toLocaleTimeString('zh-CN');
}

function dashboardKnownFirstKeys(obj, preferred) {
  const source = dashboardObject(obj);
  const keys = [];
  preferred.forEach(k => {
    if (source[k] != null) keys.push(k);
  });
  Object.keys(source).forEach(k => {
    if (!keys.includes(k)) keys.push(k);
  });
  return keys;
}

function dashboardFirstDefined(...values) {
  return values.find(v => v != null);
}

function dashboardStatusLight(service) {
  const status = service && service.status;
  if (status === 'ok') return '🟢';
  if (status === 'warn' || status === 'warning') return '🟡';
  return '🔴';
}

function renderDashboardServices(data) {
  const safeData = dashboardObject(data);
  const services = dashboardObject(safeData.services);
  const parts = dashboardKnownFirstKeys(services, ['finData', 'dashboard', 'agim']).map(k => {
    const meta = DASHBOARD_SERVICE_META[k] || {};
    return `${escapeDashboardHtml(meta.label || k)}: ${dashboardStatusLight(services[k])}`;
  });

  const a = dashboardObject(safeData.aspd);
  if (Object.keys(a).length) {
    const sourceCount = Number(a.source_count || 0);
    if (!sourceCount) {
      parts.push('<span style="color:var(--text-muted)">ASPD: 待触发</span>');
    } else {
      const failColor = a.fail_count > 0 ? 'var(--warning)' : 'var(--text-muted)';
      parts.push(`<span style="color:${failColor}">ASPD: ${escapeDashboardHtml(dashboardDisplayValue(a.ok_count, 0))}🟢 ${escapeDashboardHtml(dashboardDisplayValue(a.fail_count, 0))}🔴 / ${escapeDashboardHtml(sourceCount)}</span>`);
    }
  }

  return parts.length ? parts.join(' | ') : '服务状态未知';
}

function renderDashboardSkills(data) {
  const safeData = dashboardObject(data);
  const counts = dashboardObject(safeData.counts);
  const opencodeSkills = dashboardFirstDefined(
    counts.opencode_skills,
    counts.opencodeSkills,
    counts.skills,
    safeData.opencode_skills,
    safeData.opencodeSkills,
    safeData.skills,
  );
  const agimSkills = dashboardFirstDefined(
    counts.agim_skills,
    counts.agimSkills,
    safeData.agim_skills,
    safeData.agimSkills,
  );

  const opencodeNum = Number(opencodeSkills);
  const agimNum = Number(agimSkills);
  const hasOpencode = opencodeSkills != null && !Number.isNaN(opencodeNum);
  const hasAgim = agimSkills != null && !Number.isNaN(agimNum);

  if (hasAgim) {
    const total = (hasOpencode ? opencodeNum : 0) + agimNum;
    const opencodeText = hasOpencode ? opencodeNum : '—';
    return { value: total, sub: `opencode ${opencodeText} · agim ${agimNum}` };
  }

  return {
    value: hasOpencode ? opencodeNum : '—',
    sub: hasOpencode ? `opencode ${opencodeNum}` : 'opencode skills',
  };
}

async function fetchDashboardStatus() {
  const resp = await fetch(DASHBOARD_STATUS_URL);
  if (!resp.ok) {
    throw new Error(`HTTP ${resp.status}: ${resp.statusText || '请求失败'}`);
  }

  try {
    return await resp.json();
  } catch (err) {
    throw new Error(`响应 JSON 解析失败：${err.message || '未知错误'}`);
  }
}

function dashboardRenderAgentsImmediately() {
  if (typeof dashboardRenderAgentsTable === 'function') dashboardRenderAgentsTable();
}

function ensureDashboardAgentsShell(agentsList) {
  let summaryEl = document.getElementById('dashboard-agent-summary');
  let rowsEl = document.getElementById('dashboard-agent-rows');

  if (!summaryEl || !rowsEl) {
    agentsList.innerHTML = `
      <div id="dashboard-agent-summary" style="font-size:12px;color:var(--text-muted);margin-bottom:8px"></div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>名称</th><th>类型</th><th>状态文件</th><th>最后更新</th></tr>
          </thead>
          <tbody id="dashboard-agent-rows"></tbody>
        </table>
      </div>
    `;
    summaryEl = document.getElementById('dashboard-agent-summary');
    rowsEl = document.getElementById('dashboard-agent-rows');
  }

  const toggleButton = document.getElementById('dashboard-agent-toggle');
  if (toggleButton) toggleButton.remove();

  return { summaryEl, rowsEl };
}

function renderDashboardLoadError(error, elements) {
  const message = error && error.message ? error.message : '未知错误';
  const escapedMessage = escapeDashboardHtml(message);
  const { grid, agentsList, cronRecent } = elements;
  if (grid) grid.innerHTML = `<div class="loading" style="color:var(--danger)">⚠ 无法连接后端: ${escapedMessage}</div>`;
  if (agentsList) agentsList.innerHTML = `<p style="color:var(--danger);padding:12px">策略Agent 状态加载失败：${escapedMessage}</p>`;
  if (cronRecent) cronRecent.innerHTML = `<p style="color:var(--danger);padding:12px">Cron 记录加载失败：${escapedMessage}</p>`;
  const dot = document.getElementById('status-dot');
  if (dot) dot.className = 'status-dot error';
  const statusText = document.getElementById('status-text');
  if (statusText) statusText.textContent = '连接失败';
}

async function loadDashboard() {
  const grid = document.getElementById('stat-grid');
  const agentsList = document.getElementById('agents-list');
  const cronRecent = document.getElementById('cron-recent');
  const timeEl = document.getElementById('dashboard-time');

  if (!grid || !agentsList || !cronRecent || !timeEl) return;

  try {
    const data = dashboardObject(await fetchDashboardStatus());
    const counts = dashboardObject(data.counts);
    const services = dashboardObject(data.services);
    const cron = dashboardObject(data.cron);
    const agentsRaw = dashboardArray(data.agents);
    const recentRuns = dashboardArray(cron.recentRuns).filter(dashboardIsObject);

    timeEl.textContent = `更新于 ${formatDashboardClockTime(data.timestamp)}`;

    // Status dot
    const okCount = Object.values(services).filter(s => dashboardObject(s).status === 'ok').length;
    const totalCount = Object.values(services).length;
    const servicesAllOk = totalCount > 0 && okCount === totalCount;
    const dot = document.getElementById('status-dot');
    if (dot) dot.className = 'status-dot ' + (servicesAllOk ? 'ok' : okCount > 0 ? 'warn' : 'error');
    const statusText = document.getElementById('status-text');
    if (statusText) {
      statusText.textContent = totalCount
        ? (servicesAllOk ? '全部正常' : `${okCount}/${totalCount} 正常`)
        : '服务状态未知';
    }

    // Stat cards
    const servicesOk = Object.values(services).filter(s => dashboardObject(s).status === 'ok').length;
    const servicesTotal = Object.values(services).length;
    const skillsStat = renderDashboardSkills(data);
    const strategyAgentCount = dashboardDisplayValue(
      counts.agents,
      agentsRaw.filter(agent => getDashboardAgentType(agent).isStrategy).length,
    );
    const cronEnabled = dashboardDisplayValue(cron.enabled);
    const cronTotal = dashboardDisplayValue(cron.total);
    const dayType = data.isWeekday == null ? '日历未知' : data.isWeekday ? '📅 交易日' : '🏖️ 周末';

    grid.innerHTML = `
      <div class="stat-card">
        <div class="stat-label">服务状态</div>
        <div class="stat-value" style="color:${servicesAllOk ? 'var(--success)' : 'var(--warning)'}">${servicesTotal ? `${servicesOk}/${servicesTotal}` : '—'}</div>
        <div class="stat-sub">${renderDashboardServices(data)}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">技能</div>
        <div class="stat-value">${escapeDashboardHtml(skillsStat.value)}</div>
        <div class="stat-sub">${escapeDashboardHtml(skillsStat.sub)}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">策略Agent</div>
        <div class="stat-value">${escapeDashboardHtml(strategyAgentCount)}</div>
        <div class="stat-sub">策略Agent数量</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Cron 任务</div>
        <div class="stat-value">${escapeDashboardHtml(cronEnabled)}<span style="font-size:14px;color:var(--text-muted)">/${escapeDashboardHtml(cronTotal)}</span></div>
        <div class="stat-sub">${escapeDashboardHtml(dayType)}</div>
      </div>
    `;

    // Strategy agents list
    const agents = agentsRaw.filter(dashboardIsObject).map(a => ({
      ...a,
      type: getDashboardAgentType(a),
    }));
    if (agents.length) {
      const { summaryEl, rowsEl } = ensureDashboardAgentsShell(agentsList);

      const renderAgentsTable = () => {
        const visibleAgents = agents;

        summaryEl.textContent = '';

        rowsEl.innerHTML = visibleAgents.length
          ? visibleAgents.map(agent => `
            <tr>
              <td style="font-weight:600">${escapeDashboardHtml(dashboardDisplayValue(agent.name, '未命名'))}</td>
              <td><span class="badge ${agent.type.badgeClass}">${agent.type.label}</span></td>
              <td>${agent.hasContext ? '✅ context.md' : '⚠ 无'}</td>
              <td style="font-size:12px;color:var(--text-muted)">${escapeDashboardHtml(formatDashboardTime(agent.lastUpdated))}</td>
            </tr>
          `).join('')
          : '<tr><td colspan="4" style="padding:12px;color:var(--text-muted);text-align:center">无可显示策略Agent</td></tr>';
      };

      dashboardRenderAgentsTable = renderAgentsTable;
      dashboardRenderAgentsImmediately();
    } else {
      dashboardRenderAgentsTable = null;
      agentsList.innerHTML = '<p style="color:var(--text-muted);padding:12px">无活跃策略Agent</p>';
    }

    // Cron recent runs
    if (recentRuns.length) {
      cronRecent.innerHTML = recentRuns.map(r => `
        <div style="display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--border-soft);font-size:13px">
          <span style="font-weight:500;min-width:180px">${escapeDashboardHtml(dashboardDisplayValue(r.jobId, '未知任务'))}</span>
          ${renderBadge(dashboardDisplayValue(r.status, 'unknown'))}
          <span style="font-size:11px;color:var(--text-muted);margin-left:auto">${escapeDashboardHtml(formatDashboardTime(r.ts))}</span>
        </div>
      `).join('');
    } else {
      cronRecent.innerHTML = '<p style="color:var(--text-muted);padding:12px">无最近运行记录</p>';
    }

  } catch (e) {
    renderDashboardLoadError(e, { grid, agentsList, cronRecent });
  }
}
