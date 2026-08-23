/**
 * fin-data 系统管理页
 * 功能：系统健康、定时任务全功能管理（新增/编辑/执行/日志/启用停用/删除）、红K线排行
 */
(function () {
  var FD = window.FD;
  var $ = FD.$, el = FD.el, api = FD.api, apiAdmin = FD.apiAdmin;
  var formatTime = FD.formatTime, formatPctValue = FD.formatPctValue;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;
  var renderTable = FD.renderTable;

  var activeTab = 'cron';
  var cronTasks = [];
  var sourceNames = {};
  var observabilityTimer = null;
  var observabilityController = null;
  var observabilityRequestSeq = 0;
  var observabilityActive = false;

  function init() {
    loadHealth();
    bindMirrorRefresh();
    bindUsageStatsRefresh();
    startObservabilityRefresh();
    loadMirrorStats();
    bindTabs();
    loadSources().then(function () {
      renderCronPanel();
      loadCronTasks();
    });
    return cleanupSystem;
  }

  function cleanupSystem() {
    cleanupObservabilityRefresh();
  }

  function startObservabilityRefresh() {
    cleanupObservabilityRefresh();
    observabilityActive = true;
    loadObservabilityPanels({ showLoading: true }).finally(scheduleObservabilityRefresh);
  }

  function cleanupObservabilityRefresh() {
    observabilityActive = false;
    if (observabilityTimer) {
      clearTimeout(observabilityTimer);
      observabilityTimer = null;
    }
    observabilityRequestSeq += 1;
    if (observabilityController) {
      observabilityController.abort();
      observabilityController = null;
    }
  }

  function scheduleObservabilityRefresh() {
    if (!observabilityActive) return;
    observabilityTimer = setTimeout(function () {
      observabilityTimer = null;
      loadObservabilityPanels({ showLoading: false }).finally(scheduleObservabilityRefresh);
    }, 30 * 1000);
  }

  async function loadObservabilityPanels(options) {
    options = options || {};
    if (observabilityController) observabilityController.abort();
    observabilityController = new AbortController();
    var seq = ++observabilityRequestSeq;
    await Promise.allSettled([
      loadAspdHealth(options, observabilityController.signal, seq),
      loadAspdSourcesHealth(options, observabilityController.signal, seq),
      loadUsageStats(options, observabilityController.signal, seq),
    ]);
    if (seq === observabilityRequestSeq) observabilityController = null;
  }

  /* ===================================================================
   * ASPD 上游健康（A 股直连数据源，2026-06 接入）
   * ================================================================= */

  function aspdStatusColor(status) {
    if (status === 'ok') return 'var(--success)';
    if (status === 'fail') return 'var(--danger)';
    return 'var(--text-muted)';
  }

  function aspdFormatAge(sec) {
    if (sec == null) return '--';
    if (sec < 60) return Math.round(sec) + 's';
    if (sec < 3600) return Math.round(sec / 60) + 'min';
    return Math.round(sec / 3600) + 'h';
  }

  async function loadAspdHealth(options, signal, seq) {
    options = options || {};
    var container = $('aspd-health-content');
    if (!container) return;
    if (options.showLoading !== false) showLoading(container);
    try {
      // /aspd/health 是 ASPD 子模块的健康端点（被动观察，不主动探活）
      var data = await api('/aspd/health', { signal: signal, timeoutMs: 12000 });
      if (seq && seq !== observabilityRequestSeq) return;
      var sources = (data && data.sources) || {};
      var keys = Object.keys(sources).sort();
      if (!keys.length) {
        showEmpty(container, '暂无 ASPD 调用记录');
        return;
      }
      var rows = keys.map(function (k) {
        var v = sources[k] || {};
        var details = [];
        if (v.latency_ms != null) details.push(v.latency_ms + 'ms');
        if (v.last_status_code != null) details.push('code=' + v.last_status_code);
        if (v.count != null) details.push('count=' + v.count);
        if (v.last_op) details.push(v.last_op);
        if (v.reconnected) details.push('reconnected');
        var errCell = v.status === 'fail'
          ? String(v.last_error || '').slice(0, 80)
          : '';
        return {
          source: k,
          status: v.status || '?',
          age: aspdFormatAge(v.age_seconds),
          detail: details.join(' / ') || '--',
          err: errCell,
        };
      });

      container.innerHTML = '';
      var table = el('table', { className: 'data-table aspd-health-table' });
      var thead = el('thead', {}, el('tr', {},
        el('th', {}, '上游 Source'),
        el('th', {}, '状态'),
        el('th', {}, '距上次'),
        el('th', {}, '详情'),
        el('th', {}, '最后错误'),
      ));
      var tbody = el('tbody', {});
      rows.forEach(function (r) {
        tbody.append(el('tr', {},
          el('td', {}, r.source),
          el('td', { style: { color: aspdStatusColor(r.status), fontWeight: '600' } }, r.status),
          el('td', {}, r.age),
          el('td', { className: 'text-muted', style: { fontSize: '12px' } }, r.detail),
          el('td', { className: 'text-muted', style: { fontSize: '12px' } }, r.err),
        ));
      });
      table.append(thead, tbody);
      container.append(table);

      // note 行：解释 source_count 是被动观察的
      if (data && data.note) {
        container.append(el('div', { className: 'text-muted', style: { fontSize: '12px', marginTop: '8px' } },
          data.note));
      }
    } catch (err) {
      if (seq && seq !== observabilityRequestSeq) return;
      console.error('[system] aspd health error:', err);
      container.innerHTML = '';
      showError(container, 'ASPD 健康面板获取失败');
    }
  }

  async function loadAspdSourcesHealth(options, signal, seq) {
    options = options || {};
    var container = $('aspd-sources-health-content');
    if (!container) return;
    if (options.showLoading !== false) showLoading(container);
    try {
      var data = await api('/aspd/sources', { signal: signal, timeoutMs: 12000 });
      if (seq && seq !== observabilityRequestSeq) return;
      var endpoints = (data && data.endpoints) || [];
      if (!endpoints.length) {
        showEmpty(container, '暂无 ASPD source 元数据');
        return;
      }
      var bySource = {};
      endpoints.forEach(function (row) {
        var key = row.source || 'unknown';
        if (!bySource[key]) bySource[key] = { source: key, count: 0, protocols: {} };
        bySource[key].count += 1;
        var protocol = row.protocol || '-';
        bySource[key].protocols[protocol] = (bySource[key].protocols[protocol] || 0) + 1;
      });
      var rows = Object.keys(bySource).sort().map(function (source) {
        var r = bySource[source];
        return {
          source: source,
          count: r.count,
          protocols: Object.keys(r.protocols).sort().map(function (p) {
            return p + ':' + r.protocols[p];
          }).join(' / '),
        };
      });
      container.innerHTML = '';
      container.append(el('div', {
        className: 'text-muted',
        style: { fontSize: '12px', marginBottom: '10px' },
      }, '共 ' + endpoints.length + ' 个 ASPD 端点；该面板只读 sources 元数据，不主动探活。'));
      var tableWrap = el('div', {});
      container.append(tableWrap);
      renderTable(tableWrap, [
        { key: 'source', label: 'Source' },
        { key: 'count', label: '端点数', align: 'right', width: '90px' },
        { key: 'protocols', label: '协议分布' },
      ], rows, { emptyText: '暂无 ASPD source 元数据' });
    } catch (err) {
      if (seq && seq !== observabilityRequestSeq) return;
      console.error('[system] aspd sources error:', err);
      showError(container, 'ASPD sources 获取失败：' + err.message);
    }
  }

  function bindUsageStatsRefresh() {
    var btn = $('usage-stats-refresh-btn');
    if (!btn || btn.dataset.bound) return;
    btn.addEventListener('click', function () { refreshUsageStats(btn); });
    btn.dataset.bound = '1';
  }

  function refreshUsageStats(btn) {
    if (observabilityTimer) {
      clearTimeout(observabilityTimer);
      observabilityTimer = null;
    }
    loadUsageStats({ showLoading: true, button: btn }).finally(scheduleObservabilityRefresh);
  }

  async function loadUsageStats(options, signal, seq) {
    options = options || {};
    var container = $('usage-stats-content');
    if (!container) return;
    var btn = options.button;
    var origText = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '刷新中…'; }
    if (options.showLoading !== false) showLoading(container);
    try {
      var data = await api('admin/stats/usage', { signal: signal, timeoutMs: 12000 });
      if (seq && seq !== observabilityRequestSeq) return;
      renderUsageStats(container, data || {});
    } catch (err) {
      if (seq && seq !== observabilityRequestSeq) return;
      console.error('[system] usage stats error:', err);
      showError(container, 'API 使用率统计加载失败：' + err.message);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = origText || '刷新'; }
    }
  }

  function renderUsageStats(container, data) {
    container.innerHTML = '';
    var elapsed = Number(data.elapsed_sec) || 0;
    var uniquePaths = Number(data.unique_paths) || 0;
    var totalRequests = Number(data.total_requests) || 0;
    var usagePct = uniquePaths / 281 * 100;
    var grid = el('div', {
      className: 'stat-grid',
      style: { gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', marginBottom: '10px' },
    });
    grid.append(
      statCard('统计窗口', elapsed ? Math.round(elapsed / 60) + ' 分钟' : '--', { fontSize: '18px' }),
      statCard('Unique Paths', String(uniquePaths), { fontSize: '22px' }),
      statCard('总请求', totalRequests.toLocaleString(), { fontSize: '22px' }),
      statCard('全量覆盖', usagePct.toFixed(1) + '%', {
        fontSize: '22px',
        color: usagePct >= 50 ? 'var(--success)' : 'var(--warning)',
      }),
    );
    container.append(grid);
    var rows = data.top_50 || [];
    var tableWrap = el('div', {});
    container.append(tableWrap);
    renderTable(tableWrap, [
      { key: 'path', label: 'Path' },
      { key: 'count', label: '次数', align: 'right', width: '80px' },
      { key: 'rpm', label: 'RPM', align: 'right', width: '80px' },
    ], rows.slice(0, 12), { emptyText: '暂无调用统计' });
  }

  /* ===================================================================
   * 健康状态
   * ================================================================= */

  function statCard(label, value, styleValue) {
    var node = el('div', { className: 'stat-card' },
      el('div', { className: 'stat-card-label' }, label),
      el('div', { className: 'stat-card-value', style: styleValue || {} }, value),
    );
    return node;
  }

  async function loadHealth() {
    var container = $('system-health');
    if (!container) return;
    showLoading(container);
    try {
      var data = await api('/health');

      // /health 实际结构：
      //   { status: "ok"|"degraded", checks: { api, database, startup }, started_at, startup_errors }
      var checks = (data && data.checks) || {};
      var apiOk  = checks.api === true || data.status === 'ok';
      var dbOk   = checks.database === true;
      var startedAt = data && data.started_at ? data.started_at : null;

      container.innerHTML = '';
      container.append(
        statCard('API 状态', apiOk ? 'OK' : 'Error', {
          color: apiOk ? 'var(--success)' : 'var(--danger)',
        }),
        statCard('数据库状态', dbOk ? 'OK' : 'Error', {
          color: dbOk ? 'var(--success)' : 'var(--danger)',
        }),
        statCard('启动时间',
          startedAt ? formatTime(startedAt) : '--',
          { fontSize: '16px' }),
      );

      if (!dbOk && data && data.db_error) {
        container.append(
          el('div', { className: 'state-error', style: { gridColumn: '1 / -1' } },
            'DB: ' + String(data.db_error).slice(0, 240)),
        );
      }
    } catch (err) {
      console.error('[system] health error:', err);
      container.innerHTML = '';
      showError(container, '健康状态获取失败');
    }
  }

  /* ===================================================================
   * Data Mirror 面板
   * ================================================================= */

  function bindMirrorRefresh() {
    var btn = $('mirror-refresh-btn');
    if (!btn || btn.dataset.bound) return;
    btn.addEventListener('click', function () { refreshMirror(btn); });
    btn.dataset.bound = '1';
  }

  async function loadMirrorStats() {
    var container = $('mirror-data-content');
    if (!container) return;
    showLoading(container);
    try {
      var data = await api('mirror/stats', { timeoutMs: 12000 });
      renderMirrorStats(container, data || {});
    } catch (err) {
      console.error('[system] mirror stats error:', err);
      showError(container, 'Data Mirror 统计加载失败：' + err.message);
    }
  }

  function renderMirrorStats(container, data) {
    var tables = data.tables || {};
    var rows = Object.keys(tables).sort().map(function (source) {
      var t = tables[source] || {};
      return {
        source: source,
        table: t.table || '',
        rows: t.rows,
        date_range: (t.date_min || '--') + ' → ' + (t.date_max || '--'),
        uniq_ts_codes: t.uniq_ts_codes,
        last_cached_at: t.last_cached_at,
        error: t.error || '',
      };
    });
    if (!rows.length) {
      showEmpty(container, data.enabled === false ? 'Mirror 未启用' : '暂无 mirror 表统计');
      return;
    }
    renderTable(container, [
      { key: 'source', label: 'Source', width: '130px' },
      { key: 'table', label: '表名', width: '170px' },
      { key: 'rows', label: '行数', align: 'right', width: '90px', render: function (v) {
        return v == null ? '--' : Number(v).toLocaleString();
      } },
      { key: 'date_range', label: '覆盖日期', width: '180px' },
      { key: 'uniq_ts_codes', label: '标的数', align: 'right', width: '80px', render: function (v) {
        return v == null ? '--' : Number(v).toLocaleString();
      } },
      { key: 'last_cached_at', label: '最近缓存', width: '170px', render: function (v) {
        return v ? formatTime(v) : '--';
      } },
      { key: 'error', label: '错误', render: function (v) {
        return v ? el('span', { className: 'text-down' }, String(v).slice(0, 120)) : el('span', { className: 'text-muted' }, '—');
      } },
    ], rows, { emptyText: '暂无 mirror 表统计' });
  }

  async function refreshMirror(btn) {
    var container = $('mirror-data-content');
    if (!container) return;
    var origText = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '刷新中…'; }
    try {
      await apiAdmin('mirror/refresh?backfill_days=1', {
        method: 'POST',
        timeoutMs: 45000,
      });
      await loadMirrorStats();
    } catch (err) {
      if (err.cancelled) return;
      if (err.status === 503) {
        showError(container, (err.body && tryParseError(err.body)) || '服务端未配置管理密码（FIN_DATA_ADMIN_PASSWORD）');
      } else {
        showError(container, '手动刷新失败：' + err.message);
      }
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = origText || '手动刷新'; }
    }
  }

  /* ===================================================================
   * 数据源名字（source_id → 名称）
   * ================================================================= */

  async function loadSources() {
    try {
      var data = await api('sources');
      var arr = (data && data.sources) || [];
      sourceNames = {};
      arr.forEach(function (s) { sourceNames[s.id] = s.name || s.id; });
      // 常用但可能不在 sources 里的定时任务种类也给中文名
      Object.assign(sourceNames, {
        paper_trade_weekly_buy:       '模拟交易 · 每周开仓',
        paper_trade_daily_sell:       '模拟交易 · 每日平仓',
        paper_trade_weekly_snapshot:  '模拟交易 · 每周快照',
        industry_leaders_daily:       '行业龙头 · 每日流水线',
        industry_leaders_weekly:      '行业龙头 · 每周建议',
        stock_tracker_leader_pick:    '龙头选股 · 每日流水',
        redk_weekly_buy:              '红K短波-周三选股',
        redk_daily_check:             '红K短波-每日风控',
        redk_friday_close:            '红K短波-周五清仓',
        health_probe:                 '端点健康探针',
      });
    } catch (err) {
      console.error('[system] load sources error:', err);
      sourceNames = {};
    }
    return sourceNames;
  }

  function sourceName(sourceId) {
    return sourceNames[sourceId] || sourceId || '--';
  }

  /* ===================================================================
   * 顶层 Tab 切换
   * ================================================================= */

  function bindTabs() {
    var tabsEl = $('system-tabs');
    if (!tabsEl) return;
    if (tabsEl.dataset.bound) return;
    tabsEl.addEventListener('click', function (e) {
      var btn = e.target.closest('.tab-item');
      if (!btn || !btn.dataset.tab) return;
      tabsEl.querySelectorAll('.tab-item').forEach(function (t) { t.classList.remove('active'); });
      btn.classList.add('active');
      activeTab = btn.dataset.tab;
      switchTab(activeTab);
    });
    tabsEl.dataset.bound = '1';
  }

  function switchTab(tab) {
    if (tab === 'cron') {
      renderCronPanel();
      ensureCronUnlockThenLoad();
    } else if (tab === 'kline') {
      loadKlineTop(currentKlineSort);
    }
  }

  /* ===================================================================
   * 定时任务 — 毛玻璃密码闸门
   * 服务端现在对所有 /cron/* 都要求 X-Admin-Password，
   * 前端进入面板即用遮罩挡住内容，验证通过后才解锁。
   * ================================================================= */

  function unlockCronPanel() {
    var wrap = $('cron-lock-wrap');
    if (!wrap) return;
    wrap.classList.remove('locked');
    var overlay = wrap.querySelector('.cron-lock-overlay');
    if (overlay) overlay.remove();
  }

  function showCronLock(errorMsg) {
    var wrap = $('cron-lock-wrap');
    if (!wrap) return;
    wrap.classList.add('locked');
    var old = wrap.querySelector('.cron-lock-overlay');
    if (old) old.remove();

    var errBox = el('div', { className: 'cron-lock-err' }, errorMsg || '');
    var input = el('input', {
      type: 'password',
      className: 'form-input',
      placeholder: '管理密码',
      autocomplete: 'current-password',
    });

    var submitBtn = el('button', { className: 'btn btn-primary' }, '解锁');
    var spin = el('span', { className: 'spinner', style: { display: 'none', marginRight: '6px' } });
    submitBtn.prepend(spin);

    async function trySubmit() {
      var pwd = input.value;
      if (!pwd) { errBox.textContent = '请输入密码'; return; }
      errBox.textContent = '';
      submitBtn.disabled = true;
      spin.style.display = 'inline-block';
      try {
        // 试探性调用 GET /cron/tasks 验证密码
        var data = await api('cron/tasks', { headers: { 'X-Admin-Password': pwd } });
        sessionStorage.setItem('fd_admin_pwd', pwd);
        cronTasks = data.tasks || data.items || [];
        unlockCronPanel();
        renderCronRows();
        setCronMessage(cronTasks.length
          ? '共 ' + cronTasks.length + ' 个任务'
          : '暂无任务，点击「新增任务」创建');
      } catch (e) {
        if (e.status === 401) errBox.textContent = '密码错误，请重试';
        else if (e.status === 503) errBox.textContent = (e.body && tryParseError(e.body)) || '服务端未配置管理密码（FIN_DATA_ADMIN_PASSWORD）';
        else errBox.textContent = '验证失败：' + (e.message || '未知错误');
      } finally {
        submitBtn.disabled = false;
        spin.style.display = 'none';
      }
    }

    submitBtn.addEventListener('click', trySubmit);
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); trySubmit(); }
    });

    var overlay = el('div', { className: 'cron-lock-overlay' },
      el('div', { className: 'cron-lock-card' },
        el('h3', {}, '🔒 定时任务受保护'),
        el('p', {},
          '本面板可新增/删除/执行定时任务并查看执行日志，',
          '需要输入管理密码后才能查看与操作。',
        ),
        input,
        errBox,
        el('div', { className: 'cron-lock-actions' }, submitBtn),
      ),
    );
    wrap.append(overlay);
    setTimeout(function () { input.focus(); }, 50);
  }

  function tryParseError(body) {
    try {
      var j = JSON.parse(body);
      return j.detail || j.error || '';
    } catch (_) { return ''; }
  }

  async function ensureCronUnlockThenLoad() {
    // 优先复用 sessionStorage 里已验证通过的密码
    var pwd = sessionStorage.getItem('fd_admin_pwd') || '';
    if (!pwd) { showCronLock(''); return; }
    try {
      var data = await api('cron/tasks', { headers: { 'X-Admin-Password': pwd } });
      cronTasks = data.tasks || data.items || [];
      unlockCronPanel();
      renderCronRows();
      setCronMessage(cronTasks.length
        ? '共 ' + cronTasks.length + ' 个任务'
        : '暂无任务，点击「新增任务」创建');
    } catch (e) {
      if (e.status === 401) {
        sessionStorage.removeItem('fd_admin_pwd');
        showCronLock('密码已失效，请重新输入');
      } else if (e.status === 503) {
        showCronLock((e.body && tryParseError(e.body)) || '服务端未配置管理密码（FIN_DATA_ADMIN_PASSWORD）');
      } else {
        showCronLock('加载失败：' + (e.message || '未知错误'));
      }
    }
  }

  /* ===================================================================
   * 定时任务 — 面板骨架
   * ================================================================= */

  function renderCronPanel() {
    var content = $('system-content');
    if (!content) return;
    content.innerHTML = '';

    // 毛玻璃锁：外层 .cron-lock-wrap，内层 .cron-content，密码通过才能交互
    var lockWrap = el('div', { className: 'cron-lock-wrap locked', id: 'cron-lock-wrap' });
    var inner = el('div', { className: 'cron-content' });
    lockWrap.append(inner);
    content.append(lockWrap);

    renderCronInner(inner);
  }

  function renderCronInner(inner) {
    // 工具条
    var toolbar = el('div', { className: 'cron-toolbar' });

    var addBtn = el('button', { className: 'btn btn-primary' }, '＋ 新增任务');
    addBtn.addEventListener('click', openCronDialog.bind(null, null));
    toolbar.append(addBtn);

    var refreshBtn = el('button', { className: 'btn btn-secondary' }, '刷新列表');
    refreshBtn.addEventListener('click', loadCronTasks);
    toolbar.append(refreshBtn);

    var filterLabel = el('label', { className: 'text-muted', style: { marginLeft: '8px' } }, '分类筛选');
    toolbar.append(filterLabel);

    var filter = el('select', { id: 'cron-filter-source', className: 'form-input', style: { width: 'auto', minWidth: '140px' } });
    filter.append(el('option', { value: '' }, '全部'));
    Object.keys(sourceNames).forEach(function (id) {
      filter.append(el('option', { value: id }, sourceNames[id]));
    });
    filter.addEventListener('change', renderCronRows);
    toolbar.append(filter);

    var enAll = el('button', { className: 'btn btn-secondary btn-sm' }, '启用当前分类');
    enAll.addEventListener('click', function () { bulkToggleCron(true); });
    toolbar.append(enAll);

    var disAll = el('button', { className: 'btn btn-secondary btn-sm' }, '停用当前分类');
    disAll.addEventListener('click', function () { bulkToggleCron(false); });
    toolbar.append(disAll);

    inner.append(toolbar);

    // 消息区
    inner.append(el('div', { id: 'cron-message', className: 'text-muted', style: { margin: '8px 0', minHeight: '20px' } }));

    // 表格容器
    inner.append(el('div', { id: 'cron-table-wrap' }));
  }

  async function loadCronTasks() {
    var wrap = $('cron-table-wrap');
    if (!wrap) return;
    // GET /cron/tasks 现在同样要求密码；若 session 里没 pwd 或失效，
    // 回退到闸门流程（显示遮罩），不要直接报错
    var pwd = sessionStorage.getItem('fd_admin_pwd') || '';
    if (!pwd) { ensureCronUnlockThenLoad(); return; }
    showLoading(wrap);
    try {
      var data = await api('cron/tasks', { headers: { 'X-Admin-Password': pwd } });
      cronTasks = data.tasks || data.items || [];
      renderCronRows();
      setCronMessage(cronTasks.length
        ? '共 ' + cronTasks.length + ' 个任务'
        : '暂无任务，点击「新增任务」创建');
    } catch (err) {
      if (err.status === 401) {
        sessionStorage.removeItem('fd_admin_pwd');
        showCronLock('密码已失效，请重新输入');
        return;
      }
      console.error('[system] cron list error:', err);
      showError(wrap, '定时任务加载失败：' + err.message);
    }
  }

  function setCronMessage(msg, ok) {
    var el_ = $('cron-message');
    if (!el_) return;
    el_.textContent = msg || '';
    el_.style.color = ok === false ? 'var(--danger)'
      : ok === true ? 'var(--success)'
      : 'var(--text-muted)';
  }

  function renderCronRows() {
    var wrap = $('cron-table-wrap');
    if (!wrap) return;
    var filter = $('cron-filter-source');
    var filterId = filter ? filter.value : '';

    var list = cronTasks;
    if (filterId) list = list.filter(function (t) { return t.source_id === filterId; });

    if (!list.length) {
      showEmpty(wrap, filterId ? '该分类下暂无任务' : '暂无任务');
      return;
    }

    var columns = [
      {
        key: 'source_id', label: '分类', width: '140px',
        render: function (v) { return sourceName(v); },
      },
      {
        key: 'label', label: '标签', width: '160px',
        render: function (v) {
          return v
            ? el('span', {}, v)
            : el('span', { className: 'text-muted' }, '—');
        },
      },
      {
        key: 'cron_expr', label: 'CRON 表达式', width: '180px',
        render: function (v) {
          return el('code', {
            style: {
              fontSize: '12px',
              background: 'var(--bg-subtle)',
              padding: '2px 6px',
              borderRadius: '4px',
            },
          }, v || '--');
        },
      },
      {
        key: 'enabled', label: '启用', width: '60px', align: 'center',
        render: function (v) {
          return el('span', {
            className: 'badge ' + (v ? 'badge-success' : 'badge-muted'),
          }, v ? '启用' : '停用');
        },
      },
      {
        key: 'last_status', label: '最近状态', width: '200px',
        render: function (v, row) {
          var when = row.last_finished_at || row.last_started_at || '';
          if (!v && !when) return el('span', { className: 'text-muted' }, '—');
          var cls = 'badge ';
          if (v === 'success' || v === 'ok' || v === 'running') cls += 'badge-success';
          else if (v === 'failed' || v === 'error') cls += 'badge-danger';
          else cls += 'badge-muted';
          var wrap_ = el('div', { style: { display: 'flex', gap: '6px', alignItems: 'center', flexWrap: 'wrap' } });
          if (v) wrap_.append(el('span', { className: cls }, v));
          if (when) wrap_.append(el('span', { className: 'text-muted', style: { fontSize: '12px' } }, formatTime(when)));
          return wrap_;
        },
      },
      {
        key: '_action', label: '操作', width: '260px',
        render: function (_, row) {
          return buildActionCell(row);
        },
      },
    ];

    renderTable(wrap, columns, list, { emptyText: '暂无任务' });
  }

  function buildActionCell(row) {
    var box = el('div', { style: { display: 'inline-flex', gap: '4px', flexWrap: 'wrap' } });

    var editBtn = el('button', { className: 'btn btn-sm btn-secondary' }, '编辑');
    editBtn.addEventListener('click', function () { openCronDialog(row); });
    box.append(editBtn);

    var runBtn = el('button', { className: 'btn btn-sm btn-primary' }, '执行');
    runBtn.addEventListener('click', function (e) { runCronTask(row.id, e.target); });
    box.append(runBtn);

    var logsBtn = el('button', { className: 'btn btn-sm btn-secondary' }, '日志');
    logsBtn.addEventListener('click', function () { openCronLogs(row); });
    box.append(logsBtn);

    var toggleBtn = el('button', {
      className: 'btn btn-sm btn-secondary',
    }, row.enabled ? '停用' : '启用');
    toggleBtn.addEventListener('click', function () {
      toggleCronTask(row.id, !row.enabled);
    });
    box.append(toggleBtn);

    var delBtn = el('button', { className: 'btn btn-sm btn-danger' }, '删除');
    delBtn.addEventListener('click', function () { deleteCronTask(row); });
    box.append(delBtn);

    return box;
  }

  /* ---- 任务执行 / 启停 / 删除 ---- */

  async function runCronTask(taskId, btn) {
    if (!taskId) return;
    var origText = btn ? btn.textContent : '';
    if (btn) { btn.textContent = '执行中…'; btn.disabled = true; }
    setCronMessage('提交执行中…');
    try {
      var res = await apiAdmin('cron/tasks/' + encodeURIComponent(taskId) + '/run', { method: 'POST' });
      setCronMessage('已提交执行，日志 ID ' + (res.log_id || '-'), true);
      if (btn) btn.textContent = '已提交';
      setTimeout(function () {
        if (btn) { btn.textContent = origText; btn.disabled = false; }
        loadCronTasks();
      }, 1500);
    } catch (err) {
      if (err.cancelled) { setCronMessage('已取消'); if (btn) { btn.textContent = origText; btn.disabled = false; } return; }
      console.error('[system] run task error:', err);
      setCronMessage('执行失败：' + err.message, false);
      if (btn) { btn.textContent = origText; btn.disabled = false; }
    }
  }

  async function toggleCronTask(taskId, enable) {
    try {
      await apiAdmin('cron/tasks/' + encodeURIComponent(taskId), {
        method: 'PATCH',
        body: JSON.stringify({ enabled: enable }),
      });
      setCronMessage(enable ? '已启用' : '已停用', true);
      loadCronTasks();
    } catch (err) {
      if (err.cancelled) { setCronMessage('已取消'); return; }
      console.error('[system] toggle task error:', err);
      setCronMessage('操作失败：' + err.message, false);
    }
  }

  async function deleteCronTask(row) {
    var ok = confirm('确认删除任务「' + sourceName(row.source_id) + (row.label ? ' · ' + row.label : '') + '」？');
    if (!ok) return;
    try {
      await apiAdmin('cron/tasks/' + encodeURIComponent(row.id), { method: 'DELETE' });
      setCronMessage('已删除', true);
      loadCronTasks();
    } catch (err) {
      if (err.cancelled) { setCronMessage('已取消'); return; }
      console.error('[system] delete task error:', err);
      setCronMessage('删除失败：' + err.message, false);
    }
  }

  async function bulkToggleCron(enable) {
    var filter = $('cron-filter-source');
    var filterId = filter ? filter.value : '';
    var targets = cronTasks.filter(function (t) {
      if (filterId && t.source_id !== filterId) return false;
      return !!t.enabled !== enable;
    });
    if (!targets.length) {
      setCronMessage('当前分类下无需要切换状态的任务');
      return;
    }
    setCronMessage('批量更新中…(' + targets.length + ' 个)');
    try {
      for (var i = 0; i < targets.length; i++) {
        var t = targets[i];
        await apiAdmin('cron/tasks/' + encodeURIComponent(t.id), {
          method: 'PATCH',
          body: JSON.stringify({ enabled: enable }),
        });
      }
      setCronMessage('批量更新完成', true);
      loadCronTasks();
    } catch (err) {
      if (err.cancelled) { setCronMessage('已取消'); return; }
      setCronMessage('批量更新失败：' + err.message, false);
    }
  }

  /* ---- 新增 / 编辑 对话框 ---- */

  var dialogEl = null;

  function closeDialog() {
    if (dialogEl && dialogEl.parentNode) dialogEl.parentNode.removeChild(dialogEl);
    dialogEl = null;
  }

  function openCronDialog(row) {
    closeDialog();
    var isEdit = !!row;

    var sourceSel = el('select', { className: 'form-input' });
    if (isEdit) {
      sourceSel.append(el('option', { value: row.source_id }, sourceName(row.source_id)));
      sourceSel.disabled = true;
    } else {
      Object.keys(sourceNames).forEach(function (id) {
        sourceSel.append(el('option', { value: id }, sourceNames[id]));
      });
    }

    var exprInput = el('input', {
      type: 'text',
      className: 'form-input',
      value: isEdit ? (row.cron_expr || '') : '0 8 * * *',
      placeholder: '分 时 日 月 周，如 */15 9-15 * * 1-5',
    });

    var labelInput = el('input', {
      type: 'text',
      className: 'form-input',
      value: isEdit ? (row.label || '') : '',
      placeholder: '可选，显示标签',
    });

    var enabledCheck = el('input', { type: 'checkbox' });
    enabledCheck.checked = isEdit ? !!row.enabled : true;

    var presetRow = el('div', { style: { display: 'flex', gap: '4px', flexWrap: 'wrap', marginTop: '6px' } });
    [
      { label: '每 5 分钟', v: '*/5 * * * *' },
      { label: '每 15 分钟', v: '*/15 * * * *' },
      { label: '工作日交易时段 15m', v: '*/15 9-15 * * 1-5' },
      { label: '每天 08:00', v: '0 8 * * *' },
      { label: '每天 16:10', v: '10 16 * * *' },
      { label: '每周一 08:00', v: '0 8 * * 1' },
    ].forEach(function (p) {
      var b = el('button', { type: 'button', className: 'btn btn-sm btn-secondary' }, p.label);
      b.addEventListener('click', function () { exprInput.value = p.v; });
      presetRow.append(b);
    });

    var backdrop = el('div', { className: 'modal-backdrop show' });
    var modal = el('div', { className: 'modal' },
      el('div', { className: 'modal-header' },
        el('h3', { style: { fontFamily: 'var(--font-serif)', fontSize: '18px' } }, isEdit ? '编辑任务' : '新增任务'),
        (function () {
          var x = el('button', { className: 'btn-icon btn' }, '×');
          x.addEventListener('click', closeDialog);
          return x;
        })(),
      ),
      el('div', { className: 'form-group' },
        el('label', {}, '数据分类'),
        sourceSel,
      ),
      el('div', { className: 'form-group' },
        el('label', {}, 'Cron 表达式'),
        exprInput,
        presetRow,
      ),
      el('div', { className: 'form-group' },
        el('label', {}, '标签（可选）'),
        labelInput,
      ),
      el('div', { className: 'form-group' },
        (function () {
          var l = el('label', { className: 'checkbox-label' });
          l.append(enabledCheck);
          l.append(document.createTextNode(' 启用'));
          return l;
        })(),
      ),
      (function () {
        var footer = el('div', { className: 'modal-footer' });
        var cancel = el('button', { className: 'btn btn-secondary' }, '取消');
        cancel.addEventListener('click', closeDialog);
        var ok = el('button', { className: 'btn btn-primary' }, isEdit ? '保存' : '创建');
        ok.addEventListener('click', function () {
          saveCronTask(row, sourceSel.value, exprInput.value.trim(), labelInput.value.trim(), enabledCheck.checked);
        });
        footer.append(cancel, ok);
        return footer;
      })(),
    );
    backdrop.append(modal);
    backdrop.addEventListener('click', function (e) {
      if (e.target === backdrop) closeDialog();
    });
    FD.mountOverlay(backdrop);
    dialogEl = backdrop;
    setTimeout(function () { exprInput.focus(); exprInput.select(); }, 50);
  }

  async function saveCronTask(existing, sourceId, cronExpr, label, enabled) {
    if (!sourceId) { alert('请选择数据分类'); return; }
    if (!cronExpr) { alert('请填写 Cron 表达式'); return; }
    try {
      if (existing) {
        await apiAdmin('cron/tasks/' + encodeURIComponent(existing.id), {
          method: 'PATCH',
          body: JSON.stringify({ cron_expr: cronExpr, label: label || null, enabled: enabled }),
        });
        setCronMessage('已保存', true);
      } else {
        await apiAdmin('cron/tasks', {
          method: 'POST',
          body: JSON.stringify({ source_id: sourceId, cron_expr: cronExpr, label: label || '', enabled: enabled }),
        });
        setCronMessage('已创建', true);
      }
      closeDialog();
      loadCronTasks();
    } catch (err) {
      if (err.cancelled) { setCronMessage('已取消'); return; }
      console.error('[system] save task error:', err);
      alert('保存失败：' + err.message);
    }
  }

  /* ---- 日志对话框 ---- */

  async function openCronLogs(row) {
    closeDialog();
    var listWrap = el('div', { style: { maxHeight: '50vh', overflowY: 'auto' } });
    var detailWrap = el('div', { style: { marginTop: '12px', display: 'none' } });

    var backdrop = el('div', { className: 'modal-backdrop show' });
    var modal = el('div', { className: 'modal', style: { maxWidth: '760px' } },
      el('div', { className: 'modal-header' },
        el('h3', { style: { fontFamily: 'var(--font-serif)', fontSize: '18px' } },
          '执行日志 · ' + sourceName(row.source_id) + (row.label ? ' · ' + row.label : '')),
        (function () {
          var x = el('button', { className: 'btn-icon btn' }, '×');
          x.addEventListener('click', closeDialog);
          return x;
        })(),
      ),
      listWrap,
      detailWrap,
    );
    backdrop.append(modal);
    backdrop.addEventListener('click', function (e) {
      if (e.target === backdrop) closeDialog();
    });
    FD.mountOverlay(backdrop);
    dialogEl = backdrop;

    showLoading(listWrap);
    try {
      var data = await apiAdmin('cron/tasks/' + encodeURIComponent(row.id) + '/logs?limit=50');
      var logs = data.logs || [];
      if (!logs.length) { showEmpty(listWrap, '暂无日志'); return; }

      renderTable(listWrap, [
        { key: 'started_at', label: '开始时间', width: '180px', render: function (v) { return v ? formatTime(v) : '--'; } },
        { key: 'finished_at', label: '结束时间', width: '180px', render: function (v) { return v ? formatTime(v) : '--'; } },
        {
          key: 'status', label: '状态', width: '90px',
          render: function (v) {
            var cls = 'badge ';
            if (v === 'success' || v === 'ok') cls += 'badge-success';
            else if (v === 'failed' || v === 'error') cls += 'badge-danger';
            else cls += 'badge-muted';
            return el('span', { className: cls }, v || '-');
          },
        },
        {
          key: '_action', label: '', width: '70px',
          render: function (_, log) {
            var b = el('button', { className: 'btn btn-sm btn-secondary' }, '详情');
            b.addEventListener('click', function () { showLogDetail(log.id, detailWrap); });
            return b;
          },
        },
      ], logs);
    } catch (err) {
      showError(listWrap, '加载日志失败：' + err.message);
    }
  }

  async function showLogDetail(logId, container) {
    container.style.display = 'block';
    container.innerHTML = '';
    container.append(el('h4', { style: { fontSize: '14px', marginBottom: '8px' } }, '日志 #' + logId));
    showLoading(container);
    try {
      var log = await apiAdmin('cron/logs/' + encodeURIComponent(logId));
      container.innerHTML = '';
      container.append(el('h4', { style: { fontSize: '14px', marginBottom: '8px' } }, '日志 #' + logId));
      if (log.output) {
        container.append(el('h5', { style: { fontSize: '12px', color: 'var(--text-muted)', marginTop: '10px' } }, '输出'));
        container.append(el('pre', {
          style: {
            background: 'var(--bg-subtle)',
            padding: '10px 12px',
            borderRadius: '6px',
            fontSize: '12px',
            whiteSpace: 'pre-wrap',
            wordBreak: 'break-all',
            maxHeight: '260px',
            overflowY: 'auto',
          },
        }, log.output));
      }
      if (log.error_msg) {
        container.append(el('h5', { style: { fontSize: '12px', color: 'var(--danger)', marginTop: '10px' } }, '错误'));
        container.append(el('pre', {
          style: {
            background: 'rgba(255, 77, 79, 0.08)',
            padding: '10px 12px',
            borderRadius: '6px',
            fontSize: '12px',
            whiteSpace: 'pre-wrap',
            wordBreak: 'break-all',
            color: 'var(--danger)',
            maxHeight: '200px',
            overflowY: 'auto',
          },
        }, log.error_msg));
      }
      if (!log.output && !log.error_msg) {
        container.append(el('p', { className: 'text-muted' }, '该日志无详细输出'));
      }
    } catch (err) {
      if (err.cancelled) { container.style.display = 'none'; return; }
      showError(container, '加载日志详情失败：' + err.message);
    }
  }

  /* ===================================================================
   * 红K线排行
   * ================================================================= */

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
        className: 'btn btn-sm ' + (currentKlineSort === opt.key ? 'btn-primary' : 'btn-secondary'),
      }, opt.label);
      btn.addEventListener('click', function () { loadKlineTop(opt.key); });
      toolbar.append(btn);
    });
    content.append(toolbar);

    // 摘要 badge 条（/kline/summary）
    var summaryBar = el('div', {
      id: 'kline-summary-bar',
      style: {
        display: 'flex',
        gap: '8px',
        flexWrap: 'wrap',
        marginBottom: '10px',
        minHeight: '24px',
        alignItems: 'center',
      },
    });
    content.append(summaryBar);
    loadKlineSummary(summaryBar);

    var tableContainer = el('div', {});
    content.append(tableContainer);
    showLoading(tableContainer);

    try {
      var data = await api('kline/top?by=' + encodeURIComponent(currentKlineSort) + '&limit=30');
      var items = data.items || data || [];

      renderTable(tableContainer, [
        { key: 'code', label: '代码', width: '80px' },
        { key: 'name', label: '名称', width: '100px' },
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
        { key: 'latest_price', label: '最新价', align: 'right', width: '80px', render: function (v) {
          var n = Number(v);
          return Number.isFinite(n) ? n.toFixed(2) : '-';
        } },
      ], items, { emptyText: '暂无红K线数据' });
    } catch (err) {
      console.error('[system] kline error:', err);
      showError(tableContainer, '红K线数据加载失败：' + err.message);
    }
  }

  function makeBadge(text, cls) {
    return el('span', { className: 'badge ' + (cls || '') }, text);
  }

  async function loadKlineSummary(bar) {
    try {
      var s = await api('kline/summary');
      bar.innerHTML = '';
      if (s.date) bar.append(el('span', { className: 'text-muted', style: { fontSize: '12px' } }, '基准日 ' + s.date));
      if (s.total != null) bar.append(makeBadge('共 ' + s.total + ' 只', ''));
      if (s.avg_change_pct != null) {
        var p = formatPctValue(s.avg_change_pct);
        bar.append(el('span', {
          className: 'badge',
          style: { background: 'var(--bg-subtle)', color: p.className === 'text-up' ? 'var(--rise)' : (p.className === 'text-down' ? 'var(--fall)' : 'var(--text-soft)') },
        }, '均涨幅 ' + p.text));
      }
      if (s.up_count != null)   bar.append(makeBadge('涨 ' + s.up_count,   'badge-danger'));
      if (s.down_count != null) bar.append(makeBadge('跌 ' + s.down_count, 'badge-success'));
      if (s.flat_count != null) bar.append(makeBadge('平 ' + s.flat_count, 'badge-muted'));
      if (s.max_change_pct != null) {
        bar.append(el('span', { className: 'badge', style: { background: 'var(--bg-subtle)', color: 'var(--rise)' } },
          '极大 ' + formatPctValue(s.max_change_pct).text));
      }
      if (s.min_change_pct != null) {
        bar.append(el('span', { className: 'badge', style: { background: 'var(--bg-subtle)', color: 'var(--fall)' } },
          '极小 ' + formatPctValue(s.min_change_pct).text));
      }
    } catch (err) {
      bar.innerHTML = '';
      bar.append(el('span', { className: 'text-muted', style: { fontSize: '12px' } },
        '摘要加载失败：' + err.message));
    }
  }

  FD.registerPage('system', init);
})();
