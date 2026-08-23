/**
 * System page — 系统状态 + 审计日志
 *
 * 数据链路（单源）：
 * - loadSysStatus() 独占 Promise.all(/api/system/plugins|services|resources)
 * - loadAuditLog() 独占 /api/audit/log?limit=50
 * - loadSystem() 按当前 tab 触发上述之一（顶栏刷新 / 进页）
 * React 已挂载 → renderSystemReact(cache)
 * 否则 systemRenderNative / systemRenderAuditNative
 * tab 状态由 SystemPage 组件自持；原生路径仍走 switchSysTab。
 */

const SYSTEM_PORT_LABELS = {
  8000: 'fin-data',
  8001: '面板',
  22: 'SSH',
  80: 'HTTP',
  443: 'HTTPS',
};

let systemReactEnabled = false;
let _systemReactSetState = null;
let _systemActiveTab = 'status';
const _systemReactCache = {
  status: null,
  audit: null,
  statusError: null,
  auditError: null,
};

function escapeSystemHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[ch]));
}

function systemIsObject(value) {
  return value != null && typeof value === 'object' && !Array.isArray(value);
}

function systemObject(value) {
  return systemIsObject(value) ? value : {};
}

function systemArray(value) {
  return Array.isArray(value) ? value : [];
}

function systemDisplayValue(value, fallback) {
  return value == null || value === '' ? (fallback == null ? '—' : fallback) : value;
}

function systemPercentColor(pct) {
  const n = Number(pct);
  if (!Number.isFinite(n)) return undefined;
  if (n > 80) return '#ff4d4f';
  if (n > 60) return '#faad14';
  return undefined;
}

function systemFormatAuditTime(value) {
  if (!value) return '-';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '-' : date.toLocaleString('zh-CN');
}

function setSystemViewMode(mode) {
  const native = document.getElementById('system-native-root');
  const host = document.querySelector('#page-system > .page-container');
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

function renderSystemReact() {
  if (typeof _systemReactSetState === 'function') {
    _systemReactSetState({
      status: _systemReactCache.status,
      audit: _systemReactCache.audit,
      statusError: _systemReactCache.statusError,
      auditError: _systemReactCache.auditError,
    });
    return true;
  }
  return false;
}

function getActiveSystemTab() {
  if (systemReactEnabled && _systemReactSetState) return _systemActiveTab === 'audit' ? 'audit' : 'status';
  const active = document.querySelector('#system-native-root .sys-tab.active');
  return (active && active.getAttribute('data-tab') === 'audit') ? 'audit' : 'status';
}

function ensureSystemNativeShell() {
  const el = document.getElementById('system-page-inner');
  if (!el) return null;
  if (el.querySelector('#sys-status') && el.querySelector('#sys-audit')) return el;
  el.innerHTML = `
    <div class="tabs">
      <button class="tab sys-tab active" data-tab="status" onclick="switchSysTab('status')">⚙️ 系统状态</button>
      <button class="tab sys-tab" data-tab="audit" onclick="switchSysTab('audit')">📝 审计日志</button>
    </div>
    <div id="sys-status" class="sys-section" style="display:block"><div class="loading"><span class="spinner"></span></div></div>
    <div id="sys-audit" class="sys-section" style="display:none"><div class="loading"><span class="spinner"></span></div></div>
  `;
  return el;
}

function applyNativeSysTab(tab) {
  const key = tab === 'audit' ? 'audit' : 'status';
  document.querySelectorAll('#system-native-root .sys-tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('#system-native-root .sys-section').forEach(s => { s.style.display = 'none'; });
  const section = document.getElementById('sys-' + key);
  if (section) section.style.display = 'block';
  const btn = document.querySelector('#system-native-root .sys-tab[data-tab="' + key + '"]');
  if (btn) btn.classList.add('active');
}

function switchSysTab(tab) {
  const key = tab === 'audit' ? 'audit' : 'status';
  _systemActiveTab = key;
  ensureSystemNativeShell();
  applyNativeSysTab(key);
  if (key === 'status') loadSysStatus();
  if (key === 'audit') loadAuditLog();
}

async function fetchSystemJson(url) {
  const resp = await fetch(url);
  if (!resp.ok) {
    throw new Error('HTTP ' + resp.status + ': ' + (resp.statusText || '请求失败'));
  }
  try {
    return await resp.json();
  } catch (err) {
    throw new Error('响应 JSON 解析失败：' + ((err && err.message) || '未知错误'));
  }
}

function getSystemAntdRuntime() {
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

function createSystemPageClass(React, antd) {
  const h = React.createElement;
  const Statistic = antd.Statistic;
  const Card = antd.Card;
  const Table = antd.Table;
  const Badge = antd.Badge;
  const Tag = antd.Tag;
  const Spin = antd.Spin;
  const Empty = antd.Empty;
  const Alert = antd.Alert;
  const Row = antd.Row;
  const Col = antd.Col;
  const Tabs = antd.Tabs;

  function SystemPage(props) {
    React.Component.call(this, props);
    this.state = {
      tab: _systemActiveTab === 'audit' ? 'audit' : 'status',
      status: _systemReactCache.status,
      audit: _systemReactCache.audit,
      statusError: _systemReactCache.statusError,
      auditError: _systemReactCache.auditError,
    };
    this.onTabChange = this.onTabChange.bind(this);
  }
  SystemPage.prototype = Object.create(React.Component.prototype);
  SystemPage.prototype.constructor = SystemPage;

  SystemPage.prototype.componentDidMount = function () {
    const self = this;
    _systemReactSetState = function (next) { self.setState(next); };
    if (window.FD) window.FD.renderSystemReact = renderSystemReact;
    setSystemViewMode('react');
    this.setState({
      tab: _systemActiveTab === 'audit' ? 'audit' : 'status',
      status: _systemReactCache.status,
      audit: _systemReactCache.audit,
      statusError: _systemReactCache.statusError,
      auditError: _systemReactCache.auditError,
    });
  };

  SystemPage.prototype.componentWillUnmount = function () {
    if (_systemReactSetState) _systemReactSetState = null;
    setSystemViewMode('native');
  };

  SystemPage.prototype.onTabChange = function (key) {
    const tab = key === 'audit' ? 'audit' : 'status';
    _systemActiveTab = tab;
    this.setState({ tab: tab });
    if (tab === 'audit' && !_systemReactCache.audit && !_systemReactCache.auditError) {
      loadAuditLog();
    }
    if (tab === 'status' && !_systemReactCache.status && !_systemReactCache.statusError) {
      loadSysStatus();
    }
  };

  SystemPage.prototype.renderStatus = function () {
    const error = this.state.statusError;
    const data = this.state.status;

    if (!data && !error) {
      return h('div', { style: { minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' } },
        h(Spin, { tip: '加载系统状态…' }, h('div', { style: { minHeight: 80 } }))
      );
    }

    if (error && !data) {
      return h(Alert, {
        type: 'error',
        showIcon: true,
        message: '系统状态加载失败',
        description: String((error && error.message) || error || '未知错误'),
      });
    }

    const pluginsWrap = systemObject(data.plugins);
    const servicesWrap = systemObject(data.services);
    const resources = systemObject(data.resources);
    const svc = systemObject(servicesWrap.services);
    const plugins = systemArray(pluginsWrap.plugins);
    const ports = systemArray(resources.listeningPorts);
    const tableLocale = { emptyText: h(Empty, { description: '暂无插件', image: Empty.PRESENTED_IMAGE_SIMPLE }) };

    const serviceCards = Object.keys(svc).map(function (name) {
      const s = systemObject(svc[name]);
      const memStr = Number(s.memMb) > 0 ? (s.memMb + ' MB') : '—';
      const portStr = s.port ? ('端口 :' + s.port) : '';
      return h(Col, { key: name, xs: 24, sm: 12, lg: 6 },
        h(Card, { size: 'small' },
          h('div', { style: { marginBottom: 8 } },
            h(Badge, { status: s.active ? 'success' : 'error', text: String(name) })
          ),
          h(Statistic, { title: '状态', value: s.active ? '运行中' : '已停止' }),
          h('div', { style: { marginTop: 8, fontSize: 13, color: 'rgba(0,0,0,0.45)' } },
            'PID ' + systemDisplayValue(s.pid) + ' · ' + memStr + (portStr ? ' · ' + portStr : '')
          )
        )
      );
    });

    const resourceCards = [];
    if (systemArray(resources.loadAvg).length) {
      resourceCards.push(h(Col, { key: 'load', xs: 24, sm: 12, lg: 6 },
        h(Card, { size: 'small' },
          h(Statistic, { title: '系统负载', value: resources.loadAvg[0] }),
          h('div', { style: { marginTop: 8, fontSize: 13, color: 'rgba(0,0,0,0.45)' } }, '1min')
        )
      ));
    }
    if (systemIsObject(resources.memory)) {
      const memPct = resources.memory.usedPercent;
      const usedGb = Number(resources.memory.used) / 1024;
      const totalGb = Number(resources.memory.total) / 1024;
      resourceCards.push(h(Col, { key: 'mem', xs: 24, sm: 12, lg: 6 },
        h(Card, { size: 'small' },
          h(Statistic, {
            title: '内存',
            value: memPct,
            suffix: '%',
            valueStyle: { color: systemPercentColor(memPct) },
          }),
          h('div', { style: { marginTop: 8, fontSize: 13, color: 'rgba(0,0,0,0.45)' } },
            (Number.isFinite(usedGb) ? usedGb.toFixed(1) : '—') + ' / '
            + (Number.isFinite(totalGb) ? totalGb.toFixed(1) : '—') + ' GB'
          )
        )
      ));
    }
    if (systemIsObject(resources.disk)) {
      const diskPct = resources.disk.usedPercent;
      resourceCards.push(h(Col, { key: 'disk', xs: 24, sm: 12, lg: 6 },
        h(Card, { size: 'small' },
          h(Statistic, {
            title: '磁盘',
            value: diskPct,
            suffix: '%',
            valueStyle: { color: systemPercentColor(diskPct) },
          }),
          h('div', { style: { marginTop: 8, fontSize: 13, color: 'rgba(0,0,0,0.45)' } },
            systemDisplayValue(resources.disk.freeGb) + ' GB 可用'
          )
        )
      ));
    }
    if (resources.uptime) {
      resourceCards.push(h(Col, { key: 'uptime', xs: 24, sm: 12, lg: 6 },
        h(Card, { size: 'small' },
          h(Statistic, { title: '运行时间', value: resources.uptime }),
          h('div', { style: { marginTop: 8, fontSize: 13, color: 'rgba(0,0,0,0.45)' } },
            systemDisplayValue(resources.processCount, '-') + ' 进程'
          )
        )
      ));
    }

    const pluginRows = plugins.filter(systemIsObject).map(function (p, idx) {
      const svcInfo = systemIsObject(p.service) ? p.service : null;
      return {
        key: p.id || p.name || idx,
        name: systemDisplayValue(p.name, '未命名'),
        desc: systemDisplayValue(p.description || p.id, ''),
        version: systemDisplayValue(p.version),
        language: p.language === 'Python' ? '🐍 Python' : ('📦 ' + systemDisplayValue(p.language)),
        fileCount: systemDisplayValue(p.fileCount),
        port: p.port ? (':' + p.port) : '—',
        svcActive: svcInfo ? Boolean(svcInfo.active) : null,
        memMb: svcInfo && Number(svcInfo.memMb) > 0 ? svcInfo.memMb : 0,
      };
    });

    const pluginColumns = [
      {
        title: '名称',
        dataIndex: 'name',
        key: 'name',
        render: function (name, row) {
          return h('div', null,
            h('div', { style: { fontWeight: 500 } }, name),
            row.desc ? h('div', { style: { color: 'rgba(0,0,0,0.45)', fontSize: 11 } }, row.desc) : null
          );
        },
      },
      { title: '版本', dataIndex: 'version', key: 'version' },
      { title: '类型', dataIndex: 'language', key: 'language' },
      { title: '文件', dataIndex: 'fileCount', key: 'fileCount' },
      { title: '端口', dataIndex: 'port', key: 'port' },
      {
        title: '服务状态',
        dataIndex: 'svcActive',
        key: 'svc',
        render: function (active, row) {
          if (active == null) return h('span', { style: { color: 'rgba(0,0,0,0.45)' } }, '—');
          return h('span', null,
            h(Badge, { status: active ? 'success' : 'error', text: active ? '运行' : '停止' }),
            row.memMb ? h('span', { style: { marginLeft: 6, fontSize: 10, color: 'rgba(0,0,0,0.45)' } }, row.memMb + 'MB') : null
          );
        },
      },
    ];

    return h('div', null,
      error ? h(Alert, {
        type: 'warning',
        showIcon: true,
        message: '最近一次刷新失败，展示缓存数据',
        description: String((error && error.message) || error),
        style: { marginBottom: 16 },
      }) : null,
      serviceCards.length
        ? h(Row, { gutter: [16, 16], style: { marginBottom: 16 } }, serviceCards)
        : null,
      resourceCards.length
        ? h(Row, { gutter: [16, 16] }, resourceCards)
        : h(Empty, { description: '暂无资源数据', image: Empty.PRESENTED_IMAGE_SIMPLE }),
      ports.length
        ? h(Card, { title: '🔌 监听端口', size: 'small', style: { marginTop: 16 } },
            ports.map(function (p, idx) {
              const label = SYSTEM_PORT_LABELS[p];
              return h(Tag, { key: String(p) + '-' + idx },
                ':' + p + (label ? ' (' + label + ')' : '')
              );
            })
          )
        : null,
      h(Card, {
        title: '🧩 插件 (' + systemDisplayValue(pluginsWrap.total, pluginRows.length) + ')',
        size: 'small',
        style: { marginTop: 16 },
      },
        pluginRows.length
          ? h(Table, {
              size: 'small',
              columns: pluginColumns,
              dataSource: pluginRows,
              pagination: false,
              locale: tableLocale,
            })
          : h(Empty, { description: '暂无插件', image: Empty.PRESENTED_IMAGE_SIMPLE })
      )
    );
  };

  SystemPage.prototype.renderAudit = function () {
    const error = this.state.auditError;
    const data = this.state.audit;

    if (!data && !error) {
      return h('div', { style: { minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' } },
        h(Spin, { tip: '加载审计日志…' }, h('div', { style: { minHeight: 80 } }))
      );
    }

    if (error && !data) {
      return h(Alert, {
        type: 'error',
        showIcon: true,
        message: '审计日志加载失败',
        description: String((error && error.message) || error || '未知错误'),
      });
    }

    const logs = systemArray(data && data.logs).filter(systemIsObject);
    const rows = logs.map(function (l, idx) {
      return {
        key: String(l.ts || '') + '-' + idx,
        ts: systemFormatAuditTime(l.ts),
        action: systemDisplayValue(l.action, '-'),
        addr: systemDisplayValue(l.addr, '-'),
        detail: systemDisplayValue(l.detail || l.source, '-'),
      };
    });
    const columns = [
      { title: '时间', dataIndex: 'ts', key: 'ts', width: 180 },
      { title: '操作', dataIndex: 'action', key: 'action', width: 160 },
      { title: '客户端', dataIndex: 'addr', key: 'addr', width: 160 },
      {
        title: '详情',
        dataIndex: 'detail',
        key: 'detail',
        ellipsis: true,
      },
    ];

    return h(Card, { title: '📝 审计日志 (最近 ' + rows.length + ' 条)', size: 'small' },
      error ? h(Alert, {
        type: 'warning',
        showIcon: true,
        message: '最近一次刷新失败，展示缓存数据',
        description: String((error && error.message) || error),
        style: { marginBottom: 16 },
      }) : null,
      rows.length
        ? h(Table, {
            size: 'small',
            columns: columns,
            dataSource: rows,
            pagination: false,
            locale: { emptyText: h(Empty, { description: '暂无审计日志', image: Empty.PRESENTED_IMAGE_SIMPLE }) },
          })
        : h(Empty, { description: '暂无审计日志', image: Empty.PRESENTED_IMAGE_SIMPLE })
    );
  };

  SystemPage.prototype.render = function () {
    const tab = this.state.tab === 'audit' ? 'audit' : 'status';
    return h('div', { className: 'fd-system-react' },
      h('div', { className: 'page-header' }, h('h3', null, '⚙️ 系统')),
      h(Tabs, {
        activeKey: tab,
        onChange: this.onTabChange,
        items: [
          { key: 'status', label: '⚙️ 系统状态', children: this.renderStatus() },
          { key: 'audit', label: '📝 审计日志', children: this.renderAudit() },
        ],
      })
    );
  };

  return SystemPage;
}

function tryRegisterSystemReactPage() {
  const reg = window.FD && window.FD.registerReactPage;
  if (typeof reg !== 'function') return false;
  if (systemReactEnabled) return true;
  const rt = getSystemAntdRuntime();
  if (!rt) return false;
  try {
    const SystemPage = createSystemPageClass(rt.React, rt.antd);
    reg('system', SystemPage);
    if (window.FD) window.FD.renderSystemReact = renderSystemReact;
    systemReactEnabled = true;
    return true;
  } catch (err) {
    systemReactEnabled = false;
    if (window.console) console.warn('[system] registerReactPage 失败，回退原生', err);
    return false;
  }
}

(function bootSystemReact() {
  if (tryRegisterSystemReactPage()) return;
  let tries = 20;
  const timer = setInterval(function () {
    tries -= 1;
    if (tryRegisterSystemReactPage() || tries <= 0) clearInterval(timer);
  }, 300);
})();

function systemRenderNative(data) {
  const el = document.getElementById('sys-status');
  if (!el) return;

  const pluginsWrap = systemObject(data && data.plugins);
  const servicesWrap = systemObject(data && data.services);
  const resources = systemObject(data && data.resources);
  const svc = systemObject(servicesWrap.services);
  const plugins = systemArray(pluginsWrap.plugins);

  let html = '';

  if (Object.keys(svc).length) {
    html += '<div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(180px,1fr));margin-bottom:12px">';
    Object.keys(svc).forEach(function (name) {
      const s = systemObject(svc[name]);
      const icon = s.active ? '🟢' : '🔴';
      const memStr = Number(s.memMb) > 0 ? (s.memMb + ' MB') : '';
      html += '<div class="stat-card">'
        + '<div class="stat-label">' + icon + ' ' + escapeSystemHtml(name) + '</div>'
        + '<div class="stat-value" style="font-size:16px">' + (s.active ? '运行中' : '已停止') + '</div>'
        + '<div class="stat-sub">PID ' + escapeSystemHtml(systemDisplayValue(s.pid)) + ' · '
        + escapeSystemHtml(memStr || '—')
        + (s.port ? ' · 端口 :' + escapeSystemHtml(s.port) : '')
        + '</div></div>';
    });
    html += '</div>';
  }

  html += '<div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(160px,1fr))">';
  if (systemArray(resources.loadAvg).length) {
    html += '<div class="stat-card"><div class="stat-label">系统负载</div><div class="stat-value" style="font-size:18px">'
      + escapeSystemHtml(resources.loadAvg[0]) + '</div><div class="stat-sub">1min</div></div>';
  }
  if (systemIsObject(resources.memory)) {
    const memPct = resources.memory.usedPercent;
    const memColor = memPct > 80 ? 'var(--danger)' : memPct > 60 ? 'var(--warning)' : 'var(--text)';
    const usedGb = Number(resources.memory.used) / 1024;
    const totalGb = Number(resources.memory.total) / 1024;
    html += '<div class="stat-card"><div class="stat-label">内存</div><div class="stat-value" style="font-size:18px;color:'
      + memColor + '">' + escapeSystemHtml(memPct) + '%</div><div class="stat-sub">'
      + escapeSystemHtml(Number.isFinite(usedGb) ? usedGb.toFixed(1) : '—') + ' / '
      + escapeSystemHtml(Number.isFinite(totalGb) ? totalGb.toFixed(1) : '—') + ' GB</div></div>';
  }
  if (systemIsObject(resources.disk)) {
    const diskPct = resources.disk.usedPercent;
    const diskColor = diskPct > 80 ? 'var(--danger)' : diskPct > 60 ? 'var(--warning)' : 'var(--text)';
    html += '<div class="stat-card"><div class="stat-label">磁盘</div><div class="stat-value" style="font-size:18px;color:'
      + diskColor + '">' + escapeSystemHtml(diskPct) + '%</div><div class="stat-sub">'
      + escapeSystemHtml(systemDisplayValue(resources.disk.freeGb)) + ' GB 可用</div></div>';
  }
  if (resources.uptime) {
    html += '<div class="stat-card"><div class="stat-label">运行时间</div><div class="stat-value" style="font-size:18px">'
      + escapeSystemHtml(resources.uptime) + '</div><div class="stat-sub">'
      + escapeSystemHtml(systemDisplayValue(resources.processCount, '-')) + ' 进程</div></div>';
  }
  html += '</div>';

  const ports = systemArray(resources.listeningPorts);
  if (ports.length) {
    html += '<div class="card" style="margin-top:8px"><h4 class="card-title">🔌 监听端口</h4><div style="display:flex;gap:8px;flex-wrap:wrap">';
    ports.forEach(function (p) {
      const label = SYSTEM_PORT_LABELS[p];
      html += '<span style="background:var(--bg-subtle);padding:4px 10px;border-radius:var(--radius-sm);font-size:13px;font-family:var(--font-mono)">:'
        + escapeSystemHtml(p)
        + (label ? ' <span style="color:var(--text-muted);font-size:11px">(' + escapeSystemHtml(label) + ')</span>' : '')
        + '</span>';
    });
    html += '</div></div>';
  }

  html += '<div class="card" style="margin-top:8px"><h4 class="card-title">🧩 插件 ('
    + escapeSystemHtml(systemDisplayValue(pluginsWrap.total, 0))
    + ')</h4><div class="table-wrap"><table><thead><tr><th>名称</th><th>版本</th><th>类型</th><th>文件</th><th>端口</th><th>服务状态</th></tr></thead><tbody>';
  plugins.forEach(function (p) {
    const plugin = systemObject(p);
    let svcBadge = '';
    if (systemIsObject(plugin.service)) {
      svcBadge = plugin.service.active
        ? '<span class="badge badge-ok">🟢 运行</span>'
        : '<span class="badge badge-err">🔴 停止</span>';
      if (Number(plugin.service.memMb) > 0) {
        svcBadge += ' <span style="font-size:10px;color:var(--text-muted)">'
          + escapeSystemHtml(plugin.service.memMb) + 'MB</span>';
      }
    } else {
      svcBadge = '<span style="color:var(--text-muted);font-size:11px">—</span>';
    }
    const lang = plugin.language === 'Python' ? '🐍 Python' : ('📦 ' + systemDisplayValue(plugin.language));
    html += '<tr>'
      + '<td><span style="font-weight:500">' + escapeSystemHtml(systemDisplayValue(plugin.name, '未命名'))
      + '</span><br><span style="color:var(--text-muted);font-size:11px">'
      + escapeSystemHtml(systemDisplayValue(plugin.description || plugin.id, ''))
      + '</span></td>'
      + '<td style="font-size:12px;color:var(--text-soft)">' + escapeSystemHtml(systemDisplayValue(plugin.version)) + '</td>'
      + '<td>' + escapeSystemHtml(lang) + '</td>'
      + '<td style="font-size:12px;color:var(--text-muted)">' + escapeSystemHtml(systemDisplayValue(plugin.fileCount)) + '</td>'
      + '<td style="font-family:var(--font-mono);font-size:12px">'
      + (plugin.port ? ':' + escapeSystemHtml(plugin.port) : '—') + '</td>'
      + '<td>' + svcBadge + '</td>'
      + '</tr>';
  });
  html += '</tbody></table></div></div>';
  el.innerHTML = html;
}

function systemRenderAuditNative(d) {
  const el = document.getElementById('sys-audit');
  if (!el) return;
  const logs = systemArray(d && d.logs);
  if (!logs.length) {
    el.innerHTML = '<div class="card"><p style="color:var(--text-muted);text-align:center;padding:20px">暂无审计日志</p></div>';
    return;
  }

  // SECURITY: audit `detail` is operator-controlled via request URLs, so a
  // P0 stored XSS used to be: send `GET /api/anything?x=<img onerror=...>`,
  // wait for the dashboard operator to open this tab, payload runs in
  // their browser. Build the table with DOM nodes (textContent) instead of
  // innerHTML concatenation. React 路径用文本节点，同样不绑 href/src。
  const makeEl = (window.dash && typeof window.dash.el === 'function')
    ? window.dash.el.bind(window.dash)
    : function (tag, attrs) {
      const node = document.createElement(tag);
      const a = attrs || {};
      if (a.class) node.className = a.class;
      if (a.text != null) node.textContent = a.text;
      if (a.style && typeof a.style === 'object') Object.assign(node.style, a.style);
      return node;
    };

  const card = makeEl('div', { class: 'card' });
  card.appendChild(makeEl('h4', { class: 'card-title', text: '📝 审计日志 (最近 ' + logs.length + ' 条)' }));
  const wrap = makeEl('div', { class: 'table-wrap' });
  const table = makeEl('table');
  const thead = makeEl('thead');
  const headerRow = makeEl('tr');
  ['时间', '操作', '客户端', '详情'].forEach(function (title) {
    headerRow.appendChild(makeEl('th', { text: title }));
  });
  thead.appendChild(headerRow);
  table.appendChild(thead);
  const tbody = makeEl('tbody');
  logs.forEach(function (l) {
    const row = systemObject(l);
    const tr = makeEl('tr');
    tr.appendChild(makeEl('td', {
      style: { fontSize: '11px', color: 'var(--text-muted)', whiteSpace: 'nowrap' },
      text: systemFormatAuditTime(row.ts),
    }));
    tr.appendChild(makeEl('td', { style: { fontWeight: '500' }, text: systemDisplayValue(row.action, '-') }));
    tr.appendChild(makeEl('td', {
      style: { fontSize: '11px', color: 'var(--text-muted)', whiteSpace: 'nowrap' },
      text: systemDisplayValue(row.addr, '-'),
    }));
    tr.appendChild(makeEl('td', {
      style: { fontSize: '12px', color: 'var(--text-soft)', maxWidth: '300px', overflow: 'hidden', textOverflow: 'ellipsis' },
      text: systemDisplayValue(row.detail || row.source, '-'),
    }));
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  wrap.appendChild(table);
  card.appendChild(wrap);
  el.replaceChildren(card);
}

function systemRenderNativeError(targetId, message) {
  const el = document.getElementById(targetId);
  if (!el) return;
  el.innerHTML = '<p style="color:var(--danger);padding:20px">⚠ 加载失败: '
    + escapeSystemHtml(message || '未知错误') + '</p>';
}

async function loadSysStatus() {
  const nativeEl = document.getElementById('sys-status');
  if (nativeEl && !(systemReactEnabled && _systemReactSetState)) {
    nativeEl.innerHTML = '<div class="loading"><span class="spinner"></span></div>';
  }

  try {
    const [plugins, services, resources] = await Promise.all([
      fetchSystemJson('/api/system/plugins'),
      fetchSystemJson('/api/system/services'),
      fetchSystemJson('/api/system/resources'),
    ]);
    const data = { plugins: plugins, services: services, resources: resources };
    _systemReactCache.status = data;
    _systemReactCache.statusError = null;
    if (systemReactEnabled && renderSystemReact()) {
      setSystemViewMode('react');
      return;
    }
    setSystemViewMode('native');
    ensureSystemNativeShell();
    applyNativeSysTab(getActiveSystemTab());
    systemRenderNative(data);
  } catch (e) {
    _systemReactCache.statusError = e;
    if (systemReactEnabled && renderSystemReact() && _systemReactCache.status) {
      setSystemViewMode('react');
      return;
    }
    if (systemReactEnabled && renderSystemReact()) {
      setSystemViewMode('react');
      return;
    }
    setSystemViewMode('native');
    ensureSystemNativeShell();
    applyNativeSysTab('status');
    systemRenderNativeError('sys-status', e && e.message ? e.message : '未知错误');
  }
}

async function loadAuditLog() {
  const nativeEl = document.getElementById('sys-audit');
  if (nativeEl && !(systemReactEnabled && _systemReactSetState)) {
    nativeEl.innerHTML = '<div class="loading"><span class="spinner"></span></div>';
  }

  try {
    const d = await fetchSystemJson('/api/audit/log?limit=50');
    _systemReactCache.audit = systemObject(d);
    _systemReactCache.auditError = null;
    if (systemReactEnabled && renderSystemReact()) {
      setSystemViewMode('react');
      return;
    }
    setSystemViewMode('native');
    ensureSystemNativeShell();
    applyNativeSysTab('audit');
    systemRenderAuditNative(d);
  } catch (e) {
    _systemReactCache.auditError = e;
    if (systemReactEnabled && renderSystemReact()) {
      setSystemViewMode('react');
      return;
    }
    setSystemViewMode('native');
    ensureSystemNativeShell();
    applyNativeSysTab('audit');
    const el = document.getElementById('sys-audit');
    if (el && window.dash && typeof window.dash.el === 'function') {
      el.replaceChildren(window.dash.el('p', {
        style: { color: 'var(--danger)', padding: '20px' },
        text: '⚠ 加载失败: ' + ((e && e.message) || '未知错误'),
      }));
    } else {
      systemRenderNativeError('sys-audit', e && e.message ? e.message : '未知错误');
    }
  }
}

async function loadSystem() {
  ensureSystemNativeShell();
  const tab = getActiveSystemTab();
  if (tab === 'audit') await loadAuditLog();
  else await loadSysStatus();
}
