/**
 * fin-data 系统管理页
 */
(function () {
  var FD = window.FD;
  var $ = FD.$, el = FD.el, api = FD.api;
  var formatTime = FD.formatTime, formatPercent = FD.formatPercent, formatPctValue = FD.formatPctValue;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;
  var renderTable = FD.renderTable;

  var activeTab = 'cron';

  function init() {
    loadHealth();
    bindTabs();
    loadCronTasks();
  }

  /* ---- 健康状态 ---- */

  async function loadHealth() {
    var container = $('system-health');
    if (!container) return;
    showLoading(container);
    try {
      var data = await api('/health');
      container.innerHTML = '';

      var apiOk = data.status === 'ok' || data.status === 'healthy';
      var dbStatus = data.database || data.db || {};
      var dbOk = dbStatus.status === 'ok' || dbStatus === 'ok' || dbStatus.connected === true;
      var uptime = data.uptime || data.started_at || '--';

      container.append(
        el('div', { className: 'stat-card' },
          el('div', { className: 'stat-card-label' }, 'API 状态'),
          el('div', {
            className: 'stat-card-value',
            style: { color: apiOk ? 'var(--success, #27ae60)' : 'var(--danger, #e74c3c)' },
          }, apiOk ? 'OK' : 'Error'),
        ),
        el('div', { className: 'stat-card' },
          el('div', { className: 'stat-card-label' }, '数据库状态'),
          el('div', {
            className: 'stat-card-value',
            style: { color: dbOk ? 'var(--success, #27ae60)' : 'var(--danger, #e74c3c)' },
          }, dbOk ? 'OK' : 'Error'),
        ),
        el('div', { className: 'stat-card' },
          el('div', { className: 'stat-card-label' }, '启动时间'),
          el('div', { className: 'stat-card-value', style: { fontSize: '14px' } },
            typeof uptime === 'string' && uptime !== '--' ? formatTime(uptime) : String(uptime)),
        ),
      );
    } catch (err) {
      console.error('[system] health error:', err);
      container.innerHTML = '';
      showEmpty(container, '健康状态获取失败');
    }
  }

  /* ---- Tab 切换 ---- */

  function bindTabs() {
    var tabsEl = $('system-tabs');
    if (!tabsEl) return;
    tabsEl.addEventListener('click', function (e) {
      var btn = e.target.closest('.tab-item');
      if (!btn || !btn.dataset.tab) return;
      tabsEl.querySelectorAll('.tab-item').forEach(function (t) { t.classList.remove('active'); });
      btn.classList.add('active');
      activeTab = btn.dataset.tab;
      switchTab(activeTab);
    });
  }

  function switchTab(tab) {
    if (tab === 'cron') loadCronTasks();
    else if (tab === 'kline') loadKlineTop('consecutive');
  }

  /* ---- 定时任务 ---- */

  async function loadCronTasks() {
    var content = $('system-content');
    if (!content) return;
    showLoading(content);
    try {
      var data = await api('cron/tasks');
      var items = data.tasks || data.items || data || [];

      renderTable(content, [
        { key: 'category', label: '分类', width: '80px' },
        { key: 'label', label: '标签', width: '120px' },
        { key: 'cron_expr', label: 'cron 表达式', width: '120px', render: function (v) { return v || '--'; } },
        {
          key: 'enabled', label: '启用', width: '60px', align: 'center',
          render: function (v) {
            return el('span', {
              style: { color: v ? 'var(--success, #27ae60)' : 'var(--text-muted, #999)' },
            }, v ? '✓' : '✗');
          },
        },
        {
          key: 'last_status', label: '上次状态', width: '80px',
          render: function (v) {
            if (!v) return '--';
            var color = v === 'success' || v === 'ok' ? 'var(--success, #27ae60)' : 'var(--danger, #e74c3c)';
            return el('span', { style: { color: color } }, v);
          },
        },
        { key: 'last_run_at', label: '上次执行', width: '140px', render: function (v) { return v ? formatTime(v) : '--'; } },
        {
          key: '_action', label: '', width: '70px',
          render: function (_, row) {
            var btn = el('button', { className: 'btn btn-secondary btn-sm' }, '执行');
            btn.addEventListener('click', function (e) {
              e.stopPropagation();
              runCronTask(row.id || row.task_id, btn);
            });
            return btn;
          },
        },
      ], items, { emptyText: '暂无定时任务' });
    } catch (err) {
      console.error('[system] cron error:', err);
      showError(content, '定时任务加载失败：' + err.message);
    }
  }

  async function runCronTask(taskId, btn) {
    if (!taskId) return;
    var origText = btn.textContent;
    btn.textContent = '执行中…';
    btn.disabled = true;
    try {
      await api('cron/tasks/' + encodeURIComponent(taskId) + '/run', { method: 'POST' });
      btn.textContent = '已执行';
      setTimeout(function () { loadCronTasks(); }, 1500);
    } catch (err) {
      console.error('[system] run task error:', err);
      btn.textContent = '失败';
      setTimeout(function () {
        btn.textContent = origText;
        btn.disabled = false;
      }, 2000);
    }
  }

  /* ---- 红K线排行 ---- */

  var currentKlineSort = 'consecutive';

  async function loadKlineTop(sortBy) {
    currentKlineSort = sortBy || currentKlineSort;
    var content = $('system-content');
    if (!content) return;

    content.innerHTML = '';

    var toolbar = el('div', { style: { display: 'flex', gap: '8px', marginBottom: '12px', flexWrap: 'wrap' } });
    var sortOptions = [
      { key: 'consecutive', label: '连续红K' },
      { key: 'red_count', label: '30日红K' },
      { key: 'change_pct', label: '30日涨幅' },
    ];
    sortOptions.forEach(function (opt) {
      var btn = el('button', {
        className: 'btn ' + (currentKlineSort === opt.key ? 'btn-primary' : 'btn-secondary'),
      }, opt.label);
      btn.addEventListener('click', function () { loadKlineTop(opt.key); });
      toolbar.append(btn);
    });
    content.append(toolbar);

    var tableContainer = el('div', {});
    content.append(tableContainer);
    showLoading(tableContainer);

    try {
      var data = await api('kline/top?by=' + encodeURIComponent(currentKlineSort) + '&limit=30');
      var items = data.items || data || [];

      renderTable(tableContainer, [
        { key: 'code', label: '代码', width: '80px' },
        { key: 'name', label: '名称', width: '80px' },
        { key: 'consecutive_red_days', label: '连续红K', align: 'right', width: '80px' },
        { key: 'red_days_in_period', label: '30日红K', align: 'right', width: '80px' },
        {
          key: 'period_change_pct', label: '30日涨幅%', align: 'right', width: '90px',
          render: function (v) {
            // period_change_pct 已经是百分比（如 17.34 表示 17.34%），不要再乘 100
            var p = formatPctValue(v);
            return el('span', { className: p.className }, p.text);
          },
        },
        { key: 'latest_price', label: '最新价', align: 'right', width: '80px', render: function (v) { return v != null ? Number(v).toFixed(2) : '-'; } },
      ], items, { emptyText: '暂无红K线数据' });
    } catch (err) {
      console.error('[system] kline error:', err);
      showError(tableContainer, '红K线数据加载失败：' + err.message);
    }
  }

  FD.registerPage('system', init);
})();
