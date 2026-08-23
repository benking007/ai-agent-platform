/**
 * bgjob Page — 后台任务管理面板
 *
 * 数据链路（单源）：_bgjobRefresh() 独占 /api/bgjob/list。
 * React 已挂载 → renderBgjobReact(cache)；否则 bgjobRenderNative。
 * 详情 / 裁剪 / 命令 / 日志弹窗仍走原函数，React 表格只消费同一份缓存。
 */

let _bgjobData = null;
let _bgjobPrevStatuses = {};
const _bgjobDetailOpen = {};
const _bgjobDetailCache = {};
let _bgjobSource = 'all';   // 'all' | 'opencode' | 'claude' | 'codex'
let _bgjobStatusFilter = ''; // '' | 'running' | 'completed' | ...
let bgjobReactEnabled = false;
let _bgjobReactSetState = null;
const _bgjobReactCache = { data: null, error: null, loading: false };

// ── 入口 ──

function setBgjobViewMode(mode) {
  const native = document.getElementById('bgjob-native-root');
  const host = document.querySelector('#page-bgjob > .page-container');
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

function renderBgjobReact() {
  if (typeof _bgjobReactSetState === 'function') {
    _bgjobReactSetState({
      data: _bgjobReactCache.data,
      error: _bgjobReactCache.error,
      loading: _bgjobReactCache.loading,
      source: _bgjobSource,
      statusFilter: _bgjobStatusFilter,
      detailOpen: Object.assign({}, _bgjobDetailOpen),
      details: Object.assign({}, _bgjobDetailCache),
    });
    return true;
  }
  return false;
}

function getBgjobAntdRuntime() {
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

async function loadBgjob() {
  const el = document.getElementById('bgjob-page-inner');
  if (el && !(bgjobReactEnabled && _bgjobReactSetState)) {
    el.innerHTML = '<div class="loading"><span class="spinner"></span></div>';
  }
  await _bgjobRefresh();
}

async function _bgjobRefresh() {
  _bgjobReactCache.loading = true;
  renderBgjobReact();
  try {
    const params = new URLSearchParams();
    params.set('source', _bgjobSource);
    if (_bgjobStatusFilter) params.set('status', _bgjobStatusFilter);
    const resp = await fetch('/api/bgjob/list?' + params.toString());
    const data = await resp.json();
    if (data.error) { _renderBgjobError(data.error); return; }
    _bgjobData = data;
    _bgjobReactCache.data = data;
    _bgjobReactCache.error = null;
    _bgjobReactCache.loading = false;
    _bgjobRender();
  } catch (e) {
    console.error('bgjob refresh error', e);
    _renderBgjobError(e && e.message ? e.message : '刷新失败');
  }
}

function _renderBgjobError(msg) {
  _bgjobReactCache.error = msg;
  _bgjobReactCache.loading = false;
  if (bgjobReactEnabled && renderBgjobReact()) {
    setBgjobViewMode('react');
    return;
  }
  setBgjobViewMode('native');
  const el = document.getElementById('bgjob-page-inner');
  if (el) el.innerHTML = '<p style="color:var(--danger);padding:20px">' + _esc(msg) + '</p>';
}

function _bgjobSourceLabel(src) {
  if (src === 'claude') return '🟣 claude';
  if (src === 'opencode') return '🟠 opencode';
  if (src === 'codex') return '⚙️ codex';
  return src ? '· ' + src : '';
}

// One ?source= for every per-job API call.
function _bgjobApi(path, jid, src, init) {
  const sep = path.includes('?') ? '&' : '?';
  return fetch(path + sep + 'source=' + encodeURIComponent(src), init);
}

// ── 渲染 ──

function _bgjobRender() {
  if (bgjobReactEnabled && renderBgjobReact()) {
    setBgjobViewMode('react');
    _bgjobNotifyTransitions();
    for (const jid of Object.keys(_bgjobDetailOpen)) {
      if (_bgjobDetailOpen[jid]) _bgjobLoadDetail(jid);
    }
    return;
  }
  setBgjobViewMode('native');
  bgjobRenderNative();
}

function _bgjobNotifyTransitions() {
  const jobs = (_bgjobData && _bgjobData.jobs) || [];
  for (const j of jobs) {
    const prev = _bgjobPrevStatuses[j.id];
    if (prev && prev !== j.status) {
      if (j.status === 'completed') _toast(`✅ ${j.name} 已完成`);
      if (j.status === 'failed') _toast(`❌ ${j.name} 失败`);
      if (j.status === 'killed') _toast(`⏹️ ${j.name} 已终止`);
      if (j.status === 'paused') _toast(`⏸️ ${j.name} 已暂停`);
    }
    _bgjobPrevStatuses[j.id] = j.status;
  }
}

function bgjobRenderNative() {
  const el = document.getElementById('bgjob-page-inner');
  if (!el || !_bgjobData) return;
  const { jobs, stats } = _bgjobData;

  let html = _buildBgjobStats(stats);
  html += _buildBgjobFilters();
  html += _buildBgjobQuickBar();

  if (!jobs.length) {
    html += '<p style="color:var(--text-muted);padding:20px">暂无后台任务</p>';
  } else {
    html += '<table class="data-table" style="width:100%"><thead><tr>' +
      '<th style="width:80px">ID</th><th>名称</th><th style="width:90px">来源</th><th>状态</th>' +
      '<th style="width:180px">进度</th><th style="width:60px">PID</th>' +
      '<th style="width:80px">运行</th><th style="width:60px">操作</th>' +
      '</tr></thead><tbody>';
    for (const j of jobs) {
      html += _buildBgjobRow(j);
    }
    html += '</tbody></table>';
  }
  el.innerHTML = html;

  _bgjobNotifyTransitions();

  // Re-open detail panels that were open. _bgjobLoadDetail's `dataset.loaded`
  // gate is fresh on every rebuild, so the open detail will be re-fetched
  // exactly once per refresh — that's intentional here (operator-triggered
  // refresh; no 5s polling on this page).
  for (const jid of Object.keys(_bgjobDetailOpen)) {
    if (_bgjobDetailOpen[jid]) _bgjobLoadDetail(jid);
  }
}

function _buildBgjobStats(stats) {
  return `<div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:16px">` +
    `<div class="card" style="flex:1;min-width:100px;text-align:center;padding:10px"><b style="font-size:24px;color:var(--primary)">${stats.running}</b><br><small>运行中</small></div>` +
    `<div class="card" style="flex:1;min-width:100px;text-align:center;padding:10px"><b style="font-size:24px;color:var(--ok)">${stats.today_completed}</b><br><small>今日完成</small></div>` +
    `<div class="card" style="flex:1;min-width:100px;text-align:center;padding:10px"><b style="font-size:24px;color:var(--danger)">${stats.failed}</b><br><small>失败</small></div>` +
    `<div class="card" style="flex:1;min-width:100px;text-align:center;padding:10px"><b style="font-size:24px">${stats.total}</b><br><small>累计</small></div>` +
    `</div>`;
}

function _buildBgjobFilters() {
  let html = '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:12px">';
  const filters = [
    ['全部', ''],
    ['🟢 运行', 'running'],
    ['⏸️ 暂停', 'paused'],
    ['✅ 完成', 'completed'],
    ['❌ 失败', 'failed'],
    ['⏹️ 终止', 'killed'],
  ];
  for (const [label, value] of filters) {
    const active = _bgjobStatusFilter === value;
    html += `<button class="btn btn-sm ${active ? 'btn-primary' : 'btn-ghost'}" onclick="_bgjobFilter('${value}')" style="font-size:12px">${label}</button>`;
  }
  // Source filter — sits next to the status row, mirrors the same shape.
  html += '<span style="margin-left:12px;color:var(--text-muted);font-size:12px">来源:</span>';
  const sources = [
    ['全部', 'all'],
    ['🟠 opencode', 'opencode'],
    ['🟣 claude', 'claude'],
    ['⚙️ codex', 'codex'],
  ];
  for (const [label, value] of sources) {
    const active = _bgjobSource === value;
    html += `<button class="btn btn-sm ${active ? 'btn-primary' : 'btn-ghost'}" onclick="_bgjobSwitchSource('${value}')" style="font-size:12px">${label}</button>`;
  }
  html += `<span style="flex:1"></span>`;
  html += `<button class="btn btn-sm btn-ghost" onclick="_bgjobRefresh()">🔄 刷新</button>`;
  html += '</div>';
  return html;
}

function _buildBgjobQuickBar() {
  return '<div style="display:flex;gap:8px;margin-bottom:12px">' +
    '<button class="btn btn-ghost btn-sm" onclick="_bgjobShowPruneModal()">🧹 裁剪</button>' +
    '<button class="btn btn-ghost btn-sm" onclick="_bgjobShowCmdModal()">📋 命令速查</button>' +
    '</div>';
}

function _buildBgjobRow(j) {
  const shortId = j.id.length > 16 ? '...' + j.id.slice(-13) : j.id;
  const statusBadge = _bgjobStatusBadge(j.status);
  const progHtml = j.progress || (j.status === 'completed' ? '100%' : (j.status === 'running' ? '...' : '-'));
  const pid = j.pid && j.pid !== '-' ? j.pid : '-';
  const runtime = j.status === 'running' ? '<span class="runtime-tick" data-started="' + j.started_at + '">...</span>' : '-';
  const isOpen = _bgjobDetailOpen[j.id];
  const src = j.source || 'opencode';
  return `<tr class="bgjob-row" id="bgjob-row-${j.id}" data-source="${src}">` +
    `<td><code>${shortId}</code></td>` +
    `<td><b>${_esc(j.name)}</b></td>` +
    `<td style="font-size:11px">${_bgjobSourceLabel(src)}</td>` +
    `<td>${statusBadge}</td>` +
    `<td style="font-size:11px">${progHtml}</td>` +
    `<td>${pid}</td>` +
    `<td>${runtime}</td>` +
    `<td><button class="btn btn-sm btn-ghost" onclick="_bgjobToggleDetail('${j.id}','${src}')">${isOpen ? '🔼' : '🔍'}</button></td>` +
    `</tr>` +
    `<tr id="bgjob-detail-${j.id}" style="display:${isOpen ? '' : 'none'}"><td colspan="8" style="padding:0">` +
    `<div class="card bgjob-detail" style="margin:0;border-radius:0"><div id="bgjob-detail-inner-${j.id}" class="loading">加载中...</div></div>` +
    `</td></tr>`;
}

function _bgjobStatusBadge(s) {
  const map = {
    running:   ['🟢', 'var(--primary)'],
    paused:    ['⏸️', '#e67e22'],
    completed: ['✅', 'var(--ok)'],
    failed:    ['❌', 'var(--danger)'],
    killed:    ['⏹️', 'var(--text-muted)'],
  };
  const [icon, color] = map[s] || ['❓', 'var(--text-muted)'];
  return `<span style="color:${color};font-weight:600">${icon} ${s}</span>`;
}

// ── 详情 ──

async function _bgjobToggleDetail(jid, src) {
  if (_bgjobDetailOpen[jid]) {
    _bgjobDetailOpen[jid] = false;
    const row = document.getElementById('bgjob-detail-' + jid);
    if (row) row.style.display = 'none';
    _bgjobRender();
    return;
  }
  _bgjobDetailOpen[jid] = src || _bgjobLookupSource(jid);
  _bgjobRender();
  _bgjobLoadDetail(jid);
}

function _bgjobLookupSource(jid) {
  const job = (_bgjobData?.jobs || []).find(j => j.id === jid);
  return (job && job.source) || _bgjobSource || 'opencode';
}

async function _bgjobLoadDetail(jid) {
  if (_bgjobDetailCache[jid] && bgjobReactEnabled && _bgjobReactSetState) {
    renderBgjobReact();
    return;
  }
  const inner = document.getElementById('bgjob-detail-inner-' + jid);
  if (inner && inner.dataset.loaded && !(bgjobReactEnabled && _bgjobReactSetState)) return;
  if (inner) inner.dataset.loaded = '1';
  const src = _bgjobLookupSource(jid);
  try {
    const [sr, tr] = await Promise.all([
      _bgjobApi('/api/bgjob/status/' + jid, jid, src).then(r => r.json()),
      _bgjobApi('/api/bgjob/tail/' + jid + '?lines=30', jid, src).then(r => r.json()),
    ]);
    _bgjobDetailCache[jid] = { meta: sr, log: tr.text || '' };
    if (bgjobReactEnabled && renderBgjobReact()) return;
    _bgjobRenderDetail(jid, sr, tr.text || '');
  } catch (e) {
    _bgjobDetailCache[jid] = { error: '加载失败' };
    if (bgjobReactEnabled && renderBgjobReact()) return;
    if (inner) inner.innerHTML = '<p style="color:var(--danger)">加载失败</p>';
  }
}

function _bgjobRenderDetail(jid, meta, logText) {
  const inner = document.getElementById('bgjob-detail-inner-' + jid);
  if (!inner) return;

  let html = '<div style="padding:12px;display:flex;flex-wrap:wrap;gap:16px">';

  // Meta
  html += '<div style="flex:1;min-width:250px"><b>' + _esc(meta.name) + '</b>';
  html += ' <code style="font-size:10px">' + _esc(meta.id) + '</code>';
  html += '<div style="margin-top:4px;font-size:13px;color:var(--text-muted)">';
  html += '启动: ' + (meta.started_at || '-') + '<br>';
  if (meta.ended_at) html += '结束: ' + meta.ended_at + '<br>';
  if (meta.exit_code !== null && meta.exit_code !== undefined) html += '退出码: ' + meta.exit_code + '<br>';
  if (meta.pid) html += 'PID: ' + meta.pid;
  html += '</div></div>';

  // Progress
  const prog = meta.progress;
  if (prog && prog.total) {
    const pct = Math.round(prog.done / prog.total * 100);
    html += '<div style="flex:1;min-width:200px">';
    html += '<small>' + _esc(prog.stage || '') + ' ' + (prog.label || '') + '</small><br>';
    html += '<div style="background:var(--border);height:10px;border-radius:5px;overflow:hidden;margin:4px 0">';
    html += '<div style="background:var(--primary);height:100%;width:' + pct + '%;border-radius:5px;transition:width 0.3s"></div></div>';
    html += '<small>' + (prog.done || 0).toLocaleString() + ' / ' + (prog.total || 0).toLocaleString() + ' (' + pct + '%)';
    if (prog.eta_sec) html += ' · ETA ' + _formatSec(prog.eta_sec);
    html += '</small></div>';
  }

  // Resources
  const res = meta.resources;
  if (res) {
    const cpuTime = Number(res.cpu_time);
    html += '<div style="flex:0 0 180px;font-size:12px;color:var(--text-muted)">';
    html += 'CPU ' + (Number.isFinite(cpuTime) ? cpuTime.toFixed(1) : '0.0') + 's<br>';
    html += 'RSS ' + _formatBytes(res.rss_kb * 1024) + '<br>';
    html += 'State ' + (res.state || '?');
    html += '</div>';
  }

  html += '</div>';

  // Log tail
  if (logText) {
    html += '<div style="border-top:1px solid var(--border);padding:12px">';
    html += '<b style="font-size:13px">📄 日志末尾</b> ';
    html += '<button class="btn btn-sm btn-ghost" onclick="_bgjobShowLogModal(\'' + jid + '\')">查看全文</button>';
    html += '<pre style="background:var(--surface);padding:8px;border-radius:4px;max-height:300px;overflow:auto;font-size:11px;line-height:1.4;margin-top:4px">' + _esc(logText) + '</pre>';
    html += '</div>';
  }

  // Quick copy commands
  const shortId = meta.id.length > 16 ? '...' + meta.id.slice(-13) : meta.id;
  html += '<div style="border-top:1px solid var(--border);padding:12px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">';
  html += '<b style="font-size:13px">📋 快捷操作:</b>';
  html += _bgjobCopyBtn('bgjob status ' + shortId);
  html += _bgjobCopyBtn('bgjob tail ' + shortId + ' -f');
  if (meta.status === 'running') html += _bgjobCopyBtn('bgjob pause ' + meta.id);
  if (meta.status === 'paused') html += _bgjobCopyBtn('bgjob resume ' + meta.id);
  html += _bgjobCopyBtn('bgjob restart ' + meta.id);
  html += '</div>';

  // Action buttons
  html += '<div style="border-top:1px solid var(--border);padding:12px;display:flex;gap:8px">';
  if (meta.status === 'running') {
    html += '<button class="btn btn-sm btn-warning" onclick="_bgjobPause(\'' + meta.id + '\')">⏸️ 暂停</button>';
    html += '<button class="btn btn-sm btn-danger" onclick="_bgjobKill(\'' + meta.id + '\')">⏹️ 终止</button>';
  }
  if (meta.status === 'paused') {
    html += '<button class="btn btn-sm btn-primary" onclick="_bgjobResume(\'' + meta.id + '\')">🔄 继续</button>';
    html += '<button class="btn btn-sm btn-danger" onclick="_bgjobKill(\'' + meta.id + '\')">⏹️ 终止</button>';
  }
  if (meta.status !== 'running' && meta.status !== 'paused') {
    html += '<button class="btn btn-sm btn-primary" onclick="_bgjobRestart(\'' + meta.id + '\')">🔄 重启</button>';
  }
  html += '<button class="btn btn-sm btn-ghost" onclick="_bgjobRemove(\'' + meta.id + '\')">🗑️ 删除</button>';
  html += '</div>';

  inner.innerHTML = html;
}

function _bgjobCopyBtn(cmd) {
  return '<button class="btn btn-sm btn-ghost" onclick="_bgjobCopy(\'' + cmd.replace(/'/g, "\\'") + '\',this)" style="font-size:11px;font-family:monospace">📋 ' + _esc(cmd) + '</button>';
}

// ── 操作 ──

async function _bgjobKill(jid) {
  if (!confirm('确定终止任务 ' + jid + '？')) return;
  const src = _bgjobLookupSource(jid);
  await _bgjobApi('/api/bgjob/kill/' + jid, jid, src, { method: 'POST' });
  _bgjobRefresh();
}

async function _bgjobRestart(jid) {
  if (!confirm('确定重启任务 ' + jid + '？（将共享原 out/ 目录）')) return;
  const src = _bgjobLookupSource(jid);
  const r = await _bgjobApi('/api/bgjob/restart/' + jid, jid, src, { method: 'POST' });
  const d = await r.json();
  if (d.ok) _toast('🔄 已重启为 ' + (d.job_id || ''));
  _bgjobRefresh();
}

async function _bgjobRemove(jid) {
  if (!confirm('确定删除任务 ' + jid + '？此操作不可撤销！')) return;
  const src = _bgjobLookupSource(jid);
  await _bgjobApi('/api/bgjob/jobs/' + jid + '?force=true', jid, src, { method: 'DELETE' });
  delete _bgjobDetailOpen[jid];
  delete _bgjobDetailCache[jid];
  _bgjobRefresh();
}

async function _bgjobCopy(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
    const original = btn.innerHTML;
    btn.innerHTML = '✅ 已复制';
    setTimeout(() => { btn.innerHTML = original; }, 1500);
  } catch { /* fallback */ }
}

async function _bgjobPause(jid) {
  if (!confirm('确定暂停任务 ' + jid + '？（可用 resume 恢复）')) return;
  const src = _bgjobLookupSource(jid);
  const r = await _bgjobApi('/api/bgjob/pause/' + jid, jid, src, { method: 'POST' });
  const d = await r.json();
  if (d.ok) _toast('⏸️ 已暂停 ' + jid);
  _bgjobRefresh();
}

async function _bgjobResume(jid) {
  const src = _bgjobLookupSource(jid);
  const r = await _bgjobApi('/api/bgjob/resume/' + jid, jid, src, { method: 'POST' });
  const d = await r.json();
  if (d.ok) _toast('🔄 已恢复 ' + jid);
  _bgjobRefresh();
}

function _bgjobFilter(status) {
  _bgjobStatusFilter = status || '';
  _bgjobRefresh();
}

function _bgjobSwitchSource(src) {
  _bgjobSource = src;
  _bgjobRefresh();
}

// ── 启动 Modal ── (removed — use CLI)

// ── 裁剪 Modal ──

function _bgjobShowPruneModal() {
  let html = '<div id="bgjob-prune-modal" class="modal-overlay" onclick="if(event.target===this)this.remove()">';
  html += '<div class="modal-content" style="max-width:500px">';
  html += '<div style="display:flex;justify-content:space-between;align-items:center"><h3>🧹 裁剪旧任务</h3><button class="modal-close" onclick="document.getElementById(\'bgjob-prune-modal\').remove()">✕</button></div>';
  html += '<label>状态 (逗号分隔, 留空=全部)<br><input id="bgjob-prune-status" class="input" value="completed,failed,killed" style="width:100%"></label>';
  html += '<label>保留多久之前 (e.g. 30d, 7d)<br><input id="bgjob-prune-older" class="input" value="30d" style="width:100%"></label>';
  html += '<label>至少保留最近 N 个<br><input id="bgjob-prune-keep" class="input" value="5" style="width:100%"></label>';
  html += '<div style="margin-top:12px;display:flex;gap:8px;justify-content:flex-end">';
  html += '<button class="btn btn-ghost" onclick="document.getElementById(\'bgjob-prune-modal\').remove()">取消</button>';
  html += '<button class="btn btn-primary" onclick="_bgjobDoPrune()">✅ 确认裁剪</button>';
  html += '</div></div></div>';
  document.body.insertAdjacentHTML('beforeend', html);
}

async function _bgjobDoPrune() {
  const modal = document.getElementById('bgjob-prune-modal');
  const status = modal.querySelector('#bgjob-prune-status').value;
  const older = modal.querySelector('#bgjob-prune-older').value;
  const keep = modal.querySelector('#bgjob-prune-keep').value;
  // We can't call prune directly via API (not implemented), so show the CLI command
  let cmd = 'bgjob prune';
  if (status) cmd += ' --status ' + status;
  if (older) cmd += ' --older-than ' + older;
  if (keep) cmd += ' --keep-last ' + keep;
  cmd += ' --yes';
  try {
    await navigator.clipboard.writeText(cmd);
    _toast('📋 已复制裁剪命令: ' + cmd);
  } catch { alert('请在终端运行: ' + cmd); }
  modal.remove();
}

// ── 命令速查 Modal ──

async function _bgjobShowCmdModal() {
  const r = await fetch('/api/bgjob/commands');
  const d = await r.json();
  let html = '<div id="bgjob-cmd-modal" class="modal-overlay" onclick="if(event.target===this)this.remove()">';
  html += '<div class="modal-content" style="max-width:650px">';
  html += '<div style="display:flex;justify-content:space-between;align-items:center"><h3>📋 常用命令速查</h3><button class="modal-close" onclick="document.getElementById(\'bgjob-cmd-modal\').remove()">✕</button></div>';
  html += '<table class="data-table" style="width:100%"><tbody>';
  for (const t of d.templates) {
    html += '<tr><td style="font-size:12px">' + _esc(t.label) + '</td>' +
      '<td><code style="font-size:11px">' + _esc(t.cmd) + '</code></td>' +
      '<td><button class="btn btn-sm btn-ghost" onclick="_bgjobCopy(\'' + t.cmd.replace(/'/g, "\\'") + '\',this)">📋</button></td></tr>';
  }
  html += '</tbody></table></div></div>';
  document.body.insertAdjacentHTML('beforeend', html);
}

// ── 全文日志 Modal ──

async function _bgjobShowLogModal(jid) {
  let html = '<div id="bgjob-log-modal" class="modal-overlay" onclick="if(event.target===this)this.remove()">';
  html += '<div class="modal-content" style="max-width:80%;max-height:80vh;overflow:auto">';
  html += '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px"><h3>📄 全部日志</h3><button class="modal-close" onclick="document.getElementById(\'bgjob-log-modal\').remove()">✕</button></div>';
  html += '<pre id="bgjob-log-full" style="font-size:11px;line-height:1.4">加载中...</pre>';
  html += '</div></div>';
  document.body.insertAdjacentHTML('beforeend', html);
  try {
    const src = _bgjobLookupSource(jid);
    const r = await _bgjobApi('/api/bgjob/tail/' + jid + '?lines=5000', jid, src);
    const d = await r.json();
    document.getElementById('bgjob-log-full').textContent = d.text || '(无日志)';
  } catch (e) {
    document.getElementById('bgjob-log-full').textContent = '加载失败';
  }
}

// ── helpers ──

function _esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }

function _formatSec(s) {
  const sec = parseInt(s);
  if (sec < 60) return sec + 's';
  if (sec < 3600) return Math.floor(sec / 60) + 'm' + (sec % 60) + 's';
  return Math.floor(sec / 3600) + 'h' + Math.floor(sec % 3600 / 60) + 'm';
}

function _formatBytes(b) {
  b = Number(b);
  if (!Number.isFinite(b) || b <= 0) return '0B';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return b.toFixed(i ? 1 : 0) + u[i];
}

function _toast(msg) {
  try {
    const rt = getBgjobAntdRuntime();
    if (rt && rt.antd && rt.antd.message && typeof rt.antd.message.info === 'function') {
      rt.antd.message.info(msg);
      return;
    }
  } catch (err) { /* fallback native toast */ }
  const existing = document.querySelector('.bgjob-toast');
  if (existing) existing.remove();
  const t = document.createElement('div');
  t.className = 'bgjob-toast';
  t.style.cssText = 'position:fixed;top:16px;right:16px;background:var(--surface);border:1px solid var(--border);padding:10px 16px;border-radius:8px;z-index:9999;font-size:14px;box-shadow:0 4px 12px rgba(0,0,0,0.15);animation:fadeIn 0.3s';
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => { t.style.opacity = '0'; t.style.transition = 'opacity 0.5s'; setTimeout(() => t.remove(), 500); }, 5000);
}

function _bgjobStatusAntd(s) {
  const map = {
    running: { status: 'processing', color: 'blue', text: 'running' },
    paused: { status: 'warning', color: 'orange', text: 'paused' },
    completed: { status: 'success', color: 'green', text: 'completed' },
    failed: { status: 'error', color: 'red', text: 'failed' },
    killed: { status: 'default', color: 'default', text: 'killed' },
  };
  return map[s] || { status: 'default', color: 'default', text: s || '?' };
}

function createBgjobPageClass(React, antd) {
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
  const Row = antd.Row;
  const Col = antd.Col;
  const Progress = antd.Progress;

  function BgjobPage(props) {
    React.Component.call(this, props);
    this.state = {
      data: _bgjobReactCache.data,
      error: _bgjobReactCache.error,
      loading: _bgjobReactCache.loading || (!_bgjobReactCache.data && !_bgjobReactCache.error),
      source: _bgjobSource,
      statusFilter: _bgjobStatusFilter,
      detailOpen: Object.assign({}, _bgjobDetailOpen),
      details: Object.assign({}, _bgjobDetailCache),
    };
    this.onExpand = this.onExpand.bind(this);
  }
  BgjobPage.prototype = Object.create(React.Component.prototype);
  BgjobPage.prototype.constructor = BgjobPage;

  BgjobPage.prototype.componentDidMount = function () {
    const self = this;
    _bgjobReactSetState = function (next) { self.setState(next); };
    if (window.FD) window.FD.renderBgjobReact = renderBgjobReact;
    setBgjobViewMode('react');
    if (_bgjobReactCache.data || _bgjobReactCache.error) {
      this.setState({
        data: _bgjobReactCache.data,
        error: _bgjobReactCache.error,
        loading: false,
        source: _bgjobSource,
        statusFilter: _bgjobStatusFilter,
        detailOpen: Object.assign({}, _bgjobDetailOpen),
        details: Object.assign({}, _bgjobDetailCache),
      });
    }
  };

  BgjobPage.prototype.componentWillUnmount = function () {
    if (_bgjobReactSetState) _bgjobReactSetState = null;
    setBgjobViewMode('native');
  };

  BgjobPage.prototype.onExpand = function (expanded, row) {
    _bgjobToggleDetail(row.id, row.source);
  };

  BgjobPage.prototype.renderDetail = function (row) {
    const pack = this.state.details[row.id];
    if (!pack) {
      return h(Spin, { tip: '加载详情…' }, h('div', { style: { minHeight: 48 } }));
    }
    if (pack.error) {
      return h(Alert, { type: 'error', showIcon: true, message: pack.error });
    }
    const meta = pack.meta || {};
    const logText = pack.log || '';
    const prog = meta.progress;
    const res = meta.resources;
    const nodes = [];
    nodes.push(h('div', { key: 'meta', style: { marginBottom: 8 } },
      h('b', null, meta.name || row.name),
      ' ',
      h('code', { style: { fontSize: 10 } }, meta.id || row.id),
      h('div', { style: { marginTop: 4, fontSize: 13, color: 'rgba(0,0,0,0.45)' } },
        '启动: ' + (meta.started_at || '-') ,
        meta.ended_at ? h('span', null, h('br'), '结束: ' + meta.ended_at) : null,
        (meta.exit_code !== null && meta.exit_code !== undefined) ? h('span', null, h('br'), '退出码: ' + meta.exit_code) : null,
        meta.pid ? h('span', null, h('br'), 'PID: ' + meta.pid) : null
      )
    ));
    if (prog && prog.total) {
      const pct = Math.round(prog.done / prog.total * 100);
      nodes.push(h('div', { key: 'prog', style: { marginBottom: 8 } },
        h('div', { style: { fontSize: 12 } }, (prog.stage || '') + ' ' + (prog.label || '')),
        h(Progress, { percent: pct, size: 'small' }),
        h('small', null, (prog.done || 0).toLocaleString() + ' / ' + (prog.total || 0).toLocaleString()
          + (prog.eta_sec ? ' · ETA ' + _formatSec(prog.eta_sec) : ''))
      ));
    }
    if (res) {
      const cpuTime = Number(res.cpu_time);
      nodes.push(h('div', { key: 'res', style: { fontSize: 12, color: 'rgba(0,0,0,0.45)', marginBottom: 8 } },
        'CPU ' + (Number.isFinite(cpuTime) ? cpuTime.toFixed(1) : '0.0') + 's · RSS '
        + _formatBytes((res.rss_kb || 0) * 1024) + ' · State ' + (res.state || '?')
      ));
    }
    if (logText) {
      nodes.push(h('div', { key: 'log', style: { marginBottom: 8 } },
        h(Space, null,
          h('b', { style: { fontSize: 13 } }, '日志末尾'),
          h(Button, { size: 'small', onClick: function () { _bgjobShowLogModal(row.id); } }, '查看全文')
        ),
        h('pre', { style: { background: 'rgba(0,0,0,0.04)', padding: 8, borderRadius: 4, maxHeight: 240, overflow: 'auto', fontSize: 11, marginTop: 4 } }, logText)
      ));
    }
    const acts = [];
    if (meta.status === 'running') {
      acts.push(h(Button, { key: 'p', size: 'small', onClick: function () { _bgjobPause(meta.id); } }, '暂停'));
      acts.push(h(Button, { key: 'k', size: 'small', danger: true, onClick: function () { _bgjobKill(meta.id); } }, '终止'));
    } else if (meta.status === 'paused') {
      acts.push(h(Button, { key: 'r', size: 'small', type: 'primary', onClick: function () { _bgjobResume(meta.id); } }, '继续'));
      acts.push(h(Button, { key: 'k', size: 'small', danger: true, onClick: function () { _bgjobKill(meta.id); } }, '终止'));
    } else {
      acts.push(h(Button, { key: 'rs', size: 'small', type: 'primary', onClick: function () { _bgjobRestart(meta.id); } }, '重启'));
    }
    acts.push(h(Button, { key: 'rm', size: 'small', danger: true, onClick: function () { _bgjobRemove(meta.id); } }, '删除'));
    nodes.push(h(Space, { key: 'acts', wrap: true }, acts));
    return h('div', { style: { padding: '4px 0' } }, nodes);
  };

  BgjobPage.prototype.render = function () {
    const data = this.state.data || {};
    const error = this.state.error;
    const loading = this.state.loading;
    const stats = data.stats || {};
    const jobs = Array.isArray(data.jobs) ? data.jobs : [];
    const tableLocale = { emptyText: h(Empty, { description: '暂无后台任务', image: Empty.PRESENTED_IMAGE_SIMPLE }) };

    if (loading && !this.state.data && !error) {
      return h('div', { style: { minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' } },
        h(Spin, { tip: '加载后台任务…' }, h('div', { style: { minHeight: 80 } }))
      );
    }

    if (error && !this.state.data) {
      return h(Alert, { type: 'error', showIcon: true, message: '后台任务加载失败', description: String(error) });
    }

    const statusFilters = [
      ['全部', ''],
      ['运行', 'running'],
      ['暂停', 'paused'],
      ['完成', 'completed'],
      ['失败', 'failed'],
      ['终止', 'killed'],
    ];
    const sources = [
      ['全部', 'all'],
      ['opencode', 'opencode'],
      ['claude', 'claude'],
      ['codex', 'codex'],
    ];
    const rows = jobs.map(function (j) {
      return {
        key: j.id,
        id: j.id,
        shortId: j.id && j.id.length > 16 ? '...' + j.id.slice(-13) : j.id,
        name: j.name,
        source: j.source || 'opencode',
        status: j.status,
        progress: j.progress || (j.status === 'completed' ? '100%' : (j.status === 'running' ? '...' : '-')),
        pid: j.pid && j.pid !== '-' ? j.pid : '-',
        started_at: j.started_at,
      };
    });
    const self = this;
    const columns = [
      { title: 'ID', dataIndex: 'shortId', key: 'id', width: 110, render: function (t) { return h('code', null, t); } },
      { title: '名称', dataIndex: 'name', key: 'name' },
      { title: '来源', dataIndex: 'source', key: 'source', width: 100, render: function (src) {
        const color = src === 'claude' ? 'purple' : src === 'codex' ? 'default' : 'orange';
        return h(Tag, { color: color }, src);
      } },
      { title: '状态', dataIndex: 'status', key: 'status', width: 120, render: function (s) {
        const meta = _bgjobStatusAntd(s);
        return h(Badge, { status: meta.status, text: meta.text });
      } },
      { title: '进度', dataIndex: 'progress', key: 'progress', width: 140 },
      { title: 'PID', dataIndex: 'pid', key: 'pid', width: 80 },
    ];
    const expandedKeys = Object.keys(this.state.detailOpen || {}).filter(function (k) { return self.state.detailOpen[k]; });

    return h('div', { className: 'fd-bgjob-react' },
      h('div', { className: 'page-header' }, h('h3', null, '🎯 后台任务')),
      error ? h(Alert, {
        type: 'warning', showIcon: true, message: '最近一次刷新失败，展示缓存数据',
        description: String(error), style: { marginBottom: 16 },
      }) : null,
      h(Row, { gutter: [16, 16] },
        h(Col, { xs: 12, sm: 6 }, h(Card, { size: 'small' }, h(Statistic, { title: '运行中', value: stats.running || 0, valueStyle: { color: '#1677ff' } }))),
        h(Col, { xs: 12, sm: 6 }, h(Card, { size: 'small' }, h(Statistic, { title: '今日完成', value: stats.today_completed || 0, valueStyle: { color: '#52c41a' } }))),
        h(Col, { xs: 12, sm: 6 }, h(Card, { size: 'small' }, h(Statistic, { title: '失败', value: stats.failed || 0, valueStyle: { color: '#ff4d4f' } }))),
        h(Col, { xs: 12, sm: 6 }, h(Card, { size: 'small' }, h(Statistic, { title: '累计', value: stats.total || 0 })))
      ),
      h(Space, { wrap: true, style: { marginTop: 16, marginBottom: 8 } },
        statusFilters.map(function (pair) {
          return h(Button, {
            key: 'st-' + pair[1],
            size: 'small',
            type: self.state.statusFilter === pair[1] ? 'primary' : 'default',
            onClick: function () { _bgjobFilter(pair[1]); },
          }, pair[0]);
        }),
        h('span', { style: { color: 'rgba(0,0,0,0.45)', fontSize: 12 } }, '来源'),
        sources.map(function (pair) {
          return h(Button, {
            key: 'src-' + pair[1],
            size: 'small',
            type: self.state.source === pair[1] ? 'primary' : 'default',
            onClick: function () { _bgjobSwitchSource(pair[1]); },
          }, pair[0]);
        }),
        h(Button, { size: 'small', onClick: function () { _bgjobRefresh(); } }, '刷新'),
        h(Button, { size: 'small', onClick: function () { _bgjobShowPruneModal(); } }, '裁剪'),
        h(Button, { size: 'small', onClick: function () { _bgjobShowCmdModal(); } }, '命令速查')
      ),
      h(Card, { size: 'small', style: { marginTop: 8 } },
        h(Table, {
          size: 'small',
          columns: columns,
          dataSource: rows,
          pagination: false,
          locale: tableLocale,
          loading: loading,
          expandable: {
            expandedRowKeys: expandedKeys,
            onExpand: this.onExpand,
            expandedRowRender: function (row) { return self.renderDetail(row); },
          },
        })
      )
    );
  };

  return BgjobPage;
}

function tryRegisterBgjobReactPage() {
  const reg = window.FD && window.FD.registerReactPage;
  if (typeof reg !== 'function') return false;
  if (bgjobReactEnabled) return true;
  const rt = getBgjobAntdRuntime();
  if (!rt) return false;
  try {
    const BgjobPage = createBgjobPageClass(rt.React, rt.antd);
    reg('bgjob', BgjobPage);
    if (window.FD) window.FD.renderBgjobReact = renderBgjobReact;
    bgjobReactEnabled = true;
    return true;
  } catch (err) {
    bgjobReactEnabled = false;
    if (window.console) console.warn('[bgjob] registerReactPage 失败，回退原生', err);
    return false;
  }
}

(function bootBgjobReact() {
  if (tryRegisterBgjobReactPage()) return;
  let tries = 20;
  const timer = setInterval(function () {
    tries -= 1;
    if (tryRegisterBgjobReactPage() || tries <= 0) clearInterval(timer);
  }, 300);
})();

