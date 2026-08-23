/**
 * Sessions Page — Session 管理（OpenCode + Claude Code + Codex）
 *
 * 数据链路（单源）：
 * - loadSessionsMemory() 独占 Promise.all(/api/sessions/stats, /api/sessions/list)
 * React 已挂载 → renderSessionsReact(cache)
 * 否则 sessionsRenderNative
 * 详情 / 归档 / 复制仍走原函数，React 表格只消费同一份缓存。
 */

const SESSION_SOURCE_KEY = 'dashboard:sessions:source';
const VALID_SESSION_SOURCES = ['opencode', 'claude', 'codex'];

let sessionsReactEnabled = false;
let _sessionsReactSetState = null;
const _sessionsReactCache = {
  stats: null,
  list: null,
  error: null,
  loading: false,
  source: null,
};

function _getSessionSource() {
  const v = localStorage.getItem(SESSION_SOURCE_KEY);
  return VALID_SESSION_SOURCES.includes(v) ? v : 'opencode';
}

function _setSessionSource(s) {
  localStorage.setItem(SESSION_SOURCE_KEY, s);
}

function _sourceLabel(s) {
  if (s === 'claude') return 'Claude Code';
  if (s === 'codex') return 'Codex';
  return 'OpenCode';
}

function _resumeCmd(source, sid) {
  if (source === 'claude') return `claude --resume ${sid}`;
  if (source === 'codex') return `codex exec resume ${sid}`;
  return `opencode --resume ${sid}`;
}

function _sourceTabLabel(s) {
  if (s === 'claude') return '🧠 Claude Code';
  if (s === 'codex') return '⚙️ Codex';
  return '🔧 OpenCode';
}

function _sourceTag(s) {
  if (s === 'claude') return '🧠 claude-code';
  if (s === 'codex') return '⚙️ codex';
  return '🔧 opencode';
}

function _sessionsSandboxMeta(s) {
  const map = {
    'read-only': { color: 'success', label: 'read-only' },
    'workspace-write': { color: 'processing', label: 'workspace-write' },
    'danger-full-access': { color: 'error', label: 'full-access' },
  };
  return map[s] || { color: 'default', label: s || '—' };
}

// codex sandbox 颜色编码：read-only=绿（最安全），workspace-write=蓝（默认），
// danger-full-access=红（极危险）。其余直接灰显。
function _sandboxBadge(s) {
  const map = {
    'read-only':         { color: 'var(--success)', label: '🟢 read-only' },
    'workspace-write':   { color: 'var(--primary)', label: '🔵 workspace-write' },
    'danger-full-access':{ color: 'var(--danger)',  label: '🔴 full-access' },
  };
  const m = map[s];
  if (!m) return `<span style="color:var(--text-muted)">${escapeHtml(s)}</span>`;
  return `<span style="color:${m.color};font-weight:500">${m.label}</span>`;
}

function setSessionsViewMode(mode) {
  const native = document.getElementById('sessions-native-root');
  const host = document.querySelector('#page-sessions > .page-container');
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

function renderSessionsReact() {
  if (typeof _sessionsReactSetState === 'function') {
    _sessionsReactSetState({
      stats: _sessionsReactCache.stats,
      list: _sessionsReactCache.list,
      error: _sessionsReactCache.error,
      loading: _sessionsReactCache.loading,
      source: _sessionsReactCache.source || _getSessionSource(),
    });
    return true;
  }
  return false;
}

function getSessionsAntdRuntime() {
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

function _sessionsTabHtml(source) {
  return `
    <div class="tabs" style="display:flex;gap:6px;margin-bottom:10px">
      ${VALID_SESSION_SOURCES.map(s => `
        <button class="btn ${source === s ? 'btn-primary' : ''}"
                style="padding:6px 14px"
                onclick="switchSessionSource('${s}')">
          ${_sourceTabLabel(s)}
        </button>
      `).join('')}
    </div>
  `;
}

function _sessionsAgeText(ageHours) {
  const n = Number(ageHours);
  if (!Number.isFinite(n)) return '—';
  if (n < 1) return '<1h';
  if (n < 24) return Math.round(n) + 'h';
  return Math.round(n / 24) + 'd';
}

function createSessionsPageClass(React, antd) {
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

  function SessionsPage(props) {
    React.Component.call(this, props);
    this.state = {
      stats: _sessionsReactCache.stats,
      list: _sessionsReactCache.list,
      error: _sessionsReactCache.error,
      loading: _sessionsReactCache.loading || (!_sessionsReactCache.stats && !_sessionsReactCache.error),
      source: _sessionsReactCache.source || _getSessionSource(),
    };
  }
  SessionsPage.prototype = Object.create(React.Component.prototype);
  SessionsPage.prototype.constructor = SessionsPage;

  SessionsPage.prototype.componentDidMount = function () {
    const self = this;
    _sessionsReactSetState = function (next) { self.setState(next); };
    if (window.FD) window.FD.renderSessionsReact = renderSessionsReact;
    setSessionsViewMode('react');
    if (_sessionsReactCache.stats || _sessionsReactCache.list || _sessionsReactCache.error) {
      this.setState({
        stats: _sessionsReactCache.stats,
        list: _sessionsReactCache.list,
        error: _sessionsReactCache.error,
        loading: false,
        source: _sessionsReactCache.source || _getSessionSource(),
      });
    }
  };

  SessionsPage.prototype.componentWillUnmount = function () {
    if (_sessionsReactSetState) _sessionsReactSetState = null;
    setSessionsViewMode('native');
  };

  SessionsPage.prototype.render = function () {
    const error = this.state.error;
    const loading = this.state.loading;
    const source = this.state.source || _getSessionSource();
    const stats = this.state.stats || {};
    const list = this.state.list || {};
    const sessions = Array.isArray(list.sessions) ? list.sessions : [];
    const isCodex = source === 'codex';
    const tableLocale = { emptyText: h(Empty, { description: '暂无会话', image: Empty.PRESENTED_IMAGE_SIMPLE }) };

    const tabs = h(Space, { wrap: true, style: { marginBottom: 12 } },
      VALID_SESSION_SOURCES.map(function (s) {
        return h(Button, {
          key: s,
          type: source === s ? 'primary' : 'default',
          onClick: function () { switchSessionSource(s); },
        }, _sourceTabLabel(s));
      })
    );

    if (loading && !this.state.stats && !this.state.list) {
      return h('div', { className: 'fd-sessions-react' },
        h('div', { className: 'page-header' }, h('h3', null, '🧠 记忆')),
        tabs,
        h('div', { style: { minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' } },
          h(Spin, { tip: '加载会话…' }, h('div', { style: { minHeight: 80 } }))
        )
      );
    }

    if (error && !this.state.stats && !this.state.list) {
      return h('div', { className: 'fd-sessions-react' },
        h('div', { className: 'page-header' }, h('h3', null, '🧠 记忆')),
        tabs,
        h(Alert, {
          type: 'error',
          showIcon: true,
          message: '会话加载失败',
          description: String((error && error.message) || error || '未知错误'),
        })
      );
    }

    const daily = stats.daily || {};
    const dailyTotal = Object.keys(daily).reduce(function (acc, k) { return acc + Number(daily[k] || 0); }, 0);
    const agentEntries = stats.agentCounts ? Object.entries(stats.agentCounts).sort(function (a, b) { return b[1] - a[1]; }) : [];
    const topAgent = agentEntries[0];
    const rows = sessions.map(function (s, idx) {
      return {
        key: s.id || String(idx),
        id: s.id,
        title: s.title || '—',
        isChild: !!s.isChild,
        created: s.created ? new Date(s.created).toLocaleString('zh-CN') : '—',
        updated: s.updated ? new Date(s.updated).toLocaleString('zh-CN') : '—',
        msgCount: s.msgCount || 0,
        ageText: _sessionsAgeText(s.ageHours),
        ageHours: Number(s.ageHours),
        removable: !!s.removable,
        sandbox: s.sandbox,
        model: s.model,
        idShort: s.id && s.id.length > 12 ? s.id.slice(0, 8) + '…' : (s.id || '—'),
      };
    });

    const columns = [
      { title: '标题', dataIndex: 'title', key: 'title', ellipsis: true, render: function (text, row) {
        return h('span', { style: { fontWeight: 500 } },
          row.isChild ? h('span', { style: { color: 'rgba(0,0,0,0.45)', fontSize: 10, marginRight: 4 } }, '↳') : null,
          text
        );
      } },
      { title: '会话ID', key: 'id', width: 180, render: function (_, row) {
        return h(Space, { size: 4 },
          h('code', { style: { fontSize: 10 } }, row.idShort),
          h(Button, { size: 'small', onClick: function () { copySessionCmd(row.id, source); } }, '复制')
        );
      } },
    ];
    if (isCodex) {
      columns.push(
        { title: 'Sandbox', dataIndex: 'sandbox', key: 'sandbox', width: 150, render: function (s) {
          if (!s) return '—';
          const meta = _sessionsSandboxMeta(s);
          return h(Tag, { color: meta.color }, meta.label);
        } },
        { title: 'Model', dataIndex: 'model', key: 'model', width: 140, render: function (m) { return m || '—'; } }
      );
    }
    columns.push(
      { title: '创建时间', dataIndex: 'created', key: 'created', width: 170 },
      { title: '最后更新', dataIndex: 'updated', key: 'updated', width: 170 },
      { title: '消息', dataIndex: 'msgCount', key: 'msgCount', width: 70 },
      { title: '时长', dataIndex: 'ageText', key: 'age', width: 70, render: function (text, row) {
        const color = row.ageHours < 1 ? '#52c41a' : row.ageHours < 24 ? undefined : 'rgba(0,0,0,0.45)';
        return h('span', { style: color ? { color: color } : undefined }, text);
      } },
      { title: '操作', key: 'act', width: 140, render: function (_, row) {
        return h(Space, { size: 4 },
          h(Button, { size: 'small', onClick: function () { showSessionDetail(row.id, source); } }, '详情'),
          row.removable ? h(Button, { size: 'small', danger: true, onClick: function () { archiveSession(row.id, source); } }, '归档') : null
        );
      } }
    );

    const dailyKeys = Object.keys(daily).sort();

    return h('div', { className: 'fd-sessions-react' },
      h('div', { className: 'page-header' }, h('h3', null, '🧠 记忆')),
      tabs,
      error ? h(Alert, {
        type: 'warning',
        showIcon: true,
        message: '最近一次刷新失败，展示缓存数据',
        description: String((error && error.message) || error),
        style: { marginBottom: 16 },
      }) : null,
      h(Row, { gutter: [16, 16] },
        h(Col, { xs: 12, sm: 8 },
          h(Card, { size: 'small' },
            h(Statistic, { title: '活跃会话', value: stats.active || 0 }),
            h('div', { style: { marginTop: 8, color: 'rgba(0,0,0,0.45)', fontSize: 13 } },
              (source === 'claude' || source === 'codex')
                ? ('共 ' + (stats.total || 0))
                : ('共 ' + (stats.total || 0) + ' · 已归档 ' + (stats.archived || 0))
            )
          )
        ),
        h(Col, { xs: 12, sm: 8 },
          h(Card, { size: 'small' },
            h(Statistic, { title: '最近 7 天', value: dailyTotal }),
            h('div', { style: { marginTop: 8, color: 'rgba(0,0,0,0.45)', fontSize: 13 } }, '新会话')
          )
        ),
        topAgent ? h(Col, { xs: 12, sm: 8 },
          h(Card, { size: 'small' },
            h(Statistic, { title: '最活跃 Agent', value: topAgent[0] }),
            h('div', { style: { marginTop: 8, color: 'rgba(0,0,0,0.45)', fontSize: 13 } }, topAgent[1] + ' sessions')
          )
        ) : null
      ),
      dailyKeys.length ? h(Card, { title: '📅 最近 7 天', size: 'small', style: { marginTop: 16 } },
        h(Space, { wrap: true }, dailyKeys.map(function (day) {
          return h(Tag, { key: day }, day + ': ' + daily[day]);
        }))
      ) : null,
      h(Card, {
        title: '📋 ' + _sourceLabel(source) + ' 会话列表 (' + (list.total != null ? list.total : sessions.length) + ')',
        size: 'small',
        style: { marginTop: 16 },
      },
        h(Table, {
          size: 'small',
          columns: columns,
          dataSource: rows,
          pagination: false,
          locale: tableLocale,
          scroll: { y: 560 },
        })
      )
    );
  };

  return SessionsPage;
}

function tryRegisterSessionsReactPage() {
  const reg = window.FD && window.FD.registerReactPage;
  if (typeof reg !== 'function') return false;
  if (sessionsReactEnabled) return true;
  const rt = getSessionsAntdRuntime();
  if (!rt) return false;
  try {
    const SessionsPage = createSessionsPageClass(rt.React, rt.antd);
    reg('sessions', SessionsPage);
    if (window.FD) window.FD.renderSessionsReact = renderSessionsReact;
    sessionsReactEnabled = true;
    return true;
  } catch (err) {
    sessionsReactEnabled = false;
    if (window.console) console.warn('[sessions] registerReactPage 失败，回退原生', err);
    return false;
  }
}

(function bootSessionsReact() {
  if (tryRegisterSessionsReactPage()) return;
  let tries = 20;
  const timer = setInterval(function () {
    tries -= 1;
    if (tryRegisterSessionsReactPage() || tries <= 0) clearInterval(timer);
  }, 300);
})();

function sessionsRenderNative(stats, list, source) {
  const el = document.getElementById('sessions-page-inner');
  if (!el) return;
  const tabHtml = _sessionsTabHtml(source);
  if (stats && stats.error) {
    el.innerHTML = tabHtml + `<p style="color:var(--danger)">${escapeHtml(stats.error)}</p>`;
    return;
  }

  let html = tabHtml;
  html += `
    <div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(140px,1fr))">
      <div class="stat-card">
        <div class="stat-label">活跃会话</div>
        <div class="stat-value">${stats.active}</div>
        <div class="stat-sub">${(source === 'claude' || source === 'codex') ? '共 ' + stats.total : '共 ' + stats.total + ' · 已归档 ' + stats.archived}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">最近 7 天</div>
        <div class="stat-value">${Object.values(stats.daily || {}).reduce((a, b) => a + b, 0)}</div>
        <div class="stat-sub">新会话</div>
      </div>
    `;

  if (stats.agentCounts && Object.keys(stats.agentCounts).length) {
    const topAgent = Object.entries(stats.agentCounts).sort((a, b) => b[1] - a[1])[0];
    html += `<div class="stat-card"><div class="stat-label">最活跃 Agent</div><div class="stat-value">${topAgent[0]}</div><div class="stat-sub">${topAgent[1]} sessions</div></div>`;
  }

  html += '</div>';

  if (stats.daily && Object.keys(stats.daily).length) {
    html += '<div class="card" style="margin-top:8px"><h4 class="card-title">📅 最近 7 天</h4><div style="display:flex;gap:8px;flex-wrap:wrap">';
    for (const [day, cnt] of Object.entries(stats.daily).sort()) {
      html += `<span style="background:var(--bg-subtle);padding:4px 10px;border-radius:var(--radius-sm);font-size:13px">${day}: <strong>${cnt}</strong></span>`;
    }
    html += '</div></div>';
  }

  const sourceLabel = _sourceLabel(source);
  const isCodex = source === 'codex';
  html += `<div class="card" style="margin-top:8px"><h4 class="card-title">📋 ${sourceLabel} 会话列表 (${list.total}) </h4>
      <div class="table-wrap" style="max-height:600px;overflow-y:auto"><table><thead><tr>
        <th>标题</th><th>会话ID</th>${isCodex ? '<th>Sandbox</th><th>Model</th>' : ''}<th>创建时间</th><th>最后更新</th><th>消息</th><th>时长</th><th>操作</th>
      </tr></thead><tbody>`;

  (list.sessions || []).forEach(s => {
    const ageText = _sessionsAgeText(s.ageHours);
    const ageColor = s.ageHours < 1 ? 'var(--success)' : s.ageHours < 24 ? 'var(--text-soft)' : 'var(--text-muted)';
    const idShort = s.id.length > 12 ? s.id.slice(0, 8) + '…' : s.id;
    const cmdHint = source === 'claude' ? 'claude --resume'
      : source === 'codex' ? 'codex exec resume'
      : 'opencode --resume';
    const codexCells = isCodex
      ? `<td style="font-size:11px">${s.sandbox ? _sandboxBadge(s.sandbox) : '<span style="color:var(--text-muted)">—</span>'}</td>` +
        `<td style="font-size:11px;color:var(--text-muted)">${s.model ? escapeHtml(s.model) : '—'}</td>`
      : '';
    html += `<tr>
        <td style="font-weight:500;max-width:250px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
          ${s.isChild ? '<span style="color:var(--text-muted);font-size:10px">↳</span> ' : ''}${escapeHtml(s.title)}
        </td>
        <td style="font-size:11px;white-space:nowrap">
          <code style="font-size:10px;color:var(--text-muted)">${idShort}</code>
          <button class="btn btn-sm" style="padding:1px 6px;font-size:10px;margin-left:4px"
                  onclick="copySessionCmd('${s.id}', '${source}')"
                  title="复制 ${cmdHint} 命令">📋</button>
        </td>
        ${codexCells}
        <td style="font-size:11px;color:var(--text-muted)">${new Date(s.created).toLocaleString('zh-CN')}</td>
        <td style="font-size:11px;color:var(--text-muted)">${new Date(s.updated).toLocaleString('zh-CN')}</td>
        <td>${s.msgCount}</td>
        <td style="color:${ageColor};font-size:12px">${ageText}</td>
        <td>
          <button class="btn btn-sm" onclick="showSessionDetail('${s.id}', '${source}')">详情</button>
          ${s.removable ? `<button class="btn btn-sm" style="color:var(--danger)" onclick="archiveSession('${s.id}', '${source}')">归档</button>` : ''}
        </td>
      </tr>`;
  });

  html += '</tbody></table></div></div>';
  el.innerHTML = html;
}

async function loadSessionsMemory() {
  const source = _getSessionSource();
  const el = document.getElementById('sessions-page-inner');
  _sessionsReactCache.source = source;

  if (el && !(sessionsReactEnabled && _sessionsReactSetState)) {
    el.innerHTML = _sessionsTabHtml(source) + '<div class="loading"><span class="spinner"></span></div>';
  } else {
    _sessionsReactCache.loading = true;
    renderSessionsReact();
  }

  try {
    const qs = `?source=${encodeURIComponent(source)}`;
    const [statsResp, listResp] = await Promise.all([
      fetch('/api/sessions/stats' + qs),
      fetch('/api/sessions/list' + qs + '&limit=50'),
    ]);
    const stats = await statsResp.json();
    const list = await listResp.json();

    if (stats.error) {
      _sessionsReactCache.stats = stats;
      _sessionsReactCache.list = list;
      _sessionsReactCache.error = stats.error;
      _sessionsReactCache.loading = false;
      if (sessionsReactEnabled && renderSessionsReact()) {
        setSessionsViewMode('react');
        return;
      }
      setSessionsViewMode('native');
      sessionsRenderNative(stats, list, source);
      return;
    }

    _sessionsReactCache.stats = stats;
    _sessionsReactCache.list = list;
    _sessionsReactCache.error = null;
    _sessionsReactCache.loading = false;
    if (sessionsReactEnabled && renderSessionsReact()) {
      setSessionsViewMode('react');
      return;
    }
    setSessionsViewMode('native');
    sessionsRenderNative(stats, list, source);
  } catch (e) {
    _sessionsReactCache.error = e;
    _sessionsReactCache.loading = false;
    if (sessionsReactEnabled && renderSessionsReact()) {
      setSessionsViewMode('react');
      return;
    }
    setSessionsViewMode('native');
    if (el) el.innerHTML = _sessionsTabHtml(source) + `<p style="color:var(--danger);padding:20px">加载失败: ${escapeHtml(e.message)}</p>`;
  }
}

function switchSessionSource(s) {
  if (!VALID_SESSION_SOURCES.includes(s)) return;
  _setSessionSource(s);
  loadSessionsMemory();
}

const SESSION_PREVIEW_LIMIT = 30;

function _truncate(s, max) {
  if (typeof s !== 'string') return '';
  if (s.length <= max) return s;
  return s.slice(0, max) + '…';
}

function _roleStyle(role) {
  if (role === 'user') return { label: '👤 用户', bg: 'rgba(99,102,241,0.12)', border: '#6366f1' };
  if (role === 'assistant') return { label: '🤖 助手', bg: 'rgba(34,197,94,0.10)', border: '#22c55e' };
  if (role === 'system') return { label: '⚙️ 系统', bg: 'rgba(234,179,8,0.10)', border: '#eab308' };
  return { label: escapeHtml(role || '?'), bg: 'var(--bg-subtle)', border: 'var(--border)' };
}

function _renderMessages(payload) {
  if (!payload) return '<p style="color:var(--text-muted)">无法加载对话</p>';
  if (payload.error) return `<p style="color:var(--danger)">${escapeHtml(payload.error)}</p>`;
  const msgs = payload.messages || [];
  if (!msgs.length) return '<p style="color:var(--text-muted);padding:8px 0">该会话暂无可预览的消息</p>';

  const total = payload.total ?? msgs.length;
  const returned = payload.returned ?? msgs.length;
  const hint = total > returned
    ? `显示最近 ${returned} 条 / 共 ${total} 条`
    : `共 ${total} 条`;

  let html = `<div style="font-size:11px;color:var(--text-muted);margin:0 0 8px">${hint}</div>`;
  html += '<div style="display:flex;flex-direction:column;gap:8px">';
  for (const m of msgs) {
    const s = _roleStyle(m.role);
    const ts = m.timestamp ? new Date(m.timestamp).toLocaleString('zh-CN') : '';
    const agent = m.agent ? ` · <code style="font-size:10px">${escapeHtml(m.agent)}</code>` : '';
    const tools = (m.toolCalls && m.toolCalls.length)
      ? `<div style="font-size:11px;color:var(--text-muted);margin-top:4px">🔧 ${m.toolCalls.map(escapeHtml).join(', ')}</div>`
      : '';
    const body = _truncate(m.content || '', 4000);
    html += `
      <div style="background:${s.bg};border-left:3px solid ${s.border};border-radius:var(--radius-sm);padding:8px 10px">
        <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;margin-bottom:4px">
          <span style="font-weight:500">${s.label}${agent}</span>
          <span style="color:var(--text-muted);font-size:11px">${ts}</span>
        </div>
        <pre style="margin:0;white-space:pre-wrap;word-break:break-word;font-size:12px;font-family:inherit;line-height:1.5">${escapeHtml(body)}</pre>
        ${tools}
      </div>`;
  }
  html += '</div>';
  return html;
}

async function showSessionDetail(sid, source) {
  source = source || _getSessionSource();
  let modal = document.getElementById('session-modal');
  if (!modal) {
    modal = document.createElement('div');
    modal.id = 'session-modal';
    modal.style.cssText = 'position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,0.6);z-index:9999;display:flex;align-items:center;justify-content:center';
    modal.onclick = (e) => { if (e.target === modal) modal.remove(); };
    document.body.appendChild(modal);
  }
  modal.innerHTML = '<div style="background:var(--bg-card);border-radius:var(--radius);padding:20px;max-width:900px;width:92%;max-height:88vh;display:flex;flex-direction:column"><div class="loading"><span class="spinner"></span></div></div>';
  modal.style.display = 'flex';

  try {
    const qs = `?source=${encodeURIComponent(source)}`;
    const [detailResp, msgResp] = await Promise.all([
      fetch(`/api/sessions/${encodeURIComponent(sid)}${qs}`),
      fetch(`/api/sessions/${encodeURIComponent(sid)}/messages${qs}&limit=${SESSION_PREVIEW_LIMIT}`),
    ]);
    const d = await detailResp.json();
    const msgPayload = await msgResp.json().catch(() => ({ error: '消息接口返回了非 JSON' }));

    if (d.error) {
      modal.querySelector('div').innerHTML = `<p style="color:var(--danger)">${escapeHtml(d.error)}</p>`;
      return;
    }

    const inner = modal.querySelector('div');
    const sourceTag = _sourceTag(source);
    inner.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-shrink:0">
        <h4 style="margin:0">📋 ${escapeHtml(d.title)} <span style="font-size:11px;color:var(--text-muted);margin-left:6px">${sourceTag}</span></h4>
        <button class="btn" onclick="document.getElementById('session-modal').remove()">✕</button>
      </div>
      <div style="background:var(--bg-subtle);border-radius:var(--radius-sm);padding:10px 12px;font-size:13px;flex-shrink:0">
        <div style="display:flex;flex-wrap:wrap;gap:14px;align-items:baseline">
          <span><strong>ID:</strong> <code style="font-size:11px">${escapeHtml(d.id)}</code></span>
          <button class="btn btn-sm" style="padding:2px 8px;font-size:11px"
                  onclick="copySessionCmd('${d.id}', '${source}')">📋 复制命令</button>
          <span><strong>消息:</strong> ${d.msgCount}</span>
          ${source === 'codex' && d.sandbox ? `<span><strong>Sandbox:</strong> ${_sandboxBadge(d.sandbox)}</span>` : ''}
          ${source === 'codex' && d.model ? `<span><strong>Model:</strong> <code style="font-size:11px">${escapeHtml(d.model)}</code></span>` : ''}
          ${source === 'codex' && d.approval ? `<span><strong>Approval:</strong> <code style="font-size:11px">${escapeHtml(d.approval)}</code></span>` : ''}
          <span style="color:var(--text-muted);font-size:12px">${d.created ? new Date(d.created).toLocaleString('zh-CN') : '—'} → ${d.updated ? new Date(d.updated).toLocaleString('zh-CN') : '—'}</span>
        </div>
        <div style="margin-top:6px;color:var(--text-muted);font-size:12px">
          ${escapeHtml(d.directory || '—')}${d.parentId ? ` · 父会话 <code style="font-size:10px">${escapeHtml(d.parentId)}</code>` : ''}${d.archived ? ` · 已归档 ${new Date(d.archived).toLocaleString('zh-CN')}` : ''}
        </div>
      </div>
      <div style="margin-top:12px;flex:1;min-height:0;overflow-y:auto;padding-right:4px">
        ${_renderMessages(msgPayload)}
      </div>
    `;
  } catch (e) {
    modal.querySelector('div').innerHTML = `<p style="color:var(--danger)">${escapeHtml(e.message)}</p>`;
  }
}

async function archiveSession(sid, source) {
  source = source || _getSessionSource();
  const confirmMsg = (source === 'claude' || source === 'codex')
    ? '确定归档此会话？jsonl 将移动到 .archived/ 目录，可手工 mv 恢复。'
    : '确定归档此会话？归档后不会立即删除，可在 SQLite 中恢复。';
  if (!confirm(confirmMsg)) return;
  try {
    const resp = await fetch(`/api/sessions/${encodeURIComponent(sid)}?source=${encodeURIComponent(source)}`, { method: 'DELETE' });
    const d = await resp.json();
    if (d.ok) {
      loadSessionsMemory();
    } else {
      alert('归档失败: ' + (d.error || 'unknown'));
    }
  } catch (e) {
    alert('归档失败: ' + e.message);
  }
}

function copySessionCmd(sid, source) {
  source = source || _getSessionSource();
  const cmd = _resumeCmd(source, sid);
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(cmd).then(() => {
      showCopyToast('已复制: ' + cmd);
    }).catch(() => {
      fallbackCopy(cmd);
    });
  } else {
    fallbackCopy(cmd);
  }
}

function fallbackCopy(text) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.left = '-9999px';
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand('copy'); showCopyToast('已复制: ' + text); } catch (e) { alert('复制失败，请手动复制'); }
  document.body.removeChild(ta);
}

function showCopyToast(msg) {
  try {
    const rt = getSessionsAntdRuntime();
    if (rt && rt.antd && rt.antd.message && typeof rt.antd.message.info === 'function') {
      rt.antd.message.info(msg);
      return;
    }
  } catch (err) { /* fallback native toast */ }
  const existing = document.getElementById('copy-toast');
  if (existing) existing.remove();
  const toast = document.createElement('div');
  toast.id = 'copy-toast';
  toast.textContent = msg;
  toast.style.cssText = 'position:fixed;bottom:24px;left:50%;transform:translateX(-50%);background:#333;color:#fff;padding:8px 20px;border-radius:6px;font-size:13px;z-index:9999;opacity:0;transition:opacity 0.3s';
  document.body.appendChild(toast);
  requestAnimationFrame(() => { toast.style.opacity = '1'; });
  setTimeout(() => {
    toast.style.opacity = '0';
    setTimeout(() => toast.remove(), 300);
  }, 2000);
}

function escapeHtml(s) {
  if (s == null) return '';
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#039;');
}
