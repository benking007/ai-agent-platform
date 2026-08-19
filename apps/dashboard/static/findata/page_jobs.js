/**
 * fin-data 任务管理页：ops.jobs 列表 / 操作 + 质量巡检概览。
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var $ = FD.$, el = FD.el, api = FD.api;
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
          '<button class="btn btn-secondary btn-sm" id="jobs-refresh-btn">刷新</button>' +
          '<button class="btn btn-secondary btn-sm" id="jobs-run-quality-btn">跑巡检</button>' +
          '<button class="btn btn-primary btn-sm" id="jobs-new-backfill-btn">新建回填</button>' +
        '</div>' +
      '</div>' +
      '<div class="stat-grid" id="jobs-quality-overview"></div>' +
      '<div class="card" style="margin-top:12px">' +
        '<div class="form-row" style="gap:8px;margin-bottom:12px;flex-wrap:wrap">' +
          '<select id="jobs-filter-status" class="form-input" style="width:140px">' +
            '<option value="">全部状态</option>' +
            '<option value="pending">等待中</option>' +
            '<option value="running">运行中</option>' +
            '<option value="paused">已暂停</option>' +
            '<option value="done">已完成</option>' +
            '<option value="failed">失败</option>' +
            '<option value="cancelled">已取消</option>' +
          '</select>' +
          '<select id="jobs-filter-type" class="form-input" style="width:140px">' +
            '<option value="">全部类型</option>' +
            '<option value="backfill">回填</option>' +
            '<option value="incremental">增量补全</option>' +
            '<option value="full_build">全量构建</option>' +
            '<option value="refresh">刷新</option>' +
          '</select>' +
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
    return cleanup;
  }

  function cleanup() {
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
      await api('quality/run', { method: 'POST', timeoutMs: 60000 });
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
          render: function (v) { return typeLabel(v); },
        },
        { key: 'scope', label: '范围', width: '110px' },
        {
          key: 'status', label: '状态', width: '90px',
          render: function (v) { return statusLabel(v); },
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
      await api('jobs/' + jobId + '/' + act, { method: 'POST' });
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
        await api('jobs', {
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
