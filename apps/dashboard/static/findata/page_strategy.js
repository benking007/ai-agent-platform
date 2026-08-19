/**
 * fin-data 策略观察池页
 */
(function () {
  var FD = window.FD;
  var $ = FD.$, el = FD.el, api = FD.api;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;
  var renderTable = FD.renderTable;
  var REDK_REFRESH_MS = 30 * 1000;
  var redkTimer = null;
  var redkController = null;
  var redkRequestSeq = 0;
  var redkActive = false;

  function fmtWan(v) {
    var n = Number(v);
    return Number.isFinite(n) && n !== 0 ? (n / 10000).toFixed(0) + '万' : '-';
  }

  function fmtPct(v) {
    var n = Number(v);
    return Number.isFinite(n) ? n.toFixed(2) + '%' : '-';
  }

  var STRATEGIES = {
    org_consensus: {
      name: '机构共识', desc: '机构净买入前N', itemsKey: 'items',
      columns: [
        { key: 'secucode', label: '代码' },
        { key: 'security_name_abbr', label: '名称' },
        { key: 'net_buy_amt', label: '净买额', align: 'right', render: function (v) { return fmtWan(v); } },
        { key: 'change_rate', label: '涨跌%', render: function (v) { return fmtPct(v); } },
      ],
    },
    popular_org: {
      name: '人气+资金共振', itemsKey: 'items',
      columns: [
        { key: 'symbol', label: '代码' },
        { key: 'name', label: '名称' },
        { key: 'popular_rank', label: '人气排名' },
        { key: 'net_buy_amt', label: '净买额', render: function (v) { return fmtWan(v); } },
      ],
    },
    topic_leaders: {
      name: '题材龙头', itemsKey: 'items', timeoutMs: 90000,
      columns: [
        { key: 'plate_name', label: '题材' },
        { key: 'stock_code', label: '代码' },
        { key: 'stock_name', label: '名称' },
        { key: 'reason', label: '理由', render: function (v) { return (v || '').substring(0, 40); } },
      ],
    },
    emo_strength: {
      name: '情绪强度', itemsKey: 'items',
      columns: [
        { key: 'symbol', label: '代码' },
        { key: 'name', label: '名称' },
        { key: 'mover_type', label: '异动类型' },
        { key: 'content', label: '内容', render: function (v) { return (v || '').substring(0, 50); } },
      ],
    },
    flash_driven: {
      name: '快讯驱动', itemsKey: 'items', timeoutMs: 60000,
      columns: [
        { key: 'keyword', label: '关键词' },
        { key: 'plate_name', label: '题材' },
        { key: 'stock_code', label: '代码' },
        { key: 'stock_name', label: '名称' },
      ],
    },
    industry_leader_consensus: {
      name: '行业龙头共振', itemsKey: 'items', timeoutMs: 60000,
      columns: [
        { key: 'stock_code', label: '代码' },
        { key: 'stock_name', label: '名称' },
        { key: 'score', label: '综合分', align: 'right' },
        // SECURITY: render 必须返回 DOM 节点，不返回 HTML 字符串。
        // 旧代码返回 `'<span class="tier-' + v + '">' + v + '</span>'`，
        // 在 runStrategy 里被识别为 HTML 后 `span.innerHTML = html` 注入 ——
        // 任何写入 best_tier 字段的路径污染都能 XSS。tier 值实际是
        // 'S/A/B/C' 这种短枚举，限制白名单更稳。
        { key: 'best_tier', label: '最高tier', render: function (v) {
          var safe = (typeof v === 'string') ? v : String(v == null ? '' : v);
          // 只允许字母数字，超出白名单退化为纯文本
          var cls = /^[A-Za-z0-9_-]{1,16}$/.test(safe) ? ('tier-' + safe) : '';
          var span = document.createElement('span');
          if (cls) span.className = cls;
          span.textContent = safe;
          return span;
        } },
        { key: 'listing', label: '市场' },
      ],
    },
  };

  // todayStr lives in new_app.js (window.FD.todayStr) — single source.
  var todayStr = FD.todayStr;

  function init() {
    var dateInput = $('strategy-date');
    if (dateInput && !dateInput.value) {
      dateInput.value = todayStr();
    }

    var runBtn = $('strategy-run-btn');
    if (runBtn && !runBtn.dataset.bound) {
      runBtn.addEventListener('click', runStrategy);
      runBtn.dataset.bound = '1';
    }

    bindRedkRefresh();
    startRedkAutoRefresh();
    return cleanupStrategy;
  }

  function bindRedkRefresh() {
    var btn = $('strategy-redk-refresh-btn');
    if (!btn || btn.dataset.bound) return;
    btn.addEventListener('click', function () { refreshRedkNow(btn); });
    btn.dataset.bound = '1';
  }

  function startRedkAutoRefresh() {
    cleanupRedkRefresh();
    redkActive = true;
    loadRedkSignals({ showLoading: true }).finally(scheduleRedkRefresh);
  }

  function cleanupStrategy() {
    cleanupRedkRefresh();
  }

  function cleanupRedkRefresh() {
    redkActive = false;
    if (redkTimer) {
      clearTimeout(redkTimer);
      redkTimer = null;
    }
    redkRequestSeq += 1;
    if (redkController) {
      redkController.abort();
      redkController = null;
    }
  }

  function scheduleRedkRefresh() {
    if (!redkActive) return;
    redkTimer = setTimeout(function () {
      redkTimer = null;
      loadRedkSignals({ showLoading: false }).finally(scheduleRedkRefresh);
    }, REDK_REFRESH_MS);
  }

  function refreshRedkNow(btn) {
    if (redkTimer) {
      clearTimeout(redkTimer);
      redkTimer = null;
    }
    loadRedkSignals({ showLoading: true, button: btn }).finally(scheduleRedkRefresh);
  }

  async function loadRedkSignals(options) {
    options = options || {};
    var container = $('strategy-redk-content');
    if (!container) return;
    if (redkController) redkController.abort();
    redkController = new AbortController();
    var seq = ++redkRequestSeq;
    var btn = options.button;
    var origText = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '刷新中…'; }
    if (options.showLoading) showLoading(container);
    try {
      var data = await api('kline/top?by=consecutive&limit=10', {
        signal: redkController.signal,
        timeoutMs: 15000,
      });
      if (seq !== redkRequestSeq || !container.isConnected) return;
      var rows = data.items || data || [];
      renderTable(container, [
        { key: 'code', label: '代码', width: '78px' },
        { key: 'name', label: '名称', width: '90px' },
        { key: 'consecutive_red_days', label: '连续红K', align: 'right', width: '76px' },
        { key: 'red_days_in_period', label: '30日红K', align: 'right', width: '76px' },
        { key: 'period_change_pct', label: '30日涨幅', align: 'right', width: '82px',
          render: function (v) { return fmtPctNode(v); } },
      ], rows.slice(0, 10), { emptyText: '暂无红K信号' });
    } catch (err) {
      if (seq !== redkRequestSeq || !container.isConnected) return;
      console.error('[strategy] redk top error:', err);
      showError(container, '红K信号加载失败：' + err.message);
    } finally {
      if (seq === redkRequestSeq) redkController = null;
      if (btn) { btn.disabled = false; btn.textContent = origText || '刷新'; }
    }
  }

  function fmtPctNode(v) {
    var n = Number(v);
    if (!Number.isFinite(n)) return '--';
    var cls = n > 0 ? 'rise' : n < 0 ? 'fall' : 'text-flat';
    return el('span', { className: cls }, (n >= 0 ? '+' : '') + n.toFixed(2) + '%');
  }

  async function runStrategy() {
    var dateInput = $('strategy-date');
    var selectEl = $('strategy-select');
    var date = dateInput ? dateInput.value : todayStr();
    var strategy = selectEl ? selectEl.value : 'org_consensus';
    var cfg = STRATEGIES[strategy];
    if (!cfg) return;

    var resultsCard = $('strategy-results-card');
    var titleEl = $('strategy-title');
    var countEl = $('strategy-count');
    var resultsEl = $('strategy-results');

    if (resultsCard) resultsCard.style.display = '';
    if (titleEl) titleEl.textContent = cfg.name + ' — ' + date;
    if (countEl) countEl.textContent = '';
    showLoading(resultsEl);

    try {
      var url = 'strategies/' + strategy + '?date=' + encodeURIComponent(date);
      if (strategy === 'industry_leader_consensus') {
        url += '&limit=100';
      }
      var data = await api(url, { timeoutMs: cfg.timeoutMs || 30000 });
      var items = [];
      if (Array.isArray(data)) {
        items = data;
      } else if (data && typeof data === 'object') {
        items = data[cfg.itemsKey] || data.items || [];
      }
      if (!Array.isArray(items)) items = [];
      if (countEl) countEl.textContent = items.length + ' 条';

      // SECURITY: 旧实现允许 render 返回字符串，并在含 `<` 时
      // `span.innerHTML = html` —— 等于把 column.render 的输出当 HTML 注入。
      // 现在 column.render 必须返回 Node 或纯文本字符串；renderTable 内部按
      // textContent 处理字符串。
      var columns = cfg.columns;

      renderTable(resultsEl, columns, items, { emptyText: '该策略暂无结果' });
    } catch (err) {
      console.error('[strategy] run error:', err);
      showError(resultsEl, '策略执行失败：' + err.message);
    }
  }

  FD.registerPage('strategy', init);
})();
