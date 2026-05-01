/**
 * fin-data 策略观察池页
 */
(function () {
  var FD = window.FD;
  var $ = FD.$, el = FD.el, api = FD.api;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;
  var renderTable = FD.renderTable;

  var STRATEGIES = {
    org_consensus: {
      name: '机构共识', desc: '机构净买入前N', itemsKey: 'items',
      columns: [
        { key: 'secucode', label: '代码' },
        { key: 'security_name_abbr', label: '名称' },
        { key: 'net_buy_amt', label: '净买额', align: 'right', render: function (v) { return v ? (v / 10000).toFixed(0) + '万' : '-'; } },
        { key: 'change_rate', label: '涨跌%', render: function (v) { return v != null ? v.toFixed(2) + '%' : '-'; } },
      ],
    },
    popular_org: {
      name: '人气+资金共振', itemsKey: 'items',
      columns: [
        { key: 'symbol', label: '代码' },
        { key: 'name', label: '名称' },
        { key: 'popular_rank', label: '人气排名' },
        { key: 'net_buy_amt', label: '净买额', render: function (v) { return v ? (v / 10000).toFixed(0) + '万' : '-'; } },
      ],
    },
    topic_leaders: {
      name: '题材龙头', itemsKey: 'items',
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
      name: '快讯驱动', itemsKey: 'items',
      columns: [
        { key: 'keyword', label: '关键词' },
        { key: 'plate_name', label: '题材' },
        { key: 'stock_code', label: '代码' },
        { key: 'stock_name', label: '名称' },
      ],
    },
    industry_leader_consensus: {
      name: '行业龙头共振', itemsKey: 'items',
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

  function todayStr() {
    var d = new Date();
    var y = d.getFullYear();
    var m = String(d.getMonth() + 1).padStart(2, '0');
    var day = String(d.getDate()).padStart(2, '0');
    return y + '-' + m + '-' + day;
  }

  function init() {
    var dateInput = $('strategy-date');
    if (dateInput && !dateInput.value) {
      dateInput.value = todayStr();
    }

    var runBtn = $('strategy-run-btn');
    if (runBtn) {
      runBtn.addEventListener('click', runStrategy);
    }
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
    showLoading(resultsEl);

    try {
      var url = 'strategies/' + strategy + '?date=' + encodeURIComponent(date);
      if (strategy === 'industry_leader_consensus') {
        url += '&limit=100';
      }
      var data = await api(url);
      var items = data[cfg.itemsKey] || data.items || data || [];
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
