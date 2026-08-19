/**
 * /task (subtasks) Page — agim 子任务管理面板
 * 列表 + 详情展开 + 复制 + 统计
 */

let _subtaskData = null;
let _subtaskDetailOpen = {};
let _subtaskSource = 'all';      // 'all' | 'legacy' | 'embedded'
let _subtaskStatusFilter = '';   // '' | 'running' | ...
let _subtaskAgentFilter = '';    // '' | 'claude-code' | 'opencode' | 'codex'
let _subtaskSearchQ = '';

// ── 入口 ──

async function loadSubtasks() {
  const el = document.getElementById('subtasks-page-inner');
  el.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';
  await _subtaskRefresh();
}

async function _subtaskRefresh() {
  try {
    const params = new URLSearchParams();
    if (_subtaskSource && _subtaskSource !== 'all') params.set('source', _subtaskSource);
    if (_subtaskStatusFilter) params.set('status', _subtaskStatusFilter);
    if (_subtaskAgentFilter) params.set('agent', _subtaskAgentFilter);
    if (_subtaskSearchQ) params.set('search', _subtaskSearchQ);
    const qs = params.toString();
    const resp = await fetch('/api/subtasks/list' + (qs ? '?' + qs : ''));
    const data = await resp.json();
    if (data.error) { _renderSubtaskError(data.error); return; }
    _subtaskData = data;
    _subtaskRender();
  } catch (e) {
    console.error('subtask refresh error', e);
  }
}

function _subtaskSourceLabel(src) {
  if (src === 'legacy') return '🟡 legacy';
  if (src === 'embedded') return '🔵 embedded';
  return src ? '· ' + src : '';
}

// ── 渲染 ──

function _subtaskRender() {
  const el = document.getElementById('subtasks-page-inner');
  const { subtasks, stats } = _subtaskData;

  let html = _buildSubtaskStats(stats);
  html += _buildSubtaskFilters();
  html += _buildSubtaskQuickBar();

  if (!subtasks.length) {
    html += '<p style="color:var(--text-muted);padding:20px">暂无子任务</p>';
  } else {
    html += '<table class="data-table" style="width:100%"><thead><tr>' +
      '<th style="width:40px">#</th><th>Agent</th><th style="width:90px">来源</th><th>状态</th>' +
      '<th>提示词摘要</th><th style="width:80px">耗时</th><th style="width:60px">操作</th>' +
      '</tr></thead><tbody>';
    for (const s of subtasks) {
      html += _buildSubtaskRow(s);
    }
    html += '</tbody></table>';
  }
  el.innerHTML = html;

  // Re-open detail panels that were open
  for (const sid of Object.keys(_subtaskDetailOpen)) {
    if (_subtaskDetailOpen[sid]) _subtaskLoadDetail(sid);
  }
}

function _buildSubtaskStats(stats) {
  return `<div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:16px">` +
    `<div class="card" style="flex:1;min-width:100px;text-align:center;padding:10px"><b style="font-size:24px;color:var(--primary)">${stats.total}</b><br><small>子任务总数</small></div>` +
    `<div class="card" style="flex:1;min-width:100px;text-align:center;padding:10px"><b style="font-size:24px;color:var(--danger)">${stats.timeout}</b><br><small>超时 (${stats.timeout_rate}%)</small></div>` +
    `<div class="card" style="flex:1;min-width:100px;text-align:center;padding:10px"><b style="font-size:24px;color:var(--ok)">${stats.completed}</b><br><small>已完成</small></div>` +
    `<div class="card" style="flex:1;min-width:100px;text-align:center;padding:10px"><b style="font-size:24px">${stats.unique_parents}</b><br><small>活跃会话</small></div>` +
    `</div>`;
}

function _buildSubtaskFilters() {
  let html = '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:12px">';
  const filters = [
    ['全部', ''],
    ['🟢 进行中', 'running'],
    ['⏳ 待处理', 'pending'],
    ['✅ 已完成', 'completed'],
    ['⚠️ 超时', 'timeout'],
    ['❌ 失败', 'failed'],
    ['🚫 已取消', 'cancelled'],
  ];
  for (const [label, value] of filters) {
    const active = _subtaskStatusFilter === value;
    html += `<button class="btn btn-sm ${active ? 'btn-primary' : 'btn-ghost'}" onclick="_subtaskFilter('${value}')" style="font-size:12px">${label}</button>`;
  }
  // Source filter (legacy = isSubtask:true session, embedded = subtasks[] in parent)
  html += '<span style="margin-left:12px;color:var(--text-muted);font-size:12px">来源:</span>';
  const sources = [
    ['全部', 'all'],
    ['🔵 embedded', 'embedded'],
    ['🟡 legacy', 'legacy'],
  ];
  for (const [label, value] of sources) {
    const active = _subtaskSource === value;
    html += `<button class="btn btn-sm ${active ? 'btn-primary' : 'btn-ghost'}" onclick="_subtaskSwitchSource('${value}')" style="font-size:12px">${label}</button>`;
  }
  // Agent filter — same shape as source. Empty = 全部.
  html += '<span style="margin-left:12px;color:var(--text-muted);font-size:12px">Agent:</span>';
  const agents = [
    ['全部', ''],
    ['🧠 claude-code', 'claude-code'],
    ['🔧 opencode', 'opencode'],
    ['⚙️ codex', 'codex'],
  ];
  for (const [label, value] of agents) {
    const active = _subtaskAgentFilter === value;
    html += `<button class="btn btn-sm ${active ? 'btn-primary' : 'btn-ghost'}" onclick="_subtaskAgentSet('${value}')" style="font-size:12px">${label}</button>`;
  }
  html += `<span style="flex:1"></span>`;
  html += `<input id="subtask-search" class="input" placeholder="搜索提示词..." value="${_esc(_subtaskSearchQ)}" style="width:200px;font-size:12px" onkeydown="if(event.key==='Enter')_subtaskSearch()">`;
  html += '<button class="btn btn-sm btn-ghost" onclick="_subtaskSearch()">🔍</button>';
  html += '</div>';
  return html;
}

function _buildSubtaskQuickBar() {
  return '<div style="display:flex;gap:8px;margin-bottom:8px">' +
    '<button class="btn btn-sm btn-ghost" onclick="_subtaskRefresh()">🔄 刷新</button>' +
    '<button class="btn btn-sm btn-ghost" onclick="_subtaskShowCmdModal()">📋 命令速查</button>' +
    '</div>';
}

function _buildSubtaskRow(s) {
  const statusBadge = _subtaskStatusBadge(s.status);
  const isOpen = _subtaskDetailOpen[s.session_key];

  // Compute duration
  let dur = '-';
  if (s.created_at && s.last_activity) {
    try {
      const start = new Date(s.created_at);
      const end = new Date(s.last_activity);
      const diff = Math.round((end - start) / 1000);
      dur = _formatSec(diff);
    } catch {}
  }

  // session_key may contain `::` for embedded subtasks — escape for HTML attr.
  const safeKey = _esc(s.session_key);
  const sourceCell = _subtaskSourceLabel(s.source || 'legacy');
  return `<tr class="subtask-row" id="subtask-row-${safeKey}" data-source="${s.source || ''}">` +
    `<td><b>${s.id}</b></td>` +
    `<td>${_esc(s.agent)}</td>` +
    `<td style="font-size:11px">${sourceCell}</td>` +
    `<td>${statusBadge}</td>` +
    `<td style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px" title="${_esc(s.prompt)}">${_esc(s.prompt_short)}</td>` +
    `<td style="font-size:12px">${dur}</td>` +
    `<td><button class="btn btn-sm btn-ghost" onclick="_subtaskToggleDetail('${safeKey.replace(/'/g, "\\'")}')">${isOpen ? '🔼' : '🔍'}</button></td>` +
    `</tr>` +
    `<tr id="subtask-detail-${safeKey}" style="display:${isOpen ? '' : 'none'}"><td colspan="7" style="padding:0">` +
    `<div class="card" style="margin:0;border-radius:0"><div id="subtask-detail-inner-${safeKey}" class="loading">加载中...</div></div>` +
    `</td></tr>`;
}

function _subtaskStatusBadge(s) {
  const map = {
    running: ['🟢 进行中', 'var(--primary)'],
    completed: ['✅ 已完成', 'var(--ok)'],
    failed: ['❌ 失败', 'var(--danger)'],
    timeout: ['⚠️ 超时', '#e67e22'],
    cancelled: ['🚫 已取消', 'var(--text-muted)'],
  };
  const [label, color] = map[s] || ['❓', 'var(--text-muted)'];
  return `<span style="color:${color};font-weight:600">${label}</span>`;
}

// ── 详情 ──

async function _subtaskToggleDetail(sessionKey) {
  if (_subtaskDetailOpen[sessionKey]) {
    _subtaskDetailOpen[sessionKey] = false;
    document.getElementById('subtask-detail-' + sessionKey).style.display = 'none';
    _subtaskRender();
    return;
  }
  _subtaskDetailOpen[sessionKey] = true;
  _subtaskRender();
  _subtaskLoadDetail(sessionKey);
}

async function _subtaskLoadDetail(sessionKey) {
  const inner = document.getElementById('subtask-detail-inner-' + sessionKey);
  if (!inner || inner.dataset.loaded) return;
  inner.dataset.loaded = '1';
  try {
    // session_key may contain `::` (embedded format) — encode each segment so
    // FastAPI's path matcher still routes correctly through the {key:path} param.
    const r = await fetch('/api/subtasks/detail/' + sessionKey.split('/').map(encodeURIComponent).join('/'));
    const d = await r.json();
    _subtaskRenderDetail(sessionKey, d);
  } catch (e) {
    inner.innerHTML = '<p style="color:var(--danger)">加载失败</p>';
  }
}

function _subtaskRenderDetail(sessionKey, data) {
  // For embedded subtasks the backend returns id == sessionKey; for legacy
  // it's the parent session id. Either way, prefer the requested sessionKey
  // since that's the one the row id is bound to.
  const inner = document.getElementById('subtask-detail-inner-' + sessionKey);
  if (!inner) return;

  const messages = data.messages || [];
  // Find prompt (first user msg) and result (last assistant msg)
  let prompt = '', result = '';
  for (const m of messages) {
    if (m.role === 'user' && !prompt) prompt = m.content;
    if (m.role === 'assistant') result = m.content;
  }

  const usage = data.usage || {};
  const tokens = usage.tokens || {};
  const cost = Number(usage.cost);

  // SECURITY: previous version concatenated `prompt`/`result` into onclick
  // attribute strings (`onclick="_subtaskCopy('${prompt.replace(...)}')"`).
  // The `replace(/'/g,"\\'")` only handled single quotes — backslashes and
  // `</script>` would still break out, and prompts arrive over IM so any
  // remote sender could inject JS into the operator's browser. We now build
  // DOM nodes and bind closures directly.
  const root = dash.el('div', { style: { padding: '12px' } });

  function block(title, text) {
    root.appendChild(dash.el('b', { style: { fontSize: '13px', display: 'block', marginTop: '12px' }, text: title }));
    const copyBtn = dash.el('button', { class: 'btn btn-sm btn-ghost', style: { marginLeft: '8px', fontSize: '11px' }, text: '📋 复制' });
    copyBtn.addEventListener('click', () => dash.copyText(text || '', copyBtn));
    root.lastChild.appendChild(copyBtn);
    root.appendChild(dash.el('pre', {
      style: { background: 'var(--bg-card)', padding: '8px', borderRadius: '4px', maxHeight: '250px', overflow: 'auto', fontSize: '12px', lineHeight: '1.5', marginTop: '4px' },
      text: text || '',
    }));
  }
  block('📝 提示词', prompt);
  block('📤 结果', result);

  const stats = dash.el('div', {
    style: { display: 'flex', gap: '16px', flexWrap: 'wrap', marginTop: '12px', fontSize: '12px', color: 'var(--text-muted)' },
  });
  [
    `📊 Input: ${(tokens.input || 0).toLocaleString()}`,
    `Output: ${(tokens.output || 0).toLocaleString()}`,
    `Reasoning: ${(tokens.reasoning || 0).toLocaleString()}`,
    `Cache Read: ${(tokens.cacheRead || 0).toLocaleString()}`,
    `💰 Cost: $${Number.isFinite(cost) ? cost.toFixed(4) : '0.0000'}`,
    `Turns: ${usage.turns || '?'}`,
    `Steps: ${usage.steps || '?'}`,
  ].forEach(t => stats.appendChild(dash.el('span', { text: t })));
  root.appendChild(stats);

  root.appendChild(dash.el('div', {
    style: { marginTop: '8px', fontSize: '12px', color: 'var(--text-muted)' },
    text: `创建: ${data.createdAt || '-'}  |  最后活跃: ${data.lastActivity || '-'}`,
  }));

  // Quick actions row
  const actions = dash.el('div', {
    style: { marginTop: '12px', paddingTop: '8px', borderTop: '1px solid var(--border)', display: 'flex', gap: '8px' },
  });
  actions.appendChild(dash.el('span', { style: { fontSize: '12px' }, text: '📋 快捷:' }));
  const promptBtn = dash.el('button', { class: 'btn btn-sm btn-ghost', style: { fontSize: '11px' }, text: '📋 提示词' });
  promptBtn.addEventListener('click', () => dash.copyText(prompt || '', promptBtn));
  const resultBtn = dash.el('button', { class: 'btn btn-sm btn-ghost', style: { fontSize: '11px' }, text: '📋 结果' });
  resultBtn.addEventListener('click', () => dash.copyText(result || '', resultBtn));
  actions.appendChild(promptBtn);
  actions.appendChild(resultBtn);
  root.appendChild(actions);

  inner.replaceChildren(root);
}

// ── 操作 ──

async function _subtaskCopy(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
    const original = btn.innerHTML;
    btn.innerHTML = '✅ 已复制';
    setTimeout(() => { btn.innerHTML = original; }, 1500);
  } catch {}
}

function _subtaskFilter(status) {
  _subtaskStatusFilter = status || '';
  _subtaskRefresh();
}

function _subtaskSwitchSource(src) {
  _subtaskSource = src;
  _subtaskRefresh();
}

function _subtaskAgentSet(agent) {
  _subtaskAgentFilter = agent || '';
  _subtaskRefresh();
}

function _subtaskSearch() {
  const el = document.getElementById('subtask-search');
  _subtaskSearchQ = el ? el.value.trim() : '';
  _subtaskRefresh();
}

function _renderSubtaskError(msg) {
  document.getElementById('subtasks-page-inner').innerHTML = '<p style="color:var(--danger);padding:20px">' + _esc(msg) + '</p>';
}

// ── 命令速查 Modal ──

function _subtaskShowCmdModal() {
  const templates = [
    { label: '创建新子任务', cmd: '/task <提示词>' },
    { label: '切换到子任务 N', cmd: '/switch N' },
    { label: '收集子任务结果', cmd: '/collect N' },
    { label: '切换到主会话', cmd: '/main' },
    { label: '取消运行中子任务', cmd: '/cancel N' },
    { label: '查看帮助', cmd: '/help' },
  ];
  let html = '<div id="subtask-cmd-modal" class="modal-overlay" onclick="if(event.target===this)this.remove()">';
  html += '<div class="modal-content" style="max-width:650px">';
  html += '<div style="display:flex;justify-content:space-between;align-items:center"><h3>📋 命令速查</h3><button class="modal-close" onclick="document.getElementById(\'subtask-cmd-modal\').remove()">✕</button></div>';
  html += '<table class="data-table" style="width:100%"><tbody>';
  for (const t of templates) {
    html += '<tr><td style="font-size:12px">' + _esc(t.label) + '</td>' +
      '<td><code style="font-size:11px">' + _esc(t.cmd) + '</code></td>' +
      '<td><button class="btn btn-sm btn-ghost" onclick="_subtaskCopy(\'' + t.cmd.replace(/'/g, "\\'") + '\',this)">📋</button></td></tr>';
  }
  html += '</tbody></table></div></div>';
  document.body.insertAdjacentHTML('beforeend', html);
}
