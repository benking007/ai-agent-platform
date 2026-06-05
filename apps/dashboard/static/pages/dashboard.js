/**
 * Dashboard page — 系统总览
 */

async function loadDashboard() {
  const grid = document.getElementById('stat-grid');
  const agentsList = document.getElementById('agents-list');
  const cronRecent = document.getElementById('cron-recent');
  const timeEl = document.getElementById('dashboard-time');

  grid.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';

  try {
    const resp = await fetch('/api/dashboard/status');
    const data = await resp.json();

    timeEl.textContent = `更新于 ${new Date(data.timestamp).toLocaleTimeString('zh-CN')}`;

    // Status dot
    const okCount = Object.values(data.services).filter(s => s.status === 'ok').length;
    const totalCount = Object.values(data.services).length;
    const dot = document.getElementById('status-dot');
    dot.className = 'status-dot ' + (okCount === totalCount ? 'ok' : okCount > 0 ? 'warn' : 'error');
    document.getElementById('status-text').textContent =
      okCount === totalCount ? '全部正常' : `${okCount}/${totalCount} 正常`;

    // Stat cards
    const servicesOk = Object.values(data.services).filter(s => s.status === 'ok').length;
    const servicesTotal = Object.values(data.services).length;

    grid.innerHTML = `
      <div class="stat-card">
        <div class="stat-label">服务状态</div>
        <div class="stat-value" style="color:${servicesOk === servicesTotal ? 'var(--success)' : 'var(--warning)'}">${servicesOk}/${servicesTotal}</div>
        <div class="stat-sub">fin-data: ${data.services.finData.status === 'ok' ? '🟢' : '🔴'} | 面板: 🟢${(() => {
          // ASPD 上游摘要：触发过的 source 中 ok / fail 计数，
          // 失败 > 0 给警告色，未触发过（source_count = 0）淡灰
          const a = data.aspd;
          if (!a) return '';
          if (!a.source_count) return ' <span style="color:var(--text-muted)">| ASPD: 待触发</span>';
          const failColor = a.fail_count > 0 ? 'var(--warning)' : 'var(--text-muted)';
          return ` <span style="color:${failColor}">| ASPD: ${a.ok_count}🟢 ${a.fail_count}🔴 / ${a.source_count}</span>`;
        })()}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">技能</div>
        <div class="stat-value">${data.counts.skills}</div>
        <div class="stat-sub">已安装技能数</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Agent</div>
        <div class="stat-value">${data.counts.agents}</div>
        <div class="stat-sub">活跃子Agent</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">会话 (Sessions)</div>
        <div class="stat-value">${data.counts.sessions}</div>
        <div class="stat-sub">${(() => {
          const perSrc = data.counts.sessionsPerSource || {};
          const parts = [];
          if (perSrc.opencode != null) parts.push('🔧 ' + perSrc.opencode);
          if (perSrc.claude != null) parts.push('🧠 ' + perSrc.claude);
          if (perSrc.codex != null) parts.push('⚙️ ' + perSrc.codex);
          return parts.length ? parts.join(' · ') : '活跃会话';
        })()}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Cron 任务</div>
        <div class="stat-value">${data.cron.enabled}<span style="font-size:14px;color:var(--text-muted)">/${data.cron.total}</span></div>
        <div class="stat-sub">${data.isWeekday ? '📅 交易日' : '🏖️ 周末'}</div>
      </div>
    `;

    // Agent Runtimes — claude-code / opencode / codex 三个运行时并排展示。
    // 跟下面的 "Agents" 列表（opencode 子代理：stock-tracker 等角色书）
    // 是两个完全不同的概念：runtime = 真正跑命令的 CLI / Agent；
    // agents = opencode 内部的 subagent 角色。
    //
    // 注意：必须用一个固定容器 #runtimes-panel + innerHTML 重写，不能用
    // grid.insertAdjacentHTML('afterend', …) —— 那样每次刷新都会在 grid
    // 后追加一个新面板，刷一次首页多一个。
    const runtimesEl = document.getElementById('runtimes-panel');
    if (runtimesEl) {
      if (data.runtimes) {
        const runtimes = data.runtimes;
        const order = ['claude-code', 'opencode', 'codex'];
        const cards = order.filter(k => runtimes[k]).map(k => {
          const r = runtimes[k];
          const sess = r.sessions != null ? r.sessions : '—';
          const bg = r.bgjobs != null ? r.bgjobs : '—';
          return `
            <div class="card" style="flex:1;min-width:180px;padding:12px">
              <div style="display:flex;align-items:baseline;gap:6px;margin-bottom:6px">
                <span style="font-size:18px">${r.icon || ''}</span>
                <strong style="font-size:14px">${r.label || k}</strong>
                <code style="font-size:10px;color:var(--text-muted);margin-left:auto">${k}</code>
              </div>
              <div style="display:flex;gap:14px;font-size:12px">
                <span><span style="color:var(--text-muted)">会话</span> <strong>${sess}</strong></span>
                <span><span style="color:var(--text-muted)">bgjob</span> <strong>${bg}</strong></span>
              </div>
            </div>`;
        }).join('');
        runtimesEl.innerHTML = `
          <div style="margin-top:8px"><h4 class="card-title" style="margin-bottom:6px">🤖 Agent Runtimes</h4>
          <div style="display:flex;gap:8px;flex-wrap:wrap">${cards}</div></div>
        `;
      } else {
        runtimesEl.innerHTML = '';
      }
    }

    // Agents list
    if (data.agents.length) {
      agentsList.innerHTML = '<div class="table-wrap"><table><thead><tr><th>名称</th><th>状态文件</th><th>最后更新</th></tr></thead><tbody>' +
        data.agents.map(a => `
          <tr>
            <td style="font-weight:600">${a.name}</td>
            <td>${a.hasContext ? '✅ context.md' : '⚠ 无'}</td>
            <td style="font-size:12px;color:var(--text-muted)">${a.lastUpdated ? new Date(a.lastUpdated).toLocaleString('zh-CN') : '-'}</td>
          </tr>
        `).join('') + '</tbody></table></div>';
    } else {
      agentsList.innerHTML = '<p style="color:var(--text-muted);padding:12px">无活跃Agent</p>';
    }

    // Cron recent runs
    if (data.cron.recentRuns.length) {
      cronRecent.innerHTML = data.cron.recentRuns.map(r => `
        <div style="display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--border-soft);font-size:13px">
          <span style="font-weight:500;min-width:180px">${r.jobId}</span>
          ${renderBadge(r.status)}
          <span style="font-size:11px;color:var(--text-muted);margin-left:auto">${r.ts ? new Date(r.ts).toLocaleString('zh-CN') : '-'}</span>
        </div>
      `).join('');
    } else {
      cronRecent.innerHTML = '<p style="color:var(--text-muted);padding:12px">无最近运行记录</p>';
    }

  } catch (e) {
    grid.innerHTML = `<div class="loading" style="color:var(--danger)">⚠ 无法连接后端: ${e.message}</div>`;
    document.getElementById('status-dot').className = 'status-dot error';
    document.getElementById('status-text').textContent = '连接失败';
  }
}
