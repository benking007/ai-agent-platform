/**
 * fin-data 数据大盘 v2 — 全部离线数据完整性监控
 * 后端：dashboard /api/quality/overview（质量聚合）+ 旧 data-board 快照
 * 布局：质量摘要 → 域质量矩阵 → 异常/失败队列/告警 → 原有库表与任务视图
 * 旧视图保留：库表最新日期、missing/stale、cron 状态、权限缺口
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

  function fmtRows(source) {
    var value = fmtNum(source && source.rows);
    return source && source.rows_approx && value !== '—' ? '≈' + value : value;
  }

  function runStatusMeta(value) {
    var status = String(value || '').toLowerCase();
    if (status === 'failed' || status === 'fail' || status === 'error' || status === 'timeout') {
      return { cls: 'st-bad', label: '失败', failed: true };
    }
    if (status === 'running' || status === 'active' || status === 'queued' || status === 'pending') {
      return { cls: 'st-run', label: '运行中', failed: false };
    }
    if (status === 'success' || status === 'done' || status === 'ok' || status === 'passed') {
      return { cls: 'st-ok', label: '成功', failed: false };
    }
    return { cls: 'st-empty', label: '未执行', failed: false };
  }

  function scheduleLabel(value) {
    var labels = { enabled: '调度启用', paused: '调度停用', registered: '已登记', active: '活跃' };
    return labels[String(value || '').toLowerCase()] || dash(value);
  }

  function fmtDate(s) {
    if (!s) return '—';
    var t = String(s).replace(/[-: T]/g, '').slice(0, 14);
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
    warn: { cls: 'warn', label: '注意' },
    critical: { cls: 'critical', label: '严重' },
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
      '.db-row.db-compat{opacity:.82;background:var(--bg-subtle)}',
      '.db-name{width:190px;flex:0 0 190px;font-weight:600;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.db-sub{color:var(--text-muted);font-size:12px}',
      '.db-num{width:80px;flex:0 0 80px;text-align:right;color:var(--text-soft);font-family:var(--font-mono,Menlo,Consolas,monospace)}',
      '.db-date{width:142px;flex:0 0 142px;text-align:right;color:var(--text-muted);font-family:var(--font-mono,Menlo,Consolas,monospace);font-size:12px}',
      '.db-lag{width:86px;flex:0 0 86px;text-align:right;color:var(--warning);font-size:12px}',
      '.db-status{width:86px;flex:0 0 86px;text-align:center}',
      '.db-dot{font-size:10px;margin-right:4px;vertical-align:1px}',
      '.db-dot-ok{color:var(--success)}.db-dot-stale{color:var(--warning)}.db-dot-missing{color:var(--danger)}.db-dot-empty{color:var(--text-muted)}.db-dot-unknown{color:var(--text-muted)}',
      '.db-dot-warn{color:var(--warning)}.db-dot-critical{color:var(--danger)}',
      '.db-status-txt{font-size:12px;color:var(--text-soft)}',
      '.db-life{min-width:180px;flex:1;color:var(--text-muted);font-size:11px}',
      '.db-compat-details{margin-top:8px;border-top:1px solid var(--border-soft);padding-top:8px}',
      '.db-compat-details>summary{cursor:pointer;color:var(--text-muted);font-size:12px;font-weight:600}',
      '.db-bar{height:8px;background:var(--bg-subtle);border-radius:4px;overflow:hidden;margin-top:8px}',
      '.db-bar>i{display:block;height:100%;background:var(--accent);border-radius:4px}',
      '.db-tasks{max-height:260px;overflow:auto}',
      '.db-task{font-size:12px;color:var(--text-muted);padding:5px 0;border-bottom:1px dashed var(--border-soft);display:flex;gap:8px}',
      '.db-task:last-child{border-bottom:none}',
      '.db-task .t{flex:0 0 220px;color:var(--text);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.db-task .c{flex:0 0 120px;font-family:var(--font-mono,Menlo,Consolas,monospace)}',
      '.db-task .s{flex:0 0 70px;text-align:center}',
      '.db-task .sched{flex:0 0 76px;text-align:center;color:var(--text-muted)}',
      '.db-task.is-failed{background:color-mix(in srgb,var(--danger) 7%,transparent)}',
      '.db-task .st-ok{color:var(--success)}.db-task .st-bad{color:var(--danger);font-weight:700}.db-task .st-pause{color:var(--warning)}',
      '.db-task .st-run{color:var(--accent)}.db-task .st-empty{color:var(--text-muted)}',
      '.db-failed-tasks{max-height:320px;overflow:auto}',
      '.db-perm{font-size:12px;color:var(--text-muted);padding:4px 0;border-bottom:1px dashed var(--border-soft)}',
      '.db-perm:last-child{border-bottom:none}',
      '.db-perm b{color:var(--text-soft)}',
      '.db-meta{color:var(--text-muted);font-size:12px}',
      '.db-refresh-btn{background:var(--bg-subtle);border:1px solid var(--border);color:var(--text-soft);border-radius:6px;padding:3px 12px;font-size:12px;cursor:pointer}',
      '.db-refresh-btn:hover{background:var(--bg-hover)}',
      '.db-quality-headline{display:flex;align-items:center;gap:10px;flex-wrap:wrap}',
      '.db-quality-state{font-size:12px;padding:3px 8px;border-radius:999px;background:var(--bg-subtle);border:1px solid var(--border-soft)}',
      '.db-quality-state.ok{color:var(--success)}.db-quality-state.warn{color:var(--warning)}.db-quality-state.critical{color:var(--danger)}.db-quality-state.unknown{color:var(--text-muted)}',
      '.db-q-scroll{overflow-x:auto}',
      '.db-q-table{width:100%;min-width:1040px;border-collapse:collapse;font-size:12px}',
      '.db-q-table th{color:var(--text-muted);font-weight:500;text-align:center;padding:7px 6px;border-bottom:1px solid var(--border)}',
      '.db-q-table th:first-child,.db-q-table td:first-child{text-align:left}',
      '.db-q-table td{padding:8px 6px;border-bottom:1px dashed var(--border-soft);vertical-align:middle;text-align:center}',
      '.db-q-table tr:last-child td{border-bottom:none}',
      '.db-q-domain{font-weight:600;color:var(--text);white-space:nowrap}',
      '.db-q-cell{white-space:nowrap}.db-q-cell .db-status{width:auto;display:inline-flex;align-items:center;justify-content:center}',
      '.db-q-value{display:block;color:var(--text-muted);font-size:11px;margin-top:2px}',
      '.db-q-missing{color:var(--text-muted);font-size:11px}',
      '.db-exception{border-bottom:1px dashed var(--border-soft);padding:7px 0}',
      '.db-exception:last-child{border-bottom:none}',
      '.db-exception summary{cursor:pointer;list-style:none;display:flex;align-items:center;gap:8px}',
      '.db-exception summary::-webkit-details-marker{display:none}',
      '.db-exception summary:before{content:"▸";color:var(--text-muted);font-size:11px}',
      '.db-exception[open] summary:before{content:"▾"}',
      '.db-exception-title{font-weight:600;color:var(--text);flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.db-exception-reason{color:var(--text-muted);font-size:12px;padding:6px 26px 3px}',
      '.db-evidence{margin:4px 26px 3px;padding:7px 9px;background:var(--bg-subtle);border-radius:6px;color:var(--text-soft);font:11px/1.5 var(--font-mono,Menlo,Consolas,monospace);white-space:pre-wrap;overflow:auto;max-height:180px}',
      '.db-exception-meta{display:flex;gap:14px;flex-wrap:wrap;padding:3px 26px;color:var(--text-muted);font-size:11px}',
      '.db-queue-row,.db-alert-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:7px 0;border-bottom:1px dashed var(--border-soft)}',
      '.db-queue-row:last-child,.db-alert-row:last-child{border-bottom:none}',
      '.db-queue-count{font:600 13px var(--font-mono,Menlo,Consolas,monospace);color:var(--text);min-width:42px}',
      '.db-queue-main,.db-alert-main{flex:1;min-width:180px;color:var(--text)}',
      '.db-queue-reason,.db-alert-detail{color:var(--text-muted);font-size:12px}',
      '.db-alert-event{font-size:11px;color:var(--text-muted);min-width:52px;text-align:center}',
      '.db-legacy-details>summary{cursor:pointer;color:var(--text-soft);font-weight:600;padding:2px 0 8px}',
      '.db-legacy-details>summary::marker{color:var(--text-muted)}',
      '@media (max-width:700px){.db-name{width:130px;flex-basis:130px}.db-date{width:120px;flex-basis:120px}.db-quality-headline{align-items:flex-start}}',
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
    var compatibilityTotal = data.compatibility_total || 0;
    var bad = 0;
    (data.domains || []).forEach(function (d) { bad += d.missing + d.stale; });
    var kpis = [
      { k: '数据表', v: total, c: '' },
      { k: '兼容资产（不计健康）', v: compatibilityTotal, c: '' },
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

  function appendSourceRow(box, source, compatibility) {
    var row = el('div', { className: 'db-row' + (compatibility ? ' db-compat' : '') });
    row.appendChild(el('span', { className: 'db-name', title: source.table || '' }, source.table || '—'));
    var timeInfo = source.time_col || '无时间列';
    if (source.report_period_max) timeInfo += ' · 报告期 ' + fmtDate(source.report_period_max);
    row.appendChild(el('span', { className: 'db-sub' }, timeInfo));
    row.appendChild(el('span', { className: 'db-num' }, fmtRows(source)));
    row.appendChild(el('span', { className: 'db-date' },
      (source.announcement_date_max ? '公告 ' : '') + fmtDate(source.date_max)));
    var lag = el('span', { className: 'db-lag' }, '');
    if (source.lag_days != null && (source.status === 'stale' || source.status === 'missing')) {
      lag.textContent = '滞后 ' + source.lag_days + ' 天';
    }
    row.appendChild(lag);
    row.appendChild(statusDot(source.status, source.label || null));
    if (compatibility) {
      row.appendChild(el('span', { className: 'db-life' },
        (source.lifecycle === 'frozen' ? '冻结' : '遗留') + ' · ' +
        (source.lifecycle_reason || '兼容保留，不计入健康统计')));
    }
    box.appendChild(row);
  }

  function renderDomain(root, dom) {
    var sec = el('div', { className: 'db-domain' });
    var head = el('div', { className: 'db-domain-head' });
    var compatibility = dom.compatibility_sources || [];
    head.appendChild(el('span', { className: 'db-domain-title' },
      (dom.icon || '') + ' ' + dom.label + ' · ' + dom.total + ' 健康资产'));
    var cnt = el('span', { className: 'db-domain-count' }, '');
    var parts = [];
    if (dom.ok) parts.push(dom.ok + ' 正常');
    if (dom.stale) parts.push(dom.stale + ' 滞后');
    if (dom.missing) parts.push(dom.missing + ' 缺失');
    if (compatibility.length) parts.push(compatibility.length + ' 兼容');
    cnt.textContent = parts.join(' / ');
    head.appendChild(cnt);
    sec.appendChild(head);
    var box = el('div', { className: 'db-rows' });
    (dom.sources || []).forEach(function (source) { appendSourceRow(box, source, false); });
    sec.appendChild(box);
    if (compatibility.length) {
      var details = el('details', { className: 'db-compat-details' });
      details.appendChild(el('summary', {}, '兼容资产 · ' + compatibility.length + '（不计健康）'));
      var compatibilityBox = el('div', { className: 'db-rows' });
      compatibility.forEach(function (source) { appendSourceRow(compatibilityBox, source, true); });
      details.appendChild(compatibilityBox);
      sec.appendChild(details);
    }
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
      var run = runStatusMeta(t.last_run_status || t.last_status);
      var rowEl = el('div', { className: 'db-task' + (run.failed ? ' is-failed' : '') });
      rowEl.appendChild(el('span', { className: 't' }, t.label || t.source_id));
      rowEl.appendChild(el('span', { className: 'c' }, t.cron_expr || '—'));
      rowEl.appendChild(el('span', { className: 's ' + run.cls }, run.label));
      rowEl.appendChild(el('span', {
        className: 'sched ' + (t.schedule_state === 'paused' ? 'st-pause' : ''),
      }, scheduleLabel(t.schedule_state || t.status)));
      rowEl.appendChild(el('span', { className: 'db-sub' },
        t.last_run ? '上次 ' + fmtDate(t.last_run) : '未执行'));
      box.appendChild(rowEl);
    });
    sec.appendChild(box);
    root.appendChild(sec);
  }

  function renderFailedTasks(root, failedTasks) {
    if (!failedTasks || !failedTasks.length) return;
    var sec = el('div', { className: 'db-domain' });
    sec.appendChild(el('div', { className: 'db-domain-head' },
      el('span', { className: 'db-domain-title' }, '🚨 失败任务 · ' + failedTasks.length),
      el('span', { className: 'db-domain-count' }, 'cron 最近失败 + ops_jobs 失败记录')));
    var box = el('div', { className: 'db-failed-tasks' });
    failedTasks.forEach(function (task) {
      var active = task.active_failure !== false;
      var row = el('div', { className: 'db-task' + (active ? ' is-failed' : '') });
      row.appendChild(el('span', { className: 't' }, task.task_label || task.source_id || task.id));
      row.appendChild(el('span', { className: 'c' }, task.task_source === 'ops_job' ? 'ops_jobs' : 'cron'));
      row.appendChild(el('span', { className: 's ' + (active ? 'st-bad' : 'st-pause') },
        active ? '失败' : '历史失败'));
      row.appendChild(el('span', { className: 'db-sub' }, '上次 ' + fmtTsOrDate(task.last_run)));
      row.appendChild(el('span', { className: 'db-sub' }, '失败于 ' + fmtTsOrDate(task.failed_at)));
      box.appendChild(row);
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

  function qualityStatus(st) {
    return (st === 'ok' || st === 'warn' || st === 'critical' || st === 'unknown') ? st : 'unknown';
  }

  function metricText(metric) {
    if (!metric || metric.value == null || metric.value === '') return '—';
    var value = metric.value;
    var unit = metric.unit || '';
    if (unit === 'percent' || unit === 'percent_200' || unit === 'percent_missing') return value + '%';
    if (unit === 'days_lag') return value + '天';
    if (unit === 'seconds_old') return fmtNum(value) + '秒';
    if (unit === 'ms' || unit === 'ms_total') return value + 'ms';
    if (unit === 'rows_observed' || unit === 'funds') return fmtNum(value);
    if (unit === 'score') return value + '分';
    return fmtNum(value);
  }

  function metricCell(metric) {
    var status = qualityStatus(metric && metric.status);
    var cell = el('td', { className: 'db-q-cell' });
    cell.appendChild(statusDot(status));
    cell.appendChild(el('span', { className: 'db-q-value' }, metricText(metric)));
    return cell;
  }

  function renderQualitySummary(root, data) {
    var summary = data.summary || {};
    var queue = data.failure_queue || {};
    var alerts = data.alerts || [];
    var state = qualityStatus(summary.status);
    var sec = el('div', { className: 'db-summary' });
    var kpis = [
      { k: '统一质量状态', v: STATUS_META[state].label, c: state },
      { k: '质量域', v: dash(summary.domain_total), c: '' },
      { k: '数据集', v: dash(summary.dataset_total), c: '' },
      { k: '严重', v: dash(summary.critical), c: summary.critical ? 'bad' : 'good' },
      { k: '注意', v: dash(summary.warn), c: summary.warn ? 'warn' : 'good' },
      { k: '未知', v: dash(summary.unknown), c: summary.unknown ? 'warn' : 'good' },
      { k: '失败队列', v: dash(queue.total), c: queue.total ? 'bad' : 'good' },
      { k: '告警历史', v: alerts.length, c: '' },
    ];
    kpis.forEach(function (k) {
      sec.appendChild(el('div', { className: 'db-kpi' },
        el('div', { className: 'k' }, k.k),
        el('div', { className: 'v' + (k.c ? ' ' + k.c : '') }, k.v)));
    });
    root.appendChild(sec);
  }

  function renderQualityMatrix(root, data) {
    var domains = data.domains || [];
    var dimensions = data.dimensions || ['coverage', 'latency', 'freshness', 'completeness', 'format', 'consistency', 'continuity', 'failure_queue'];
    var labels = {
      coverage: '覆盖', latency: '延迟', freshness: '新鲜度', completeness: '完整性',
      format: '格式', consistency: '一致性', continuity: '连续性', failure_queue: '失败队列',
    };
    var sec = el('div', { className: 'db-domain' });
    var head = el('div', { className: 'db-domain-head' });
    head.appendChild(el('span', { className: 'db-domain-title' }, '🧭 域质量矩阵'));
    head.appendChild(el('span', { className: 'db-domain-count' }, '未知维度不计为正常'));
    sec.appendChild(head);
    var scroll = el('div', { className: 'db-q-scroll' });
    var table = el('table', { className: 'db-q-table' });
    var tr = el('tr');
    tr.appendChild(el('th', {}, '域'));
    tr.appendChild(el('th', {}, '总状态'));
    dimensions.forEach(function (dimension) { tr.appendChild(el('th', {}, labels[dimension] || dimension)); });
    table.appendChild(el('thead', {}, tr));
    var body = el('tbody');
    domains.forEach(function (domain) {
      var row = el('tr');
      var title = el('td', { className: 'db-q-domain' }, (domain.icon || '') + ' ' + (domain.label || domain.key));
      title.appendChild(el('span', { className: 'db-q-missing' }, ' · ' + dash(domain.dataset_count) + ' 个数据集'));
      row.appendChild(title);
      row.appendChild(el('td', {}, statusDot(qualityStatus(domain.status))));
      dimensions.forEach(function (dimension) { row.appendChild(metricCell((domain.metrics || {})[dimension])); });
      body.appendChild(row);
    });
    table.appendChild(body);
    scroll.appendChild(table);
    sec.appendChild(scroll);
    root.appendChild(sec);
  }

  function evidenceText(evidence) {
    if (!evidence || !evidence.length) return '暂无结构化证据';
    try { return JSON.stringify(evidence, null, 2); } catch (e) { return String(evidence); }
  }

  function renderQualityExceptions(root, data) {
    var exceptions = data.exceptions || [];
    var sec = el('div', { className: 'db-domain' });
    var head = el('div', { className: 'db-domain-head' });
    head.appendChild(el('span', { className: 'db-domain-title' }, '⚠️ 异常列表'));
    head.appendChild(el('span', { className: 'db-domain-count' }, exceptions.length ? '点击展开证据' : '当前无可行动异常'));
    sec.appendChild(head);
    if (!exceptions.length) {
      sec.appendChild(el('div', { className: 'db-meta' }, '质量巡检与失败队列均未发现可行动异常。'));
      root.appendChild(sec);
      return;
    }
    exceptions.forEach(function (item, index) {
      var details = el('details', { className: 'db-exception', open: index === 0 && qualityStatus(item.status) === 'critical' });
      var summary = el('summary');
      summary.appendChild(statusDot(qualityStatus(item.status)));
      summary.appendChild(el('span', { className: 'db-exception-title' }, item.label || item.dataset || item.id || '质量异常'));
      summary.appendChild(el('span', { className: 'db-sub' }, item.domain || ''));
      details.appendChild(summary);
      details.appendChild(el('div', { className: 'db-exception-reason' }, item.reason || '未提供原因'));
      details.appendChild(el('pre', { className: 'db-evidence' }, evidenceText(item.evidence)));
      var age = item.report_age_seconds == null ? '—' : fmtNum(item.report_age_seconds) + ' 秒';
      details.appendChild(el('div', { className: 'db-exception-meta' },
        '数据截至: ' + fmtTsOrDate(item.as_of),
        '报告年龄: ' + age,
        '来源: ' + (item.source || '—')));
      if (item.unknown_dimensions && item.unknown_dimensions.length) {
        details.appendChild(el('div', { className: 'db-exception-meta' }, '未接入维度: ' + item.unknown_dimensions.join('、')));
      }
      sec.appendChild(details);
    });
    root.appendChild(sec);
  }

  function renderFailureQueue(root, data) {
    var queue = data.failure_queue || {};
    var sec = el('div', { className: 'db-domain' });
    var head = el('div', { className: 'db-domain-head' });
    head.appendChild(el('span', { className: 'db-domain-title' }, '🧱 失败队列积压'));
    head.appendChild(el('span', { className: 'db-domain-count' },
      (queue.total || 0) + ' 项 · ' + (STATUS_META[qualityStatus(queue.status)] || STATUS_META.unknown).label));
    sec.appendChild(head);
    var entries = queue.items || [];
    if (!entries.length) {
      sec.appendChild(el('div', { className: 'db-meta' }, '暂无失败队列积压。'));
    } else {
      entries.forEach(function (item) {
        var row = el('div', { className: 'db-queue-row' });
        row.appendChild(statusDot(qualityStatus(item.status)));
        row.appendChild(el('span', { className: 'db-queue-count' }, '×' + dash(item.count)));
        row.appendChild(el('span', { className: 'db-queue-main' }, item.dataset || item.id || '失败项'));
        row.appendChild(el('span', { className: 'db-queue-reason' }, item.reason || ''));
        row.appendChild(el('span', { className: 'db-sub' }, item.as_of ? '截至 ' + fmtTsOrDate(item.as_of) : ''));
        sec.appendChild(row);
      });
    }
    root.appendChild(sec);
  }

  function renderQualityAlerts(root, data) {
    var alerts = data.alerts || [];
    var sec = el('div', { className: 'db-domain' });
    var head = el('div', { className: 'db-domain-head' });
    head.appendChild(el('span', { className: 'db-domain-title' }, '🔔 质量告警历史'));
    head.appendChild(el('span', { className: 'db-domain-count' }, alerts.length + ' 条'));
    sec.appendChild(head);
    if (!alerts.length) {
      sec.appendChild(el('div', { className: 'db-meta' }, '暂无质量告警历史。'));
    } else {
      alerts.forEach(function (item) {
        var event = item.event || 'alert';
        var status = event === 'recovered' ? 'ok' : qualityStatus(item.status || item.level);
        var row = el('div', { className: 'db-alert-row' });
        row.appendChild(statusDot(status));
        row.appendChild(el('span', { className: 'db-alert-event' }, event === 'recovered' ? '恢复' : (event === 'changed' ? '变化' : '告警')));
        row.appendChild(el('span', { className: 'db-alert-main' }, item.title || item.dataset || '质量告警'));
        row.appendChild(el('span', { className: 'db-alert-detail' }, item.detail || ''));
        row.appendChild(el('span', { className: 'db-sub' }, fmtTsOrDate(item.time)));
        sec.appendChild(row);
      });
    }
    root.appendChild(sec);
  }

  function renderLegacyBoard(root, data) {
    var legacy = data.legacy || {};
    var details = el('details', { className: 'db-legacy-details', open: true });
    details.appendChild(el('summary', {}, '📚 原有库表健康视图（保留）'));
    var content = el('div', { className: 'db-board' });
    renderSummary(content, legacy);
    (legacy.domains || []).forEach(function (domain) { renderDomain(content, domain); });
    renderTasks(content, legacy.tasks);
    renderFailedTasks(content, data.failed_tasks || legacy.failed_tasks);
    renderPerms(content, legacy.permissions);
    details.appendChild(content);
    root.appendChild(details);
  }

  function renderBoard(root, data) {
    root.innerHTML = '';
    var board = el('div', { className: 'db-board' });
    if (data && data.protocol_version === 'quality-overview.v1') {
      renderQualitySummary(board, data);
      renderQualityMatrix(board, data);
      renderQualityExceptions(board, data);
      renderFailureQueue(board, data);
      renderQualityAlerts(board, data);
      renderLegacyBoard(board, data);
    } else {
      renderSummary(board, data);
      (data.domains || []).forEach(function (d) { renderDomain(board, d); });
      renderTasks(board, data.tasks);
      renderFailedTasks(board, data.failed_tasks);
      renderPerms(board, data.permissions);
    }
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

  async function fetchQualityOverview() {
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, API_TIMEOUT);
    try {
      var resp = await fetch('/api/quality/overview', {
        credentials: 'include',
        headers: { 'Accept': 'application/json' },
        signal: controller.signal,
      });
      if (!resp.ok) {
        var body = '';
        try { body = await resp.text(); } catch (e) { /* ignore */ }
        throw new Error('质量聚合 API ' + resp.status + (body ? ': ' + body.slice(0, 120) : ''));
      }
      return await resp.json();
    } finally {
      clearTimeout(timer);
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
      var data;
      var qualityLoaded = true;
      try {
        data = await fetchQualityOverview();
      } catch (qualityErr) {
        // Older deployments can still render the original board while the
        // dashboard service is being upgraded.
        qualityLoaded = false;
        data = await api('composite/data-board/overview', { timeoutMs: API_TIMEOUT });
      }
      if (seq !== _loadSeq) return;
      if (!data || data.success === false) {
        if (!_data) showError(root, '数据大盘暂不可用：' + ((data && (data.error || data.detail)) || '上游失败'));
        return;
      }
      _data = data;
      renderBoard(root, _data);
      if (meta) meta.textContent = (qualityLoaded ? '刷新于 ' : '旧视图 · 刷新于 ') + (data.generated_at || '—') +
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
