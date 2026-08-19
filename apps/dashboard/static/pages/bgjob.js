/**
 * bgjob Page — 后台任务管理面板
 * 列表 + 详情展开 + 启动/裁剪/命令 Modal + 通知（手动刷新）
 */

let _bgjobData = null;
let _bgjobPrevStatuses = {};
const _bgjobDetailOpen = {};
let _bgjobSource = 'all';   // 'all' | 'opencode' | 'claude' | 'codex'
let _bgjobStatusFilter = ''; // '' | 'running' | 'completed' | ...

// ── 入口 ──

async function loadBgjob() {
  const el = document.getElementById('bgjob-page-inner');
  el.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';
  await _bgjobRefresh();
}

async function _bgjobRefresh() {
  try {
    const params = new URLSearchParams();
    params.set('source', _bgjobSource);
    if (_bgjobStatusFilter) params.set('status', _bgjobStatusFilter);
    const resp = await fetch('/api/bgjob/list?' + params.toString());
    const data = await resp.json();
    if (data.error) { _renderBgjobError(data.error); return; }
    _bgjobData = data;
    _bgjobRender();
  } catch (e) {
    console.error('bgjob refresh error', e);
  }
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
  const el = document.getElementById('bgjob-page-inner');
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

  // Check status transitions for toast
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
    document.getElementById('bgjob-detail-' + jid).style.display = 'none';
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
  const inner = document.getElementById('bgjob-detail-inner-' + jid);
  if (!inner || inner.dataset.loaded) return;
  inner.dataset.loaded = '1';
  const src = _bgjobLookupSource(jid);
  try {
    const [sr, tr] = await Promise.all([
      _bgjobApi('/api/bgjob/status/' + jid, jid, src).then(r => r.json()),
      _bgjobApi('/api/bgjob/tail/' + jid + '?lines=30', jid, src).then(r => r.json()),
    ]);
    _bgjobRenderDetail(jid, sr, tr.text || '');
  } catch (e) {
    inner.innerHTML = '<p style="color:var(--danger)">加载失败</p>';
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
  const existing = document.querySelector('.bgjob-toast');
  if (existing) existing.remove();
  const t = document.createElement('div');
  t.className = 'bgjob-toast';
  t.style.cssText = 'position:fixed;top:16px;right:16px;background:var(--surface);border:1px solid var(--border);padding:10px 16px;border-radius:8px;z-index:9999;font-size:14px;box-shadow:0 4px 12px rgba(0,0,0,0.15);animation:fadeIn 0.3s';
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => { t.style.opacity = '0'; t.style.transition = 'opacity 0.5s'; setTimeout(() => t.remove(), 500); }, 5000);
}
