/**
 * fin-data 基金市场看板（阶段 1 MVP）
 * 后端：/api/v1/composite/fund-market-overview|types|performance|etf|flows
 * 模式：IIFE + FD.registerPage('fund-market', init)，原生 ES5
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var $ = FD.$, el = FD.el, api = FD.api;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;

  var _tab = 'overview';
  var _period = '1y';
  var _sort = 'return';
  var _charts = [];
  var _pendingEls = [];
  var _resizeHandler = null;
  var _visObs = null;

  var TABS = [
    { key: 'overview', label: '总览' },
    { key: 'types', label: '类型结构' },
    { key: 'performance', label: '业绩风险' },
    { key: 'etf', label: '指数基金' },
    { key: 'flows', label: '资金流' }
  ];

  var PERIODS = [
    { key: '1m', label: '1月' },
    { key: '3m', label: '3月' },
    { key: '6m', label: '6月' },
    { key: '1y', label: '1年' },
    { key: '3y', label: '3年' },
    { key: 'ytd', label: '今年' }
  ];

  function dash(v, digits) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    return typeof digits === 'number' ? n.toFixed(digits) : String(n);
  }

  function clsChg(v) {
    var n = Number(v);
    if (!isFinite(n) || n === 0) return '';
    return n > 0 ? 'up' : 'down';
  }

  function themeColors() {
    var dark = document.documentElement.getAttribute('data-theme') === 'dark';
    return {
      accent: dark ? '#D97757' : '#C96442',
      line2: dark ? '#86A789' : '#3F8559',
      axis: dark ? '#A39E90' : '#8A8578',
      split: dark ? '#3A3832' : '#E5E1D8',
      tipBg: dark ? '#2A2824' : '#ffffff',
      tipBorder: dark ? '#3A3832' : '#E5E1D8',
      tipText: dark ? '#F5F3EE' : '#2D2B26'
    };
  }

  function ensureEcharts() {
    var e = window.echarts;
    return (e && typeof e.init === 'function') ? e : null;
  }

  function isPageVisible() {
    var page = document.getElementById('page-fund-market');
    if (!page || !page.classList.contains('page-active')) return false;
    return page.offsetWidth > 0 || page.offsetHeight > 0;
  }

  function bindVisibility() {
    if (_visObs) return;
    var page = document.getElementById('page-fund-market');
    if (page && window.MutationObserver) {
      _visObs = new MutationObserver(function () {
        if (isPageVisible()) flushPendingAndResize();
      });
      _visObs.observe(page, { attributes: true, attributeFilter: ['class'] });
    }
    window.addEventListener('hashchange', onHashChange);
  }

  function onHashChange() {
    if (isPageVisible()) flushPendingAndResize();
  }

  function queuePending(node) {
    var i;
    for (i = 0; i < _pendingEls.length; i++) {
      if (_pendingEls[i] === node) return;
    }
    _pendingEls.push(node);
  }

  function flushPendingAndResize() {
    var els = _pendingEls.slice();
    _pendingEls = [];
    var i;
    for (i = 0; i < els.length; i++) {
      try {
        if (els[i] && typeof els[i]._fmApply === 'function') els[i]._fmApply();
      } catch (err) {
        console.error('[fund-market] echart pending init:', err);
      }
    }
    resizeCharts();
  }

  function resizeCharts() {
    var i;
    for (i = 0; i < _charts.length; i++) {
      try {
        if (_charts[i] && !_charts[i].isDisposed()) _charts[i].resize();
      } catch (e) { /* ignore */ }
    }
  }

  function ensureResizeListener() {
    if (_resizeHandler) return;
    _resizeHandler = function () { resizeCharts(); };
    window.addEventListener('resize', _resizeHandler);
  }

  function disposeCharts() {
    var i;
    for (i = 0; i < _charts.length; i++) {
      try {
        if (_charts[i] && !_charts[i].isDisposed()) _charts[i].dispose();
      } catch (e) { /* ignore */ }
    }
    _charts = [];
    _pendingEls = [];
    if (_resizeHandler) {
      window.removeEventListener('resize', _resizeHandler);
      _resizeHandler = null;
    }
    if (_visObs) {
      _visObs.disconnect();
      _visObs = null;
    }
    window.removeEventListener('hashchange', onHashChange);
  }

  function initBarChart(node, labels, values) {
    var lib = ensureEcharts();
    if (!lib || !node) return null;
    bindVisibility();
    var tc = themeColors();
    var option = {
      tooltip: { trigger: 'axis', backgroundColor: tc.tipBg, borderColor: tc.tipBorder, textStyle: { color: tc.tipText } },
      grid: { left: 48, right: 16, top: 24, bottom: 72 },
      xAxis: {
        type: 'category',
        data: labels,
        axisLabel: { color: tc.axis, rotate: 30 },
        axisLine: { lineStyle: { color: tc.split } }
      },
      yAxis: {
        type: 'value',
        name: '亿元',
        axisLabel: { color: tc.axis },
        splitLine: { lineStyle: { color: tc.split } }
      },
      series: [{
        type: 'bar',
        data: values,
        itemStyle: { color: tc.accent }
      }]
    };
    function apply() {
      var inst = lib.getInstanceByDom(node);
      var w = node.clientWidth, h = node.clientHeight;
      if (!w || !h) {
        queuePending(node);
        setTimeout(function () { try { if (node._fmApply) node._fmApply(); } catch (e) { /* ignore */ } }, 250);
        return null;
      }
      if (!inst) {
        inst = lib.init(node);
        _charts.push(inst);
        ensureResizeListener();
      }
      inst.setOption(option, true);
      try { if (!inst.isDisposed()) inst.resize(); } catch (e) { /* ignore */ }
      return inst;
    }
    node._fmApply = apply;
    if (!isPageVisible()) {
      queuePending(node);
      setTimeout(function () { try { if (node._fmApply) node._fmApply(); } catch (e) { /* ignore */ } }, 250);
      return lib.getInstanceByDom(node) || null;
    }
    return apply();
  }

  function ensureDom() {
    var root = document.querySelector('.fd-scope') || document;
    var page = root.querySelector('#page-fund-market') || root.querySelector('#fd-page-fund-market');
    if (!page) {
      var container = root.querySelector('.page-container');
      if (!container) return null;
      page = el('section', { id: 'page-fund-market', className: 'page' });
      page.appendChild(el('div', { className: 'page-header' },
        el('h3', {}, '基金市场'),
        el('div', { style: { display: 'flex', gap: '8px', alignItems: 'center' } },
          el('span', { className: 'text-muted', id: 'fund-market-meta' }),
          el('button', { className: 'btn btn-secondary btn-sm', id: 'fund-market-refresh-btn' }, '刷新')
        )
      ));
      page.appendChild(el('div', { className: 'text-muted precious-disclaimer', id: 'fund-market-disclaimer' },
        '口径：规模为 ifund 最新披露（亿元，非实时）。权益占比=股票+混合。ETF/资金流无数据时如实留空。不构成投资建议。'
      ));
      page.appendChild(el('div', { id: 'fund-market-list' }));
      container.appendChild(page);
    }
    var list = $('fund-market-list');
    if (list) return list;
    list = el('div', { id: 'fund-market-list' });
    page.appendChild(list);
    return list;
  }

  function metricCard(label, value, sub) {
    return el('div', { className: 'card', style: { padding: '10px 12px', minWidth: '0' } },
      el('div', { className: 'text-muted', style: { fontSize: '12px' } }, label),
      el('div', { className: 'precious-card-price', style: { fontSize: '20px', fontWeight: '600' } }, value),
      el('div', { className: 'text-muted', style: { fontSize: '11px', marginTop: '4px' } }, sub || '')
    );
  }

  function simpleTable(headers, rows) {
    var trh = el('tr', {});
    var hi;
    for (hi = 0; hi < headers.length; hi++) trh.appendChild(el('th', {}, headers[hi]));
    var thead = el('thead', {});
    thead.appendChild(trh);
    var tbody = el('tbody', {});
    var i, j, tr, empty;
    if (!rows || !rows.length) {
      empty = el('td', { className: 'text-muted' }, '暂无数据');
      empty.setAttribute('colspan', String(headers.length));
      tbody.appendChild(el('tr', {}, empty));
    } else {
      for (i = 0; i < rows.length; i++) {
        tr = el('tr', {});
        for (j = 0; j < rows[i].length; j++) tr.appendChild(el('td', {}, rows[i][j]));
        tbody.appendChild(tr);
      }
    }
    return el('div', { style: { overflowX: 'auto' } },
      el('table', { className: 'table' }, thead, tbody)
    );
  }

  function noteLine(text) {
    return el('div', { className: 'text-muted', style: { fontSize: '12px', marginTop: '8px', lineHeight: '1.6' } }, text || '');
  }

  function setMeta(text) {
    var meta = $('fund-market-meta');
    if (meta) meta.textContent = text || '';
  }

  function renderOverview(data) {
    var host = $('fm-pane-overview');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '总览加载失败');
      return;
    }
    var cards = el('div', { className: 'stat-grid', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' } },
      metricCard('基金总数', dash(data.fund_total, 0) + ' 只', 'funds 表'),
      metricCard('总规模', dash(data.total_scale, 2) + ' 亿', '有规模 ' + dash(data.funds_with_scale, 0) + ' 只'),
      metricCard('权益占比', dash(data.equity_pct, 2) + '%', '股票+混合 / 总规模'),
      metricCard('头部集中度', dash(data.head_concentration_pct, 2) + '%', '规模前 10 公司')
    );
    host.appendChild(cards);
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '市场摘要'),
      el('div', { style: { fontSize: '13px', lineHeight: '1.7' } }, data.summary || '—')
    ));

    var typeRows = (data.type_distribution || []).map(function (r) {
      return [r.fund_type || '—', r.category || '—', dash(r.count, 0), dash(r.scale, 2)];
    });
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '类型分布（按规模）'),
      simpleTable(['原始类型', '归类', '数量', '规模(亿)'], typeRows)
    ));

    var coRows = (data.top_companies || []).map(function (r) {
      return [r.fund_company || '—', dash(r.count, 0), dash(r.scale, 2)];
    });
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '规模 Top10 基金公司'),
      simpleTable(['公司', '只数', '规模(亿)'], coRows)
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderTypes(data) {
    var host = $('fm-pane-types');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '类型结构加载失败');
      return;
    }
    var cats = data.categories || [];
    var rows = cats.map(function (r) {
      return [r.category, dash(r.count, 0), dash(r.scale, 2), dash(r.avg_return_1y, 2), dash(r.avg_return_3y, 2), dash(r.avg_sharpe_1y, 2)];
    });
    host.appendChild(el('div', { className: 'card', style: { padding: '12px' } },
      el('h4', { className: 'card-title' }, '九大类结构'),
      simpleTable(['类别', '数量', '规模(亿)', '平均1年收益%', '平均3年收益%', '平均1年夏普'], rows)
    ));
    var chartCard = el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '规模柱状'),
      el('div', { id: 'fm-type-chart', style: { height: '320px' } })
    );
    host.appendChild(chartCard);
    host.appendChild(noteLine((data.mapping || '') + '。' + (data.note || '')));
    initBarChart(
      $('fm-type-chart'),
      cats.map(function (r) { return r.category; }),
      cats.map(function (r) { return Number(r.scale) || 0; })
    );
  }

  function renderPerformance(data) {
    var host = $('fm-pane-performance');
    if (!host) return;
    var tableHost = $('fm-perf-table');
    if (!tableHost) {
      host.innerHTML = '';
      return;
    }
    tableHost.innerHTML = '';
    if (!data || data.success === false) {
      showError(tableHost, (data && (data.note || data.error)) || '榜单加载失败');
      return;
    }
    var rows = (data.items || []).map(function (r, idx) {
      var retCls = clsChg(r['return']);
      return [
        String(idx + 1),
        r.fund_code || '—',
        r.name || '—',
        r.category || r.type || '—',
        r.company || '—',
        dash(r.scale, 2),
        el('span', { className: retCls }, dash(r['return'], 2)),
        dash(r.drawdown, 2),
        dash(r.sharpe, 2)
      ];
    });
    tableHost.appendChild(simpleTable(
      ['#', '代码', '名称', '类型', '公司', '规模(亿)', '收益%', '回撤%', '夏普'],
      rows
    ));
    var note = $('fm-perf-note');
    if (note) note.textContent = data.note || '';
  }

  function renderEtf(data) {
    var host = $('fm-pane-etf');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '指数基金加载失败');
      return;
    }
    host.appendChild(el('div', { className: 'stat-grid', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' } },
      metricCard('ETF/指数只数', dash(data.etf_count, 0), 'ifund 口径'),
      metricCard('合计规模', dash(data.etf_scale, 2) + ' 亿', '最新披露'),
      metricCard('tushare ETF', data.tushare_etf_count == null ? '—' : dash(data.tushare_etf_count, 0), '对照')
    ));
    var topRows = (data.top20 || []).map(function (r) {
      return [r.fund_code || '—', r.name || '—', r.type || '—', r.company || '—', dash(r.scale, 2)];
    });
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '规模 Top20'),
      simpleTable(['代码', '名称', '类型', '公司', '规模(亿)'], topRows)
    ));
    var flowRows = function (arr) {
      return (arr || []).map(function (r) {
        return [r.ts_code || '—', r.name || '—', dash(r.share_from, 2), dash(r.share_to, 2), dash(r.share_chg, 2), (r.date_from || '') + '→' + (r.date_to || '')];
      });
    };
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '近十日份额流入'),
      simpleTable(['代码', '名称', '期初', '期末', '变动', '区间'], flowRows(data.share_inflow))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '近十日份额流出'),
      simpleTable(['代码', '名称', '期初', '期末', '变动', '区间'], flowRows(data.share_outflow))
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderFlows(data) {
    var host = $('fm-pane-flows');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '资金流加载失败');
      return;
    }
    host.appendChild(el('div', { className: 'stat-grid', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' } },
      metricCard('近90天新发', dash(data.new_count, 0) + ' 只', '自 ' + (data.since || '—')),
      metricCard('tushare 对照', data.tushare_new_count == null ? '—' : dash(data.tushare_new_count, 0) + ' 只', 'fund_basic E+O')
    ));
    var catRows = (data.new_by_category || []).map(function (r) {
      return [r.category || '—', dash(r.count, 0), dash(r.scale, 2)];
    });
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '新发按类型'),
      simpleTable(['类别', '只数', '规模(亿)'], catRows)
    ));
    var newRows = (data.new_issues || []).map(function (r) {
      return [r.establish_date || '—', r.fund_code || '—', r.name || '—', r.category || r.type || '—', r.company || '—', dash(r.scale, 2)];
    });
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '新发明细'),
      simpleTable(['成立日', '代码', '名称', '类型', '公司', '规模(亿)'], newRows)
    ));
    var flowRows = function (arr) {
      return (arr || []).map(function (r) {
        return [r.ts_code || '—', r.name || '—', dash(r.share_chg, 2), (r.date_from || '') + '→' + (r.date_to || '')];
      });
    };
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '份额流入（推算）'),
      simpleTable(['代码', '名称', '份额变动', '区间'], flowRows(data.share_inflow))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '份额流出（推算）'),
      simpleTable(['代码', '名称', '份额变动', '区间'], flowRows(data.share_outflow))
    ));
    host.appendChild(noteLine(data.note));
  }

  function showTab(key) {
    _tab = key;
    var tabs = $('fm-tabs');
    if (tabs) {
      var btns = tabs.querySelectorAll('.tab-item');
      var i;
      for (i = 0; i < btns.length; i++) {
        if (btns[i].getAttribute('data-tab') === key) btns[i].classList.add('active');
        else btns[i].classList.remove('active');
      }
    }
    var panes = ['overview', 'types', 'performance', 'etf', 'flows'];
    var j, node;
    for (j = 0; j < panes.length; j++) {
      node = $('fm-pane-' + panes[j]);
      if (node) node.style.display = panes[j] === key ? '' : 'none';
    }
    if (key === 'types') flushPendingAndResize();
  }

  function buildShell(list) {
    list.innerHTML = '';
    var tabBar = el('div', { className: 'tabs', id: 'fm-tabs' });
    var i, btn;
    for (i = 0; i < TABS.length; i++) {
      btn = el('button', {
        className: 'tab-item' + (TABS[i].key === _tab ? ' active' : ''),
        type: 'button'
      }, TABS[i].label);
      btn.setAttribute('data-tab', TABS[i].key);
      btn.addEventListener('click', (function (k) {
        return function () { showTab(k); };
      })(TABS[i].key));
      tabBar.appendChild(btn);
    }
    list.appendChild(tabBar);

    list.appendChild(el('div', { id: 'fm-pane-overview' }));
    list.appendChild(el('div', { id: 'fm-pane-types', style: { display: 'none' } }));

    var perf = el('div', { id: 'fm-pane-performance', style: { display: 'none' } });
    var toolbar = el('div', { className: 'form-row', style: { gap: '8px', flexWrap: 'wrap', margin: '12px 0' } });
    var pSel = el('select', { id: 'fm-period', className: 'form-input', style: { width: '120px' } });
    for (i = 0; i < PERIODS.length; i++) {
      pSel.appendChild(el('option', { value: PERIODS[i].key }, PERIODS[i].label));
    }
    pSel.value = _period;
    pSel.addEventListener('change', function () {
      _period = pSel.value;
      loadPerformance();
    });
    var sSel = el('select', { id: 'fm-sort', className: 'form-input', style: { width: '120px' } });
    sSel.appendChild(el('option', { value: 'return' }, '按收益'));
    sSel.appendChild(el('option', { value: 'drawdown' }, '按回撤'));
    sSel.appendChild(el('option', { value: 'sharpe' }, '按夏普'));
    sSel.value = _sort;
    sSel.addEventListener('change', function () {
      _sort = sSel.value;
      loadPerformance();
    });
    toolbar.appendChild(pSel);
    toolbar.appendChild(sSel);
    perf.appendChild(toolbar);
    perf.appendChild(el('div', { id: 'fm-perf-table' }));
    perf.appendChild(el('div', { className: 'text-muted', id: 'fm-perf-note', style: { fontSize: '12px', marginTop: '8px' } }));
    list.appendChild(perf);

    list.appendChild(el('div', { id: 'fm-pane-etf', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'fm-pane-flows', style: { display: 'none' } }));
  }

  async function loadOverview() {
    var host = $('fm-pane-overview');
    if (host) showLoading(host, '加载总览…');
    try {
      var data = await api('composite/fund-market-overview', { timeoutMs: 45000 });
      renderOverview(data);
      setMeta(data && data.fetch_time ? ('更新 ' + data.fetch_time) : '');
    } catch (err) {
      if (host) showError(host, '总览失败：' + err.message);
    }
  }

  async function loadTypes() {
    var host = $('fm-pane-types');
    if (host) showLoading(host, '加载类型结构…');
    try {
      var data = await api('composite/fund-market-types', { timeoutMs: 45000 });
      renderTypes(data);
    } catch (err) {
      if (host) showError(host, '类型结构失败：' + err.message);
    }
  }

  async function loadPerformance() {
    var host = $('fm-perf-table') || $('fm-pane-performance');
    if (host) showLoading(host, '加载榜单…');
    try {
      var data = await api('composite/fund-market-performance?period=' + encodeURIComponent(_period) + '&sort=' + encodeURIComponent(_sort) + '&limit=20', { timeoutMs: 45000 });
      renderPerformance(data);
    } catch (err) {
      if (host) showError(host, '榜单失败：' + err.message);
    }
  }

  async function loadEtf() {
    var host = $('fm-pane-etf');
    if (host) showLoading(host, '加载指数基金…');
    try {
      var data = await api('composite/fund-market-etf', { timeoutMs: 45000 });
      renderEtf(data);
    } catch (err) {
      if (host) showError(host, '指数基金失败：' + err.message);
    }
  }

  async function loadFlows() {
    var host = $('fm-pane-flows');
    if (host) showLoading(host, '加载资金流…');
    try {
      var data = await api('composite/fund-market-flows', { timeoutMs: 45000 });
      renderFlows(data);
    } catch (err) {
      if (host) showError(host, '资金流失败：' + err.message);
    }
  }

  async function refreshAll() {
    setMeta('加载中…');
    await loadOverview();
    await loadTypes();
    await loadPerformance();
    await loadEtf();
    await loadFlows();
    showTab(_tab);
  }

  function init() {
    var list = ensureDom();
    if (!list) return;
    buildShell(list);
    var btn = $('fund-market-refresh-btn');
    if (btn) btn.addEventListener('click', refreshAll);
    refreshAll();
    return function () {
      disposeCharts();
      if (btn) btn.removeEventListener('click', refreshAll);
    };
  }

  FD.registerPage('fund-market', init);
})();
