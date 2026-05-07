/**
 * Cron Page — 任务调度可视化面板
 */

async function loadCron() {
  const el = document.getElementById('cron-page-inner');
  el.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';

  try {
    const [statsResp, jobsResp] = await Promise.all([
      fetch('/api/cron/stats'),
      fetch('/api/cron/jobs'),
    ]);
    const stats = await statsResp.json();
    const jobsData = await jobsResp.json();

    // ── Runner 状态 ──
    const runnerAlive = stats.runnerAlive || jobsData.runnerAlive;
    let html = `
      <div style="display:flex;gap:12px;align-items:center;margin-bottom:12px">
        <div class="badge badge-${runnerAlive ? 'ok' : 'err'}">
          ${runnerAlive ? '🟢 调度运行中' : '🔴 调度已停止'}
        </div>
      </div>

      <div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(140px,1fr))">
        <div class="stat-card"><div class="stat-label">任务总数</div><div class="stat-value">${stats.total || 0}</div></div>
        <div class="stat-card"><div class="stat-label">已启用</div><div class="stat-value" style="color:var(--success)">${stats.enabled || 0}</div></div>
        <div class="stat-card"><div class="stat-label">执行记录</div><div class="stat-value">${stats.recentRuns?.length || 0}</div><div class="stat-sub">最近 10 条</div></div>
        ${stats.disk ? `<div class="stat-card"><div class="stat-label">磁盘</div><div class="stat-value" style="color:${stats.disk.usedPercent > 80 ? 'var(--danger)' : 'var(--text)'}">${stats.disk.usedPercent}%</div><div class="stat-sub">${stats.disk.freeGb} GB 可用</div></div>` : ''}
      </div>`;

    if (jobsData.jobs?.length) {
      html += '<div class="card" style="margin-top:12px"><h4 class="card-title">⏰ 调度任务列表</h4><div class="table-wrap"><table><thead><tr><th>名称</th><th>Cron</th><th>下次触发</th><th>状态</th><th>执行次数</th><th>成功率</th><th>最近</th></tr></thead><tbody>';

      for (const j of jobsData.jobs) {
        const name = j.name || j.id || '未命名';
        const expr = j.schedule?.expr || j.cron || '—';
        const nrStr = j.nextRun ? new Date(j.nextRun).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—';
        const last = j.lastRun || {};
        const successRate = j.successRate !== undefined ? j.successRate : '—';
        const isRunning = last.status === 'started';

        html += `<tr>
          <td style="font-weight:500">${name}</td>
          <td style="font-family:var(--font-mono);font-size:12px">${expr}</td>
          <td style="font-size:12px;color:var(--accent)">${nrStr}</td>
          <td>${j.enabled ? '<span class="badge badge-ok">🟢 启用</span>' : '<span class="badge badge-warn">禁用</span>'}</td>
          <td>${j.totalRuns || 0}</td>
          <td>${successRate !== '—' ? successRate + '%' : '—'}</td>
          <td style="font-size:12px;color:var(--text-muted)">
            ${last.ts ? new Date(last.ts).toLocaleString('zh-CN') : '—'}
            <span class="badge badge-${last.status === 'ok' ? 'ok' : last.status === 'started' ? 'warn' : 'err'}" style="font-size:10px">${last.status || '—'}</span>
          </td>
        </tr>`;
      }
      html += '</tbody></table></div></div>';

      // ── 运行历史 ──
      html += '<div class="card" style="margin-top:12px"><h4 class="card-title">🕐 最近运行记录</h4>';
      if (stats.recentRuns?.length) {
        html += '<div style="max-height:400px;overflow-y:auto">';
        for (const r of stats.recentRuns) {
          const statusBadge = r.status === 'ok' ? '🟢' : r.status === 'started' ? '🟡' : r.status === 'error' ? '🔴' : '⚪';
          html += `<div style="display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--border-soft);font-size:13px">
            <span>${statusBadge}</span>
            <span style="font-weight:500;min-width:180px">${r.jobId}</span>
            <span style="color:var(--text-muted)">${r.ts ? new Date(r.ts).toLocaleString('zh-CN') : '—'}</span>
            <span style="color:var(--text-soft);font-size:12px;margin-left:auto">${(r.summary || '').substring(0, 80)}</span>
            <button class="btn btn-sm" onclick="loadRunHistory('${r.jobId}')" style="flex-shrink:0">历史</button>
          </div>`;
        }
        html += '</div>';
      } else {
        html += '<p style="color:var(--text-muted);font-size:13px;padding:12px">暂无运行记录</p>';
      }
      html += '</div>';
    }

    el.innerHTML = html;
  } catch (e) {
    el.innerHTML = `<p style="color:var(--danger);padding:20px">加载失败: ${e.message}</p>`;
  }
}

async function loadRunHistory(jobId) {
  // 弹出一个简单的 modal 显示运行历史
  let modal = document.getElementById('cron-run-modal');
  if (!modal) {
    modal = document.createElement('div');
    modal.id = 'cron-run-modal';
    modal.style.cssText = 'position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,0.6);z-index:9999;display:flex;align-items:center;justify-content:center';
    modal.onclick = (e) => { if (e.target === modal) modal.remove(); };
    document.body.appendChild(modal);
  }

  modal.innerHTML = '<div style="background:var(--bg-card);border-radius:var(--radius);padding:20px;max-width:700px;width:90%;max-height:80vh;overflow-y:auto"><div class="loading"><span class="spinner"></span>加载历史...</div></div>';
  modal.style.display = 'flex';

  try {
    const resp = await fetch(`/api/cron/runs/${jobId}?limit=50`);
    const d = await resp.json();
    const inner = modal.querySelector('div');

    let html = `<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
      <h4 style="margin:0">📜 ${jobId} 运行历史 (${d.total} 条)</h4>
      <button class="btn" onclick="document.getElementById('cron-run-modal').remove()">✕</button>
    </div>`;

    if (d.runs && d.runs.length) {
      html += '<div style="max-height:55vh;overflow-y:auto">';
      for (const r of d.runs) {
        const s = r.status === 'ok' ? '🟢' : r.status === 'started' ? '🟡' : r.status === 'error' ? '🔴' : '⚪';
        html += `<details style="margin:4px 0;font-size:12px"><summary>${s} ${r.ts ? new Date(r.ts).toLocaleString('zh-CN') : '—'} · ${r.status} · PID ${r.pid || '—'}</summary>
          <div style="padding:8px;background:var(--bg-subtle);border-radius:4px;margin-top:4px">
            ${r.summary ? '<div style="margin-bottom:4px"><strong>输出:</strong><br><pre style="white-space:pre-wrap;font-size:11px">' + r.summary + '</pre></div>' : ''}
            ${r.error ? '<div style="color:var(--danger)"><strong>错误:</strong><br><pre style="white-space:pre-wrap;font-size:11px">' + r.error + '</pre></div>' : ''}
          </div>
        </details>`;
      }
      html += '</div>';
    } else {
      html += '<p style="color:var(--text-muted)">暂无记录</p>';
    }

    inner.innerHTML = html;
  } catch (e) {
    modal.querySelector('div').innerHTML = `<p style="color:var(--danger)">${e.message}</p>`;
  }
}
