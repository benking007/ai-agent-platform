/**
 * /task (subtasks) Page — agim 子任务管理面板
 *
 * 数据链路（单源）：_subtaskRefresh() 独占 /api/subtasks/list。
 * React 已挂载 → renderSubtasksReact(cache)；否则 subtasksRenderNative。
 * 详情 / 命令弹窗仍走原函数，React 表格只消费同一份缓存。
 */

let _subtaskData = null;
let _subtaskDetailOpen = {};
const _subtaskDetailCache = {};
let _subtaskSource = 'all';      // 'all' | 'legacy' | 'embedded'
let _subtaskStatusFilter = '';   // '' | 'running' | ...
let _subtaskAgentFilter = '';    // '' | 'claude-code' | 'opencode' | 'codex'
let _subtaskSearchQ = '';
let subtasksReactEnabled = false;
let _subtaskReactSetState = null;
const _subtaskReactCache = { data: null, error: null, loading: false };

function setSubtasksViewMode(mode) {
  const native = document.getElementById('subtasks-native-root');
  const host = document.querySelector('#page-subtasks > .page-container');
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

function renderSubtasksReact() {
  if (typeof _subtaskReactSetState === 'function') {
    _subtaskReactSetState({
      data: _subtaskReactCache.data,
      error: _subtaskReactCache.error,
      loading: _subtaskReactCache.loading,
      source: _subtaskSource,
      statusFilter: _subtaskStatusFilter,
      agentFilter: _subtaskAgentFilter,
      searchQ: _subtaskSearchQ,
      detailOpen: Object.assign({}, _subtaskDetailOpen),
      details: Object.assign({}, _subtaskDetailCache),
    });
    return true;
  }
  return false;
}

function getSubtasksAntdRuntime() {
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

async function loadSubtasks() {
  const el = document.getElementById('subtasks-page-inner');
  if (el && !(subtasksReactEnabled && _subtaskReactSetState)) {
    el.innerHTML = '<div class="loading"><span class="spinner"></span></div>';
  }
  await _subtaskRefresh();
}

async function _subtaskRefresh() {
  _subtaskReactCache.loading = true;
  renderSubtasksReact();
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
    _subtaskReactCache.data = data;
    _subtaskReactCache.error = null;
    _subtaskReactCache.loading = false;
    _subtaskRender();
  } catch (e) {
    console.error('subtask refresh error', e);
    _renderSubtaskError(e && e.message ? e.message : '刷新失败');
  }
}

function _subtaskSourceLabel(src) {
  if (src === 'legacy') return '🟡 legacy';
  if (src === 'embedded') return '🔵 embedded';
  return src ? '· ' + src : '';
}

function _subtaskDuration(s) {
  if (!s || !s.created_at || !s.last_activity) return '-';
  try {
    const start = new Date(s.created_at);
    const end = new Date(s.last_activity);
    const diff = Math.round((end - start) / 1000);
    return typeof _formatSec === 'function' ? _formatSec(diff) : (diff + 's');
  } catch (err) {
    return '-';
  }
}

function _subtaskStatusAntd(s) {
  const map = {
    running: { status: 'processing', color: 'blue', text: '进行中' },
    pending: { status: 'default', color: 'default', text: '待处理' },
    completed: { status: 'success', color: 'green', text: '已完成' },
    failed: { status: 'error', color: 'red', text: '失败' },
    timeout: { status: 'warning', color: 'orange', text: '超时' },
    cancelled: { status: 'default', color: 'default', text: '已取消' },
  };
  return map[s] || { status: 'default', color: 'default', text: s || '?' };
}

function _subtaskRender() {
  if (subtasksReactEnabled && renderSubtasksReact()) {
    setSubtasksViewMode('react');
    for (const sid of Object.keys(_subtaskDetailOpen)) {
      if (_subtaskDetailOpen[sid]) _subtaskLoadDetail(sid);
    }
    return;
  }
  setSubtasksViewMode('native');
  subtasksRenderNative();
}

function subtasksRenderNative() {
  const el = document.getElementById('subtasks-page-inner');
  if (!el || !_subtaskData) return;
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
  const dur = _subtaskDuration(s);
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
    pending: ['⏳ 待处理', 'var(--text-muted)'],
    completed: ['✅ 已完成', 'var(--ok)'],
    failed: ['❌ 失败', 'var(--danger)'],
    timeout: ['⚠️ 超时', '#e67e22'],
    cancelled: ['🚫 已取消', 'var(--text-muted)'],
  };
  const [label, color] = map[s] || ['❓', 'var(--text-muted)'];
  return `<span style="color:${color};font-weight:600">${label}</span>`;
}

async function _subtaskToggleDetail(sessionKey) {
  if (_subtaskDetailOpen[sessionKey]) {
    _subtaskDetailOpen[sessionKey] = false;
    const row = document.getElementById('subtask-detail-' + sessionKey);
    if (row) row.style.display = 'none';
    _subtaskRender();
    return;
  }
  _subtaskDetailOpen[sessionKey] = true;
  _subtaskRender();
  _subtaskLoadDetail(sessionKey);
}

async function _subtaskLoadDetail(sessionKey) {
  if (_subtaskDetailCache[sessionKey] && subtasksReactEnabled && _subtaskReactSetState) {
    renderSubtasksReact();
    return;
  }
  const inner = document.getElementById('subtask-detail-inner-' + sessionKey);
  if (inner && inner.dataset.loaded && !(subtasksReactEnabled && _subtaskReactSetState)) return;
  if (inner) inner.dataset.loaded = '1';
  try {
    const r = await fetch('/api/subtasks/detail/' + sessionKey.split('/').map(encodeURIComponent).join('/'));
    const d = await r.json();
    _subtaskDetailCache[sessionKey] = d;
    if (subtasksReactEnabled && renderSubtasksReact()) return;
    _subtaskRenderDetail(sessionKey, d);
  } catch (e) {
    _subtaskDetailCache[sessionKey] = { error: '加载失败' };
    if (subtasksReactEnabled && renderSubtasksReact()) return;
    if (inner) inner.innerHTML = '<p style="color:var(--danger)">加载失败</p>';
  }
}

function _subtaskPromptResult(data) {
  const messages = (data && data.messages) || [];
  let prompt = '', result = '';
  for (const m of messages) {
    if (m.role === 'user' && !prompt) prompt = m.content;
    if (m.role === 'assistant') result = m.content;
  }
  return { prompt: prompt, result: result };
}

function _subtaskRenderDetail(sessionKey, data) {
  const inner = document.getElementById('subtask-detail-inner-' + sessionKey);
  if (!inner) return;

  const extracted = _subtaskPromptResult(data);
  const prompt = extracted.prompt;
  const result = extracted.result;
  const usage = data.usage || {};
  const tokens = usage.tokens || {};
  const cost = Number(usage.cost);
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

async function _subtaskCopy(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
    const original = btn.innerHTML;
    btn.innerHTML = '✅ 已复制';
    setTimeout(() => { btn.innerHTML = original; }, 1500);
  } catch (err) { /* ignore */ }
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
  _subtaskSearchQ = el ? el.value.trim() : _subtaskSearchQ;
  _subtaskRefresh();
}

function _renderSubtaskError(msg) {
  _subtaskReactCache.error = msg;
  _subtaskReactCache.loading = false;
  if (subtasksReactEnabled && renderSubtasksReact()) {
    setSubtasksViewMode('react');
    return;
  }
  setSubtasksViewMode('native');
  const el = document.getElementById('subtasks-page-inner');
  if (el) el.innerHTML = '<p style="color:var(--danger);padding:20px">' + _esc(msg) + '</p>';
}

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

function _subtaskCopyPlain(text) {
  if (window.dash && typeof window.dash.copyText === 'function') {
    window.dash.copyText(text || '');
    return;
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text || '');
  }
}

function createSubtasksPageClass(React, antd) {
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
  const Input = antd.Input;

  function SubtasksPage(props) {
    React.Component.call(this, props);
    this.state = {
      data: _subtaskReactCache.data,
      error: _subtaskReactCache.error,
      loading: _subtaskReactCache.loading || (!_subtaskReactCache.data && !_subtaskReactCache.error),
      source: _subtaskSource,
      statusFilter: _subtaskStatusFilter,
      agentFilter: _subtaskAgentFilter,
      searchQ: _subtaskSearchQ,
      detailOpen: Object.assign({}, _subtaskDetailOpen),
      details: Object.assign({}, _subtaskDetailCache),
    };
    this.onExpand = this.onExpand.bind(this);
  }
  SubtasksPage.prototype = Object.create(React.Component.prototype);
  SubtasksPage.prototype.constructor = SubtasksPage;

  SubtasksPage.prototype.componentDidMount = function () {
    const self = this;
    _subtaskReactSetState = function (next) { self.setState(next); };
    if (window.FD) window.FD.renderSubtasksReact = renderSubtasksReact;
    setSubtasksViewMode('react');
    if (_subtaskReactCache.data || _subtaskReactCache.error) {
      this.setState({
        data: _subtaskReactCache.data,
        error: _subtaskReactCache.error,
        loading: false,
        source: _subtaskSource,
        statusFilter: _subtaskStatusFilter,
        agentFilter: _subtaskAgentFilter,
        searchQ: _subtaskSearchQ,
        detailOpen: Object.assign({}, _subtaskDetailOpen),
        details: Object.assign({}, _subtaskDetailCache),
      });
    }
  };

  SubtasksPage.prototype.componentWillUnmount = function () {
    if (_subtaskReactSetState) _subtaskReactSetState = null;
    setSubtasksViewMode('native');
  };

  SubtasksPage.prototype.onExpand = function (expanded, row) {
    _subtaskToggleDetail(row.session_key);
  };

  SubtasksPage.prototype.renderDetail = function (row) {
    const pack = this.state.details[row.session_key];
    if (!pack) {
      return h(Spin, { tip: '加载详情…' }, h('div', { style: { minHeight: 48 } }));
    }
    if (pack.error) {
      return h(Alert, { type: 'error', showIcon: true, message: pack.error });
    }
    const extracted = _subtaskPromptResult(pack);
    const usage = pack.usage || {};
    const tokens = usage.tokens || {};
    const cost = Number(usage.cost);
    return h('div', { style: { padding: '4px 0' } },
      h('div', { style: { marginBottom: 8 } },
        h(Space, null,
          h('b', { style: { fontSize: 13 } }, '提示词'),
          h(Button, { size: 'small', onClick: function () { _subtaskCopyPlain(extracted.prompt || ''); } }, '复制')
        ),
        h('pre', { style: { background: 'rgba(0,0,0,0.04)', padding: 8, borderRadius: 4, maxHeight: 220, overflow: 'auto', fontSize: 12, marginTop: 4 } }, extracted.prompt || '')
      ),
      h('div', { style: { marginBottom: 8 } },
        h(Space, null,
          h('b', { style: { fontSize: 13 } }, '结果'),
          h(Button, { size: 'small', onClick: function () { _subtaskCopyPlain(extracted.result || ''); } }, '复制')
        ),
        h('pre', { style: { background: 'rgba(0,0,0,0.04)', padding: 8, borderRadius: 4, maxHeight: 220, overflow: 'auto', fontSize: 12, marginTop: 4 } }, extracted.result || '')
      ),
      h('div', { style: { fontSize: 12, color: 'rgba(0,0,0,0.45)', marginBottom: 8 } },
        'Input ' + (tokens.input || 0).toLocaleString()
        + ' · Output ' + (tokens.output || 0).toLocaleString()
        + ' · Reasoning ' + (tokens.reasoning || 0).toLocaleString()
        + ' · Cache ' + (tokens.cacheRead || 0).toLocaleString()
        + ' · Cost $' + (Number.isFinite(cost) ? cost.toFixed(4) : '0.0000')
        + ' · Turns ' + (usage.turns || '?')
        + ' · Steps ' + (usage.steps || '?')
      ),
      h('div', { style: { fontSize: 12, color: 'rgba(0,0,0,0.45)' } },
        '创建: ' + (pack.createdAt || '-') + '  |  最后活跃: ' + (pack.lastActivity || '-')
      )
    );
  };

  SubtasksPage.prototype.render = function () {
    const data = this.state.data || {};
    const error = this.state.error;
    const loading = this.state.loading;
    const stats = data.stats || {};
    const items = Array.isArray(data.subtasks) ? data.subtasks : [];
    const tableLocale = { emptyText: h(Empty, { description: '暂无子任务', image: Empty.PRESENTED_IMAGE_SIMPLE }) };

    if (loading && !this.state.data && !error) {
      return h('div', { style: { minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' } },
        h(Spin, { tip: '加载子任务…' }, h('div', { style: { minHeight: 80 } }))
      );
    }

    if (error && !this.state.data) {
      return h(Alert, { type: 'error', showIcon: true, message: '子任务加载失败', description: String(error) });
    }

    const statusFilters = [
      ['全部', ''],
      ['进行中', 'running'],
      ['待处理', 'pending'],
      ['已完成', 'completed'],
      ['超时', 'timeout'],
      ['失败', 'failed'],
      ['已取消', 'cancelled'],
    ];
    const sources = [
      ['全部', 'all'],
      ['embedded', 'embedded'],
      ['legacy', 'legacy'],
    ];
    const agents = [
      ['全部', ''],
      ['claude-code', 'claude-code'],
      ['opencode', 'opencode'],
      ['codex', 'codex'],
    ];
    const rows = items.map(function (s, idx) {
      return {
        key: s.session_key || String(idx),
        id: s.id,
        session_key: s.session_key,
        agent: s.agent || '—',
        source: s.source || 'legacy',
        status: s.status,
        prompt_short: s.prompt_short || '',
        prompt: s.prompt || '',
        duration: _subtaskDuration(s),
      };
    });
    const self = this;
    const columns = [
      { title: '#', dataIndex: 'id', key: 'id', width: 56, render: function (t) { return h('b', null, t); } },
      { title: 'Agent', dataIndex: 'agent', key: 'agent', width: 120 },
      { title: '来源', dataIndex: 'source', key: 'source', width: 110, render: function (src) {
        const color = src === 'embedded' ? 'blue' : src === 'legacy' ? 'gold' : 'default';
        return h(Tag, { color: color }, src);
      } },
      { title: '状态', dataIndex: 'status', key: 'status', width: 110, render: function (s) {
        const meta = _subtaskStatusAntd(s);
        return h(Badge, { status: meta.status, text: meta.text });
      } },
      { title: '提示词摘要', dataIndex: 'prompt_short', key: 'prompt', ellipsis: true },
      { title: '耗时', dataIndex: 'duration', key: 'duration', width: 80 },
    ];
    const expandedKeys = Object.keys(this.state.detailOpen || {}).filter(function (k) { return self.state.detailOpen[k]; });
    const Search = Input.Search || Input;

    return h('div', { className: 'fd-subtasks-react' },
      h('div', { className: 'page-header' }, h('h3', null, '📨 子任务')),
      error ? h(Alert, {
        type: 'warning', showIcon: true, message: '最近一次刷新失败，展示缓存数据',
        description: String(error), style: { marginBottom: 16 },
      }) : null,
      h(Row, { gutter: [16, 16] },
        h(Col, { xs: 12, sm: 6 }, h(Card, { size: 'small' }, h(Statistic, { title: '子任务总数', value: stats.total || 0, valueStyle: { color: '#1677ff' } }))),
        h(Col, { xs: 12, sm: 6 }, h(Card, { size: 'small' },
          h(Statistic, { title: '超时', value: stats.timeout || 0, valueStyle: { color: '#ff4d4f' } }),
          h('div', { style: { marginTop: 8, color: 'rgba(0,0,0,0.45)', fontSize: 13 } }, (stats.timeout_rate != null ? stats.timeout_rate : 0) + '%')
        )),
        h(Col, { xs: 12, sm: 6 }, h(Card, { size: 'small' }, h(Statistic, { title: '已完成', value: stats.completed || 0, valueStyle: { color: '#52c41a' } }))),
        h(Col, { xs: 12, sm: 6 }, h(Card, { size: 'small' }, h(Statistic, { title: '活跃会话', value: stats.unique_parents || 0 })))
      ),
      h(Space, { wrap: true, style: { marginTop: 16, marginBottom: 8 } },
        statusFilters.map(function (pair) {
          return h(Button, {
            key: 'st-' + pair[1],
            size: 'small',
            type: self.state.statusFilter === pair[1] ? 'primary' : 'default',
            onClick: function () { _subtaskFilter(pair[1]); },
          }, pair[0]);
        }),
        h('span', { style: { color: 'rgba(0,0,0,0.45)', fontSize: 12 } }, '来源'),
        sources.map(function (pair) {
          return h(Button, {
            key: 'src-' + pair[1],
            size: 'small',
            type: self.state.source === pair[1] ? 'primary' : 'default',
            onClick: function () { _subtaskSwitchSource(pair[1]); },
          }, pair[0]);
        }),
        h('span', { style: { color: 'rgba(0,0,0,0.45)', fontSize: 12 } }, 'Agent'),
        agents.map(function (pair) {
          return h(Button, {
            key: 'ag-' + pair[1],
            size: 'small',
            type: self.state.agentFilter === pair[1] ? 'primary' : 'default',
            onClick: function () { _subtaskAgentSet(pair[1]); },
          }, pair[0]);
        }),
        h(Search, {
          size: 'small',
          placeholder: '搜索提示词...',
          style: { width: 220 },
          allowClear: true,
          defaultValue: this.state.searchQ,
          onSearch: function (v) {
            _subtaskSearchQ = String(v || '').trim();
            _subtaskRefresh();
          },
        }),
        h(Button, { size: 'small', onClick: function () { _subtaskRefresh(); } }, '刷新'),
        h(Button, { size: 'small', onClick: function () { _subtaskShowCmdModal(); } }, '命令速查')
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

  return SubtasksPage;
}

function tryRegisterSubtasksReactPage() {
  const reg = window.FD && window.FD.registerReactPage;
  if (typeof reg !== 'function') return false;
  if (subtasksReactEnabled) return true;
  const rt = getSubtasksAntdRuntime();
  if (!rt) return false;
  try {
    const SubtasksPage = createSubtasksPageClass(rt.React, rt.antd);
    reg('subtasks', SubtasksPage);
    if (window.FD) window.FD.renderSubtasksReact = renderSubtasksReact;
    subtasksReactEnabled = true;
    return true;
  } catch (err) {
    subtasksReactEnabled = false;
    if (window.console) console.warn('[subtasks] registerReactPage 失败，回退原生', err);
    return false;
  }
}

(function bootSubtasksReact() {
  if (tryRegisterSubtasksReactPage()) return;
  let tries = 20;
  const timer = setInterval(function () {
    tries -= 1;
    if (tryRegisterSubtasksReactPage() || tries <= 0) clearInterval(timer);
  }, 300);
})();
