/**
 * fin-data 采集监控：每个 cron_tasks 任务最近的运行情况。只读。
 * 后端：GET /api/v1/cron/monitor、/api/v1/cron/monitor/{id}/logs（dashboard 代理代带管理密码）。
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var $ = FD.$, el = FD.el, api = FD.api;
  var showLoading = FD.showLoading, showError = FD.showError, renderTable = FD.renderTable;
  var mountOverlay = FD.mountOverlay;

  var POLL_MS = 60000;
  var _pollTimer = null;
  var _loadSeq = 0;
  var _data = null;
  var _filter = 'all';
  var _keyword = '';

  var STATUS_LABELS = {
    success: '成功',
    failed: '失败',
    partial: '部分成功',
    skipped: '跳过',
    skipped_config: '未配置跳过',
    abandoned: '已放弃',
    running: '运行中',
    fail: '失败',
    error: '失败',
    timeout: '超时',
  };
  var FAILURE = { failed: 1, abandoned: 1, fail: 1, error: 1, timeout: 1 };
  var STATE_ORDER = { missed: 0, failed: 1, running: 2, never: 3, ok: 4, disabled: 5 };
  var FILTERS = [
    { key: 'all', label: '全部', match: function () { return true; } },
    { key: 'failed', label: '失败', tone: 'bad', match: function (t) { return t.enabled && !!FAILURE[t.last_status]; } },
    { key: 'missed', label: '未按时运行', tone: 'bad', match: function (t) { return !!t.missed; } },
    { key: 'running', label: '运行中', tone: 'run', match: function (t) { return t.last_status === 'running'; } },
    { key: 'disabled', label: '已停用', tone: 'muted', match: function (t) { return !t.enabled; } },
  ];

  function dash(v) { return (v == null || v === '') ? '—' : String(v); }

  // 后端给的都是 +08:00 字符串，直接截取，不按浏览器时区换算。
  function fmtTs(s) {
    if (!s) return '—';
    var m = String(s).match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
    return m ? m[2] + '-' + m[3] + ' ' + m[4] + ':' + m[5] : String(s);
  }

  function fullTs(s) {
    if (!s) return '';
    return String(s).replace('T', ' ').replace(/\+08:00$/, '');
  }

  function fmtDur(sec) {
    if (sec == null) return '—';
    if (sec < 60) return sec + ' 秒';
    if (sec < 3600) return Math.floor(sec / 60) + ' 分 ' + (sec % 60) + ' 秒';
    return Math.floor(sec / 3600) + ' 时 ' + Math.floor((sec % 3600) / 60) + ' 分';
  }

  function statusTone(status) {
    if (FAILURE[status]) return 'bad';
    if (status === 'success') return 'ok';
    if (status === 'running') return 'run';
    if (status === 'partial' || status === 'skipped' || status === 'skipped_config') return 'warn';
    return 'muted';
  }

  function tag(text, tone, title) {
    return el('span', { className: 'cm-tag cm-' + (tone || 'muted'), title: title || null }, text);
  }

  function ensureStyles() {
    if (document.getElementById('cm-style')) return;
    var css = [
      '.cm-summary{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:12px}',
      '.cm-kpi{background:var(--bg-card);border:1px solid var(--border-soft);border-radius:8px;padding:8px 14px;min-width:110px;cursor:pointer;text-align:left;font:inherit;color:inherit}',
      '.cm-kpi:hover{background:var(--bg-hover)}',
      '.cm-kpi.active{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent) inset}',
      '.cm-kpi .k{color:var(--text-muted);font-size:11px;margin-bottom:3px}',
      '.cm-kpi .v{font-size:17px;font-weight:700;color:var(--text);font-family:var(--font-mono,Menlo,Consolas,monospace)}',
      '.cm-kpi .v.bad{color:var(--danger)}.cm-kpi .v.run{color:var(--accent)}.cm-kpi .v.muted{color:var(--text-muted)}',
      '.cm-toolbar{display:flex;gap:8px;align-items:center;margin-bottom:10px;flex-wrap:wrap}',
      '.cm-toolbar .form-input{width:240px}',
      '.cm-name{font-weight:600;color:var(--text)}',
      '.cm-sub{color:var(--text-muted);font-size:11px;font-family:var(--font-mono,Menlo,Consolas,monospace)}',
      '.cm-mono{font-family:var(--font-mono,Menlo,Consolas,monospace);font-size:12px;white-space:nowrap}',
      '.cm-tag{display:inline-block;font-size:11px;line-height:18px;padding:0 6px;border-radius:4px;margin:1px 4px 1px 0;white-space:nowrap;border:1px solid transparent}',
      '.cm-ok{color:var(--success);border-color:color-mix(in srgb,var(--success) 40%,transparent)}',
      '.cm-bad{color:var(--danger);border-color:color-mix(in srgb,var(--danger) 40%,transparent)}',
      '.cm-warn{color:var(--warning);border-color:color-mix(in srgb,var(--warning) 40%,transparent)}',
      '.cm-run{color:var(--accent);border-color:color-mix(in srgb,var(--accent) 40%,transparent)}',
      '.cm-muted{color:var(--text-muted);border-color:var(--border-soft)}',
      '.cm-err{color:var(--text-soft);font-size:12px;max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.cm-fail-n{font-family:var(--font-mono,Menlo,Consolas,monospace);font-size:12px}',
      '.cm-fail-n.bad{color:var(--danger);font-weight:700}',
      '.cm-log{border-bottom:1px dashed var(--border-soft);padding:8px 0}',
      '.cm-log:last-child{border-bottom:none}',
      '.cm-log-head{display:flex;gap:10px;align-items:center;flex-wrap:wrap;font-size:12px;color:var(--text-muted)}',
      '.cm-pre{margin:6px 0 0;padding:7px 9px;background:var(--bg-subtle);border-radius:6px;color:var(--text-soft);font:11px/1.5 var(--font-mono,Menlo,Consolas,monospace);white-space:pre-wrap;word-break:break-all;max-height:200px;overflow:auto}',
      '.cm-log details>summary{cursor:pointer;color:var(--text-muted);font-size:12px;margin-top:4px}',
    ].join('\n');
    var style = document.createElement('style');
    style.id = 'cm-style';
    style.textContent = css;
    document.head.appendChild(style);
  }

  function ensurePage() {
    var root = document.querySelector('.fd-scope') || document;
    var existing = root.querySelector('#page-cron-monitor');
    if (existing) return existing;
    var container = root.querySelector('.page-container');
    if (!container) return null;
    var section = el('section', { id: 'page-cron-monitor', className: 'page' });
    section.innerHTML =
      '<div class="page-header">' +
        '<h3>采集监控</h3>' +
        '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-left:auto">' +
          '<span id="cm-meta" style="color:var(--text-muted);font-size:12px">加载中…</span>' +
          '<button class="btn btn-secondary btn-sm" id="cm-refresh-btn">刷新</button>' +
        '</div>' +
      '</div>' +
      '<div class="cm-summary" id="cm-summary"></div>' +
      '<div class="card">' +
        '<div class="cm-toolbar">' +
          '<input id="cm-search" class="form-input" placeholder="按名称或 source_id 过滤">' +
          '<span id="cm-count" class="text-muted" style="font-size:12px"></span>' +
        '</div>' +
        '<div id="cm-table"></div>' +
      '</div>';
    container.appendChild(section);
    // 路由在 init 之前就切过 page-active；section 是这里才建的，深链进来时要补上。
    if (location.hash.replace(/^#/, '').split('?')[0] === 'cron-monitor') {
      section.classList.add('page-active');
    }
    return section;
  }

  function bindOnce() {
    var refresh = $('cm-refresh-btn');
    if (refresh && !refresh.dataset.bound) {
      refresh.dataset.bound = '1';
      refresh.addEventListener('click', function () { load(); });
    }
    var search = $('cm-search');
    if (search && !search.dataset.bound) {
      search.dataset.bound = '1';
      search.addEventListener('input', function () {
        _keyword = search.value.trim().toLowerCase();
        renderRows();
      });
    }
  }

  function renderSummary() {
    var box = $('cm-summary');
    if (!box) return;
    box.innerHTML = '';
    var tasks = (_data && _data.tasks) || [];
    FILTERS.forEach(function (f) {
      var n = tasks.filter(f.match).length;
      var btn = el('button', {
        type: 'button',
        className: 'cm-kpi' + (_filter === f.key ? ' active' : ''),
        dataset: { filter: f.key },
      },
        el('div', { className: 'k' }, f.label),
        el('div', { className: 'v' + (n && f.tone ? ' ' + f.tone : '') }, String(n)),
      );
      btn.addEventListener('click', function () {
        _filter = _filter === f.key ? 'all' : f.key;
        renderSummary();
        renderRows();
      });
      box.appendChild(btn);
    });
  }

  function visibleTasks() {
    var tasks = ((_data && _data.tasks) || []).slice();
    var f = FILTERS.filter(function (x) { return x.key === _filter; })[0] || FILTERS[0];
    tasks = tasks.filter(f.match);
    if (_keyword) {
      tasks = tasks.filter(function (t) {
        return String(t.label || '').toLowerCase().indexOf(_keyword) !== -1
          || String(t.source_id || '').toLowerCase().indexOf(_keyword) !== -1;
      });
    }
    tasks.sort(function (a, b) {
      var d = (STATE_ORDER[a.state] ?? 9) - (STATE_ORDER[b.state] ?? 9);
      return d || a.id - b.id;
    });
    return tasks;
  }

  function nameCell(_v, t) {
    return el('div', {},
      el('div', { className: 'cm-name' }, t.label || t.source_id || '—'),
      t.label ? el('div', { className: 'cm-sub' }, t.source_id || '') : null,
    );
  }

  function statusCell(_v, t) {
    var wrap = el('div', {});
    if (t.last_status) {
      wrap.appendChild(tag(STATUS_LABELS[t.last_status] || t.last_status, statusTone(t.last_status)));
    } else {
      wrap.appendChild(tag('未运行过', 'muted'));
    }
    if (t.missed) {
      wrap.appendChild(tag('未按时运行', 'bad', '应在 ' + fullTs(t.expected_at) + ' 运行'));
    }
    if (t.enabled && t.in_scheduler === false) {
      wrap.appendChild(tag('未挂到调度器', 'warn'));
    }
    return wrap;
  }

  function durationCell(_v, t) {
    if (t.last_status === 'running' && t.running_for_sec != null) {
      return el('span', { className: 'cm-mono' }, '已跑 ' + fmtDur(t.running_for_sec));
    }
    return el('span', { className: 'cm-mono' }, fmtDur(t.duration_sec));
  }

  function failCell(_v, t) {
    return el('span', {
      className: 'cm-fail-n' + (t.failures_recent ? ' bad' : ''),
      title: '近 ' + ((_data && _data.days) || 7) + ' 天：失败 ' + t.failures_recent + ' 次，共 ' + t.runs_recent + ' 次',
    }, t.failures_recent + ' / ' + t.runs_recent);
  }

  function errorCell(_v, t) {
    if (!t.last_error_line) return el('span', { className: 'text-muted' }, '—');
    return el('div', {},
      t.last_error_memory_cap ? tag('内存上限', 'bad') : null,
      el('div', { className: 'cm-err', title: t.last_error_line }, t.last_error_line),
      el('div', { className: 'cm-sub' }, fmtTs(t.last_error_at)),
    );
  }

  function tsCell(key) {
    return function (_v, t) {
      return el('span', { className: 'cm-mono', title: fullTs(t[key]) }, fmtTs(t[key]));
    };
  }

  function renderRows() {
    var box = $('cm-table');
    if (!box || !_data) return;
    var rows = visibleTasks();
    var count = $('cm-count');
    if (count) count.textContent = '显示 ' + rows.length + ' / ' + (_data.tasks || []).length + ' 个任务';
    renderTable(box, [
      { key: 'label', label: '名称', width: '220px', render: nameCell },
      {
        key: 'enabled', label: '启用', width: '60px',
        render: function (v) { return v ? tag('启用', 'ok') : tag('停用', 'muted'); },
      },
      {
        key: 'cron_expr', label: 'cron（北京时间）', width: '150px',
        render: function (v) { return el('code', { className: 'cm-mono' }, dash(v)); },
      },
      { key: 'last_started_at', label: '上次运行', width: '100px', render: tsCell('last_started_at') },
      { key: 'last_status', label: '上次状态', width: '130px', render: statusCell },
      { key: 'duration_sec', label: '耗时', width: '100px', render: durationCell },
      { key: 'next_run_at', label: '下次运行', width: '100px', render: tsCell('next_run_at') },
      { key: 'failures_recent', label: '近 ' + (_data.days || 7) + ' 天失败', width: '90px', render: failCell },
      { key: 'last_error_line', label: '最近错误', render: errorCell },
    ], rows, {
      emptyText: '没有符合条件的任务',
      onRowClick: function (t) { openLogs(t); },
    });
  }

  async function load(opts) {
    var box = $('cm-table');
    if (!box) return;
    var seq = ++_loadSeq;
    if (!opts || !opts.silent) showLoading(box);
    try {
      var data = await api('cron/monitor', { timeoutMs: 30000 });
      if (seq !== _loadSeq) return;
      _data = data || { tasks: [] };
      var meta = $('cm-meta');
      if (meta) {
        meta.textContent = '更新于 ' + fullTs(_data.generated_at) +
          (_data.scheduler_running ? '' : ' · 调度器未运行，下次运行按表达式推算');
      }
      renderSummary();
      renderRows();
    } catch (err) {
      if (seq !== _loadSeq || (opts && opts.silent)) return;
      console.error('[cron-monitor] load error:', err);
      showError(box, '采集监控加载失败：' + (err && err.message ? err.message : err));
    }
  }

  function closeModal() {
    var node = document.querySelector('.cm-modal-backdrop');
    if (node) node.remove();
  }

  async function openLogs(t) {
    closeModal();
    var body = el('div', { style: { maxHeight: '70vh', overflow: 'auto' } },
      el('div', { className: 'text-muted' }, '加载中…'));
    var backdrop = el('div', { className: 'modal-backdrop show cm-modal-backdrop' });
    var modal = el('div', { className: 'modal', style: { maxWidth: '860px', width: '94%' } },
      el('div', { className: 'modal-header', style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' } },
        el('h4', { style: { margin: 0 } }, (t.label || t.source_id) + ' · 最近运行'),
        el('button', { className: 'btn btn-icon', type: 'button', onclick: closeModal }, '×'),
      ),
      el('div', { className: 'cm-sub', style: { marginBottom: '8px' } },
        (t.source_id || '') + ' · ' + (t.cron_expr || '') + (t.enabled ? '' : ' · 已停用')),
      body,
    );
    backdrop.append(modal);
    backdrop.addEventListener('click', function (e) { if (e.target === backdrop) closeModal(); });
    mountOverlay(backdrop);
    try {
      var data = await api('cron/monitor/' + encodeURIComponent(t.id) + '/logs?limit=30');
      var logs = (data && data.logs) || [];
      body.innerHTML = '';
      if (!logs.length) {
        body.append(el('div', { className: 'text-muted' }, '没有运行记录'));
        return;
      }
      logs.forEach(function (log) {
        var item = el('div', { className: 'cm-log' },
          el('div', { className: 'cm-log-head' },
            tag(STATUS_LABELS[log.status] || log.status || '—', statusTone(log.status)),
            el('span', { className: 'cm-mono' }, '开始 ' + (fullTs(log.started_at) || '—')),
            el('span', { className: 'cm-mono' }, '结束 ' + (fullTs(log.finished_at) || '—')),
            el('span', { className: 'cm-mono' }, '耗时 ' + fmtDur(log.duration_sec)),
            el('span', { className: 'cm-sub' }, '#' + log.id),
          ),
        );
        if (log.error_msg) item.append(el('pre', { className: 'cm-pre' }, log.error_msg));
        if (log.output_head) {
          item.append(el('details', {},
            el('summary', {}, '输出（前 2000 字）'),
            el('pre', { className: 'cm-pre' }, log.output_head),
          ));
        }
        body.append(item);
      });
    } catch (err) {
      body.innerHTML = '';
      showError(body, '日志加载失败：' + (err && err.message ? err.message : err));
    }
  }

  function startPoll() {
    if (_pollTimer) clearInterval(_pollTimer);
    _pollTimer = setInterval(function () {
      if (!document.querySelector('#page-cron-monitor.page-active')) return;
      load({ silent: true });
    }, POLL_MS);
  }

  function cleanup() {
    if (_pollTimer) {
      clearInterval(_pollTimer);
      _pollTimer = null;
    }
    closeModal();
  }

  function init() {
    ensureStyles();
    ensurePage();
    bindOnce();
    load();
    startPoll();
    return cleanup;
  }

  FD.registerPage('cron-monitor', init);
})();
