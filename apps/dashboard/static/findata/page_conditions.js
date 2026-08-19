/**
 * fin-data 条件选股页
 * 通过 /api/v1/realtime/conditions 访问海通选股平台，
 * 支持预设策略或自定义条件 q。
 */
(function () {
  var FD = window.FD;
  var $ = FD.$, el = FD.el, api = FD.api;
  var formatNumber = FD.formatNumber, formatPctValue = FD.formatPctValue;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;
  var renderTable = FD.renderTable;

  // 与 realtime_conditions.STRATEGY_QUERIES 键对齐，label 用中文
  var STRATEGIES = [
    { group: '技术形态', items: [
      { id: 'box_breakout',     label: '箱体突破' },
      { id: 'laoya_head',       label: '老鸭头' },
      { id: 'w_bottom',         label: 'W 底' },
      { id: 'chushui_furong',   label: '出水芙蓉' },
      { id: 'duofang_pao',      label: '多方炮' },
      { id: 'macd_gold_volume', label: 'MACD 金叉量价齐升' },
    ]},
    { group: '均线 / MACD / BOLL', items: [
      { id: 'ma_bull_align',    label: '均线多头排列' },
      { id: 'ma_converge',      label: '均线粘合' },
      { id: 'ma_5_cross_10',    label: '5 日上穿 10 日均线' },
      { id: 'price_above_250ma',label: '股价高于 250 日均线' },
      { id: 'macd_timed',       label: 'MACD 日线金叉' },
      { id: 'boll_timed',       label: 'BOLL 60 分钟突破上轨' },
    ]},
    { group: '估值 / 基本面', items: [
      { id: 'low_pb_pe',        label: '低市净率低市盈率' },
      { id: 'pe_positive',      label: '市盈率 > 0' },
      { id: 'pe_range',         label: '市盈率 10-30' },
      { id: 'pb_range',         label: '市净率 3-10' },
      { id: 'profit_growth',    label: '净利增长连续 3 年 >10%' },
      { id: 'earnings_jump',    label: '业绩大幅预增' },
      { id: 'roe_consecutive',  label: 'ROE 连续 3 年 5-15%' },
      { id: 'gross_margin_consecutive',    label: '毛利率连续 3 年 5-15%' },
      { id: 'revenue_growth_consecutive',  label: '营收连续 1 年 >10%' },
      { id: 'asset_liability_consecutive', label: '资产负债率连续 3 年 <50%' },
    ]},
    { group: '新高新低 / 涨跌幅', items: [
      { id: 'new_high',                      label: '创历史新高 5 日内' },
      { id: 'new_low',                       label: '创历史新低 5 日内' },
      { id: 'change_consecutive_above_5',    label: '涨跌幅连续 5 天 >5%' },
      { id: 'change_consecutive_below_5',    label: '涨跌幅连续 5 天 <-5%' },
      { id: 'change_consecutive_0_5',        label: '涨跌幅连续 5 天 0-5%' },
      { id: 'change_consecutive_neg5_0',     label: '涨跌幅连续 5 天 -5-0%' },
    ]},
    { group: '市值 / 量价', items: [
      { id: 'float_cap_range',       label: '流通市值 50-200 亿' },
      { id: 'float_share_range',     label: '流通股本 5-10 亿' },
      { id: 'volume_ratio_range',    label: '量比 1.5-3' },
      { id: 'turnover_consecutive',  label: '换手率连续 1 天 1-5%' },
      { id: 'chip_profit_range',     label: '筹码盈利比 10-30%' },
    ]},
    { group: '主题概念', items: [
      { id: 'inst_research',  label: '机构密集调研' },
      { id: 'ah_premium',     label: 'AH 股比价' },
      { id: 'pv',             label: '光伏概念' },
      { id: 'brain_machine',  label: '脑机接口' },
      { id: 'storage',        label: '储能' },
      { id: 'ai_agent',       label: 'AI 智能体' },
    ]},
  ];

  var DEFAULT_STRATEGY = 'low_pb_pe';

  function init() {
    // 策略下拉（按分组）
    var sel = $('cond-strategy');
    if (sel && !sel.dataset.filled) {
      STRATEGIES.forEach(function (g) {
        var og = document.createElement('optgroup');
        og.label = g.group;
        g.items.forEach(function (it) {
          var op = document.createElement('option');
          op.value = it.id;
          op.textContent = it.label + '  （' + it.id + '）';
          if (it.id === DEFAULT_STRATEGY) op.selected = true;
          og.appendChild(op);
        });
        sel.appendChild(og);
      });
      sel.dataset.filled = '1';
    }

    var btn = $('cond-run-btn');
    if (btn && !btn.dataset.bound) {
      btn.addEventListener('click', runConditions);
      btn.dataset.bound = '1';
    }
    var q = $('cond-query');
    if (q && !q.dataset.bound) {
      q.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); runConditions(); }
      });
      q.dataset.bound = '1';
    }
  }

  function currentStrategyLabel(id) {
    for (var i = 0; i < STRATEGIES.length; i++) {
      for (var j = 0; j < STRATEGIES[i].items.length; j++) {
        if (STRATEGIES[i].items[j].id === id) return STRATEGIES[i].items[j].label;
      }
    }
    return id;
  }

  async function runConditions() {
    var strategy = ($('cond-strategy') || {}).value || '';
    var q = (($('cond-query') || {}).value || '').trim();
    var limit = parseInt(($('cond-limit') || {}).value || '50', 10);
    if (!Number.isFinite(limit)) limit = 50;
    limit = Math.max(1, Math.min(500, limit));
    if (!strategy && !q) { alert('请至少选择一个预设策略或填写自定义条件'); return; }

    var resultsCard = $('cond-results-card');
    var titleEl = $('cond-results-title');
    var countEl = $('cond-count');
    var results = $('cond-results');
    if (resultsCard) resultsCard.style.display = '';
    showLoading(results);

    var qs = [];
    if (q) qs.push('q=' + encodeURIComponent(q));
    else if (strategy) qs.push('strategy=' + encodeURIComponent(strategy));
    if (limit) qs.push('limit=' + encodeURIComponent(limit));
    var url = 'realtime/conditions' + (qs.length ? '?' + qs.join('&') : '');

    try {
      var data = await api(url);
      var items = Array.isArray(data) ? data : (data.items || []);
      if (titleEl) {
        titleEl.textContent = q
          ? '自定义条件：' + q
          : '预设策略：' + currentStrategyLabel(strategy);
      }
      if (countEl) countEl.textContent = '命中 ' + items.length + ' 只';

      if (!items.length) { showEmpty(results, '无匹配结果'); return; }

      renderTable(results, [
        { key: 'symbol', label: '代码', width: '100px',
          render: function (v, row) { return v || row.code || '-'; } },
        { key: 'name', label: '名称', width: '120px' },
        { key: 'last', label: '最新价', align: 'right', width: '90px',
          render: function (v) { return v != null ? formatNumber(v, 2) : '-'; } },
        { key: 'change_percent', label: '涨跌幅', align: 'right', width: '90px',
          render: function (v) {
            // 海通 /conditions 返回的 change_percent 已经是百分比值
            var p = formatPctValue(v);
            return el('span', { className: p.className }, p.text);
          },
        },
      ], items, { emptyText: '无匹配结果' });
    } catch (err) {
      console.error('[conditions] error:', err);
      if (countEl) countEl.textContent = '';
      showError(results, '查询失败：' + (err.message || '未知错误'));
    }
  }

  FD.registerPage('conditions', init);
})();
