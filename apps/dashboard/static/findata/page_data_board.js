/**
 * fin-data 数据大盘 v2 — 全部离线数据完整性监控
 * 后端：/api/v1/composite/data-board/overview（15min 缓存）
 * 布局：健康/iFund 摘要 → 域分组（14 域，每域表行状态） → 自动化任务 → 权限缺口
 * 状态灯：ok 绿 / stale 黄 / missing 红 / empty 灰 / unknown 灰
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var $ = FD.$, el = FD.el, api = FD.api;
  var showLoading = FD.showLoading, showError = FD.showError;

  var POLL_MS = 60000;
  var API_TIMEOUT = 30000;
  var _pollTimer = null;
  var _visHandler = null;
  var _loadSeq = 0;
  var _data = null;

  function dash(v) { return (v == null || v === '') ? '—' : String(v); }

  function fmtNum(v) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    if (n >= 10000) return (n / 10000).toFixed(1) + '万';
    return n.toLocaleString('en-US');
  }

  function fmtDate(s) {
    if (!s) return '—';
    var t = String(s).replace(/[-: ]/g, '').slice(0, 14);
    if (/^\d{8}$/.test(t)) return t.slice(0, 4) + '-' + t.slice(4, 6) + '-' + t.slice(6, 8);
    if (/^\d{14}$/.test(t)) {
      return t.slice(0, 4) + '-' + t.slice(4, 6) + '-' + t.slice(6, 8) + ' ' +
        t.slice(8, 10) + ':' + t.slice(10, 12);
    }
    if (/^\d{4}$/.test(t)) return t;
    return dash(s);
  }

  function fmtTsOrDate(s) {
    if (s == null || s === '') return '—';
    if (/^\d{10}$/.test(String(s)) && Number(s) > 1e9) {
      var d = new Date(Number(s) * 1000);
      var p = function (x) { return x < 10 ? '0' + x : String(x); };
      return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' +
        p(d.getHours()) + ':' + p(d.getMinutes());
    }
    return fmtDate(s);
  }

  var STATUS_META = {
    ok: { cls: 'ok', label: '正常' },
    stale: { cls: 'stale', label: '滞后' },
    missing: { cls: 'missing', label: '缺失' },
    empty: { cls: 'empty', label: '空表' },
    unknown: { cls: 'unknown', label: '未知' },
  };

  function statusDot(st, label) {
    var info = STATUS_META[st] || STATUS_META.unknown;
    var dot = document.createElement('span');
    dot.className = 'db-dot db-dot-' + info.cls;
    dot.textContent = '●';
    var txt = document.createElement('span');
    txt.className = 'db-status-txt';
    txt.textContent = label || info.label;
    var wrap = document.createElement('span');
    wrap.className = 'db-status';
    wrap.appendChild(dot);
    wrap.appendChild(txt);
    return wrap;
  }

  function ensureStyles() {
    if (document.getElementById('db-style')) return;
    var css = [
      '.db-board{display:flex;flex-direction:column;gap:14px;padding:4px 2px;font-size:13px;color:var(--text)}',
      '.db-summary{display:flex;flex-wrap:wrap;gap:10px}',
      '.db-kpi{background:var(--bg-card);border:1px solid var(--border-soft);border-radius:8px;padding:8px 14px;min-width:120px}',
      '.db-kpi .k{color:var(--text-muted);font-size:11px;margin-bottom:3px}',
      '.db-kpi .v{font-size:17px;font-weight:700;color:var(--text);font-family:var(--font-mono,Menlo,Consolas,monospace)}',
      '.db-kpi .v.good{color:var(--success)}.db-kpi .v.warn{color:var(--warning)}.db-kpi .v.bad{color:var(--danger)}',
      '.db-domain{background:var(--bg-card);border:1px solid var(--border-soft);border-radius:10px;padding:12px 14px}',
      '.db-domain-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:8px}',
      '.db-domain-title{font-size:14px;color:var(--text);font-weight:600}',
      '.db-domain-count{font-size:12px;color:var(--text-muted)}',
      '.db-row{display:flex;align-items:center;gap:10px;padding:6px 4px;border-bottom:1px dashed var(--border-soft)}',
      '.db-row:last-child{border-bottom:none}',
      '.db-name{width:190px;flex:0 0 190px;font-weight:600;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.db-sub{color:var(--text-muted);font-size:12px}',
      '.db-num{width:80px;flex:0 0 80px;text-align:right;color:var(--text-soft);font-family:var(--font-mono,Menlo,Consolas,monospace)}',
      '.db-date{width:142px;flex:0 0 142px;text-align:right;color:var(--text-muted);font-family:var(--font-mono,Menlo,Consolas,monospace);font-size:12px}',
      '.db-lag{width:86px;flex:0 0 86px;text-align:right;color:var(--warning);font-size:12px}',
      '.db-status{width:86px;flex:0 0 86px;text-align:center}',
      '.db-dot{font-size:10px;margin-right:4px;vertical-align:1px}',
      '.db-dot-ok{color:var(--success)}.db-dot-stale{color:var(--warning)}.db-dot-missing{color:var(--danger)}.db-dot-empty{color:var(--text-muted)}.db-dot-unknown{color:var(--text-muted)}',
      '.db-status-txt{font-size:12px;color:var(--text-soft)}',
      '.db-bar{height:8px;background:var(--bg-subtle);border-radius:4px;overflow:hidden;margin-top:8px}',
      '.db-bar>i{display:block;height:100%;background:var(--accent);border-radius:4px}',
      '.db-tasks{max-height:260px;overflow:auto}',
      '.db-task{font-size:12px;color:var(--text-muted);padding:5px 0;border-bottom:1px dashed var(--border-soft);display:flex;gap:8px}',
      '.db-task:last-child{border-bottom:none}',
      '.db-task .t{flex:0 0 220px;color:var(--text);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.db-task .c{flex:0 0 120px;font-family:var(--font-mono,Menlo,Consolas,monospace)}',
      '.db-task .s{flex:0 0 70px;text-align:center}',
      '.db-task .st-ok{color:var(--success)}.db-task .st-bad{color:var(--danger)}.db-task .st-pause{color:var(--warning)}',
      '.db-perm{font-size:12px;color:var(--text-muted);padding:4px 0;border-bottom:1px dashed var(--border-soft)}',
      '.db-perm:last-child{border-bottom:none}',
      '.db-perm b{color:var(--text-soft)}',
      '.db-meta{color:var(--text-muted);font-size:12px}',
      '.db-refresh-btn{background:var(--bg-subtle);border:1px solid var(--border);color:var(--text-soft);border-radius:6px;padding:3px 12px;font-size:12px;cursor:pointer}',
      '.db-refresh-btn:hover{background:var(--bg-hover)}',
    ].join('\n');
    var style = document.createElement('style');
    style.id = 'db-style';
    style.textContent = css;
    document.head.appendChild(style);
  }

  function renderSummary(root, data) {
    var h = data.health || {};
    var it = data.ifund || {};
    var sec = el('div', { className: 'db-summary' });
    var total = data.table_total || 0;
    var bad = 0;
    (data.domains || []).forEach(function (d) { bad += d.missing + d.stale; });
    var kpis = [
      { k: '数据表', v: total, c: '' },
      { k: '异常（缺失+滞后）', v: bad, c: bad ? 'bad' : 'good' },
      { k: '端点可用率', v: h.ok_ratio != null ? Math.round(h.ok_ratio * 100) + '%' : '—', c: h.ok_ratio >= 0.8 ? 'good' : (h.ok_ratio >= 0.5 ? 'warn' : 'bad') },
      { k: '5xx 上游', v: dash(h.http_5xx), c: h.http_5xx ? 'bad' : 'good' },
      { k: 'iFund 基金数', v: fmtNum(it.funds), c: '' },
      { k: 'iFund 净值日', v: fmtDate(it.fund_nav_latest), c: '' },
    ];
    kpis.forEach(function (k) {
      sec.appendChild(el('div', { className: 'db-kpi' },
        el('div', { className: 'k' }, k.k),
        el('div', { className: 'v' + (k.c ? ' ' + k.c : '') }, k.v)));
    });
    root.appendChild(sec);
  }

  function renderDomain(root, dom) {
    var sec = el('div', { className: 'db-domain' });
    var head = el('div', { className: 'db-domain-head' });
    head.appendChild(el('span', { className: 'db-domain-title' },
      (dom.icon || '') + ' ' + dom.label + ' · ' + dom.total + ' 表'));
    var cnt = el('span', { className: 'db-domain-count' }, '');
    var parts = [];
    if (dom.ok) parts.push(dom.ok + ' 正常');
    if (dom.stale) parts.push(dom.stale + ' 滞后');
    if (dom.missing) parts.push(dom.missing + ' 缺失');
    cnt.textContent = parts.join(' / ');
    head.appendChild(cnt);
    sec.appendChild(head);
    var box = el('div', { className: 'db-rows' });
    (dom.sources || []).forEach(function (s) {
      var row = el('div', { className: 'db-row' });
      row.appendChild(el('span', { className: 'db-name' },
        s.table + (s.time_col ? '' : '')));
      row.appendChild(el('span', { className: 'db-sub' }, s.time_col || '无时间列'));
      row.appendChild(el('span', { className: 'db-num' }, fmtNum(s.rows)));
      row.appendChild(el('span', { className: 'db-date' }, fmtDate(s.date_max)));
      var lag = el('span', { className: 'db-lag' }, '');
      if (s.lag_days != null && s.status === 'stale') lag.textContent = '滞后 ' + s.lag_days + ' 天';
      if (s.lag_days != null && s.status === 'missing') lag.textContent = '滞后 ' + s.lag_days + ' 天';
      row.appendChild(lag);
      row.appendChild(statusDot(s.status, s.label || null));
      box.appendChild(row);
    });
    sec.appendChild(box);
    root.appendChild(sec);
  }

  function renderTasks(root, tasks) {
    if (!tasks || !tasks.length) return;
    var sec = el('div', { className: 'db-domain' });
    sec.appendChild(el('div', { className: 'db-domain-head' },
      el('span', { className: 'db-domain-title' }, '⚙️ 自动化任务 · ' + tasks.length),
      el('span', { className: 'db-domain-count' }, '')));
    var box = el('div', { className: 'db-tasks' });
    tasks.forEach(function (t) {
      var rowEl = el('div', { className: 'db-task' });
      rowEl.appendChild(el('span', { className: 't' }, t.label || t.source_id));
      rowEl.appendChild(el('span', { className: 'c' }, t.cron_expr || '—'));
      var s = el('span', { className: 's ' + (t.status === 'enabled' ? 'st-ok' : (t.status === 'paused' ? 'st-pause' : 'st-bad')) },
        t.status === 'enabled' ? '启用' : (t.status === 'paused' ? '停用' : dash(t.last_status)));
      rowEl.appendChild(s);
      rowEl.appendChild(el('span', { className: 'db-sub' },
        t.last_run ? '上次 ' + fmtDate(t.last_run) : '未执行'));
      box.appendChild(rowEl);
    });
    sec.appendChild(box);
    root.appendChild(sec);
  }

  function renderPerms(root, perms) {
    if (!perms || !perms.length) return;
    var sec = el('div', { className: 'db-domain' });
    sec.appendChild(el('div', { className: 'db-domain-head' },
      el('span', { className: 'db-domain-title' }, '🔑 数据源权限缺口 · ' + perms.length),
      el('span', { className: 'db-domain-count' }, 'Tushare token 升级后自动缓解')));
    var box = el('div', { className: 'db-perms' });
    perms.forEach(function (p) {
      var line = el('div', { className: 'db-perm' });
      line.appendChild(el('b', {}, p.api + ' '));
      line.appendChild(document.createTextNode(p.note || ''));
      box.appendChild(line);
    });
    sec.appendChild(box);
    root.appendChild(sec);
  }

  function renderBoard(root, data) {
    root.innerHTML = '';
    var board = el('div', { className: 'db-board' });
    renderSummary(board, data);
    (data.domains || []).forEach(function (d) { renderDomain(board, d); });
    renderTasks(board, data.tasks);
    renderPerms(board, data.permissions);
    root.appendChild(board);
  }

  function syncPoll() {
    var page = document.getElementById('page-data-board');
    if (_pollTimer) { clearInterval(_pollTimer); _pollTimer = null; }
    if (!page || !page.offsetParent) return;
    _pollTimer = setInterval(function () { loadBoard(false); }, POLL_MS);
  }

  function bindVisibility() {
    var page = document.getElementById('page-data-board');
    if (!page || _visHandler) return;
    _visHandler = function () {
      if (document.visibilityState === 'visible') {
        loadBoard(false);
        syncPoll();
      } else if (_pollTimer) {
        clearInterval(_pollTimer);
        _pollTimer = null;
      }
    };
    document.addEventListener('visibilitychange', _visHandler);
  }

  function bindRefresh() {
    var btn = document.getElementById('data-board-refresh-btn');
    if (btn && !btn.dataset.bound) {
      btn.addEventListener('click', function () { loadBoard(true); });
      btn.dataset.bound = '1';
    }
  }

  async function loadBoard(showSpin) {
    var root = document.getElementById('data-board-root');
    if (!root) return;
    var seq = ++_loadSeq;
    if (showSpin && !_data) showLoading(root);
    var meta = document.getElementById('data-board-meta');
    if (meta && _data) meta.textContent = '刷新中…';
    try {
      var data = await api('composite/data-board/overview', { timeoutMs: API_TIMEOUT });
      if (seq !== _loadSeq) return;
      if (!data || data.success === false) {
        if (!_data) showError(root, '数据大盘暂不可用：' + ((data && (data.error || data.detail)) || '上游失败'));
        return;
      }
      _data = data;
      renderBoard(root, _data);
      if (meta) meta.textContent = '刷新于 ' + (data.generated_at || '—') +
        (data.benchmark_date ? ' · 基准日 ' + fmtDate(data.benchmark_date) : '');
    } catch (err) {
      if (seq !== _loadSeq) return;
      console.error('[data-board] load error:', err);
      if (!_data) showError(root, '加载失败：' + ((err && err.message) || '请稍后重试'));
    }
    syncPoll();
  }

  function init() {
    ensureStyles();
    bindRefresh();
    bindVisibility();
    var meta = document.getElementById('data-board-meta');
    if (meta && !_data) meta.textContent = '加载中…';
    loadBoard(true);
    return function cleanupDataBoard() {
      if (_pollTimer) { clearInterval(_pollTimer); _pollTimer = null; }
      if (_visHandler) { document.removeEventListener('visibilitychange', _visHandler); _visHandler = null; }
    };
  }

  FD.registerPage('data-board', init);
})();
