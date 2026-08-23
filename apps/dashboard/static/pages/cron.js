/**
 * Cron Page — 任务调度可视化面板
 *
 * 数据链路（单源）：
 * - loadCron() 独占 Promise.all(/api/cron/stats, /api/cron/jobs)
 * - loadRunHistory() 独占 /api/cron/runs/:id（弹窗，不改主缓存）
 * React 已挂载 → renderCronReact(cache)
 * 否则 cronRenderNative
 */

let cronReactEnabled = false;
let _cronReactSetState = null;
const _cronReactCache = {
  stats: null,
  jobs: null,
  error: null,
  loading: false,
};

function escapeCronHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[ch]));
}

function cronIsObject(value) {
  return value != null && typeof value === 'object' && !Array.isArray(value);
}

function cronObject(value) {
  return cronIsObject(value) ? value : {};
}

function cronArray(value) {
  return Array.isArray(value) ? value : [];
}

function cronFormatTime(value, opts) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleString('zh-CN', opts || undefined);
}

function cronLastStatusMeta(status) {
  if (status === 'ok') return { status: 'success', text: 'ok', color: 'success' };
  if (status === 'started') return { status: 'warning', text: 'started', color: 'warning' };
  if (status === 'error') return { status: 'error', text: 'error', color: 'error' };
  return { status: 'default', text: status || '—', color: 'default' };
}

function setCronViewMode(mode) {
  const native = document.getElementById('cron-native-root');
  const host = document.querySelector('#page-cron > .page-container');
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

function renderCronReact() {
  if (typeof _cronReactSetState === 'function') {
    _cronReactSetState({
      stats: _cronReactCache.stats,
      jobs: _cronReactCache.jobs,
      error: _cronReactCache.error,
      loading: _cronReactCache.loading,
    });
    return true;
  }
  return false;
}

function getCronAntdRuntime() {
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

function createCronPageClass(React, antd) {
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
  const Row = antd.Row;
  const Col = antd.Col;

  function CronPage(props) {
    React.Component.call(this, props);
    this.state = {
      stats: _cronReactCache.stats,
      jobs: _cronReactCache.jobs,
      error: _cronReactCache.error,
      loading: _cronReactCache.loading || (!_cronReactCache.stats && !_cronReactCache.error),
    };
  }
  CronPage.prototype = Object.create(React.Component.prototype);
  CronPage.prototype.constructor = CronPage;

  CronPage.prototype.componentDidMount = function () {
    const self = this;
    _cronReactSetState = function (next) { self.setState(next); };
    if (window.FD) window.FD.renderCronReact = renderCronReact;
    setCronViewMode('react');
    if (_cronReactCache.stats || _cronReactCache.jobs || _cronReactCache.error) {
      this.setState({
        stats: _cronReactCache.stats,
        jobs: _cronReactCache.jobs,
        error: _cronReactCache.error,
        loading: false,
      });
    }
  };

  CronPage.prototype.componentWillUnmount = function () {
    if (_cronReactSetState) _cronReactSetState = null;
    setCronViewMode('native');
  };

  CronPage.prototype.render = function () {
    const error = this.state.error;
    const loading = this.state.loading;
    const stats = cronObject(this.state.stats);
    const jobsWrap = cronObject(this.state.jobs);
    const tableLocale = { emptyText: h(Empty, { description: '暂无数据', image: Empty.PRESENTED_IMAGE_SIMPLE }) };

    if (loading && !this.state.stats && !this.state.jobs) {
      return h('div', { style: { minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' } },
        h(Spin, { tip: '加载调度…' }, h('div', { style: { minHeight: 80 } }))
      );
    }

    if (error && !this.state.stats && !this.state.jobs) {
      return h(Alert, {
        type: 'error',
        showIcon: true,
        message: '调度加载失败',
        description: String((error && error.message) || error || '未知错误'),
      });
    }

    const runnerAlive = stats.runnerAlive || jobsWrap.runnerAlive;
    const jobs = cronArray(jobsWrap.jobs).filter(cronIsObject);
    const recentRuns = cronArray(stats.recentRuns).filter(cronIsObject);
    const disk = cronObject(stats.disk);
    const diskPct = Number(disk.usedPercent);
    const diskColor = Number.isFinite(diskPct) && diskPct > 80 ? '#ff4d4f' : undefined;

    const jobRows = jobs.map(function (j, idx) {
      const last = cronObject(j.lastRun);
      const lastMeta = cronLastStatusMeta(last.status);
      const successRate = j.successRate !== undefined && j.successRate !== null ? j.successRate : '—';
      return {
        key: j.id || j.name || String(idx),
        name: j.name || j.id || '未命名',
        expr: (j.schedule && j.schedule.expr) || j.cron || '—',
        nextRun: j.nextRun ? cronFormatTime(j.nextRun, { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—',
        enabled: !!j.enabled,
        totalRuns: j.totalRuns || 0,
        successRate: successRate === '—' ? '—' : successRate + '%',
        lastTs: last.ts ? cronFormatTime(last.ts) : '—',
        lastStatus: last.status || '—',
        lastMeta: lastMeta,
        jobId: j.id || j.name || '',
      };
    });

    const jobColumns = [
      { title: '名称', dataIndex: 'name', key: 'name' },
      { title: 'Cron', dataIndex: 'expr', key: 'expr', render: function (text) {
        return h('span', { style: { fontFamily: 'var(--font-mono)', fontSize: 12 } }, text);
      } },
      { title: '下次触发', dataIndex: 'nextRun', key: 'nextRun' },
      { title: '状态', dataIndex: 'enabled', key: 'enabled', render: function (on) {
        return h(Tag, { color: on ? 'success' : 'warning' }, on ? '启用' : '禁用');
      } },
      { title: '执行次数', dataIndex: 'totalRuns', key: 'totalRuns', width: 90 },
      { title: '成功率', dataIndex: 'successRate', key: 'successRate', width: 90 },
      { title: '最近', key: 'last', render: function (_, row) {
        return h('span', null,
          row.lastTs + ' ',
          h(Badge, { status: row.lastMeta.status, text: row.lastMeta.text })
        );
      } },
    ];

    const runRows = recentRuns.map(function (r, idx) {
      const meta = cronLastStatusMeta(r.status);
      return {
        key: (r.jobId || 'job') + '-' + idx,
        jobId: r.jobId || '—',
        ts: r.ts ? cronFormatTime(r.ts) : '—',
        status: r.status || '—',
        meta: meta,
        summary: String(r.summary || '').substring(0, 80),
      };
    });
    const runColumns = [
      { title: '状态', dataIndex: 'status', key: 'status', width: 90, render: function (_, row) {
        return h(Badge, { status: row.meta.status, text: row.meta.text });
      } },
      { title: '任务', dataIndex: 'jobId', key: 'jobId' },
      { title: '时间', dataIndex: 'ts', key: 'ts', width: 180 },
      { title: '摘要', dataIndex: 'summary', key: 'summary', ellipsis: true },
      { title: '', key: 'act', width: 80, render: function (_, row) {
        return h(Button, { size: 'small', onClick: function () { loadRunHistory(row.jobId); } }, '历史');
      } },
    ];

    return h('div', { className: 'fd-cron-react' },
      h('div', { className: 'page-header' }, h('h3', null, '⏰ 任务调度')),
      error ? h(Alert, {
        type: 'warning',
        showIcon: true,
        message: '最近一次刷新失败，展示缓存数据',
        description: String((error && error.message) || error),
        style: { marginBottom: 16 },
      }) : null,
      h(Badge, {
        status: runnerAlive ? 'success' : 'error',
        text: runnerAlive ? '调度运行中' : '调度已停止',
        style: { marginBottom: 16 },
      }),
      h(Row, { gutter: [16, 16], style: { marginTop: 12 } },
        h(Col, { xs: 12, sm: 8, lg: 6 },
          h(Card, { size: 'small' }, h(Statistic, { title: '任务总数', value: stats.total || 0 }))
        ),
        h(Col, { xs: 12, sm: 8, lg: 6 },
          h(Card, { size: 'small' }, h(Statistic, { title: '已启用', value: stats.enabled || 0, valueStyle: { color: '#52c41a' } }))
        ),
        h(Col, { xs: 12, sm: 8, lg: 6 },
          h(Card, { size: 'small' },
            h(Statistic, { title: '执行记录', value: recentRuns.length }),
            h('div', { style: { marginTop: 8, color: 'rgba(0,0,0,0.45)', fontSize: 13 } }, '最近 10 条')
          )
        ),
        disk.usedPercent != null ? h(Col, { xs: 12, sm: 8, lg: 6 },
          h(Card, { size: 'small' },
            h(Statistic, { title: '磁盘', value: disk.usedPercent, suffix: '%', valueStyle: diskColor ? { color: diskColor } : undefined }),
            h('div', { style: { marginTop: 8, color: 'rgba(0,0,0,0.45)', fontSize: 13 } }, (disk.freeGb != null ? disk.freeGb + ' GB 可用' : ''))
          )
        ) : null
      ),
      h(Card, { title: '⏰ 调度任务列表', size: 'small', style: { marginTop: 16 } },
        jobRows.length
          ? h(Table, { size: 'small', columns: jobColumns, dataSource: jobRows, pagination: false, locale: tableLocale })
          : h(Empty, { description: '暂无调度任务', image: Empty.PRESENTED_IMAGE_SIMPLE })
      ),
      h(Card, { title: '🕐 最近运行记录', size: 'small', style: { marginTop: 16 } },
        runRows.length
          ? h(Table, { size: 'small', columns: runColumns, dataSource: runRows, pagination: false, locale: tableLocale })
          : h(Empty, { description: '暂无运行记录', image: Empty.PRESENTED_IMAGE_SIMPLE })
      )
    );
  };

  return CronPage;
}

function tryRegisterCronReactPage() {
  const reg = window.FD && window.FD.registerReactPage;
  if (typeof reg !== 'function') return false;
  if (cronReactEnabled) return true;
  const rt = getCronAntdRuntime();
  if (!rt) return false;
  try {
    const CronPage = createCronPageClass(rt.React, rt.antd);
    reg('cron', CronPage);
    if (window.FD) window.FD.renderCronReact = renderCronReact;
    cronReactEnabled = true;
    return true;
  } catch (err) {
    cronReactEnabled = false;
    if (window.console) console.warn('[cron] registerReactPage 失败，回退原生', err);
    return false;
  }
}

(function bootCronReact() {
  if (tryRegisterCronReactPage()) return;
  let tries = 20;
  const timer = setInterval(function () {
    tries -= 1;
    if (tryRegisterCronReactPage() || tries <= 0) clearInterval(timer);
  }, 300);
})();

function cronRenderNative(stats, jobsData) {
  const el = document.getElementById('cron-page-inner');
  if (!el) return;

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

      html += `<tr>
          <td style="font-weight:500">${escapeCronHtml(name)}</td>
          <td style="font-family:var(--font-mono);font-size:12px">${escapeCronHtml(expr)}</td>
          <td style="font-size:12px;color:var(--accent)">${escapeCronHtml(nrStr)}</td>
          <td>${j.enabled ? '<span class="badge badge-ok">🟢 启用</span>' : '<span class="badge badge-warn">禁用</span>'}</td>
          <td>${j.totalRuns || 0}</td>
          <td>${successRate !== '—' ? successRate + '%' : '—'}</td>
          <td style="font-size:12px;color:var(--text-muted)">
            ${last.ts ? escapeCronHtml(new Date(last.ts).toLocaleString('zh-CN')) : '—'}
            <span class="badge badge-${last.status === 'ok' ? 'ok' : last.status === 'started' ? 'warn' : 'err'}" style="font-size:10px">${escapeCronHtml(last.status || '—')}</span>
          </td>
        </tr>`;
    }
    html += '</tbody></table></div></div>';

    html += '<div class="card" style="margin-top:12px"><h4 class="card-title">🕐 最近运行记录</h4>';
    if (stats.recentRuns?.length) {
      html += '<div style="max-height:400px;overflow-y:auto">';
      for (const r of stats.recentRuns) {
        const statusBadge = r.status === 'ok' ? '🟢' : r.status === 'started' ? '🟡' : r.status === 'error' ? '🔴' : '⚪';
        html += `<div style="display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--border-soft);font-size:13px">
            <span>${statusBadge}</span>
            <span style="font-weight:500;min-width:180px">${escapeCronHtml(r.jobId)}</span>
            <span style="color:var(--text-muted)">${r.ts ? escapeCronHtml(new Date(r.ts).toLocaleString('zh-CN')) : '—'}</span>
            <span style="color:var(--text-soft);font-size:12px;margin-left:auto">${escapeCronHtml((r.summary || '').substring(0, 80))}</span>
            <button class="btn btn-sm" onclick="loadRunHistory('${String(r.jobId || '').replace(/'/g, "\\'")}')" style="flex-shrink:0">历史</button>
          </div>`;
      }
      html += '</div>';
    } else {
      html += '<p style="color:var(--text-muted);font-size:13px;padding:12px">暂无运行记录</p>';
    }
    html += '</div>';
  }

  el.innerHTML = html;
}

async function loadCron() {
  const el = document.getElementById('cron-page-inner');
  if (el && !(cronReactEnabled && _cronReactSetState)) {
    el.innerHTML = '<div class="loading"><span class="spinner"></span></div>';
  } else {
    _cronReactCache.loading = true;
    renderCronReact();
  }

  try {
    const [statsResp, jobsResp] = await Promise.all([
      fetch('/api/cron/stats'),
      fetch('/api/cron/jobs'),
    ]);
    const stats = await statsResp.json();
    const jobsData = await jobsResp.json();
    _cronReactCache.stats = stats;
    _cronReactCache.jobs = jobsData;
    _cronReactCache.error = null;
    _cronReactCache.loading = false;
    if (cronReactEnabled && renderCronReact()) {
      setCronViewMode('react');
      return;
    }
    setCronViewMode('native');
    cronRenderNative(stats, jobsData);
  } catch (e) {
    _cronReactCache.error = e;
    _cronReactCache.loading = false;
    if (cronReactEnabled && renderCronReact()) {
      setCronViewMode('react');
      return;
    }
    setCronViewMode('native');
    if (el) el.innerHTML = `<p style="color:var(--danger);padding:20px">加载失败: ${escapeCronHtml(e.message)}</p>`;
  }
}

async function loadRunHistory(jobId) {
  let modal = document.getElementById('cron-run-modal');
  if (!modal) {
    modal = document.createElement('div');
    modal.id = 'cron-run-modal';
    modal.style.cssText = 'position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,0.6);z-index:9999;display:flex;align-items:center;justify-content:center';
    modal.onclick = (e) => { if (e.target === modal) modal.remove(); };
    document.body.appendChild(modal);
  }

  modal.innerHTML = '<div style="background:var(--bg-card);border-radius:var(--radius);padding:20px;max-width:700px;width:90%;max-height:80vh;overflow-y:auto"><div class="loading"><span class="spinner"></span></div></div>';
  modal.style.display = 'flex';

  try {
    const resp = await fetch(`/api/cron/runs/${encodeURIComponent(jobId)}?limit=50`);
    const d = await resp.json();
    const inner = modal.querySelector('div');

    let html = `<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
      <h4 style="margin:0">📜 ${escapeCronHtml(jobId)} 运行历史 (${d.total} 条)</h4>
      <button class="btn" onclick="document.getElementById('cron-run-modal').remove()">✕</button>
    </div>`;

    if (d.runs && d.runs.length) {
      html += '<div style="max-height:55vh;overflow-y:auto">';
      for (const r of d.runs) {
        const s = r.status === 'ok' ? '🟢' : r.status === 'started' ? '🟡' : r.status === 'error' ? '🔴' : '⚪';
        html += `<details style="margin:4px 0;font-size:12px"><summary>${s} ${r.ts ? escapeCronHtml(new Date(r.ts).toLocaleString('zh-CN')) : '—'} · ${escapeCronHtml(r.status)} · PID ${escapeCronHtml(r.pid || '—')}</summary>
          <div style="padding:8px;background:var(--bg-subtle);border-radius:4px;margin-top:4px">
            ${r.summary ? '<div style="margin-bottom:4px"><strong>输出:</strong><br><pre style="white-space:pre-wrap;font-size:11px">' + escapeCronHtml(r.summary) + '</pre></div>' : ''}
            ${r.error ? '<div style="color:var(--danger)"><strong>错误:</strong><br><pre style="white-space:pre-wrap;font-size:11px">' + escapeCronHtml(r.error) + '</pre></div>' : ''}
          </div>
        </details>`;
      }
      html += '</div>';
    } else {
      html += '<p style="color:var(--text-muted)">暂无记录</p>';
    }

    inner.innerHTML = html;
  } catch (e) {
    modal.querySelector('div').innerHTML = `<p style="color:var(--danger)">${escapeCronHtml(e.message)}</p>`;
  }
}
