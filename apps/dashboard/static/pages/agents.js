/**
 * Agents Page — Agent 可视化面板
 * 展示 Agent 定义、状态、调度、执行历史、产出
 */

let _agentExecData = null;

async function loadAgents() {
  const el = document.getElementById('agents-page-inner');
  el.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';

  try {
    const [agentsResp, execResp] = await Promise.all([
      fetch('/api/agents/list'),
      fetch('/api/agents/execution/status'),
    ]);
    const d = await agentsResp.json();
    _agentExecData = await execResp.json();

    if (d.error) { el.innerHTML = `<p style="color:var(--danger)">${d.error}</p>`; return; }
    if (!d.agents.length) { el.innerHTML = '<p style="color:var(--text-muted);padding:20px">无活跃 Agent</p>'; return; }

    // ── 执行状态概要栏 ──
    let statusBar = '<div style="display:flex;gap:16px;flex-wrap:wrap;margin-bottom:16px">';
    const ej = _agentExecData.jobs || {};
    const activeCount = Object.values(ej).filter(j => j.isRunning).length;
    const totalRuns = Object.values(ej).reduce((s, j) => s + (j.total || 0), 0);
    statusBar += `<div class="badge badge-ok">🟢 调度运行: ${activeCount > 0 ? activeCount + ' 个进行中' : '空闲'}</div>`;
    statusBar += `<div class="badge">📊 累计执行: ${totalRuns} 次</div>`;
    statusBar += '</div>';

    // ── Agent 卡片 ──
    let cardsHtml = '';
    for (const a of d.agents) {
      const state = _getAgentState(a, ej);
      cardsHtml += _buildAgentCard(a, state);
    }

    el.innerHTML = statusBar + cardsHtml;
  } catch (e) {
    el.innerHTML = `<p style="color:var(--danger)">加载失败: ${e.message}</p>`;
  }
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
  const el = document.getElementById(`agent-detail-${name}`);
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
  const el = document.getElementById(`agent-detail-${name}`);
  el.innerHTML = '<div class="loading-sm"><span class="spinner"></span></div>';
  try {
    const resp = await fetch(`/api/agents/${encodeURIComponent(name)}/reports?limit=15`);
    const d = await resp.json();
    el.innerHTML = _agentRenderFileList(name, 'report', d.reports, '暂无报告');
  } catch (e) { el.innerHTML = `<p style="color:var(--danger)">${e.message}</p>`; }
}

async function loadAgentSessions(name) {
  const el = document.getElementById(`agent-detail-${name}`);
  el.innerHTML = '<div class="loading-sm"><span class="spinner"></span></div>';
  try {
    const resp = await fetch(`/api/agents/${encodeURIComponent(name)}/status`);
    const d = await resp.json();
    el.innerHTML = _agentRenderFileList(name, 'session', d.sessions, '暂无会话记录');
  } catch (e) { el.innerHTML = `<p style="color:var(--danger)">${e.message}</p>`; }
}

async function loadAgentData(name) {
  const el = document.getElementById(`agent-detail-${name}`);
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
