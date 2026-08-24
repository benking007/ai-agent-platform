/**
 * fin-data 基金市场看板（阶段 3）
 * 后端：/api/v1/composite/fund-market-{overview|types|performance|etf|flows|companies|holdings|style|managers|report|ai-themes|ai-herding|daily-brief} + POST fund-market-ai-pick / fund-market-ai-feedback
 * 模式：IIFE + FD.registerPage('fund-market', init)，原生 ES5
 * ECharts：先 dispose 再动 DOM，禁止对图表容器 innerHTML 清空后再复用旧实例
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var $ = FD.$, el = FD.el, api = FD.api;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;
  var fundLink = FD.fundLink || function (code, name) { return name || '—'; };
  var stockLink = FD.stockLink || function (code, name) { return name || '—'; };

  function stockName(code, name) {
    return stockLink(code, (name == null || name === '') ? (code || '—') : name);
  }

  var _tab = 'overview';
  var _period = '1y';
  var _sort = 'return';
  var _charts = [];
  var _pendingEls = [];
  var _resizeHandler = null;
  var _visObs = null;

  var TAB_GROUPS = [
    {
      title: '市场',
      tabs: [
        { key: 'overview', label: '总览' },
        { key: 'types', label: '类型结构' },
        { key: 'performance', label: '业绩风险' },
        { key: 'etf', label: '指数基金' },
        { key: 'flows', label: '资金流' }
      ]
    },
    {
      title: '增强',
      tabs: [
        { key: 'companies', label: '公司分析' },
        { key: 'holdings', label: '持仓赛道' },
        { key: 'style', label: '风格' },
        { key: 'managers', label: '基金经理' },
        { key: 'report', label: '周报' }
      ]
    },
    {
      title: 'AI 洞察',
      tabs: [
        { key: 'ai-themes', label: '赛道押注' },
        { key: 'ai-herding', label: '抱团预警' },
        { key: 'daily-brief', label: '日报' },
        { key: 'ai-pick', label: 'AI 选基' }
      ]
    }
  ];
  var TABS = TAB_GROUPS[0].tabs.concat(TAB_GROUPS[1].tabs, TAB_GROUPS[2].tabs);
  var PANE_KEYS = TABS.map(function (t) { return t.key; });
  var AI_PICK_HISTORY_KEY = 'fm_ai_pick_history';
  var AI_PICK_HISTORY_MAX = 5;
  var _aiPickLast = null;
  var SLOW_REFRESH_MS = 5 * 60 * 1000;
  var _slowTimer = null;
  var _silentRefresh = false;
  var _lastAsOf = '';
  var _slowTickCount = 0;

  var apiRaw = FD.api;
  var showLoadingRaw = FD.showLoading;
  var showErrorRaw = FD.showError;
  api = function (path, opts) {
    return apiRaw(path, opts).then(function (data) {
      try { noteAsOf(data); } catch (e) { /* ignore */ }
      return data;
    });
  };
  showLoading = function (node, msg) {
    if (_silentRefresh) return;
    return showLoadingRaw(node, msg);
  };
  showError = function (node, msg) {
    if (_silentRefresh) {
      console.error('[fund-market] silent refresh:', msg);
      return;
    }
    return showErrorRaw(node, msg);
  };

  function resolveIntervalMs(defaultMs) {
    try {
      var raw = ((location.hash.split('?')[1] || location.search || '') + '').replace(/^\?/, '');
      var m = /(?:^|&)refresh_ms=(\d+)/.exec(raw);
      if (m) {
        var n = parseInt(m[1], 10);
        if (n >= 10000 && n <= 600000) return n;
      }
    } catch (e) { /* ignore */ }
    return defaultMs;
  }

  function inRefreshWindow() {
    var now = new Date();
    var day = now.getDay();
    if (day === 0 || day === 6) return false;
    var minutes = now.getHours() * 60 + now.getMinutes();
    return minutes >= 9 * 60 && minutes <= 17 * 60 + 30;
  }

  function pageHidden() {
    return !!(document.hidden || document.visibilityState === 'hidden');
  }

  function hashOnPage(pageKey) {
    var h = (location.hash || '').replace(/^#/, '').split('?')[0];
    return h === pageKey;
  }

  function pickAsOf(data) {
    if (!data || typeof data !== 'object') return '';
    var v = data.as_of || data.fetched_at || data.fetch_time || data.date_label || '';
    return v ? String(v) : '';
  }

  function noteAsOf(data) {
    var v = pickAsOf(data);
    if (v) _lastAsOf = v;
    paintRefreshBadge();
  }

  function formatRefreshBadge(asOf) {
    var hint = '每 5 分钟自动刷新';
    if (asOf) return '数据时间 ' + asOf + ' · ' + hint;
    return hint;
  }

  function ensureRefreshBadge() {
    var node = $('fund-market-refresh-badge');
    if (node) return node;
    node = el('span', { className: 'badge badge-muted', id: 'fund-market-refresh-badge', style: { fontSize: '12px' } });
    var after = $('fund-market-meta');
    if (after && after.parentNode) after.parentNode.insertBefore(node, after.nextSibling);
    return node;
  }

  function paintRefreshBadge() {
    var node = ensureRefreshBadge();
    if (!node) return;
    node.textContent = formatRefreshBadge(_lastAsOf);
  }

  function canAutoRefresh() {
    if (pageHidden()) return false;
    if (!isPageVisible()) return false;
    if (!hashOnPage('fund-market')) return false;
    if (!inRefreshWindow()) return false;
    return true;
  }

  function loadCurrentTab() {
    if (_tab === 'overview') return loadOverview();
    if (_tab === 'types') return loadTypes();
    if (_tab === 'performance') return loadPerformance();
    if (_tab === 'etf') return loadEtf();
    if (_tab === 'flows') return loadFlows();
    if (_tab === 'companies') return loadCompanies();
    if (_tab === 'holdings') return loadHoldings();
    if (_tab === 'style') return loadStyle();
    if (_tab === 'managers') return loadManagers();
    if (_tab === 'report') return loadReport();
    if (_tab === 'ai-themes') return loadAiThemes();
    if (_tab === 'ai-herding') return loadAiHerding();
    if (_tab === 'daily-brief') return loadDailyBrief();
    return Promise.resolve();
  }

  function onSlowTick() {
    if (!canAutoRefresh()) return;
    _slowTickCount += 1;
    _silentRefresh = true;
    Promise.resolve(loadCurrentTab()).then(function () {
      _silentRefresh = false;
    }, function () {
      _silentRefresh = false;
    });
  }

  function startSlowRefresh() {
    if (_slowTimer) return;
    paintRefreshBadge();
    _slowTimer = setInterval(onSlowTick, resolveIntervalMs(SLOW_REFRESH_MS));
    try {
      window.__fdFundRefresh = {
        slowMs: resolveIntervalMs(SLOW_REFRESH_MS),
        getSlowTimer: function () { return _slowTimer; },
        getTickCount: function () { return _slowTickCount; },
        tick: onSlowTick
      };
    } catch (e) { /* ignore */ }
  }

  function stopSlowRefresh() {
    if (_slowTimer) { clearInterval(_slowTimer); _slowTimer = null; }
  }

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
      accent: dark ? '#1677FF' : '#1677FF',
      line2: dark ? '#3C8618' : '#389E0D',
      axis: dark ? '#7D7D7D' : '#8C8C8C',
      split: dark ? '#424242' : '#D9D9D9',
      tipBg: dark ? '#1F1F1F' : '#ffffff',
      tipBorder: dark ? '#424242' : '#D9D9D9',
      tipText: dark ? '#E5E5E5' : '#1F1F1F'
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

  function disposeNodeChart(node) {
    var lib = ensureEcharts();
    if (!lib || !node) return;
    try {
      var inst = lib.getInstanceByDom(node);
      if (inst && !inst.isDisposed()) inst.dispose();
      _charts = _charts.filter(function (c) { return c !== inst; });
    } catch (e) { /* ignore */ }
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

  function initBarChart(node, labels, values, yName) {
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
        name: yName || '亿元',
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
        '口径：规模为 ifund 最新披露（亿元，非实时）。权益占比=股票+混合。ETF/资金流无数据时如实留空。历史业绩不代表未来表现，基金投资有风险，不构成投资建议。'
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
        tr = el('tr', { className: i % 2 ? 'row-stripe' : '' });
        for (j = 0; j < rows[i].length; j++) tr.appendChild(el('td', {}, rows[i][j]));
        tbody.appendChild(tr);
      }
    }
    return el('div', { style: { overflowX: 'auto' } },
      el('table', { className: 'data-table' }, thead, tbody)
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
    disposeNodeChart($('fm-type-chart'));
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
        fundLink(r.fund_code, r.name || '—'),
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
      return [r.fund_code || '—', fundLink(r.fund_code, r.name || '—'), r.type || '—', r.company || '—', dash(r.scale, 2)];
    });
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '规模 Top20'),
      simpleTable(['代码', '名称', '类型', '公司', '规模(亿)'], topRows)
    ));
    var flowRows = function (arr) {
      return (arr || []).map(function (r) {
        return [r.ts_code || '—', fundLink(r.ts_code || r.fund_code, r.name || '—'), dash(r.share_from, 2), dash(r.share_to, 2), dash(r.share_chg, 2), (r.date_from || '') + '→' + (r.date_to || '')];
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
      return [r.establish_date || '—', r.fund_code || '—', fundLink(r.fund_code, r.name || '—'), r.category || r.type || '—', r.company || '—', dash(r.scale, 2)];
    });
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '新发明细'),
      simpleTable(['成立日', '代码', '名称', '类型', '公司', '规模(亿)'], newRows)
    ));
    var flowRows = function (arr) {
      return (arr || []).map(function (r) {
        return [r.ts_code || '—', fundLink(r.ts_code || r.fund_code, r.name || '—'), dash(r.share_chg, 2), (r.date_from || '') + '→' + (r.date_to || '')];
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

  function renderCompanies(data) {
    var host = $('fm-pane-companies');
    if (!host) return;
    disposeNodeChart($('fm-co-chart'));
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '公司分析加载失败');
      return;
    }
    host.appendChild(el('div', { className: 'stat-grid', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' } },
      metricCard('基金公司', dash(data.company_count, 0) + ' 家', '有公司名'),
      metricCard('合计规模', dash(data.total_scale, 2) + ' 亿', '最新披露'),
      metricCard('CR5', dash(data.cr5_pct, 2) + '%', '规模前 5 / 总规模'),
      metricCard('CR10', dash(data.cr10_pct, 2) + '%', '规模前 10 / 总规模')
    ));
    var rows = (data.top20 || []).map(function (r, idx) {
      var line = (r.product_line || []).map(function (p) {
        return (p.category || '') + ' ' + dash(p.count, 0);
      }).join('；');
      return [
        String(idx + 1),
        r.fund_company || '—',
        dash(r.count, 0),
        dash(r.scale, 2),
        dash(r.avg_return_1y, 2),
        dash(r.avg_return_3y, 2),
        dash(r.avg_sharpe_1y, 2),
        line || '—'
      ];
    });
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '公司 Top20'),
      simpleTable(['#', '公司', '只数', '规模(亿)', '平均1年%', '平均3年%', '平均夏普', '产品线 top5'], rows)
    ));
    var chartCard = el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '规模柱状（Top10）'),
      el('div', { id: 'fm-co-chart', style: { height: '320px' } })
    );
    host.appendChild(chartCard);
    host.appendChild(noteLine(data.note));
    var top10 = (data.top20 || []).slice(0, 10);
    initBarChart(
      $('fm-co-chart'),
      top10.map(function (r) { return r.fund_company || ''; }),
      top10.map(function (r) { return Number(r.scale) || 0; })
    );
  }

  function renderHoldings(data) {
    var host = $('fm-pane-holdings');
    if (!host) return;
    disposeNodeChart($('fm-hold-chart'));
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '持仓赛道加载失败');
      return;
    }
    host.appendChild(el('div', { className: 'stat-grid', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' } },
      metricCard('持仓季', data.quarter || '—', '股票 ' + dash(data.row_count, 0) + ' 行'),
      metricCard('覆盖基金', dash(data.fund_count, 0) + ' 只', '股票 ' + dash(data.asset_count, 0) + ' 只'),
      metricCard('未分类', dash(data.unmapped_count, 0) + ' 只', '无行业映射')
    ));
    var l1 = data.industry_l1 || [];
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '申万一行业配置'),
      simpleTable(['行业', '持有市值', '基金数', '股票数', '占比%'], l1.map(function (r) {
        return [r.sw_l1 || '—', dash(r.market_value, 2), dash(r.funds, 0), dash(r.assets, 0), dash(r.pct, 2)];
      }))
    ));
    var chartCard = el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '行业市值柱状'),
      el('div', { id: 'fm-hold-chart', style: { height: '320px' } })
    );
    host.appendChild(chartCard);
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '赛道热度（申万二 top20）'),
      simpleTable(['二级', '一级', '持有市值', '基金数', '占比%'], (data.hot_l2 || []).map(function (r) {
        return [r.sw_l2 || '—', r.sw_l1 || '—', dash(r.market_value, 2), dash(r.funds, 0), dash(r.pct, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '重仓股 Top50'),
      simpleTable(['代码', '名称', '持有市值', '持有基金数', '占比%'], (data.top50 || []).map(function (r) {
        return [stockName(r.asset_code, r.asset_code || '—'), stockName(r.asset_code, r.asset_name || '—'), dash(r.market_value, 2), dash(r.funds, 0), dash(r.pct, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '抱团度 Top20'),
      simpleTable(['代码', '名称', '持有基金数', '持有市值'], (data.herding_top20 || []).map(function (r) {
        return [stockName(r.asset_code, r.asset_code || '—'), stockName(r.asset_code, r.asset_name || '—'), dash(r.funds, 0), dash(r.market_value, 2)];
      }))
    ));
    host.appendChild(noteLine(data.note));
    var chartSrc = l1.filter(function (r) { return r.sw_l1 && r.sw_l1 !== '未分类'; }).slice(0, 12);
    initBarChart(
      $('fm-hold-chart'),
      chartSrc.map(function (r) { return r.sw_l1; }),
      chartSrc.map(function (r) { return Number(r.market_value) || 0; })
    );
  }

  function renderStyle(data) {
    var host = $('fm-pane-style');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '风格加载失败');
      return;
    }
    host.appendChild(el('div', { className: 'stat-grid', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' } },
      metricCard('持仓季', data.quarter || '—', 'trade_date ' + (data.trade_date || '—')),
      metricCard('已标注', dash(data.annotated_count, 0) + ' / ' + dash((data.top50 || []).length, 0), 'tushare daily_basic')
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '风格分布（数量 / 市值）'),
      simpleTable(['风格', '只数', '持有市值', '占比%'], (data.distribution || []).map(function (r) {
        return [r.key || '—', dash(r.count, 0), dash(r.market_value, 2), dash(r.pct, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '市值风格'),
      simpleTable(['档位', '只数', '持有市值', '占比%'], (data.size_distribution || []).map(function (r) {
        return [r.key || '—', dash(r.count, 0), dash(r.market_value, 2), dash(r.pct, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '估值风格'),
      simpleTable(['档位', '只数', '持有市值', '占比%'], (data.value_distribution || []).map(function (r) {
        return [r.key || '—', dash(r.count, 0), dash(r.market_value, 2), dash(r.pct, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '重仓股风格标注'),
      simpleTable(['代码', '名称', '风格', '流通市值(万)', 'PE_TTM', '持有市值'], (data.top50 || []).map(function (r) {
        return [stockName(r.asset_code, r.asset_code || '—'), stockName(r.asset_code, r.asset_name || '—'), r.style || '—', dash(r.circ_mv, 2), dash(r.pe_ttm, 2), dash(r.market_value, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '风格基金（每风格最多 10）'),
      simpleTable(['代码', '名称', '公司', '主导风格', '风格占比%', '规模(亿)'], (data.top_style_funds || []).map(function (r) {
        return [r.fund_code || '—', fundLink(r.fund_code, r.name || '—'), r.company || '—', r.style || '—', dash(r.style_pct, 2), dash(r.scale, 2)];
      }))
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderManagers(data) {
    var host = $('fm-pane-managers');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '基金经理加载失败');
      return;
    }
    host.appendChild(el('div', { className: 'stat-grid', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' } },
      metricCard('在任经理', dash(data.manager_count, 0) + ' 人', 'tenure 段 ' + dash(data.current_tenure_rows, 0)),
      metricCard('在管≥5只', dash(data.managers_ge5, 0) + ' 人', '按 tenure 基金数')
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '平均任期分布'),
      simpleTable(['区间', '人数'], (data.tenure_distribution || []).map(function (r) {
        return [r.bucket || '—', dash(r.count, 0)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '经理榜 Top30'),
      simpleTable(['经理', '管理规模(亿)', '在管基金', '平均任期天', '最佳任期收益%', '最新任期收益%'], (data.top30 || []).map(function (r) {
        return [r.manager || '—', dash(r.scale, 2), dash(r.fund_count, 0), dash(r.avg_tenure_days, 0), dash(r.best_tenure_return, 2), dash(r.latest_tenure_return, 2)];
      }))
    ));
    host.appendChild(noteLine(data.note));
  }

  function maybeFundMarkdownCell(text) {
    if (text == null) return '—';
    if (typeof text !== 'string') return text;
    var raw = text.replace(/^\*+|\*+$/g, '').replace(/^\s+|\s+$/g, '');
    if (/^\d{6}(?:\.[A-Za-z]+)?$/.test(raw)) return fundLink(raw, raw);
    var m = raw.match(/^(.+?)\s*[（(](\d{6})[）)]\s*$/);
    if (m) return fundLink(m[2], raw);
    return text;
  }

  function appendMarkdown(host, md) {
    var wrap = el('div', { className: 'fm-md', style: { fontSize: '13px', lineHeight: '1.75' } });
    var lines = String(md || '').split('\n');
    var i, line, tableBuf = [];
    function flushTable() {
      if (!tableBuf.length) return;
      var cells = tableBuf.map(function (ln) {
        return ln.replace(/^\|/, '').replace(/\|$/, '').split('|').map(function (c) { return c.trim(); });
      });
      var headers = cells[0] || [];
      var start = 1;
      if (cells[1] && cells[1].every(function (c) { return /^:?-+:?$/.test(c) || c === '---' || c.indexOf('---') === 0; })) {
        start = 2;
      }
      var rows = cells.slice(start).map(function (row) {
        return row.map(function (cell) { return maybeFundMarkdownCell(cell); });
      });
      wrap.appendChild(simpleTable(headers, rows));
      tableBuf = [];
    }
    for (i = 0; i < lines.length; i++) {
      line = lines[i];
      if (line.indexOf('|') === 0) {
        tableBuf.push(line);
        continue;
      }
      flushTable();
      if (!line) continue;
      if (line.indexOf('# ') === 0) {
        wrap.appendChild(el('h3', { className: 'card-title', style: { margin: '12px 0 8px' } }, line.replace(/^#+\s*/, '')));
      } else if (line.indexOf('## ') === 0 || line.indexOf('### ') === 0) {
        wrap.appendChild(el('h4', { className: 'card-title', style: { margin: '12px 0 8px' } }, line.replace(/^#+\s*/, '')));
      } else if (line.indexOf('- ') === 0) {
        wrap.appendChild(el('div', { style: { paddingLeft: '12px' } }, '• ' + line.slice(2)));
      } else {
        wrap.appendChild(el('div', {}, line));
      }
    }
    flushTable();
    host.appendChild(wrap);
  }

  function renderReport(data) {
    var host = $('fm-pane-report');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '周报加载失败');
      return;
    }
    var card = el('div', { className: 'card', style: { padding: '12px' } });
    if (data.markdown) appendMarkdown(card, data.markdown);
    else card.appendChild(el('pre', { style: { whiteSpace: 'pre-wrap', fontSize: '13px' } }, '暂无周报'));
    host.appendChild(card);
    host.appendChild(noteLine(data.note));
  }

  function signalCard(sig) {
    var warn = sig && sig.level === 'warn';
    var border = warn ? '#E39402' : '#3B82C4';
    var bg = warn ? 'rgba(227,148,2,0.12)' : 'rgba(59,130,196,0.12)';
    return el('div', {
      className: 'card',
      style: {
        padding: '10px 12px',
        borderLeft: '3px solid ' + border,
        background: bg
      }
    },
      el('div', { className: 'text-muted', style: { fontSize: '11px' } }, (sig && sig.level ? String(sig.level) : 'info') + ' · ' + ((sig && sig.code) || '')),
      el('div', { style: { fontSize: '13px', marginTop: '4px', lineHeight: '1.6' } }, (sig && sig.message) || '—')
    );
  }

  function renderAiThemes(data) {
    var host = $('fm-pane-ai-themes');
    if (!host) return;
    disposeNodeChart($('fm-ai-theme-chart'));
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '赛道押注加载失败');
      return;
    }
    host.appendChild(el('div', { className: 'stat-grid', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' } },
      metricCard('持仓季', data.quarter || '—', '股票 ' + dash(data.row_count, 0) + ' 行'),
      metricCard('押注基金', dash(data.theme_fund_count, 0) + ' 只', '展示规模 top20'),
      metricCard('拥挤赛道', dash((data.crowded_themes || []).length, 0) + ' 个', '重仓占比≥30%')
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '赛道押注基金 Top20'),
      simpleTable(['代码', '名称', '公司', '规模(亿)', '押注赛道', '占比%', '持有市值'], (data.theme_funds || []).map(function (r) {
        return [r.fund_code || '—', fundLink(r.fund_code, r.name || '—'), r.company || '—', dash(r.scale, 2), r.theme || '—', dash(r.theme_pct, 2), dash(r.theme_mv, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '拥挤赛道 Top20'),
      simpleTable(['二级', '一级', '重仓基金数', '平均占比%'], (data.crowded_themes || []).map(function (r) {
        return [r.sw_l2 || '—', r.sw_l1 || '—', dash(r.concentrated_funds, 0), dash(r.avg_pct, 2)];
      }))
    ));
    var chartCard = el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '赛道集中度（重仓基金数）'),
      el('div', { id: 'fm-ai-theme-chart', style: { height: '320px' } })
    );
    host.appendChild(chartCard);
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '相对市场偏离 Top10'),
      simpleTable(['赛道', '押注占比%', '市场占比%', '偏离'], (data.deviation_top10 || []).map(function (r) {
        return [r.sw_l2 || '—', dash(r.bet_pct, 2), dash(r.market_pct, 2), dash(r.deviation, 2)];
      }))
    ));
    host.appendChild(noteLine(data.note));
    var chartSrc = (data.crowded_themes || []).slice(0, 12);
    initBarChart(
      $('fm-ai-theme-chart'),
      chartSrc.map(function (r) { return r.sw_l2 || ''; }),
      chartSrc.map(function (r) { return Number(r.concentrated_funds) || 0; }),
      '只'
    );
  }

  function renderAiHerding(data) {
    var host = $('fm-pane-ai-herding');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '抱团预警加载失败');
      return;
    }
    var sigWrap = el('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '10px' } });
    var sigs = data.signals || [];
    var si;
    if (!sigs.length) {
      sigWrap.appendChild(el('div', { className: 'text-muted' }, '暂无信号'));
    } else {
      for (si = 0; si < sigs.length; si++) sigWrap.appendChild(signalCard(sigs[si]));
    }
    host.appendChild(el('div', { className: 'card', style: { padding: '12px' } },
      el('h4', { className: 'card-title' }, '预警信号'),
      sigWrap
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '抱团股 Top20'),
      simpleTable(['代码', '名称', '持有基金数', '持有市值', '行业'], (data.herding_top20 || []).map(function (r) {
        return [stockName(r.asset_code, r.asset_code || '—'), stockName(r.asset_code, r.asset_name || '—'), dash(r.funds, 0), dash(r.market_value, 2), (r.sw_l1 || '—') + ' / ' + (r.sw_l2 || '—')];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '赛道抱团 Top15'),
      simpleTable(['二级', '一级', '重仓基金数', '平均占比%', '综合分'], (data.theme_herding || []).map(function (r) {
        return [r.sw_l2 || '—', r.sw_l1 || '—', dash(r.concentrated_funds, 0), dash(r.avg_pct, 2), dash(r.score, 2)];
      }))
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderDailyBrief(data) {
    var host = $('fm-pane-daily-brief');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '日报加载失败');
      return;
    }
    var card = el('div', { className: 'card', style: { padding: '12px' } });
    if (data.markdown) appendMarkdown(card, data.markdown);
    else card.appendChild(el('pre', { style: { whiteSpace: 'pre-wrap', fontSize: '13px' } }, '暂无日报'));
    host.appendChild(card);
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
    var panes = PANE_KEYS;
    var j, node;
    for (j = 0; j < panes.length; j++) {
      node = $('fm-pane-' + panes[j]);
      if (node) node.style.display = panes[j] === key ? '' : 'none';
    }
    if (key === 'types' || key === 'companies' || key === 'holdings' || key === 'ai-themes') flushPendingAndResize();
  }

  function buildShell(list) {
    list.innerHTML = '';
    var tabBar = el('div', { id: 'fm-tabs', style: { display: 'flex', flexWrap: 'wrap', gap: '6px', alignItems: 'center' } });
    var g, i, btn, grp, label;
    for (g = 0; g < TAB_GROUPS.length; g++) {
      grp = TAB_GROUPS[g];
      label = el('span', { className: 'text-muted', style: { fontSize: '11px', marginLeft: g ? '10px' : '0', marginRight: '4px' } }, grp.title);
      tabBar.appendChild(label);
      for (i = 0; i < grp.tabs.length; i++) {
        btn = el('button', {
          className: 'tab-item' + (grp.tabs[i].key === _tab ? ' active' : ''),
          type: 'button'
        }, grp.tabs[i].label);
        btn.setAttribute('data-tab', grp.tabs[i].key);
        btn.addEventListener('click', (function (k) {
          return function () { showTab(k); };
        })(grp.tabs[i].key));
        tabBar.appendChild(btn);
      }
    }
    if (FD.bindFundLinkDelegation) FD.bindFundLinkDelegation(list);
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
    list.appendChild(el('div', { id: 'fm-pane-companies', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'fm-pane-holdings', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'fm-pane-style', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'fm-pane-managers', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'fm-pane-report', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'fm-pane-ai-themes', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'fm-pane-ai-herding', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'fm-pane-daily-brief', style: { display: 'none' } }));
    list.appendChild(buildAiPickPane());
  }

  function buildAiPickPane() {
    var pane = el('div', { id: 'fm-pane-ai-pick', style: { display: 'none' } });
    var box = el('div', { className: 'card', style: { padding: '12px' } });
    box.appendChild(el('h4', { className: 'card-title' }, '用自然语言描述需求'));
    var ta = el('textarea', {
      id: 'fm-ai-pick-q',
      className: 'form-input',
      style: { width: '100%', minHeight: '72px', resize: 'vertical', marginTop: '8px' }
    });
    ta.setAttribute('maxlength', '200');
    ta.setAttribute('placeholder', '例如：稳健的债券基金，规模5亿以上');
    box.appendChild(ta);
    box.appendChild(el('div', {
      className: 'text-muted',
      style: { fontSize: '12px', marginTop: '8px' }
    }, '最近查询'));
    box.appendChild(el('div', { id: 'fm-ai-pick-history', style: { marginTop: '4px' } }));
    var row = el('div', { className: 'form-row', style: { gap: '8px', marginTop: '8px', flexWrap: 'wrap' } });
    var btn = el('button', { id: 'fm-ai-pick-btn', className: 'btn btn-primary btn-sm', type: 'button' }, '开始选基');
    var again = el('button', { id: 'fm-ai-pick-again', className: 'btn btn-secondary btn-sm', type: 'button' }, '换一批');
    btn.addEventListener('click', function () { loadAiPick(false); });
    again.addEventListener('click', function () { onAiPickReshuffle(); });
    row.appendChild(btn);
    row.appendChild(again);
    box.appendChild(row);
    pane.appendChild(box);
    pane.appendChild(el('div', { id: 'fm-ai-pick-result' }));
    renderAiPickHistory();
    return pane;
  }

  function readAiPickHistory() {
    try {
      var raw = localStorage.getItem(AI_PICK_HISTORY_KEY);
      var arr = raw ? JSON.parse(raw) : [];
      if (!arr || !arr.length) return [];
      return arr.slice(0, AI_PICK_HISTORY_MAX);
    } catch (e) {
      return [];
    }
  }

  function saveAiPickHistory(q) {
    var text = String(q || '').replace(/^\s+|\s+$/g, '');
    if (!text) return;
    var list = readAiPickHistory();
    var next = [{ q: text, ts: Date.now() }];
    var i;
    for (i = 0; i < list.length; i++) {
      if (list[i] && list[i].q !== text) next.push(list[i]);
    }
    next = next.slice(0, AI_PICK_HISTORY_MAX);
    try {
      localStorage.setItem(AI_PICK_HISTORY_KEY, JSON.stringify(next));
    } catch (e) { /* quota / private mode */ }
    renderAiPickHistory();
  }

  function renderAiPickHistory() {
    var host = $('fm-ai-pick-history');
    if (!host) return;
    host.innerHTML = '';
    var list = readAiPickHistory();
    if (!list.length) {
      host.appendChild(el('div', { className: 'text-muted', style: { fontSize: '12px' } }, '暂无记录'));
      return;
    }
    var i;
    for (i = 0; i < list.length; i++) {
      (function (item) {
        var chip = el('button', {
          className: 'btn btn-secondary btn-sm',
          type: 'button',
          style: { marginRight: '6px', marginTop: '4px', maxWidth: '220px', overflow: 'hidden', textOverflow: 'ellipsis' }
        }, item.q || '');
        chip.addEventListener('click', function () {
          var ta = $('fm-ai-pick-q');
          if (ta) ta.value = item.q || '';
        });
        host.appendChild(chip);
      })(list[i]);
    }
  }

  function candidatesTopFrom(data) {
    var list = (data && data.candidates) || [];
    var out = [];
    var i, row;
    for (i = 0; i < list.length && i < 5; i++) {
      row = list[i] || {};
      out.push({ code: row.fund_code || '', score: row.score });
    }
    return out;
  }

  function rememberAiPick(data, q) {
    _aiPickLast = {
      q: q,
      constraints: (data && data.constraints) || [],
      candidates_top: candidatesTopFrom(data),
      picked_at: (data && data.fetch_time) || ''
    };
  }

  function sendAiPickFeedback(payload, silent) {
    var p = api('composite/fund-market-ai-feedback', {
      method: 'POST',
      body: JSON.stringify(payload),
      timeoutMs: 8000
    });
    if (silent) {
      p.then(function () {}, function () {});
      return p;
    }
    return p;
  }

  function feedbackPayload(action, fundCode) {
    var last = _aiPickLast || {};
    return {
      q: last.q || '',
      constraints: last.constraints || [],
      candidates_top: last.candidates_top || [],
      action: action,
      fund_code: fundCode || null,
      picked_at: last.picked_at || ''
    };
  }

  function onAiPickReshuffle() {
    if (_aiPickLast && _aiPickLast.q) {
      sendAiPickFeedback(feedbackPayload('reshuffle', null), true);
    }
    loadAiPick(true);
  }

  function constraintBadge(src) {
    var llm = src === 'llm';
    return el('span', {
      className: 'text-muted',
      style: {
        fontSize: '11px',
        marginLeft: '6px',
        padding: '1px 6px',
        borderRadius: '8px',
        background: llm ? 'rgba(99,102,241,0.16)' : 'rgba(136,136,136,0.16)',
        color: llm ? '#6366F1' : ''
      }
    }, llm ? 'llm' : 'rule');
  }

  function scoreBar(score) {
    var n = Number(score);
    if (!isFinite(n)) n = 0;
    if (n < 0) n = 0;
    if (n > 100) n = 100;
    var wrap = el('div', { style: { marginTop: '8px' } });
    wrap.appendChild(el('div', { className: 'text-muted', style: { fontSize: '12px' } }, '评分 ' + n.toFixed(1)));
    var track = el('div', {
      style: { height: '8px', borderRadius: '4px', background: 'rgba(136,136,136,0.2)', overflow: 'hidden', marginTop: '4px' }
    });
    track.appendChild(el('div', {
      style: { width: n + '%', height: '100%', background: themeColors().accent }
    }));
    wrap.appendChild(track);
    return wrap;
  }

  function renderAiPick(data) {
    var host = $('fm-ai-pick-result');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '选基失败');
      return;
    }
    var cons = data.constraints || [];
    var cCard = el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } });
    cCard.appendChild(el('h4', { className: 'card-title' }, '解析出的约束'));
    if (!cons.length) {
      cCard.appendChild(el('div', { className: 'text-muted', style: { fontSize: '13px', marginTop: '6px' } }, '未解析出显式条件，按默认权益类 + 成立满 1 年筛选'));
    } else {
      var wrap = el('div', { style: { display: 'flex', flexWrap: 'wrap', gap: '8px', marginTop: '8px' } });
      var i, item, val, chip;
      for (i = 0; i < cons.length; i++) {
        item = cons[i] || {};
        val = item.value;
        if (val && typeof val === 'object') val = JSON.stringify(val);
        chip = el('div', {
          style: { padding: '6px 10px', borderRadius: '8px', background: 'rgba(136,136,136,0.12)', fontSize: '13px' }
        }, String(item.key || '') + ' = ' + String(val == null ? '—' : val));
        chip.appendChild(constraintBadge(item.source));
        wrap.appendChild(chip);
      }
      cCard.appendChild(wrap);
    }
    host.appendChild(cCard);

    if (data.explain) {
      var expCard = el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } });
      expCard.appendChild(el('h4', { className: 'card-title' }, 'AI 组合解读'));
      expCard.appendChild(el('div', { style: { fontSize: '13px', lineHeight: '1.7', marginTop: '6px' } }, String(data.explain)));
      host.appendChild(expCard);
    } else if (data.note && String(data.note).indexOf('组合解读不可用') >= 0) {
      host.appendChild(el('div', { className: 'text-muted', style: { fontSize: '12px', marginTop: '8px' } }, '组合解读不可用'));
    }

    var list = data.candidates || [];
    host.appendChild(el('div', { className: 'text-muted', style: { fontSize: '12px', margin: '10px 0 4px' } },
      '候选 ' + dash(data.count, 0) + ' 只，展示 ' + list.length + ' 只'));
    if (!list.length) {
      host.appendChild(el('div', { className: 'card', style: { padding: '12px' } },
        el('div', { className: 'text-muted' }, (data.note || '无匹配基金') + '（未伪造）')
      ));
    } else {
      var k;
      for (k = 0; k < list.length; k++) {
        host.appendChild(renderAiPickCard(list[k]));
      }
    }
    host.appendChild(noteLine(data.note));
    host.appendChild(el('div', {
      className: 'card',
      style: { marginTop: '12px', padding: '10px 12px', borderLeft: '3px solid #E39402', background: 'rgba(227,148,2,0.10)', fontSize: '13px', lineHeight: '1.6' }
    }, '历史业绩不代表未来表现，基金投资有风险，请根据自身风险承受能力谨慎决策。持仓数据截至 ' + (data.quarter || '2026Q2') + '，推荐逻辑见上方约束回显。'));
  }

  function renderAiPickCard(row) {
    var r = row || {};
    var card = el('div', { className: 'card', style: { marginTop: '10px', padding: '12px' } });
    card.appendChild(el('div', { style: { fontSize: '16px', fontWeight: '600' } },
      fundLink(r.fund_code, (r.name || '—') + (r.fund_code ? '  ' + r.fund_code : ''))
    ));
    card.appendChild(el('div', { className: 'text-muted', style: { fontSize: '12px', marginTop: '4px' } },
      (r.fund_type || '—') + ' · ' + (r.company || '—')));
    card.appendChild(scoreBar(r.score));
    card.appendChild(el('div', { className: 'text-muted', style: { fontSize: '12px', marginTop: '8px', lineHeight: '1.6' } },
      '1y收益 ' + dash(r.return_1y, 2) + '% · 波动 ' + dash(r.volatility_1y, 2) + '% · 回撤 ' + dash(r.max_drawdown_1y, 2) +
      '% · 夏普 ' + dash(r.sharpe_1y, 2) + ' · 规模 ' + dash(r.scale, 2) + ' 亿'));
    var reasons = r.reasons || [];
    var ul = el('ul', { style: { margin: '8px 0 0 18px', padding: 0, fontSize: '13px', lineHeight: '1.6' } });
    var i;
    if (!reasons.length) {
      ul.appendChild(el('li', { className: 'text-muted' }, '无引用理由'));
    } else {
      for (i = 0; i < reasons.length; i++) ul.appendChild(el('li', {}, String(reasons[i])));
    }
    card.appendChild(ul);
    var fb = el('div', { className: 'form-row', style: { gap: '8px', marginTop: '10px', flexWrap: 'wrap' } });
    var likeBtn = el('button', { className: 'btn btn-secondary btn-sm', type: 'button' }, '👍');
    var dislikeBtn = el('button', { className: 'btn btn-secondary btn-sm', type: 'button' }, '👎');
    likeBtn.setAttribute('data-action', 'like');
    dislikeBtn.setAttribute('data-action', 'dislike');
    function markChosen(action) {
      likeBtn.disabled = true;
      dislikeBtn.disabled = true;
      likeBtn.style.opacity = action === 'like' ? '1' : '0.45';
      dislikeBtn.style.opacity = action === 'dislike' ? '1' : '0.45';
    }
    function onVote(action) {
      if (!_aiPickLast || !_aiPickLast.q) return;
      var payload = feedbackPayload(action, r.fund_code || '');
      sendAiPickFeedback(payload, false).then(function () {
        markChosen(action);
      }).catch(function (err) {
        var msg = el('div', { className: 'text-muted', style: { fontSize: '12px', marginTop: '6px' } },
          '反馈失败：' + (err && err.message ? err.message : '写入失败'));
        card.appendChild(msg);
      });
    }
    likeBtn.addEventListener('click', function () { onVote('like'); });
    dislikeBtn.addEventListener('click', function () { onVote('dislike'); });
    fb.appendChild(likeBtn);
    fb.appendChild(dislikeBtn);
    card.appendChild(fb);
    return card;
  }

  async function loadAiPick(again) {
    var host = $('fm-ai-pick-result');
    var ta = $('fm-ai-pick-q');
    var q = ta && ta.value ? String(ta.value).replace(/^\s+|\s+$/g, '') : '';
    if (!q) {
      if (host) showError(host, '请先输入选基需求');
      return;
    }
    if (q.length > 200) {
      if (host) showError(host, '需求不能超过 200 字');
      return;
    }
    if (host) showLoading(host, again ? '换一批…' : '正在解析并筛选…');
    try {
      var data = await api('composite/fund-market-ai-pick', {
        method: 'POST',
        body: JSON.stringify({ q: q, top_n: 10 }),
        timeoutMs: 45000
      });
      saveAiPickHistory(q);
      rememberAiPick(data, q);
      renderAiPick(data);
    } catch (err) {
      if (host) showError(host, 'AI 选基失败：' + err.message);
    }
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

  async function loadCompanies() {
    var host = $('fm-pane-companies');
    if (host) showLoading(host, '加载公司分析…');
    try {
      var data = await api('composite/fund-market-companies', { timeoutMs: 45000 });
      renderCompanies(data);
    } catch (err) {
      if (host) showError(host, '公司分析失败：' + err.message);
    }
  }

  async function loadHoldings() {
    var host = $('fm-pane-holdings');
    if (host) showLoading(host, '加载持仓赛道…');
    try {
      var data = await api('composite/fund-market-holdings', { timeoutMs: 60000 });
      renderHoldings(data);
    } catch (err) {
      if (host) showError(host, '持仓赛道失败：' + err.message);
    }
  }

  async function loadStyle() {
    var host = $('fm-pane-style');
    if (host) showLoading(host, '加载风格…');
    try {
      var data = await api('composite/fund-market-style', { timeoutMs: 60000 });
      renderStyle(data);
    } catch (err) {
      if (host) showError(host, '风格失败：' + err.message);
    }
  }

  async function loadManagers() {
    var host = $('fm-pane-managers');
    if (host) showLoading(host, '加载基金经理…');
    try {
      var data = await api('composite/fund-market-managers', { timeoutMs: 60000 });
      renderManagers(data);
    } catch (err) {
      if (host) showError(host, '基金经理失败：' + err.message);
    }
  }

  async function loadReport() {
    var host = $('fm-pane-report');
    if (host) showLoading(host, '加载周报…');
    try {
      var data = await api('composite/fund-market-report', { timeoutMs: 60000 });
      renderReport(data);
    } catch (err) {
      if (host) showError(host, '周报失败：' + err.message);
    }
  }

  async function loadAiThemes() {
    var host = $('fm-pane-ai-themes');
    if (host) showLoading(host, '加载赛道押注…');
    try {
      var data = await api('composite/fund-market-ai-themes', { timeoutMs: 60000 });
      renderAiThemes(data);
    } catch (err) {
      if (host) showError(host, '赛道押注失败：' + err.message);
    }
  }

  async function loadAiHerding() {
    var host = $('fm-pane-ai-herding');
    if (host) showLoading(host, '加载抱团预警…');
    try {
      var data = await api('composite/fund-market-ai-herding', { timeoutMs: 60000 });
      renderAiHerding(data);
    } catch (err) {
      if (host) showError(host, '抱团预警失败：' + err.message);
    }
  }

  async function loadDailyBrief() {
    var host = $('fm-pane-daily-brief');
    if (host) showLoading(host, '加载日报…');
    try {
      var data = await api('composite/fund-market-daily-brief', { timeoutMs: 60000 });
      renderDailyBrief(data);
    } catch (err) {
      if (host) showError(host, '日报失败：' + err.message);
    }
  }

  async function refreshAll() {
    setMeta('加载中…');
    await Promise.all([
      loadOverview(),
      loadTypes(),
      loadPerformance(),
      loadEtf(),
      loadFlows(),
      loadCompanies(),
      loadHoldings(),
      loadStyle(),
      loadManagers(),
      loadReport(),
      loadAiThemes(),
      loadAiHerding(),
      loadDailyBrief()
    ]);
    showTab(_tab);
  }

  function init() {
    var list = ensureDom();
    if (!list) return;
    buildShell(list);
    var btn = $('fund-market-refresh-btn');
    if (btn && !btn.dataset.bound) {
      btn.addEventListener('click', refreshAll);
      btn.dataset.bound = '1';
    }
    startSlowRefresh();
    refreshAll();
    return function () {
      stopSlowRefresh();
      disposeCharts();
      if (btn && btn.dataset.bound) {
        btn.removeEventListener('click', refreshAll);
        delete btn.dataset.bound;
      }
    };
  }

  FD.registerPage('fund-market', init);
})();
