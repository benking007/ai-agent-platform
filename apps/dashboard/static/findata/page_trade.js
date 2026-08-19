/**
 * fin-data 模拟交易页
 */
(function () {
  var FD = window.FD;
  var $ = FD.$, el = FD.el, api = FD.api, apiAdmin = FD.apiAdmin;
  var formatNumber = FD.formatNumber, formatPercent = FD.formatPercent, formatTime = FD.formatTime;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;
  var renderTable = FD.renderTable;

  var activeTab = 'positions';

  function fmtFixed(v, digits) {
    var n = Number(v);
    return Number.isFinite(n) ? n.toFixed(digits) : '-';
  }

  function firstValue(obj, keys) {
    for (var i = 0; i < keys.length; i++) {
      if (obj && obj[keys[i]] != null) return obj[keys[i]];
    }
    return null;
  }

  function init() {
    renderTradeToolbar();
    loadOverview();
    bindTabs();
    loadPositions();
  }

  /* ---- 管理动作工具条：刷新最新价 / 手动执行 / 手动平仓（受密码保护）---- */

  // todayStr lives in new_app.js (window.FD.todayStr) — single source.
  var todayStr = FD.todayStr;

  function renderTradeToolbar() {
    var header = (document.querySelector('.fd-scope') || document).querySelector('#page-trade .page-header');
    if (!header || header.querySelector('.trade-actions')) return;
    var actions = el('div', {
      className: 'trade-actions',
      style: { display: 'flex', gap: '8px', flexWrap: 'wrap', marginLeft: 'auto' },
    });

    var refreshBtn = el('button', { className: 'btn btn-secondary btn-sm', title: 'POST /paper-trade/positions/refresh' }, '🔄 刷新最新价');
    refreshBtn.addEventListener('click', function () {
      runTradeAction('positions/refresh?write_snapshot=false', 'POST', refreshBtn, '已刷新', '刷新失败', function () {
        loadPositions();
        loadOverview();
      });
    });
    actions.append(refreshBtn);

    var execBtn = el('button', { className: 'btn btn-primary btn-sm', title: 'POST /paper-trade/runs/execute' }, '▶️ 执行选股');
    execBtn.addEventListener('click', function () {
      var date = prompt('交易日期 (YYYY-MM-DD)，留空则为今天', todayStr());
      if (date === null) return;
      date = (date || '').trim() || todayStr();
      var dry = confirm('是否 dry-run（试运行，不真写入）？\n确定 = dry-run\n取消 = 实际写入') ? '&dry_run=true' : '';
      runTradeAction('runs/execute?trade_date=' + encodeURIComponent(date) + dry, 'POST', execBtn,
        '已执行', '执行失败', function () {
          loadOverview();
          if (activeTab === 'runs') loadRuns();
        });
    });
    actions.append(execBtn);

    var closeBtn = el('button', { className: 'btn btn-secondary btn-sm', title: 'POST /paper-trade/runs/close-due' }, '⏹ 平仓到期');
    closeBtn.addEventListener('click', function () {
      var date = prompt('交易日期 (YYYY-MM-DD)，留空则为今天', todayStr());
      if (date === null) return;
      date = (date || '').trim() || todayStr();
      if (!confirm('确认对 ' + date + ' 到期的持仓执行平仓？')) return;
      runTradeAction('runs/close-due?trade_date=' + encodeURIComponent(date), 'POST', closeBtn,
        '已平仓', '平仓失败', function () {
          loadPositions();
          loadOverview();
        });
    });
    actions.append(closeBtn);

    header.append(actions);
  }

  async function runTradeAction(pathWithQuery, method, btn, okText, failText, onOk) {
    var orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = '执行中…';
    try {
      var res = await apiAdmin('paper-trade/' + pathWithQuery, { method: method });
      btn.textContent = okText;
      if (typeof onOk === 'function') onOk(res);
    } catch (err) {
      if (err.cancelled) { btn.textContent = '已取消'; }
      else { btn.textContent = failText; console.error('[trade] action error:', err); alert(failText + '：' + err.message); }
    } finally {
      setTimeout(function () { btn.textContent = orig; btn.disabled = false; }, 1500);
    }
  }

  /* ---- 总览卡片 ---- */

  async function loadOverview() {
    var container = $('trade-overview');
    if (!container) return;
    showLoading(container);
    try {
      var data = await api('paper-trade/overview');
      container.innerHTML = '';

      var totalAssetsRaw = firstValue(data, ['total_assets', 'total_asset']);
      var totalProfitRaw = firstValue(data, ['total_profit', 'total_pnl']);
      var totalAsset = totalAssetsRaw != null ? formatNumber(totalAssetsRaw) : '--';
      var posCount = data.current_positions_count != null ? data.current_positions_count : '--';
      var totalPnl = totalProfitRaw != null ? formatNumber(totalProfitRaw) : '--';
      var pnlClass = '';
      if (totalProfitRaw != null) {
        pnlClass = Number(totalProfitRaw) > 0 ? 'text-up' : Number(totalProfitRaw) < 0 ? 'text-down' : '';
      }
      var winRateValue = Number(data.total_win_rate);
      var winRate = Number.isFinite(winRateValue)
        ? (Math.abs(winRateValue) <= 1 ? winRateValue * 100 : winRateValue).toFixed(1) + '%'
        : '--';

      var cards = [
        { label: '总资产', value: totalAsset, cls: '' },
        { label: '持仓数', value: String(posCount), cls: '' },
        { label: '累计盈亏', value: totalPnl, cls: pnlClass },
        { label: '胜率', value: winRate, cls: '' },
      ];

      cards.forEach(function (c) {
        container.append(
          el('div', { className: 'stat-card' },
            el('div', { className: 'stat-card-label' }, c.label),
            el('div', { className: 'stat-card-value ' + c.cls }, c.value),
          ),
        );
      });
    } catch (err) {
      console.error('[trade] overview error:', err);
      container.innerHTML = '';
      showEmpty(container, '总览数据暂不可用');
    }
  }

  /* ---- Tab 切换 ---- */

  function bindTabs() {
    var tabsEl = $('trade-tabs');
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
    if (tab === 'positions') loadPositions();
    else if (tab === 'trades') loadTrades();
    else if (tab === 'runs') loadRuns();
  }

  /* ---- 持仓 ---- */

  async function loadPositions() {
    var content = $('trade-content');
    if (!content) return;
    showLoading(content);
    try {
      var data = await api('paper-trade/positions?status=open&refresh=true&limit=50');
      var items = data.items || [];

      renderTable(content, [
        { key: 'symbol', label: '代码', width: '80px' },
        { key: 'stock_name', label: '名称', width: '80px' },
        { key: 'pool_type', label: '策略', width: '80px' },
        { key: 'buy_price', label: '买入价', align: 'right', width: '80px', render: function (v) { return fmtFixed(v, 2); } },
        { key: 'latest_price', label: '最新价', align: 'right', width: '80px', render: function (v) { return fmtFixed(v, 2); } },
        {
          key: 'latest_return_rate', label: '收益率', align: 'right', width: '80px',
          render: function (v) {
            var p = formatPercent(v);
            return el('span', { className: p.className }, p.text);
          },
        },
        { key: 'holding_days', label: '持有天数', align: 'right', width: '70px', render: function (v) { return v != null ? v + '天' : '-'; } },
        { key: 'status', label: '状态', width: '60px' },
      ], items, { emptyText: '暂无持仓' });
    } catch (err) {
      console.error('[trade] positions error:', err);
      showError(content, '持仓加载失败：' + err.message);
    }
  }

  /* ---- 交易流水 ---- */

  async function loadTrades() {
    var content = $('trade-content');
    if (!content) return;
    showLoading(content);
    try {
      var data = await api('paper-trade/trades?limit=50');
      var items = data.items || [];

      renderTable(content, [
        { key: 'trade_time', label: '时间', width: '140px', render: function (v) { return formatTime(v); } },
        { key: 'symbol', label: '代码', width: '80px' },
        { key: 'stock_name', label: '名称', width: '80px' },
        {
          key: 'side', label: '方向', width: '60px',
          render: function (v) {
            var isBuy = (v || '').toLowerCase().indexOf('buy') !== -1 || v === '买入';
            return el('span', { style: { color: isBuy ? 'var(--rise, #e74c3c)' : 'var(--fall, #2ecc71)', fontWeight: '600' } }, v || '-');
          },
        },
        { key: 'price', label: '价格', align: 'right', width: '80px', render: function (v) { return fmtFixed(v, 2); } },
        { key: 'quantity', label: '数量', align: 'right', width: '70px' },
        { key: 'amount', label: '金额', align: 'right', width: '100px', render: function (v) { return v != null ? formatNumber(v) : '-'; } },
      ], items, { emptyText: '暂无交易流水' });
    } catch (err) {
      console.error('[trade] trades error:', err);
      showError(content, '交易流水加载失败：' + err.message);
    }
  }

  /* ---- 策略批次 ---- */

  async function loadRuns() {
    var content = $('trade-content');
    if (!content) return;
    showLoading(content);
    try {
      var data = await api('paper-trade/runs?limit=20');
      var items = data.items || [];

      renderTable(content, [
        { key: 'run_time', label: '运行时间', width: '140px', render: function (v, row) { return formatTime(v || row.created_at); } },
        { key: 'strategy_name', label: '策略', width: '100px' },
        { key: 'trade_date', label: '交易日', width: '100px' },
        { key: 'core_count', label: '核心数', align: 'right', width: '70px', render: function (v) { return v != null ? v : '0'; } },
        { key: 'watch_count', label: '观察数', align: 'right', width: '70px', render: function (v) { return v != null ? v : '0'; } },
        { key: 'status', label: '状态', width: '70px' },
      ], items, { emptyText: '暂无策略批次' });
    } catch (err) {
      console.error('[trade] runs error:', err);
      showError(content, '策略批次加载失败：' + err.message);
    }
  }

  FD.registerPage('trade', init);
})();
