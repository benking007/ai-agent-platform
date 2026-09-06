/**
 * fin-data 任务管理页：ops.jobs 列表 / 操作 + 质量巡检概览。
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var $ = FD.$, el = FD.el, api = FD.api, apiAdmin = FD.apiAdmin || FD.api;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;
  var renderTable = FD.renderTable, formatTime = FD.formatTime, mountOverlay = FD.mountOverlay;

  var pollTimer = null;
  var currentJobId = null;

  var TYPE_LABELS = {
    full_build: '全量构建',
    incremental: '增量补全',
    backfill: '回填',
    refresh: '刷新',
  };
  var STATUS_LABELS = {
    pending: '等待中',
    running: '运行中',
    paused: '已暂停',
    done: '已完成',
    failed: '失败',
    cancelled: '已取消',
  };
  function typeLabel(t) { return TYPE_LABELS[t] || t || '--'; }
  function statusLabel(s) { return STATUS_LABELS[s] || s || '--'; }

  function getJobsAntd() {
    try {
      var rt = (window.FD && window.FD.antd) || window.__FD_ANTD || {};
      var React = rt.React || window.React;
      var ReactDOM = rt.ReactDOM || window.ReactDOM;
      var antd = rt.antd || window.antd;
      if (React && ReactDOM && antd
        && typeof React.createElement === 'function'
        && typeof ReactDOM.createRoot === 'function') {
        return { React: React, ReactDOM: ReactDOM, antd: antd };
      }
    } catch (err) { /* vendor 未就绪则走原生回退 */ }
    return null;
  }

  function jobsAntdTheme(antdLib) {
    var dark = document.documentElement.getAttribute('data-theme') === 'dark';
    var algorithm = antdLib.theme
      ? (dark ? antdLib.theme.darkAlgorithm : antdLib.theme.defaultAlgorithm)
      : undefined;
    return {
      locale: (antdLib.locales && antdLib.locales.zh_CN) || undefined,
      theme: algorithm ? { algorithm: algorithm } : undefined,
    };
  }

  function statusTagColor(s) {
    if (s === 'done') return 'success';
    if (s === 'failed') return 'error';
    if (s === 'running') return 'processing';
    if (s === 'paused') return 'warning';
    if (s === 'cancelled') return 'default';
    if (s === 'pending') return 'blue';
    return 'default';
  }

  function typeTagColor(t) {
    if (t === 'full_build') return 'purple';
    if (t === 'incremental') return 'cyan';
    if (t === 'backfill') return 'geekblue';
    if (t === 'refresh') return 'orange';
    return 'default';
  }

  function renderTypeCell(v) {
    var label = typeLabel(v);
    try {
      var rt = getJobsAntd();
      if (rt && rt.antd.Tag) {
        return rt.React.createElement(rt.antd.Tag, { color: typeTagColor(v) }, label);
      }
    } catch (err) { /* 回退纯文本 */ }
    return label;
  }

  function renderStatusCell(v) {
    var label = statusLabel(v);
    try {
      var rt = getJobsAntd();
      if (rt && rt.antd.Tag) {
        return rt.React.createElement(rt.antd.Tag, { color: statusTagColor(v) }, label);
      }
    } catch (err) { /* 回退纯文本 */ }
    return label;
  }

  function ensureJobsHost(hostId, childId) {
    var host = $(hostId);
    if (host) return host;
    var child = $(childId);
    if (!child || !child.parentNode) return null;
    var wrap = document.createElement('span');
    wrap.id = hostId;
    child.parentNode.insertBefore(wrap, child);
    wrap.appendChild(child);
    return wrap;
  }

  function mountJobsAntdSelect(hostId, selectId, options, width) {
    var rt = getJobsAntd();
    var Select = rt && rt.antd.Select;
    var host = ensureJobsHost(hostId, selectId);
    var native = $(selectId);
    if (!rt || !Select || !host || !native) {
      if (window.console) console.warn('[jobs] mountJobsAntdSelect skip', hostId, { rt: !!rt, Select: !!Select, host: !!host, native: !!native });
      return false;
    }
    if (host.dataset.antdMounted === '1') return true;
    try {
      native.style.display = 'none';
      var mount = document.createElement('div');
      mount.style.display = 'inline-block';
      host.appendChild(mount);
      var root = rt.ReactDOM.createRoot(mount);
      host.__fdAntdRoot = root;
      var h = rt.React.createElement;
      function paint(value) {
        root.render(h(rt.antd.ConfigProvider, jobsAntdTheme(rt.antd),
          h(Select, {
            allowClear: true,
            placeholder: native.options && native.options[0] ? native.options[0].text : '全部',
            style: { width: width || 140 },
            value: value || undefined,
            options: options,
            onChange: function (next) {
              native.value = next || '';
              paint(next || '');
              loadJobs();
            },
          })
        ));
      }
      host.__fdAntdPaintSelect = function () { paint(native.value); };
      host.dataset.fdJobsHost = '1';
      paint(native.value);
      host.dataset.antdMounted = '1';
      return true;
    } catch (err) {
      native.style.display = '';
      if (window.console) console.warn('[jobs] antd Select fallback:', err);
      return false;
    }
  }

  function mountJobsAntdRefresh() {
    var rt = getJobsAntd();
    var Button = rt && rt.antd.Button;
    var host = ensureJobsHost('jobs-refresh-host', 'jobs-refresh-btn');
    var native = $('jobs-refresh-btn');
    if (!rt || !Button || !host || !native) return false;
    if (host.dataset.antdMounted === '1') return true;
    try {
      native.style.display = 'none';
      var mount = document.createElement('span');
      host.insertBefore(mount, native);
      var root = rt.ReactDOM.createRoot(mount);
      host.__fdAntdRoot = root;
      var h = rt.React.createElement;
      function paintRefresh() {
        root.render(h(rt.antd.ConfigProvider, jobsAntdTheme(rt.antd),
          h(Button, {
            size: 'small',
            onClick: function () {
              loadQuality();
              loadJobs();
            },
          }, '刷新')
        ));
      }
      host.__fdAntdPaintRefresh = paintRefresh;
      host.dataset.fdJobsHost = '1';
      paintRefresh();
      host.dataset.antdMounted = '1';
      return true;
    } catch (err) {
      native.style.display = '';
      if (window.console) console.warn('[jobs] antd Button fallback:', err);
      return false;
    }
  }

  function mountJobsAntdControls() {
    try {
      mountJobsAntdSelect('jobs-filter-status-host', 'jobs-filter-status', [
        { value: 'pending', label: '等待中' },
        { value: 'running', label: '运行中' },
        { value: 'paused', label: '已暂停' },
        { value: 'done', label: '已完成' },
        { value: 'failed', label: '失败' },
        { value: 'cancelled', label: '已取消' },
      ], 140);
      mountJobsAntdSelect('jobs-filter-type-host', 'jobs-filter-type', [
        { value: 'backfill', label: '回填' },
        { value: 'incremental', label: '增量补全' },
        { value: 'full_build', label: '全量构建' },
        { value: 'refresh', label: '刷新' },
      ], 140);
      mountJobsAntdRefresh();
    } catch (err) {
      if (window.console) console.warn('[jobs] antd controls fallback:', err);
    }
  }

  function ensurePage() {
    var root = document.querySelector('.fd-scope') || document;
    var existing = root.querySelector('#page-jobs') || root.querySelector('#fd-page-jobs');
    if (existing) return existing;
    var container = root.querySelector('.page-container');
    if (!container) return null;
    var section = el('section', { id: 'page-jobs', className: 'page' });
    section.innerHTML =
      '<div class="page-header">' +
        '<h3>任务管理</h3>' +
        '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-left:auto">' +
          '<span id="jobs-refresh-host">' +
            '<button class="btn btn-secondary btn-sm" id="jobs-refresh-btn">刷新</button>' +
          '</span>' +
          '<button class="btn btn-secondary btn-sm" id="jobs-run-quality-btn">跑巡检</button>' +
          '<button class="btn btn-primary btn-sm" id="jobs-new-backfill-btn">新建回填</button>' +
        '</div>' +
      '</div>' +
      '<div class="stat-grid" id="jobs-quality-overview"></div>' +
      '<div class="card" style="margin-top:12px">' +
        '<div class="form-row" style="gap:8px;margin-bottom:12px;flex-wrap:wrap">' +
          '<span id="jobs-filter-status-host">' +
            '<select id="jobs-filter-status" class="form-input" style="width:140px">' +
              '<option value="">全部状态</option>' +
              '<option value="pending">等待中</option>' +
              '<option value="running">运行中</option>' +
              '<option value="paused">已暂停</option>' +
              '<option value="done">已完成</option>' +
              '<option value="failed">失败</option>' +
              '<option value="cancelled">已取消</option>' +
            '</select>' +
          '</span>' +
          '<span id="jobs-filter-type-host">' +
            '<select id="jobs-filter-type" class="form-input" style="width:140px">' +
              '<option value="">全部类型</option>' +
              '<option value="backfill">回填</option>' +
              '<option value="incremental">增量补全</option>' +
              '<option value="full_build">全量构建</option>' +
              '<option value="refresh">刷新</option>' +
            '</select>' +
          '</span>' +
        '</div>' +
        '<div id="jobs-list"></div>' +
      '</div>';
    container.appendChild(section);
    return section;
  }

  function init() {
    ensurePage();
    bindOnce();
    loadQuality();
    loadJobs();
    startPoll();
    window.addEventListener('fd-theme-change', jobsThemeRepaint);
    return cleanup;
  }

  function jobsThemeRepaint() {
    // 主题切换联动：重渲 Select/Button（antd root 不在挂载层管理内）
    Array.prototype.forEach.call(document.querySelectorAll('[data-fd-jobs-host]'), function (host) {
      try {
        if (typeof host.__fdAntdPaintSelect === 'function') host.__fdAntdPaintSelect();
        if (typeof host.__fdAntdPaintRefresh === 'function') host.__fdAntdPaintRefresh();
      } catch (err) { /* ignore */ }
    });
  }

  function cleanup() {
    window.removeEventListener('fd-theme-change', jobsThemeRepaint);
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPoll() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(function () {
      var page = document.querySelector('#page-jobs.page-active, #fd-page-jobs.page-active');
      if (!page) return;
      loadJobs({ silent: true });
      loadQuality({ silent: true });
    }, 15000);
  }

  function bindOnce() {
    var refresh = $('jobs-refresh-btn');
    var runQ = $('jobs-run-quality-btn');
    var createBtn = $('jobs-new-backfill-btn');
    var st = $('jobs-filter-status');
    var tp = $('jobs-filter-type');
    if (refresh && !refresh.dataset.bound) {
      refresh.dataset.bound = '1';
      refresh.addEventListener('click', function () {
        loadQuality();
        loadJobs();
      });
    }
    if (runQ && !runQ.dataset.bound) {
      runQ.dataset.bound = '1';
      runQ.addEventListener('click', runQuality);
    }
    if (createBtn && !createBtn.dataset.bound) {
      createBtn.dataset.bound = '1';
      createBtn.addEventListener('click', showCreateForm);
    }
    if (st && !st.dataset.bound) {
      st.dataset.bound = '1';
      st.addEventListener('change', function () { loadJobs(); });
    }
    if (tp && !tp.dataset.bound) {
      tp.dataset.bound = '1';
      tp.addEventListener('change', function () { loadJobs(); });
    }
    mountJobsAntdControls();
  }

  function resultClass(result) {
    if (result === 'pass') return 'text-up';
    if (result === 'fail') return 'text-down';
    return '';
  }

  async function loadQuality(opts) {
    var box = $('jobs-quality-overview');
    if (!box) return;
    if (!opts || !opts.silent) showLoading(box);
    try {
      var data = await api('quality/report');
      var dims = (data && data.dimensions) || {};
      var keys = ['coverage', 'freshness', 'completeness', 'consistency', 'interruption'];
      var labels = {
        coverage: '覆盖率',
        freshness: '时效',
        completeness: '完整性',
        consistency: '一致性',
        interruption: '中断',
      };
      box.innerHTML = '';
      keys.forEach(function (k) {
        var d = dims[k];
        var score = d && d.score != null ? Number(d.score).toFixed(1) : '--';
        var st = d && d.result ? d.result : 'n/a';
        box.append(
          el('div', { className: 'stat-card' },
            el('div', { className: 'stat-card-label' }, labels[k] || k),
            el('div', { className: 'stat-card-value ' + resultClass(st) }, String(score)),
            el('div', { className: 'stat-card-change' }, st),
          ),
        );
      });
    } catch (err) {
      if (opts && opts.silent) return;
      console.error('[jobs] quality report error:', err);
      box.innerHTML = '';
      showEmpty(box, '巡检报告暂不可用');
    }
  }

  async function runQuality() {
    var btn = $('jobs-run-quality-btn');
    var orig = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '巡检中…'; }
    try {
      await apiAdmin('quality/run', { method: 'POST', timeoutMs: 60000 });
      await loadQuality();
      await loadJobs();
    } catch (err) {
      alert('巡检失败：' + (err && err.message ? err.message : err));
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = orig || '跑巡检'; }
    }
  }

  function progressBar(job) {
    var pct = Number(job.progress || 0);
    if (!Number.isFinite(pct)) pct = 0;
    var done = job.done != null ? job.done : '';
    var total = job.total != null ? job.total : '';
    var label = (done !== '' && total !== '') ? (done + '/' + total) : (pct + '%');
    var bar = el('div', { className: 'progress', title: label },
      el('div', {
        className: 'progress-bar' + (job.status === 'failed' ? ' danger' : job.status === 'done' ? ' success' : ''),
        style: { width: Math.max(0, Math.min(100, pct)) + '%' },
      }),
    );
    return el('div', {}, bar, el('div', { className: 'text-muted', style: { fontSize: '12px', marginTop: '4px' } }, label));
  }

  async function loadJobs(opts) {
    var box = $('jobs-list');
    if (!box) return;
    if (!opts || !opts.silent) showLoading(box);
    var st = $('jobs-filter-status');
    var tp = $('jobs-filter-type');
    var qs = ['page=1', 'page_size=50'];
    if (st && st.value) qs.push('status=' + encodeURIComponent(st.value));
    if (tp && tp.value) qs.push('type=' + encodeURIComponent(tp.value));
    try {
      var data = await api('jobs?' + qs.join('&'));
      var items = (data && data.items) || [];
      renderTable(box, [
        { key: 'id', label: 'ID', width: '70px' },
        {
          key: 'type', label: '类型', width: '90px',
          render: function (v) { return renderTypeCell(v); },
        },
        { key: 'scope', label: '范围', width: '110px' },
        {
          key: 'status', label: '状态', width: '90px',
          render: function (v) { return renderStatusCell(v); },
        },
        {
          key: 'progress', label: '进度', width: '140px',
          render: function (_v, row) { return progressBar(row); },
        },
        {
          key: 'updated_at', label: '更新', width: '150px',
          render: function (v, row) { return formatTime(v || row.heartbeat_at || row.created_at); },
        },
        {
          key: 'id', label: '操作', width: '220px',
          render: function (_v, row) { return actionButtons(row); },
        },
      ], items, {
        emptyText: '暂无任务',
        onRowClick: function (row) { openDetail(row.id); },
      });
    } catch (err) {
      if (opts && opts.silent) return;
      console.error('[jobs] list error:', err);
      showError(box, '任务列表加载失败：' + err.message);
    }
  }

  function actionButtons(job) {
    var wrap = el('div', { style: { display: 'flex', gap: '4px', flexWrap: 'wrap' } });
    function add(label, act, enabled) {
      var btn = el('button', {
        className: 'btn btn-secondary btn-sm',
        type: 'button',
        disabled: !enabled,
      }, label);
      btn.addEventListener('click', function (e) {
        e.stopPropagation();
        if (!enabled) return;
        doAction(job.id, act);
      });
      wrap.append(btn);
    }
    add('暂停', 'pause', job.status === 'pending' || job.status === 'running');
    add('继续', 'resume', job.status === 'paused');
    add('重试', 'retry', job.status === 'failed');
    add('取消', 'cancel', job.status === 'pending' || job.status === 'running' || job.status === 'paused');
    return wrap;
  }

  async function doAction(jobId, act) {
    try {
      await apiAdmin('jobs/' + jobId + '/' + act, { method: 'POST' });
      await loadJobs();
      if (currentJobId === jobId) openDetail(jobId);
    } catch (err) {
      alert(act + ' 失败：' + (err && err.message ? err.message : err));
    }
  }

  function closeModal() {
    var node = document.querySelector('.fd-jobs-modal-backdrop');
    if (node) node.remove();
    currentJobId = null;
  }

  function showModal(title, bodyNode, footerNodes) {
    closeModal();
    var backdrop = el('div', { className: 'modal-backdrop show fd-jobs-modal-backdrop' });
    var modal = el('div', { className: 'modal', style: { maxWidth: '720px', width: '92%' } });
    var head = el('div', { className: 'modal-header', style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '12px' } },
      el('h4', { style: { margin: 0 } }, title),
      el('button', { className: 'btn btn-icon', type: 'button', onclick: closeModal }, '×'),
    );
    modal.append(head, bodyNode);
    if (footerNodes) {
      var foot = el('div', { style: { display: 'flex', gap: '8px', justifyContent: 'flex-end', marginTop: '12px' } });
      footerNodes.forEach(function (n) { foot.append(n); });
      modal.append(foot);
    }
    backdrop.append(modal);
    backdrop.addEventListener('click', function (e) {
      if (e.target === backdrop) closeModal();
    });
    mountOverlay(backdrop);
    return backdrop;
  }

  async function openDetail(jobId) {
    currentJobId = jobId;
    var body = el('div', {}, el('div', { className: 'text-muted' }, '加载中…'));
    showModal('任务 #' + jobId, body);
    try {
      var job = await api('jobs/' + jobId);
      var logs = await api('jobs/' + jobId + '/logs?limit=80');
      body.innerHTML = '';
      body.append(
        el('div', { className: 'text-muted', style: { marginBottom: '8px' } },
          typeLabel(job.type) + ' / ' + (job.scope || '') + ' · ' + statusLabel(job.status) +
          (job.error ? ' · ' + job.error : ''),
        ),
        progressBar(job),
      );
      var steps = job.steps || [];
      if (steps.length) {
        body.append(el('h4', { className: 'card-title', style: { marginTop: '12px' } }, '步骤'));
        steps.forEach(function (s) {
          body.append(el('div', { className: 'text-muted' },
            (s.step_name || '') + ' · ' + (s.status || '') + ' · ' + (s.progress || 0) + '%',
          ));
        });
      }
      body.append(el('h4', { className: 'card-title', style: { marginTop: '12px' } }, '日志'));
      var logBox = el('pre', {
        style: {
          maxHeight: '240px', overflow: 'auto', fontSize: '12px',
          background: 'var(--bg-hover)', padding: '8px', borderRadius: '6px',
        },
      });
      var items = (logs && logs.logs) || [];
      logBox.textContent = items.map(function (l) {
        return '[' + (l.created_at || '') + '] ' + (l.level || '') + ' ' + (l.message || '');
      }).join('\n') || '暂无日志';
      body.append(logBox);
    } catch (err) {
      body.innerHTML = '';
      showError(body, '详情加载失败：' + err.message);
    }
  }

  function showCreateForm() {
    var ts = el('input', { className: 'form-input', placeholder: 'ts_code 可选，如 600519.SH' });
    var start = el('input', { className: 'form-input', type: 'date' });
    var end = el('input', { className: 'form-input', type: 'date' });
    var today = FD.todayStr ? FD.todayStr() : new Date().toISOString().slice(0, 10);
    end.value = today;
    var d = new Date();
    d.setDate(d.getDate() - 7);
    start.value = d.toISOString().slice(0, 10);
    var form = el('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px' } },
      el('label', {}, '标的 ts_code（空=全市场）'), ts,
      el('label', {}, '开始日期'), start,
      el('label', {}, '结束日期'), end,
    );
    var ok = el('button', { className: 'btn btn-primary', type: 'button' }, '创建');
    var cancel = el('button', { className: 'btn btn-secondary', type: 'button' }, '取消');
    cancel.addEventListener('click', closeModal);
    ok.addEventListener('click', async function () {
      if (!start.value || !end.value) {
        alert('请填写起止日期');
        return;
      }
      var params = { start_date: start.value, end_date: end.value };
      if (ts.value.trim()) params.ts_code = ts.value.trim();
      try {
        await apiAdmin('jobs', {
          method: 'POST',
          body: JSON.stringify({ type: 'backfill', scope: 'daily_kline', params: params }),
        });
        closeModal();
        loadJobs();
      } catch (err) {
        alert('创建失败：' + (err && err.message ? err.message : err));
      }
    });
    showModal('新建回填', form, [cancel, ok]);
  }

  FD.registerPage('jobs', init);
})();
