/**
 * Agents Page — Agent 可视化面板
 *
 * 数据链路（单源）：loadAgents() 独占 /api/agents/list + execution/status + redk status。
 * React 已挂载 → renderAgentsReact(cache)；否则 agentsRenderNative。
 * RedK 监控卡 HTML 仍由 _buildRedkCard 生成（按钮 onclick 全局函数），刷新走同一缓存。
 */

let _agentExecData = null;
let _redkStatusData = null;
let _redkTimers = [];
let _redkRefreshInFlight = false;
let _agentsListData = null;
let agentsReactEnabled = false;
let _agentsReactSetState = null;
const _agentsReactCache = { agents: null, exec: null, redk: null, error: null, loading: false };
let _agentsDetail = { open: false, name: '', kind: '', loading: false, error: null, data: null };

const REDK_STATUS_URL = '/api/findata/api/v1/redk-short-wave/status';

function setAgentsViewMode(mode) {
  const native = document.getElementById('agents-native-root');
  const host = document.querySelector('#page-agents > .page-container');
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

function renderAgentsReact() {
  if (typeof _agentsReactSetState === 'function') {
    _agentsReactSetState({
      agents: _agentsReactCache.agents,
      exec: _agentsReactCache.exec,
      redk: _agentsReactCache.redk,
      error: _agentsReactCache.error,
      loading: _agentsReactCache.loading,
      detail: Object.assign({}, _agentsDetail),
    });
    return true;
  }
  return false;
}

function getAgentsAntdRuntime() {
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

async function loadAgents() {
  const el = document.getElementById('agents-page-inner');
  if (el && !(agentsReactEnabled && _agentsReactSetState)) {
    el.innerHTML = '<div class="loading"><span class="spinner"></span></div>';
  } else {
    _agentsReactCache.loading = true;
    renderAgentsReact();
  }
  _redkClearTimers();

  try {
    const [agentsResp, execResp, redkResp] = await Promise.all([
      fetch('/api/agents/list'),
      fetch('/api/agents/execution/status'),
      fetch(REDK_STATUS_URL).catch((e) => e),
    ]);
    const d = await agentsResp.json();
    _agentExecData = await execResp.json();
    _redkStatusData = await _redkReadResponse(redkResp);
    _agentsListData = d;
    _agentsReactCache.agents = d;
    _agentsReactCache.exec = _agentExecData;
    _agentsReactCache.redk = _redkStatusData;
    _agentsReactCache.error = d && d.error ? d.error : null;
    _agentsReactCache.loading = false;

    if (d.error) {
      if (agentsReactEnabled && renderAgentsReact()) {
        setAgentsViewMode('react');
        return;
      }
      setAgentsViewMode('native');
      if (el) el.innerHTML = `<p style="color:var(--danger)">${d.error}</p>`;
      return;
    }

    if (agentsReactEnabled && renderAgentsReact()) {
      setAgentsViewMode('react');
      _redkStartTimers();
      return;
    }
    setAgentsViewMode('native');
    agentsRenderNative(d, _agentExecData, _redkStatusData);
    _redkStartTimers();
  } catch (e) {
    _agentsReactCache.error = e;
    _agentsReactCache.loading = false;
    if (agentsReactEnabled && renderAgentsReact()) {
      setAgentsViewMode('react');
      return;
    }
    setAgentsViewMode('native');
    if (el) el.innerHTML = `<p style="color:var(--danger)">加载失败: ${e.message}</p>`;
  }
}

function agentsRenderNative(d, execData, redkData) {
  const el = document.getElementById('agents-page-inner');
  if (!el) return;
  let statusBar = '<div style="display:flex;gap:16px;flex-wrap:wrap;margin-bottom:16px">';
  const ej = (execData && execData.jobs) || {};
  const activeCount = Object.values(ej).filter(j => j.isRunning).length;
  const totalRuns = Object.values(ej).reduce((s, j) => s + (j.total || 0), 0);
  statusBar += `<div class="badge badge-ok">🟢 调度运行: ${activeCount > 0 ? activeCount + ' 个进行中' : '空闲'}</div>`;
  statusBar += `<div class="badge">📊 累计执行: ${totalRuns} 次</div>`;
  statusBar += '</div>';

  let cardsHtml = _buildRedkCard(redkData);
  const agents = (d && d.agents) || [];
  if (!agents.length) {
    cardsHtml += '<p style="color:var(--text-muted);padding:20px">无活跃 Agent</p>';
  }
  for (const a of agents) {
    const state = _getAgentState(a, ej);
    cardsHtml += _buildAgentCard(a, state);
  }
  el.innerHTML = statusBar + cardsHtml;
}

async function _redkReadResponse(resp) {
  if (resp instanceof Error) return { error: resp.message };
  if (!resp || !resp.ok) {
    return { error: resp ? `HTTP ${resp.status}` : '请求失败' };
  }
  try {
    return await resp.json();
  } catch (e) {
    return { error: e.message || String(e) };
  }
}

function _redkClearTimers() {
  for (const t of _redkTimers) clearInterval(t);
  _redkTimers = [];
}

function _redkStartTimers() {
  _redkClearTimers();
  _redkTimers.push(setInterval(() => _redkRefreshCard('cron'), 30000));
  _redkTimers.push(setInterval(() => _redkRefreshCard('status'), 60000));
  _redkTimers.push(setInterval(() => _redkRefreshCard('positions'), 300000));
}

async function _redkRefreshCard() {
  if (_redkRefreshInFlight) return;
  if (typeof currentPage !== 'undefined' && currentPage !== 'agents') {
    _redkClearTimers();
    return;
  }
  const wrap = document.getElementById('redk-monitor-card-wrap');
  if (!wrap && !(agentsReactEnabled && _agentsReactSetState)) return;
  _redkRefreshInFlight = true;
  try {
    _redkStatusData = await _redkReadResponse(await fetch(REDK_STATUS_URL));
    _agentsReactCache.redk = _redkStatusData;
    if (agentsReactEnabled && renderAgentsReact()) return;
    wrap.outerHTML = _buildRedkCard(_redkStatusData);
  } catch (e) {
    _redkStatusData = { error: e.message || String(e) };
    _agentsReactCache.redk = _redkStatusData;
    if (agentsReactEnabled && renderAgentsReact()) return;
    wrap.outerHTML = _buildRedkCard(_redkStatusData);
  } finally {
    _redkRefreshInFlight = false;
  }
}

function _redkEsc(value) {
  if (window.dash && typeof window.dash.esc === 'function') return window.dash.esc(value);
  if (typeof _esc === 'function') return _esc(value);
  return String(value == null ? '' : value).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);
}

function _redkMoney(value) {
  const n = Number(value || 0);
  const sign = n > 0 ? '+' : '';
  return `${sign}¥${n.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`;
}

function _redkPrice(value) {
  const n = Number(value || 0);
  return n > 0 ? n.toFixed(2) : '--';
}

function _redkPct(value) {
  const n = Number(value || 0) * 100;
  const sign = n > 0 ? '+' : '';
  return `${sign}${n.toFixed(2)}%`;
}

function _redkDate(value) {
  if (!value) return '--';
  return String(value).slice(0, 10);
}

function _redkTime(value) {
  if (!value) return '--';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return _redkEsc(value);
  return d.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function _redkCountdown(nextRun) {
  if (!nextRun) return '--';
  const ms = new Date(nextRun).getTime() - Date.now();
  if (!Number.isFinite(ms)) return '--';
  if (ms <= 0) return '待触发';
  const mins = Math.floor(ms / 60000);
  const days = Math.floor(mins / 1440);
  const hours = Math.floor((mins % 1440) / 60);
  const rem = mins % 60;
  if (days > 0) return `${days}天${hours}小时`;
  if (hours > 0) return `${hours}小时${rem}分`;
  return `${Math.max(1, rem)}分`;
}

function _redkActionLabel(action) {
  return ({
    pick: '选股',
    buy: '买入',
    stop: '止损',
    take: '止盈',
    close: '清仓',
    sell: '卖出',
    hold: '持有',
  })[action] || action || '--';
}

function _redkBuildStat(label, value, tone) {
  const color = tone === 'bad' ? 'var(--fall)' : tone === 'good' ? 'var(--rise)' : 'var(--text)';
  return `<div style="min-width:128px;padding:10px 12px;border:1px solid var(--border);border-radius:8px;background:var(--bg-sidebar)">
    <div style="font-size:11px;color:var(--text-soft)">${label}</div>
    <div style="font-size:16px;font-weight:700;color:${color};white-space:nowrap">${value}</div>
  </div>`;
}

function _buildRedkCard(data) {
  const d = data || {};
  const error = d.error || (Array.isArray(d.errors) && d.errors.length ? d.errors[0] : '');
  const positions = Array.isArray(d.positions) ? d.positions : [];
  const cron = Array.isArray(d.cron_status) ? d.cron_status : [];
  const overview = d.overview || {};
  const weeklyTask = cron.find((t) => t.source_id === 'redk_weekly_buy') || {};
  const nextPick = weeklyTask.next_run;
  const status = d.status || 'unknown';
  const paused = status === 'paused';
  const partial = status === 'partial';
  const statusText = paused ? '已暂停' : partial ? '部分启用' : status === 'running' ? '运行中' : '未知';
  const statusColor = paused ? 'var(--text-soft)' : partial ? 'var(--text-soft)' : status === 'running' ? 'var(--rise)' : 'var(--text-soft)';
  const weeklyProfit = Number(overview.weekly_profit || 0);
  const totalProfit = Number(overview.total_profit || 0);

  if (error && !d.ok) {
    return `<div id="redk-monitor-card-wrap" style="margin-bottom:16px">
      <section style="background:var(--bg-card);color:var(--text);border:1px solid var(--border);border-radius:8px;padding:18px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
          <div>
            <div style="font-size:12px;color:var(--text-soft)">RedK Short Wave</div>
            <h4 style="margin:2px 0 0;font-size:18px;color:var(--text)">红K短波策略</h4>
          </div>
          <span style="font-size:12px;color:var(--fall)">加载失败: ${_redkEsc(error)}</span>
        </div>
      </section>
    </div>`;
  }

  const posHtml = positions.length ? positions.map((p) => {
    const rate = Number(p.latest_return_rate != null ? p.latest_return_rate : p.unrealized_profit_rate || 0);
    const rateColor = rate >= 0 ? 'var(--rise)' : 'var(--fall)';
    return `<div style="min-width:0;border:1px solid var(--border);border-radius:8px;background:var(--bg-sidebar);padding:12px">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">
        <div style="min-width:0">
          <div style="font-weight:700;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${_redkEsc(p.symbol)} ${_redkEsc(p.stock_name || '')}</div>
          <div style="font-size:11px;color:var(--text-soft);margin-top:2px">${_redkEsc(p.pool_type || 'redk')}</div>
        </div>
        <div style="font-weight:700;color:${rateColor};white-space:nowrap">${_redkPct(rate)}</div>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:10px;font-size:12px;color:var(--text-soft)">
        <span>买入 ${_redkPrice(p.buy_price)}</span>
        <span>现价 ${_redkPrice(p.latest_price)}</span>
        <span>入场 ${_redkDate(p.buy_time)}</span>
        <span>到期 ${_redkDate(p.planned_sell_date)}</span>
      </div>
    </div>`;
  }).join('') : '<div style="font-size:13px;color:var(--text-soft);padding:10px 0">暂无在途持仓</div>';

  const ops = Array.isArray(d.recent_ops) ? d.recent_ops : [];
  const opsHtml = ops.length ? ops.map((op) => {
    const action = _redkActionLabel(op.action);
    const code = op.code ? `${_redkEsc(op.code)} ${_redkEsc(op.name || '')}` : _redkEsc(op.name || '');
    const detail = op.price ? `${_redkPrice(op.price)} × ${_redkEsc(op.quantity || '-')}` : _redkEsc(op.reason || '');
    return `<div style="display:grid;grid-template-columns:90px 64px minmax(0,1fr) auto;gap:8px;align-items:center;padding:8px 0;border-bottom:1px solid var(--border);font-size:12px">
      <span style="color:var(--text-soft)">${_redkTime(op.time)}</span>
      <span style="color:var(--text);font-weight:700">${action}</span>
      <span style="color:var(--text-soft);overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${code || '--'}</span>
      <span style="color:var(--text-soft);white-space:nowrap">${detail}</span>
    </div>`;
  }).join('') : '<div style="font-size:13px;color:var(--text-soft);padding:10px 0">暂无操作记录</div>';

  const cronHtml = cron.length ? cron.map((t) => {
    const dot = t.enabled ? 'var(--rise)' : 'var(--text-soft)';
    return `<div style="display:flex;justify-content:space-between;gap:8px;font-size:12px;color:var(--text-soft);padding:4px 0">
      <span><span style="display:inline-block;width:7px;height:7px;border-radius:50%;background:${dot};margin-right:6px"></span>${_redkEsc(t.name || t.source_id)}</span>
      <span style="color:var(--text-soft)">${_redkEsc(t.last_status || 'never')} · ${_redkTime(t.last_run)}</span>
    </div>`;
  }).join('') : '<div style="font-size:12px;color:var(--text-soft)">未找到 cron 任务</div>';

  const pauseAction = paused ? 'resume' : 'pause';
  const pauseText = paused ? '恢复' : '暂停';
  const errorsHtml = Array.isArray(d.errors) && d.errors.length
    ? `<div style="margin-top:10px;color:var(--fall);font-size:12px">${_redkEsc(d.errors.join(' / '))}</div>`
    : '';

  return `<div id="redk-monitor-card-wrap" style="margin-bottom:16px">
    <section style="background:var(--bg-card);color:var(--text);border:1px solid var(--border);border-radius:8px;padding:18px">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:14px;flex-wrap:wrap">
        <div>
          <div style="font-size:12px;color:var(--accent);font-weight:700;letter-spacing:.04em">REDK SHORT WAVE</div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:2px">
            <h4 style="font-size:18px;margin:0;color:var(--text)">红K短波策略</h4>
            <span style="font-size:12px;border:1px solid var(--border);border-radius:999px;padding:2px 8px;color:${statusColor}">${statusText}</span>
            <span style="font-size:12px;color:var(--text-soft)">${_redkEsc(d.strategy_version || 'deepseek-v4-pro')}</span>
          </div>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end">
          <button class="btn btn-sm" style="background:var(--bg-sidebar);color:var(--text);border-color:var(--border)" onclick="_redkRunAction('dry-run-pick')">Dry-run 选股</button>
          <button class="btn btn-sm" style="background:var(--accent);color:#fff;border-color:var(--accent)" onclick="_redkRunAction('real-pick')">实盘选股</button>
          <button class="btn btn-sm" style="background:var(--bg-sidebar);color:var(--text);border-color:var(--border)" onclick="_redkRunAction('${pauseAction}')">${pauseText}</button>
          <button class="btn btn-sm" style="background:var(--bg-sidebar);color:var(--text);border-color:var(--border)" onclick="_redkRunAction('force-close')">强制清仓</button>
          <button class="btn btn-sm" style="background:var(--bg-sidebar);color:var(--text);border-color:var(--border)" onclick="_redkViewLog()">查看日志</button>
        </div>
      </div>

      <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:14px">
        ${_redkBuildStat('下次选股', _redkCountdown(nextPick), '')}
        ${_redkBuildStat('持仓数', String(positions.length), '')}
        ${_redkBuildStat('本周盈亏', _redkMoney(weeklyProfit), weeklyProfit >= 0 ? 'good' : 'bad')}
        ${_redkBuildStat('累计盈亏', `${_redkMoney(totalProfit)} / ${_redkPct(overview.total_profit_rate || 0)}`, totalProfit >= 0 ? 'good' : 'bad')}
        ${_redkBuildStat('持仓市值', `¥${Number(overview.market_value || 0).toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`, '')}
        ${_redkBuildStat('红K日期', _redkEsc(d.kline_date || '--'), '')}
      </div>

      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px;margin-top:16px">
        <div>
          <div style="font-size:12px;color:var(--text-soft);margin-bottom:8px">持仓</div>
          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px">${posHtml}</div>
        </div>
        <div>
          <div style="font-size:12px;color:var(--text-soft);margin-bottom:8px">最近操作</div>
          <div style="border:1px solid var(--border);border-radius:8px;background:var(--bg-sidebar);padding:0 10px">${opsHtml}</div>
          <div style="margin-top:10px">${cronHtml}</div>
        </div>
      </div>
      ${errorsHtml}
      <div style="margin-top:10px;font-size:11px;color:var(--text-soft)">更新时间 ${_redkTime(d.updated_at)}</div>
    </section>
  </div>`;
}

function _redkAdminPassword() {
  const cached = sessionStorage.getItem('fd_admin_pwd') || '';
  const pwd = prompt('输入 FIN_DATA_ADMIN_PASSWORD', cached);
  if (!pwd) return null;
  sessionStorage.setItem('fd_admin_pwd', pwd);
  return pwd;
}

async function _redkRunAction(action) {
  const labels = {
    'dry-run-pick': 'Dry-run 选股',
    'real-pick': '实盘选股',
    pause: '暂停 RedK cron',
    resume: '恢复 RedK cron',
    'force-close': '强制清仓',
  };
  if ((action === 'real-pick' || action === 'force-close') &&
      !confirm(`确认执行「${labels[action]}」？`)) {
    return;
  }
  const pwd = _redkAdminPassword();
  if (!pwd) return;

  try {
    const resp = await fetch(`/api/findata/api/v1/redk-short-wave/actions/${action}`, {
      method: 'POST',
      headers: { 'X-Admin-Password': pwd },
    });
    const text = await resp.text();
    let body = {};
    try { body = text ? JSON.parse(text) : {}; } catch (_) { body = { output: text }; }
    if (!resp.ok || body.ok === false) {
      if (resp.status === 401) sessionStorage.removeItem('fd_admin_pwd');
      alert(`执行失败: ${body.error || body.detail || resp.statusText || '未知错误'}`);
      return;
    }
    if (body.output) {
      dashOpenMarkdownModal({
        title: labels[action] || action,
        subtitle: body.returncode != null ? `returncode=${body.returncode}` : '',
        content: body.output,
        mode: 'text',
      });
    } else {
      alert(`已提交: ${labels[action] || action}${body.log_id ? '，日志 ID ' + body.log_id : ''}`);
    }
    _redkRefreshCard();
  } catch (e) {
    alert(`执行失败: ${e.message || e}`);
  }
}

function _redkViewLog() {
  const d = _redkStatusData || {};
  const parts = [];
  if (Array.isArray(d.cron_status)) {
    for (const t of d.cron_status) {
      const text = (t.last_output_excerpt || t.last_error || '').trim();
      if (text) parts.push(`[${t.name || t.source_id}]\n${text}`);
    }
  }
  if (d.log_tail) parts.push(`[redk_strategy.log]\n${d.log_tail}`);
  dashOpenMarkdownModal({
    title: '红K短波日志',
    subtitle: d.updated_at ? '更新时间 ' + _redkTime(d.updated_at) : '',
    content: parts.join('\n\n') || '暂无日志',
    mode: 'text',
  });
}

function _getAgentState(a, execJobs) {
  const jobSchedules = a.jobSchedules || [];
  let running = false;
  let lastOk = null;
  let successRate = 0;
  let total = 0;

  for (const s of jobSchedules) {
    const jid = s.id;
    if (execJobs[jid]) {
      if (execJobs[jid].isRunning) running = true;
      if (execJobs[jid].lastStatus === 'ok' && execJobs[jid].lastTs > (lastOk || '')) {
        lastOk = execJobs[jid].lastTs;
      }
      total += execJobs[jid].total || 0;
      const ok = execJobs[jid].ok || 0;
      successRate = total > 0 ? Math.round((ok + (execJobs[jid].ok || 0)) / (total || 1) * 100) : 0;
    }
  }
  return { running, lastOk, successRate, total };
}

function _buildAgentCard(a, state) {
  const statusIcon = state.running ? '🟡' : (a.hasContext ? '🟢' : '⚪');
  const statusText = state.running ? '执行中' : (a.hasContext ? '就绪' : '待激活');

  let jobsHtml = '';
  if (a.jobSchedules && a.jobSchedules.length) {
    jobsHtml = '<div style="margin-top:8px;font-size:12px;color:var(--text-soft)">📅 调度任务:</div>';
    for (const j of a.jobSchedules) {
      const nr = j.nextRun ? new Date(j.nextRun).toLocaleString('zh-CN', { hour: '2-digit', minute: '2-digit', month: '2-digit', day: '2-digit' }) : '无';
      jobsHtml += `<div style="display:flex;justify-content:space-between;font-size:12px;padding:2px 8px;background:var(--bg-subtle);border-radius:4px;margin:2px 0">
        <span>${j.enabled ? '🟢' : '⚪'} ${j.name}</span>
        <span style="color:var(--text-muted)">${j.schedule.expr || '—'}</span>
        <span style="color:var(--accent)">→ ${nr}</span>
      </div>`;
    }
  }

  const latestReport = a.latestReport
    ? `<div style="font-size:12px;margin-top:4px">📄 ${a.latestReport.name} (${new Date(a.latestReport.modified).toLocaleString('zh-CN')})</div>`
    : '<div style="font-size:12px;margin-top:4px;color:var(--text-muted)">暂无报告</div>';

  return `
    <div class="card" style="margin-bottom:12px">
      <div style="display:flex;justify-content:space-between;align-items:flex-start">
        <div>
          <div style="display:flex;align-items:center;gap:8px">
            <span style="font-size:18px">${statusIcon}</span>
            <h4 class="card-title" style="margin:0">${a.displayName || a.name}</h4>
            <span class="badge badge-${state.running ? 'warn' : 'ok'}">${statusText}</span>
            <span class="badge" style="font-size:11px">${a.mode}</span>
            <span class="badge" style="font-size:11px;color:var(--text-muted)">${a.model}</span>
          </div>
          <p style="font-size:13px;color:var(--text-soft);margin:4px 0">${a.description}</p>
          <div style="display:flex;gap:12px;font-size:12px;color:var(--text-muted);margin-top:4px">
            <span>${a.hasContext ? '✅ context.md' : '❌ context.md'} (${formatSize(a.contextSize)})</span>
            <span>${a.hasMemory ? '✅ MEMORY.md' : '❌ MEMORY.md'}</span>
            <span>📂 reports: ${a.reportCount}</span>
            <span>📋 sessions: ${a.sessionCount}</span>
          </div>
          ${state.total > 0 ? `<div style="font-size:12px;color:var(--text-muted);margin-top:2px">📊 执行 ${state.total} 次 · 成功率 ${state.successRate}% ${state.lastOk ? '· 最近: ' + new Date(state.lastOk).toLocaleString('zh-CN') : ''}</div>` : ''}
        </div>
      </div>

      ${jobsHtml}
      ${latestReport}

      <div style="margin-top:10px;display:flex;gap:6px;flex-wrap:wrap">
        <button class="btn btn-sm" onclick="loadAgentDetail('${a.name}')">📋 上下文详情</button>
        <button class="btn btn-sm" onclick="loadAgentReports('${a.name}')">📄 报告列表</button>
        <button class="btn btn-sm" onclick="loadAgentSessions('${a.name}')">📋 会话列表</button>
        <button class="btn btn-sm" onclick="loadAgentData('${a.name}')">📊 数据文件</button>
      </div>

      <div id="agent-detail-${a.name}" style="margin-top:8px"></div>
    </div>`;
}

// ── 详情 ──

async function loadAgentDetail(name) {
  if (await _agentsOpenReactDetail(name, 'status')) return;
  const el = document.getElementById(`agent-detail-${name}`);
  if (!el) return;
  el.innerHTML = '<div class="loading-sm"><span class="spinner"></span></div>';
  try {
    const resp = await fetch(`/api/agents/${encodeURIComponent(name)}/status`);
    const d = await resp.json();
    if (d.error) { el.innerHTML = `<p style="color:var(--danger)">${d.error}</p>`; return; }

    let html = `<div style="background:var(--bg-subtle);border-radius:var(--radius-sm);padding:12px;font-size:13px">
      <div style="display:flex;gap:16px;flex-wrap:wrap;margin-bottom:8px">
        <span><strong>描述:</strong> ${d.description || '—'}</span>
        <span><strong>模型:</strong> ${d.model}</span>
        <span><strong>模式:</strong> ${d.mode}</span>
      </div>`;

    if (d.keyFields && Object.keys(d.keyFields).length) {
      html += '<div style="margin-top:4px"><strong>关键字段:</strong><br>';
      for (const [k, v] of Object.entries(d.keyFields)) {
        html += `<span style="margin-right:12px">${k}: ${v || '—'}</span>`;
      }
      html += '</div>';
    }

    html += '<div style="margin-top:8px"><strong>Sections:</strong> ' + (d.sections || []).join(' · ') + '</div>';
    html += '</div>';
    el.innerHTML = html;
  } catch (e) { el.innerHTML = `<p style="color:var(--danger)">${e.message}</p>`; }
}

// ── 列表 + Modal 预览 ──────────────────────────────────────
// 之前 reports / sessions / data 用 <details> 内联展开渲染 markdown，问题：
//   - 容器宽度窄，markdown 表格被横向裁切看不全
//   - 长文档双层滚动，体验差
// 改成：列表用按钮形式展示，点击单条 → 调专门的 full-content API → 用
// dashOpenMarkdownModal 弹窗展示完整内容（modal 90vw × 85vh + 表格横滚 wrapper）。

function _agentFmtMeta(item) {
  return `${formatSize(item.size)} · ${new Date(item.modified).toLocaleString('zh-CN')}`;
}

function _agentRenderFileList(name, kind, items, emptyText) {
  // kind: 'report' | 'session' | 'data'
  const ICONS = { report: '📄', session: '📋', data: '📊' };
  const TITLE = { report: '报告列表', session: '会话记录', data: '数据文件' };
  if (!items || !items.length) return `<p style="color:var(--text-muted);font-size:13px">${emptyText}</p>`;
  const safeAgent = encodeURIComponent(name);
  let html = '<div style="background:var(--bg-subtle);border-radius:var(--radius-sm);padding:12px;font-size:13px;max-height:500px;overflow-y:auto">';
  html += `<strong>${TITLE[kind]} (${items.length} 条):</strong>`;
  html += '<div style="display:flex;flex-direction:column;gap:4px;margin-top:6px">';
  for (const item of items) {
    const safeName = encodeURIComponent(item.name);
    const onclick = `_agentOpen${kind === 'report' ? 'Report' : kind === 'session' ? 'Session' : 'Data'}('${safeAgent}', '${safeName}', '${_esc(item.name).replace(/'/g, "\\'")}')`;
    html += `<button type="button" class="btn btn-sm" style="text-align:left;justify-content:flex-start;width:100%;font-size:12px" onclick="${onclick}">
      <span style="margin-right:6px">${ICONS[kind]}</span>
      <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${_esc(item.name)}</span>
      <span style="color:var(--text-muted);margin-left:8px;flex-shrink:0">${_esc(_agentFmtMeta(item))}</span>
    </button>`;
  }
  html += '</div></div>';
  return html;
}

async function loadAgentReports(name) {
  if (await _agentsOpenReactDetail(name, 'report')) return;
  const el = document.getElementById(`agent-detail-${name}`);
  if (!el) return;
  el.innerHTML = '<div class="loading-sm"><span class="spinner"></span></div>';
  try {
    const resp = await fetch(`/api/agents/${encodeURIComponent(name)}/reports?limit=15`);
    const d = await resp.json();
    el.innerHTML = _agentRenderFileList(name, 'report', d.reports, '暂无报告');
  } catch (e) { el.innerHTML = `<p style="color:var(--danger)">${e.message}</p>`; }
}

async function loadAgentSessions(name) {
  if (await _agentsOpenReactDetail(name, 'session')) return;
  const el = document.getElementById(`agent-detail-${name}`);
  if (!el) return;
  el.innerHTML = '<div class="loading-sm"><span class="spinner"></span></div>';
  try {
    const resp = await fetch(`/api/agents/${encodeURIComponent(name)}/status`);
    const d = await resp.json();
    el.innerHTML = _agentRenderFileList(name, 'session', d.sessions, '暂无会话记录');
  } catch (e) { el.innerHTML = `<p style="color:var(--danger)">${e.message}</p>`; }
}

async function loadAgentData(name) {
  if (await _agentsOpenReactDetail(name, 'data')) return;
  const el = document.getElementById(`agent-detail-${name}`);
  if (!el) return;
  el.innerHTML = '<div class="loading-sm"><span class="spinner"></span></div>';
  try {
    const resp = await fetch(`/api/agents/${encodeURIComponent(name)}/status`);
    const d = await resp.json();
    el.innerHTML = _agentRenderFileList(name, 'data', d.dataFiles, '暂无数据文件');
  } catch (e) { el.innerHTML = `<p style="color:var(--danger)">${e.message}</p>`; }
}

// 单文件 fetch + 弹 modal —— 三个 kind 共享同一套 modal，只在 API path / mode 上分。
async function _agentFetchAndOpen(opts) {
  const { url, displayName, mode } = opts;
  // 先开一个 loading modal，避免请求慢时 UI 死寂
  dashOpenMarkdownModal({
    title: displayName,
    subtitle: '加载中...',
    content: '',
    mode,
  });
  try {
    const r = await fetch(url);
    const d = await r.json();
    if (d.error) {
      dashOpenMarkdownModal({
        title: displayName,
        subtitle: `❌ ${d.error}`,
        content: d.error,
        mode: 'text',
      });
      return;
    }
    let subtitle = '';
    if (d.size != null) subtitle += formatSize(d.size);
    if (d.modified) subtitle += (subtitle ? ' · ' : '') + new Date(d.modified).toLocaleString('zh-CN');
    if (d.truncated) subtitle += ' · ⚠ 超出 4MB 上限，仅显示开头';
    dashOpenMarkdownModal({
      title: displayName,
      subtitle,
      content: d.content || '',
      mode,
    });
  } catch (e) {
    dashOpenMarkdownModal({
      title: displayName,
      subtitle: '❌ 加载失败',
      content: String(e && e.message || e),
      mode: 'text',
    });
  }
}

function _agentOpenReport(agent, fname, displayName) {
  _agentFetchAndOpen({
    url: `/api/agents/${agent}/report/${fname}`,
    displayName: '📄 ' + displayName,
    mode: 'md',
  });
}
function _agentOpenSession(agent, fname, displayName) {
  _agentFetchAndOpen({
    url: `/api/agents/${agent}/session/${fname}`,
    displayName: '📋 ' + displayName,
    mode: 'md',
  });
}
function _agentOpenData(agent, fname, displayName) {
  // 数据文件大概率是 JSON / CSV / log，等宽 pre 显示更好读，不强行 md 渲染。
  _agentFetchAndOpen({
    url: `/api/agents/${agent}/data/${fname}`,
    displayName: '📊 ' + displayName,
    mode: /\.md$/i.test(displayName) ? 'md' : 'text',
  });
}

async function _agentsOpenReactDetail(name, kind) {
  if (!(agentsReactEnabled && _agentsReactSetState)) return false;
  _agentsDetail = { open: true, name: name, kind: kind, loading: true, error: null, data: null };
  renderAgentsReact();
  try {
    let data = null;
    if (kind === 'report') {
      const resp = await fetch(`/api/agents/${encodeURIComponent(name)}/reports?limit=15`);
      data = await resp.json();
    } else {
      const resp = await fetch(`/api/agents/${encodeURIComponent(name)}/status`);
      data = await resp.json();
    }
    if (data && data.error) {
      _agentsDetail = { open: true, name: name, kind: kind, loading: false, error: data.error, data: null };
    } else {
      _agentsDetail = { open: true, name: name, kind: kind, loading: false, error: null, data: data };
    }
    renderAgentsReact();
  } catch (e) {
    _agentsDetail = { open: true, name: name, kind: kind, loading: false, error: (e && e.message) || String(e), data: null };
    renderAgentsReact();
  }
  return true;
}

function _agentsCloseDetail() {
  _agentsDetail = { open: false, name: '', kind: '', loading: false, error: null, data: null };
  renderAgentsReact();
}

function createAgentsPageClass(React, antd) {
  const h = React.createElement;
  const Statistic = antd.Statistic;
  const Card = antd.Card;
  const Table = antd.Table;
  const Badge = antd.Badge;
  const Tag = antd.Tag;
  const Spin = antd.Spin;
  const Empty = antd.Empty;
  const Alert = antd.Alert;
  const Button = antd.Button;
  const Space = antd.Space;
  const Modal = antd.Modal;
  const Row = antd.Row;
  const Col = antd.Col;
  const List = antd.List;

  function AgentsPage(props) {
    React.Component.call(this, props);
    this.state = {
      agents: _agentsReactCache.agents,
      exec: _agentsReactCache.exec,
      redk: _agentsReactCache.redk,
      error: _agentsReactCache.error,
      loading: _agentsReactCache.loading || (!_agentsReactCache.agents && !_agentsReactCache.error),
      detail: Object.assign({}, _agentsDetail),
    };
  }
  AgentsPage.prototype = Object.create(React.Component.prototype);
  AgentsPage.prototype.constructor = AgentsPage;

  AgentsPage.prototype.componentDidMount = function () {
    const self = this;
    _agentsReactSetState = function (next) { self.setState(next); };
    if (window.FD) window.FD.renderAgentsReact = renderAgentsReact;
    setAgentsViewMode('react');
    if (_agentsReactCache.agents || _agentsReactCache.error) {
      this.setState({
        agents: _agentsReactCache.agents,
        exec: _agentsReactCache.exec,
        redk: _agentsReactCache.redk,
        error: _agentsReactCache.error,
        loading: false,
        detail: Object.assign({}, _agentsDetail),
      });
    }
  };

  AgentsPage.prototype.componentWillUnmount = function () {
    if (_agentsReactSetState) _agentsReactSetState = null;
    setAgentsViewMode('native');
  };

  AgentsPage.prototype.renderDetailBody = function (detail) {
    if (detail.loading) {
      return h(Spin, { tip: '加载详情…' }, h('div', { style: { minHeight: 64 } }));
    }
    if (detail.error) {
      return h(Alert, { type: 'error', showIcon: true, message: String(detail.error) });
    }
    const data = detail.data || {};
    if (detail.kind === 'status') {
      const fields = data.keyFields && typeof data.keyFields === 'object'
        ? Object.keys(data.keyFields).map(function (k) {
          return h('div', { key: k }, k + ': ' + (data.keyFields[k] || '—'));
        })
        : [];
      return h('div', { style: { fontSize: 13 } },
        h('div', null, '描述: ' + (data.description || '—')),
        h('div', null, '模型: ' + (data.model || '—') + ' · 模式: ' + (data.mode || '—')),
        fields.length ? h('div', { style: { marginTop: 8 } }, h('b', null, '关键字段'), fields) : null,
        h('div', { style: { marginTop: 8 } }, 'Sections: ' + ((data.sections || []).join(' · ') || '—'))
      );
    }
    const items = detail.kind === 'report' ? (data.reports || [])
      : detail.kind === 'session' ? (data.sessions || [])
      : (data.dataFiles || []);
    const emptyText = detail.kind === 'report' ? '暂无报告' : detail.kind === 'session' ? '暂无会话记录' : '暂无数据文件';
    if (!items.length) return h(Empty, { description: emptyText, image: Empty.PRESENTED_IMAGE_SIMPLE });
    const agentName = detail.name;
    return h(List, {
      size: 'small',
      dataSource: items,
      renderItem: function (item) {
        return h(List.Item, {
          actions: [h(Button, {
            size: 'small',
            type: 'link',
            onClick: function () {
              if (detail.kind === 'report') _agentOpenReport(encodeURIComponent(agentName), encodeURIComponent(item.name), item.name);
              else if (detail.kind === 'session') _agentOpenSession(encodeURIComponent(agentName), encodeURIComponent(item.name), item.name);
              else _agentOpenData(encodeURIComponent(agentName), encodeURIComponent(item.name), item.name);
            },
          }, '打开')],
        }, item.name + ' · ' + _agentFmtMeta(item));
      },
    });
  };

  AgentsPage.prototype.render = function () {
    const wrap = this.state.agents || {};
    const error = this.state.error;
    const loading = this.state.loading;
    const exec = this.state.exec || {};
    const ej = exec.jobs || {};
    const agents = Array.isArray(wrap.agents) ? wrap.agents : [];
    const tableLocale = { emptyText: h(Empty, { description: '无活跃 Agent', image: Empty.PRESENTED_IMAGE_SIMPLE }) };

    if (loading && !this.state.agents && !error) {
      return h('div', { style: { minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' } },
        h(Spin, { tip: '加载策略Agent…' }, h('div', { style: { minHeight: 80 } }))
      );
    }

    if (error && !agents.length) {
      return h(Alert, {
        type: 'error',
        showIcon: true,
        message: '策略Agent 加载失败',
        description: String((error && error.message) || error || '未知错误'),
      });
    }

    const activeCount = Object.values(ej).filter(function (j) { return j && j.isRunning; }).length;
    const totalRuns = Object.values(ej).reduce(function (s, j) { return s + ((j && j.total) || 0); }, 0);
    const rows = agents.map(function (a, idx) {
      const state = _getAgentState(a, ej);
      return {
        key: a.name || String(idx),
        name: a.displayName || a.name || '未命名',
        rawName: a.name,
        running: state.running,
        statusText: state.running ? '执行中' : (a.hasContext ? '就绪' : '待激活'),
        mode: a.mode || '—',
        model: a.model || '—',
        hasContext: !!a.hasContext,
        reportCount: a.reportCount || 0,
        sessionCount: a.sessionCount || 0,
        total: state.total || 0,
        successRate: state.successRate || 0,
        desc: a.description || '',
        jobs: a.jobSchedules || [],
      };
    });
    const columns = [
      { title: '名称', dataIndex: 'name', key: 'name', render: function (text, row) {
        return h('div', null,
          h('div', { style: { fontWeight: 600 } }, text),
          row.desc ? h('div', { style: { fontSize: 12, color: 'rgba(0,0,0,0.45)' } }, row.desc) : null
        );
      } },
      { title: '状态', dataIndex: 'statusText', key: 'status', width: 100, render: function (text, row) {
        return h(Badge, { status: row.running ? 'processing' : (row.hasContext ? 'success' : 'default'), text: text });
      } },
      { title: '模式', dataIndex: 'mode', key: 'mode', width: 90, render: function (t) { return h(Tag, null, t); } },
      { title: '模型', dataIndex: 'model', key: 'model', ellipsis: true },
      { title: 'context', dataIndex: 'hasContext', key: 'ctx', width: 90, render: function (has) {
        return h(Tag, { color: has ? 'success' : 'warning' }, has ? '有' : '无');
      } },
      { title: '报告/会话', key: 'rs', width: 100, render: function (_, row) {
        return row.reportCount + ' / ' + row.sessionCount;
      } },
      { title: '操作', key: 'act', width: 280, render: function (_, row) {
        return h(Space, { wrap: true, size: 4 },
          h(Button, { size: 'small', onClick: function () { loadAgentDetail(row.rawName); } }, '上下文'),
          h(Button, { size: 'small', onClick: function () { loadAgentReports(row.rawName); } }, '报告'),
          h(Button, { size: 'small', onClick: function () { loadAgentSessions(row.rawName); } }, '会话'),
          h(Button, { size: 'small', onClick: function () { loadAgentData(row.rawName); } }, '数据')
        );
      } },
    ];
    const detail = this.state.detail || {};
    const detailTitle = detail.kind === 'report' ? '报告列表'
      : detail.kind === 'session' ? '会话列表'
      : detail.kind === 'data' ? '数据文件'
      : '上下文详情';

    return h('div', { className: 'fd-agents-react' },
      h('div', { className: 'page-header' }, h('h3', null, '🤖 策略Agent 监控')),
      error ? h(Alert, {
        type: 'warning', showIcon: true, message: '最近一次刷新失败，展示缓存数据',
        description: String((error && error.message) || error), style: { marginBottom: 16 },
      }) : null,
      h(Row, { gutter: [16, 16] },
        h(Col, { xs: 12, sm: 8 },
          h(Card, { size: 'small' },
            h(Statistic, { title: '调度运行', value: activeCount > 0 ? activeCount : '空闲', suffix: activeCount > 0 ? '个进行中' : '' })
          )
        ),
        h(Col, { xs: 12, sm: 8 },
          h(Card, { size: 'small' }, h(Statistic, { title: '累计执行', value: totalRuns }))
        ),
        h(Col, { xs: 12, sm: 8 },
          h(Card, { size: 'small' }, h(Statistic, { title: 'Agent 数', value: agents.length }))
        )
      ),
      this.state.redk ? h('div', {
        style: { marginTop: 16 },
        dangerouslySetInnerHTML: { __html: _buildRedkCard(this.state.redk) },
      }) : null,
      h(Card, { title: '策略Agent 列表', size: 'small', style: { marginTop: 16 } },
        rows.length
          ? h(Table, { size: 'small', columns: columns, dataSource: rows, pagination: false, locale: tableLocale })
          : h(Empty, { description: '无活跃 Agent', image: Empty.PRESENTED_IMAGE_SIMPLE })
      ),
      h(Modal, {
        title: (detail.name || '') + ' · ' + detailTitle,
        open: !!detail.open,
        onCancel: _agentsCloseDetail,
        footer: h(Button, { onClick: _agentsCloseDetail }, '关闭'),
        width: 720,
      }, this.renderDetailBody(detail))
    );
  };

  return AgentsPage;
}

function tryRegisterAgentsReactPage() {
  const reg = window.FD && window.FD.registerReactPage;
  if (typeof reg !== 'function') return false;
  if (agentsReactEnabled) return true;
  const rt = getAgentsAntdRuntime();
  if (!rt) return false;
  try {
    const AgentsPage = createAgentsPageClass(rt.React, rt.antd);
    reg('agents', AgentsPage);
    if (window.FD) window.FD.renderAgentsReact = renderAgentsReact;
    agentsReactEnabled = true;
    return true;
  } catch (err) {
    agentsReactEnabled = false;
    if (window.console) console.warn('[agents] registerReactPage 失败，回退原生', err);
    return false;
  }
}

(function bootAgentsReact() {
  if (tryRegisterAgentsReactPage()) return;
  let tries = 20;
  const timer = setInterval(function () {
    tries -= 1;
    if (tryRegisterAgentsReactPage() || tries <= 0) clearInterval(timer);
  }, 300);
})();

