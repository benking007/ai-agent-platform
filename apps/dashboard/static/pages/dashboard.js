/**
 * Dashboard page — 系统总览
 *
 * 数据链路（单源）：loadDashboard() 独占 fetch('/api/dashboard/status')。
 * - React 已登记且 DashboardPage 已挂载 → FD.renderDashboardReact(data)
 * - 否则走 dashboardRenderNative（原 innerHTML 路径，完整保留）
 * 轮询：app.js setInterval 60s + 顶栏 refresh 仍调用 loadDashboard，不在组件内再 fetch。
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
let dashboardReactEnabled = false;
let _dashboardReactSetState = null;
const _dashboardReactCache = { data: null, error: null };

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
  if (Number.isNaN(date.getTime())) return '-';
  return date.toLocaleTimeString('zh-CN');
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

function dashboardServiceBadgeMeta(service) {
  const status = service && service.status;
  if (status === 'ok') return { status: 'success', text: '正常' };
  if (status === 'warn' || status === 'warning') return { status: 'warning', text: '注意' };
  return { status: 'error', text: '异常' };
}

function dashboardCronBadgeMeta(status) {
  const s = dashboardDisplayValue(status, 'unknown');
  if (s === 'ok' || s === 'active') return { status: 'success', text: '正常' };
  if (s === 'error') return { status: 'error', text: '异常' };
  if (s === 'warn') return { status: 'warning', text: '注意' };
  return { status: 'default', text: String(s) };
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
  const { grid, agentsList, cronRecent } = elements || {};
  if (grid) grid.innerHTML = `<div class="loading" style="color:var(--danger)">⚠ 无法连接后端: ${escapedMessage}</div>`;
  if (agentsList) agentsList.innerHTML = `<p style="color:var(--danger);padding:12px">策略Agent 状态加载失败：${escapedMessage}</p>`;
  if (cronRecent) cronRecent.innerHTML = `<p style="color:var(--danger);padding:12px">Cron 记录加载失败：${escapedMessage}</p>`;
  const dot = document.getElementById('status-dot');
  if (dot) dot.className = 'status-dot error';
  const statusText = document.getElementById('status-text');
  if (statusText) statusText.textContent = '连接失败';
}

function updateDashboardChrome(data, error) {
  const dot = document.getElementById('status-dot');
  const statusText = document.getElementById('status-text');
  const timeEl = document.getElementById('dashboard-time');
  if (error) {
    if (dot) dot.className = 'status-dot error';
    if (statusText) statusText.textContent = '连接失败';
    return;
  }
  const safeData = dashboardObject(data);
  const services = dashboardObject(safeData.services);
  const okCount = Object.values(services).filter(s => dashboardObject(s).status === 'ok').length;
  const totalCount = Object.values(services).length;
  const servicesAllOk = totalCount > 0 && okCount === totalCount;
  if (dot) dot.className = 'status-dot ' + (servicesAllOk ? 'ok' : okCount > 0 ? 'warn' : 'error');
  if (statusText) {
    statusText.textContent = totalCount
      ? (servicesAllOk ? '全部正常' : `${okCount}/${totalCount} 正常`)
      : '服务状态未知';
  }
  if (timeEl) timeEl.textContent = `更新于 ${formatDashboardClockTime(safeData.timestamp)}`;
}

function setDashboardViewMode(mode) {
  const native = document.getElementById('dashboard-native-root');
  const host = document.querySelector('#page-dashboard > .page-container');
  if (mode === 'react') {
    if (native) native.style.display = 'none';
    if (host) {
      host.style.display = '';
      host.style.padding = '0';
      host.style.flex = 'none';
    }
  } else {
    if (native) native.style.display = '';
    if (host) host.style.display = 'none';
  }
}

function renderDashboardReact(data, error) {
  _dashboardReactCache.data = data || null;
  _dashboardReactCache.error = error || null;
  if (typeof _dashboardReactSetState === 'function') {
    _dashboardReactSetState({
      data: _dashboardReactCache.data,
      error: _dashboardReactCache.error,
      loading: false,
    });
    return true;
  }
  return false;
}

function getDashboardAntdRuntime() {
  try {
    const rt = (window.FD && window.FD.antd) || window.__FD_ANTD || {};
    const React = rt.React || window.React;
    const antd = rt.antd || window.antd;
    if (React && antd && typeof React.createElement === 'function' && React.Component) {
      return { React: React, antd: antd };
    }
  } catch (err) { /* vendor 未就绪 */ }
  return null;
}

function createDashboardPageClass(React, antd) {
  const h = React.createElement;
  const Statistic = antd.Statistic;
  const Card = antd.Card;
  const Table = antd.Table;
  const Badge = antd.Badge;
  const Tag = antd.Tag;
  const Spin = antd.Spin;
  const Empty = antd.Empty;
  const Alert = antd.Alert;
  const Row = antd.Row;
  const Col = antd.Col;

  function DashboardPage(props) {
    React.Component.call(this, props);
    this.state = {
      data: _dashboardReactCache.data,
      error: _dashboardReactCache.error,
      loading: !_dashboardReactCache.data && !_dashboardReactCache.error,
    };
  }
  DashboardPage.prototype = Object.create(React.Component.prototype);
  DashboardPage.prototype.constructor = DashboardPage;

  DashboardPage.prototype.componentDidMount = function () {
    const self = this;
    _dashboardReactSetState = function (next) { self.setState(next); };
    if (window.FD) window.FD.renderDashboardReact = renderDashboardReact;
    setDashboardViewMode('react');
    if (_dashboardReactCache.data || _dashboardReactCache.error) {
      this.setState({
        data: _dashboardReactCache.data,
        error: _dashboardReactCache.error,
        loading: false,
      });
    }
  };

  DashboardPage.prototype.componentWillUnmount = function () {
    if (_dashboardReactSetState) _dashboardReactSetState = null;
    setDashboardViewMode('native');
  };

  DashboardPage.prototype.render = function () {
    const data = dashboardObject(this.state.data);
    const error = this.state.error;
    const loading = this.state.loading;

    if (loading && !this.state.data) {
      return h('div', { style: { minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' } },
        h(Spin, { tip: '加载总览…' }, h('div', { style: { minHeight: 80 } }))
      );
    }

    if (error && !this.state.data) {
      return h(Alert, {
        type: 'error',
        showIcon: true,
        message: '无法连接后端',
        description: String((error && error.message) || error || '未知错误'),
      });
    }

    const counts = dashboardObject(data.counts);
    const services = dashboardObject(data.services);
    const cron = dashboardObject(data.cron);
    const agentsRaw = dashboardArray(data.agents);
    const recentRuns = dashboardArray(cron.recentRuns).filter(dashboardIsObject);
    const okCount = Object.values(services).filter(s => dashboardObject(s).status === 'ok').length;
    const totalCount = Object.values(services).length;
    const servicesAllOk = totalCount > 0 && okCount === totalCount;
    const skillsStat = renderDashboardSkills(data);
    const strategyAgentCount = dashboardDisplayValue(
      counts.agents,
      agentsRaw.filter(agent => getDashboardAgentType(agent).isStrategy).length,
    );
    const cronEnabled = dashboardDisplayValue(cron.enabled);
    const cronTotal = dashboardDisplayValue(cron.total);
    const dayType = data.isWeekday == null ? '日历未知' : data.isWeekday ? '📅 交易日' : '🏖️ 周末';

    const serviceKeys = dashboardKnownFirstKeys(services, ['finData', 'dashboard', 'agim']);
    const serviceNodes = serviceKeys.map(function (k) {
      const meta = DASHBOARD_SERVICE_META[k] || {};
      const badge = dashboardServiceBadgeMeta(services[k]);
      return h('span', { key: k, style: { marginRight: 12 } },
        (meta.label || k) + ' ',
        h(Badge, { status: badge.status, text: badge.text })
      );
    });
    const aspd = dashboardObject(data.aspd);
    if (Object.keys(aspd).length) {
      const sourceCount = Number(aspd.source_count || 0);
      if (!sourceCount) {
        serviceNodes.push(h(Tag, { key: 'aspd' }, 'ASPD: 待触发'));
      } else {
        serviceNodes.push(h(Tag, {
          key: 'aspd',
          color: aspd.fail_count > 0 ? 'warning' : 'default',
        }, 'ASPD: ' + dashboardDisplayValue(aspd.ok_count, 0) + '🟢 '
          + dashboardDisplayValue(aspd.fail_count, 0) + '🔴 / ' + sourceCount));
      }
    }

    const agents = agentsRaw.filter(dashboardIsObject).map(function (a, idx) {
      const type = getDashboardAgentType(a);
      return {
        key: a.name || idx,
        name: dashboardDisplayValue(a.name, '未命名'),
        typeLabel: type.label,
        isStrategy: type.isStrategy,
        hasContext: Boolean(a.hasContext),
        lastUpdated: formatDashboardTime(a.lastUpdated),
      };
    });

    const agentColumns = [
      { title: '名称', dataIndex: 'name', key: 'name' },
      {
        title: '类型',
        dataIndex: 'typeLabel',
        key: 'type',
        render: function (text, row) {
          return h(Tag, { color: row.isStrategy ? 'green' : 'orange' }, text);
        },
      },
      {
        title: '状态文件',
        dataIndex: 'hasContext',
        key: 'ctx',
        render: function (has) {
          return has ? h(Tag, { color: 'success' }, 'context.md') : h(Tag, { color: 'warning' }, '无');
        },
      },
      { title: '最后更新', dataIndex: 'lastUpdated', key: 'ts' },
    ];

    const cronRows = recentRuns.map(function (r, idx) {
      return {
        key: (r.jobId || 'job') + '-' + idx,
        jobId: dashboardDisplayValue(r.jobId, '未知任务'),
        status: dashboardDisplayValue(r.status, 'unknown'),
        ts: formatDashboardTime(r.ts),
      };
    });
    const cronColumns = [
      { title: '任务', dataIndex: 'jobId', key: 'jobId' },
      {
        title: '状态',
        dataIndex: 'status',
        key: 'status',
        render: function (status) {
          const meta = dashboardCronBadgeMeta(status);
          return h(Badge, { status: meta.status, text: meta.text });
        },
      },
      { title: '时间', dataIndex: 'ts', key: 'ts' },
    ];

    const tableLocale = { emptyText: h(Empty, { description: '暂无数据', image: Empty.PRESENTED_IMAGE_SIMPLE }) };

    return h('div', { className: 'fd-dashboard-react' },
      h('div', { className: 'page-header' },
        h('h3', null, '系统总览'),
        h('span', { className: 'text-muted' }, '更新于 ' + formatDashboardClockTime(data.timestamp))
      ),
      error ? h(Alert, {
        type: 'warning',
        showIcon: true,
        message: '最近一次刷新失败，展示缓存数据',
        description: String((error && error.message) || error),
        style: { marginBottom: 16 },
      }) : null,
      h(Row, { gutter: [16, 16] },
        h(Col, { xs: 24, sm: 12, lg: 6 },
          h(Card, { size: 'small' },
            h(Statistic, {
              title: '服务状态',
              value: totalCount ? okCount : '—',
              suffix: totalCount ? '/ ' + totalCount : '',
              valueStyle: { color: servicesAllOk ? '#52c41a' : '#faad14' },
            }),
            h('div', { style: { marginTop: 8, fontSize: 13 } },
              serviceNodes.length ? serviceNodes : '服务状态未知')
          )
        ),
        h(Col, { xs: 24, sm: 12, lg: 6 },
          h(Card, { size: 'small' },
            h(Statistic, { title: '技能', value: skillsStat.value }),
            h('div', { style: { marginTop: 8, color: 'rgba(0,0,0,0.45)', fontSize: 13 } }, skillsStat.sub)
          )
        ),
        h(Col, { xs: 24, sm: 12, lg: 6 },
          h(Card, { size: 'small' },
            h(Statistic, { title: '策略Agent', value: strategyAgentCount }),
            h('div', { style: { marginTop: 8, color: 'rgba(0,0,0,0.45)', fontSize: 13 } }, '策略Agent数量')
          )
        ),
        h(Col, { xs: 24, sm: 12, lg: 6 },
          h(Card, { size: 'small' },
            h(Statistic, {
              title: 'Cron 任务',
              value: cronEnabled,
              suffix: '/ ' + cronTotal,
            }),
            h('div', { style: { marginTop: 8, color: 'rgba(0,0,0,0.45)', fontSize: 13 } }, dayType)
          )
        )
      ),
      h(Row, { gutter: [16, 16], style: { marginTop: 16 } },
        h(Col, { xs: 24, lg: 12 },
          h(Card, { title: '策略Agent', size: 'small' },
            agents.length
              ? h(Table, {
                  size: 'small',
                  columns: agentColumns,
                  dataSource: agents,
                  pagination: false,
                  locale: tableLocale,
                })
              : h(Empty, { description: '无活跃策略Agent', image: Empty.PRESENTED_IMAGE_SIMPLE })
          )
        ),
        h(Col, { xs: 24, lg: 12 },
          h(Card, { title: 'Cron 最近运行', size: 'small' },
            cronRows.length
              ? h(Table, {
                  size: 'small',
                  columns: cronColumns,
                  dataSource: cronRows,
                  pagination: false,
                  locale: tableLocale,
                })
              : h(Empty, { description: '无最近运行记录', image: Empty.PRESENTED_IMAGE_SIMPLE })
          )
        )
      )
    );
  };

  return DashboardPage;
}

function tryRegisterDashboardReactPage() {
  const reg = window.FD && window.FD.registerReactPage;
  if (typeof reg !== 'function') return false;
  if (dashboardReactEnabled) return true;
  const rt = getDashboardAntdRuntime();
  if (!rt) return false;
  try {
    const DashboardPage = createDashboardPageClass(rt.React, rt.antd);
    reg('dashboard', DashboardPage);
    if (window.FD) window.FD.renderDashboardReact = renderDashboardReact;
    dashboardReactEnabled = true;
    return true;
  } catch (err) {
    dashboardReactEnabled = false;
    if (window.console) console.warn('[dashboard] registerReactPage 失败，回退原生', err);
    return false;
  }
}

(function bootDashboardReact() {
  if (tryRegisterDashboardReactPage()) return;
  let tries = 20;
  const timer = setInterval(function () {
    tries -= 1;
    if (tryRegisterDashboardReactPage() || tries <= 0) clearInterval(timer);
  }, 300);
})();

function dashboardRenderNative(data) {
  const grid = document.getElementById('stat-grid');
  const agentsList = document.getElementById('agents-list');
  const cronRecent = document.getElementById('cron-recent');
  const timeEl = document.getElementById('dashboard-time');
  if (!grid || !agentsList || !cronRecent || !timeEl) return;

  const safeData = dashboardObject(data);
  const counts = dashboardObject(safeData.counts);
  const services = dashboardObject(safeData.services);
  const cron = dashboardObject(safeData.cron);
  const agentsRaw = dashboardArray(safeData.agents);
  const recentRuns = dashboardArray(cron.recentRuns).filter(dashboardIsObject);

  timeEl.textContent = `更新于 ${formatDashboardClockTime(safeData.timestamp)}`;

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

  const servicesOk = Object.values(services).filter(s => dashboardObject(s).status === 'ok').length;
  const servicesTotal = Object.values(services).length;
  const skillsStat = renderDashboardSkills(safeData);
  const strategyAgentCount = dashboardDisplayValue(
    counts.agents,
    agentsRaw.filter(agent => getDashboardAgentType(agent).isStrategy).length,
  );
  const cronEnabled = dashboardDisplayValue(cron.enabled);
  const cronTotal = dashboardDisplayValue(cron.total);
  const dayType = safeData.isWeekday == null ? '日历未知' : safeData.isWeekday ? '📅 交易日' : '🏖️ 周末';

  grid.innerHTML = `
      <div class="stat-card">
        <div class="stat-label">服务状态</div>
        <div class="stat-value" style="color:${servicesAllOk ? 'var(--success)' : 'var(--warning)'}">${servicesTotal ? `${servicesOk}/${servicesTotal}` : '—'}</div>
        <div class="stat-sub">${renderDashboardServices(safeData)}</div>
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
}

async function loadDashboard() {
  const grid = document.getElementById('stat-grid');
  const agentsList = document.getElementById('agents-list');
  const cronRecent = document.getElementById('cron-recent');

  try {
    const data = dashboardObject(await fetchDashboardStatus());
    updateDashboardChrome(data, null);
    _dashboardReactCache.data = data;
    _dashboardReactCache.error = null;
    if (dashboardReactEnabled && renderDashboardReact(data, null)) {
      setDashboardViewMode('react');
      return;
    }
    setDashboardViewMode('native');
    dashboardRenderNative(data);
  } catch (e) {
    updateDashboardChrome(null, e);
    setDashboardViewMode('native');
    renderDashboardLoadError(e, { grid, agentsList, cronRecent });
  }
}
