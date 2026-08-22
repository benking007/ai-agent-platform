/**
 * fin-data A 股市场看板（阶段 1）
 * 后端：/api/v1/composite/a-share-{overview|indices|sectors|flows|sentiment|news}
 * 模式：IIFE + FD.registerPage('a-share-market', init)，原生 ES5
 * ECharts：先 dispose 再动 DOM，禁止对图表容器 innerHTML 清空后再复用旧实例
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var $ = FD.$, el = FD.el, api = FD.api;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;

  var _tab = 'overview';
  var _charts = [];
  var _pendingEls = [];
  var _resizeHandler = null;
  var _visObs = null;

  var TAB_GROUPS = [
    {
      title: '市场',
      tabs: [
        { key: 'overview', label: '市场总览' },
        { key: 'indices', label: '指数估值' },
        { key: 'sectors', label: '行业板块' }
      ]
    },
    {
      title: '资金与情绪',
      tabs: [
        { key: 'flows', label: '资金流向' },
        { key: 'sentiment', label: '情绪广度' },
        { key: 'news', label: '资讯事件' }
      ]
    }
  ];
  var TABS = TAB_GROUPS[0].tabs.concat(TAB_GROUPS[1].tabs);
  var PANE_KEYS = TABS.map(function (t) { return t.key; });

  function dash(v, digits) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return String(v);
    return typeof digits === 'number' ? n.toFixed(digits) : String(n);
  }

  function clsChg(v) {
    var n = Number(v);
    if (!isFinite(n) || n === 0) return '';
    return n > 0 ? 'up' : 'down';
  }

  function signed(v, digits) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    var s = (typeof digits === 'number') ? n.toFixed(digits) : String(n);
    return n > 0 ? '+' + s : s;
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
    var page = document.getElementById('page-a-share-market');
    if (!page || !page.classList.contains('page-active')) return false;
    return page.offsetWidth > 0 || page.offsetHeight > 0;
  }

  function bindVisibility() {
    if (_visObs) return;
    var page = document.getElementById('page-a-share-market');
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
        if (els[i] && typeof els[i]._asApply === 'function') els[i]._asApply();
      } catch (err) {
        console.error('[a-share] echart pending init:', err);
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

  function initLineChart(node, seriesList) {
    var lib = ensureEcharts();
    if (!lib || !node) return null;
    bindVisibility();
    var tc = themeColors();
    var option = {
      tooltip: { trigger: 'axis', backgroundColor: tc.tipBg, borderColor: tc.tipBorder, textStyle: { color: tc.tipText } },
      legend: { type: 'scroll', textStyle: { color: tc.axis }, top: 0 },
      grid: { left: 48, right: 16, top: 36, bottom: 32 },
      xAxis: {
        type: 'category',
        data: (seriesList[0] && seriesList[0].dates) || [],
        axisLabel: { color: tc.axis },
        axisLine: { lineStyle: { color: tc.split } }
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: tc.axis },
        splitLine: { lineStyle: { color: tc.split } }
      },
      series: seriesList.map(function (s, idx) {
        return {
          name: s.name,
          type: 'line',
          showSymbol: false,
          data: s.values,
          lineStyle: { width: idx === 0 ? 2 : 1.2 }
        };
      })
    };
    function apply() {
      disposeNodeChart(node);
      if (node.offsetWidth <= 0 && node.offsetHeight <= 0) {
        queuePending(node);
        return null;
      }
      var inst = lib.init(node);
      inst.setOption(option);
      _charts.push(inst);
      ensureResizeListener();
      return inst;
    }
    node._asApply = apply;
    if (!isPageVisible()) {
      queuePending(node);
      setTimeout(function () { try { if (node._asApply) node._asApply(); } catch (e) { /* ignore */ } }, 250);
      return lib.getInstanceByDom(node) || null;
    }
    return apply();
  }

  function ensureDom() {
    var root = document.querySelector('.fd-scope') || document;
    var page = root.querySelector('#page-a-share-market') || root.querySelector('#fd-page-a-share-market');
    if (!page) {
      var container = root.querySelector('.page-container');
      if (!container) return null;
      page = el('section', { id: 'page-a-share-market', className: 'page' });
      page.appendChild(el('div', { className: 'page-header' },
        el('h3', {}, 'A股市场'),
        el('div', { style: { display: 'flex', gap: '8px', alignItems: 'center' } },
          el('span', { className: 'text-muted', id: 'a-share-meta' }),
          el('button', { className: 'btn btn-secondary btn-sm', id: 'a-share-refresh-btn' }, '刷新')
        )
      ));
      page.appendChild(el('div', { className: 'text-muted precious-disclaimer', id: 'a-share-disclaimer' },
        '口径：温度计=情绪30%+涨跌比20%+涨停20%+量能15%+北向15%，缺项重归一。上游失败留空。不构成投资建议。'
      ));
      page.appendChild(el('div', { id: 'a-share-list' }));
      container.appendChild(page);
    }
    var list = $('a-share-list');
    if (list) return list;
    list = el('div', { id: 'a-share-list' });
    page.appendChild(list);
    return list;
  }

  function metricCard(label, value, sub, cls) {
    return el('div', { className: 'card', style: { padding: '10px 12px', minWidth: '0' } },
      el('div', { className: 'text-muted', style: { fontSize: '12px' } }, label),
      el('div', { className: 'precious-card-price ' + (cls || ''), style: { fontSize: '20px', fontWeight: '600' } }, value),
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
    var meta = $('a-share-meta');
    if (meta) meta.textContent = text || '';
  }

  function thermoBar(score, level) {
    var n = Number(score);
    if (!isFinite(n)) n = 0;
    n = Math.max(0, Math.min(100, n));
    var wrap = el('div', { className: 'card', style: { padding: '12px' } },
      el('h4', { className: 'card-title' }, '温度计 ' + dash(score, 1) + (level ? ' · ' + level : '')),
      el('div', { style: { height: '12px', background: 'var(--bg-soft, #eee)', borderRadius: '8px', overflow: 'hidden' } },
        el('div', { style: {
          width: n + '%',
          height: '100%',
          background: n < 30 ? '#3B82F6' : (n < 55 ? '#86A789' : (n < 70 ? '#D97757' : '#C0392B')),
          borderRadius: '8px'
        } })
      ),
      el('div', { className: 'text-muted', style: { fontSize: '11px', marginTop: '6px' } }, '0 冰点 · 50 中性 · 100 过热')
    );
    return wrap;
  }

  function indexStrip(indices) {
    var grid = el('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '8px' } });
    var i, it, pct;
    for (i = 0; i < (indices || []).length; i++) {
      it = indices[i];
      pct = it.pct_chg;
      grid.appendChild(metricCard(
        it.name || it.ts_code || '—',
        dash(it.last, 2),
        signed(pct, 2) + '%',
        clsChg(pct)
      ));
    }
    if (!indices || !indices.length) {
      grid.appendChild(el('div', { className: 'text-muted' }, '指数实时暂缺'));
    }
    return grid;
  }

  function renderOverview(data) {
    var host = $('as-pane-overview');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '总览加载失败');
      return;
    }
    host.appendChild(indexStrip(data.indices || []));
    var b = data.breadth || {};
    var h = data.hsgt || {};
    var m = data.margin || {};
    var th = data.thermometer || {};
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '10px', marginTop: '12px' }
    },
      metricCard('上涨 / 下跌', dash(b.up_count, 0) + ' / ' + dash(b.down_count, 0), '平 ' + dash(b.flat_count, 0)),
      metricCard('涨停 / 跌停', dash(b.limit_up, 0) + ' / ' + dash(b.limit_down, 0), '家'),
      metricCard('两市成交', dash(b.amount_total, 0) + ' 亿', b.amount_avg20 != null ? '20日均 ' + dash(b.amount_avg20, 0) : '20日均不足'),
      metricCard('北向净流入', signed(h.north_money_yi, 1) + ' 亿', h.trade_date || ''),
      metricCard('融资余额', dash(m.rzye_yi, 0) + ' 亿', m.trade_date || ''),
      metricCard('站上20日均', b.breadth20 != null ? dash(b.breadth20 * 100, 1) + '%' : '—', '宽度')
    ));
    host.appendChild(el('div', { style: { marginTop: '12px' } }, thermoBar(th.score, th.level)));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '市场摘要'),
      el('div', { style: { fontSize: '13px', lineHeight: '1.7' } }, data.summary || '—')
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderIndices(data) {
    var host = $('as-pane-indices');
    if (!host) return;
    disposeNodeChart($('as-pe-chart'));
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '指数估值加载失败');
      return;
    }
    var rows = (data.items || []).map(function (r) {
      return [
        r.name || r.ts_code || '—',
        dash(r.last, 2),
        el('span', { className: clsChg(r.pct_chg) }, signed(r.pct_chg, 2)),
        dash(r.pe_ttm, 2),
        dash(r.pb, 2),
        r.pe_pctile != null ? dash(r.pe_pctile, 1) + '%' : '—',
        r.valuation_level || '—',
        r.risk_premium_pct != null ? dash(r.risk_premium_pct, 2) + 'pp' : '—'
      ];
    });
    host.appendChild(el('div', { className: 'card', style: { padding: '12px' } },
      el('h4', { className: 'card-title' }, '宽基估值（近 3 年分位）'),
      simpleTable(['指数', '点位', '涨跌%', 'PE_TTM', 'PB', 'PE分位', '等级', '风险溢价'], rows)
    ));
    var chartCard = el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '近 1 年 PE 走势'),
      el('div', { id: 'as-pe-chart', style: { height: '320px' } })
    );
    host.appendChild(chartCard);
    var series = [];
    var items = data.items || [];
    var i, pts, dates, vals, j;
    for (i = 0; i < items.length; i++) {
      pts = items[i].points || [];
      dates = [];
      vals = [];
      for (j = 0; j < pts.length; j++) {
        dates.push(pts[j].date);
        vals.push(pts[j].pe);
      }
      if (dates.length) series.push({ name: items[i].name, dates: dates, values: vals });
    }
    host.appendChild(noteLine((data.cn_10y && data.cn_10y.value != null ? '10Y国债 ' + data.cn_10y.value + '%（' + (data.cn_10y.date || '') + '）。' : '') + (data.note || '')));
    if (series.length) initLineChart($('as-pe-chart'), series);
  }

  function renderSectors(data) {
    var host = $('as-pane-sectors');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '行业加载失败');
      return;
    }
    function mapRows(list) {
      return (list || []).map(function (r) {
        return [
          r.name || r.ts_code || '—',
          el('span', { className: clsChg(r.pct_chg) }, signed(r.pct_chg, 2)),
          dash(r.amount, 0),
          dash(r.pe, 2),
          dash(r.pb, 2),
          r.pe_pctile != null ? dash(r.pe_pctile, 1) + '%' : '—'
        ];
      });
    }
    host.appendChild(el('div', { className: 'card', style: { padding: '12px' } },
      el('h4', { className: 'card-title' }, '涨幅 Top10（截至 ' + (data.sector_date || '—') + '）'),
      simpleTable(['行业', '涨跌%', '成交额', 'PE', 'PB', 'PE分位'], mapRows(data.top10))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '跌幅 Top10'),
      simpleTable(['行业', '涨跌%', '成交额', 'PE', 'PB', 'PE分位'], mapRows(data.bottom10))
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderFlows(data) {
    var host = $('as-pane-flows');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '资金流加载失败');
      return;
    }
    var h = data.hsgt || {};
    var m = data.margin || {};
    var dt = (data.dragon_tiger && data.dragon_tiger.items) || [];
    var bk = data.block_trade || [];
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' }
    },
      metricCard('北向净流入', signed(h.north_money_yi, 1) + ' 亿', '沪 ' + dash(h.hgt_yi, 1) + ' / 深 ' + dash(h.sgt_yi, 1)),
      metricCard('融资余额', dash(m.rzye_yi, 0) + ' 亿', '融券 ' + dash(m.rqye_yi, 0)),
      metricCard('龙虎榜', dash(dt.length, 0) + ' 条', (data.dragon_tiger && data.dragon_tiger.trade_date) || '—'),
      metricCard('大宗 Top', dash(bk.length, 0) + ' 笔', data.trade_date || '')
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '北向十大成交'),
      simpleTable(['代码', '名称', '涨跌%', '净买'], (data.hsgt_top10 || []).map(function (r) {
        return [r.ts_code || '—', r.name || '—', el('span', { className: clsChg(r.pct_chg) }, signed(r.pct_chg, 2)), dash(r.net_amount, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '龙虎榜净买 Top10'),
      simpleTable(['代码', '名称', '净买', '买入', '卖出'], dt.map(function (r) {
        return [r.ts_code || '—', r.name || '—', dash(r.net_buy, 2), dash(r.buy_amt, 2), dash(r.sell_amt, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '大宗成交 Top10'),
      simpleTable(['代码', '名称', '成交额', '买方', '卖方'], bk.map(function (r) {
        return [r.ts_code || '—', r.name || '—', dash(r.amount, 2), r.buyer || '—', r.seller || '—'];
      }))
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderSentiment(data) {
    var host = $('as-pane-sentiment');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '情绪加载失败');
      return;
    }
    var lim = data.limit || {};
    var b = data.breadth || {};
    var th = data.thermometer || {};
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '10px' }
    },
      metricCard('涨停', dash(lim.up, 0), '炸板 ' + dash(lim.zha, 0)),
      metricCard('跌停', dash(lim.down, 0), ''),
      metricCard('20日新高/低', dash(b.new_high20, 0) + ' / ' + dash(b.new_low20, 0), '60日 ' + dash(b.new_high60, 0) + '/' + dash(b.new_low60, 0)),
      metricCard('250日新高/低', dash(b.new_high250, 0) + ' / ' + dash(b.new_low250, 0), '宽度 ' + (b.breadth20 != null ? dash(b.breadth20 * 100, 1) + '%' : '—'))
    ));
    host.appendChild(el('div', { style: { marginTop: '12px' } }, thermoBar(th.score, th.level)));
    var facRows = (th.factors || []).map(function (f) {
      return [f.label || f.key, dash((f.weight_used != null ? f.weight_used : f.weight) * 100, 1) + '%', dash(f.raw, 1), dash(f.contrib, 1)];
    });
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '温度计因子'),
      simpleTable(['因子', '权重', '原始分', '贡献'], facRows)
    ));
    var ladder = (data.ladder && data.ladder.dist) || [];
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '连板天梯'),
      simpleTable(['连板', '家数'], ladder.map(function (r) {
        return [String(r.nums) + ' 板', dash(r.count, 0)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '最高板'),
      simpleTable(['代码', '名称', '连板'], ((data.ladder && data.ladder.top) || []).map(function (r) {
        return [r.ts_code || '—', r.name || '—', dash(r.nums, 0)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '最强板块'),
      simpleTable(['板块', '涨停数', '成分'], (data.strongest_boards || []).map(function (r) {
        return [r.name || r.ts_code || '—', dash(r.up_nums, 0), dash(r.cons_nums, 0)];
      }))
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderNews(data) {
    var host = $('as-pane-news');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '资讯加载失败');
      return;
    }
    var grid = el('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: '12px' } });
    function col(title, rows, headers) {
      return el('div', { className: 'card', style: { padding: '12px' } },
        el('h4', { className: 'card-title' }, title),
        simpleTable(headers, rows)
      );
    }
    grid.appendChild(col('快讯', (data.flash || []).map(function (r) {
      return [r.time || '—', r.title || '—'];
    }), ['时间', '标题']));
    grid.appendChild(col('公告', (data.announcements || []).map(function (r) {
      return [r.date || '—', r.title || '—'];
    }), ['日期', '标题']));
    grid.appendChild(col('研报', (data.research || []).map(function (r) {
      return [r.institution || '—', r.rating || '—', r.title || '—'];
    }), ['机构', '评级', '标题']));
    host.appendChild(grid);
    host.appendChild(noteLine(data.note));
  }

  function showTab(key) {
    _tab = key;
    var tabs = $('as-tabs');
    if (tabs) {
      var btns = tabs.querySelectorAll('.tab-item');
      var i;
      for (i = 0; i < btns.length; i++) {
        if (btns[i].getAttribute('data-tab') === key) btns[i].classList.add('active');
        else btns[i].classList.remove('active');
      }
    }
    var j, node;
    for (j = 0; j < PANE_KEYS.length; j++) {
      node = $('as-pane-' + PANE_KEYS[j]);
      if (node) node.style.display = PANE_KEYS[j] === key ? '' : 'none';
    }
    if (key === 'indices') flushPendingAndResize();
  }

  function buildShell(list) {
    list.innerHTML = '';
    var tabBar = el('div', { id: 'as-tabs', style: { display: 'flex', flexWrap: 'wrap', gap: '6px', alignItems: 'center' } });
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
    list.appendChild(tabBar);
    list.appendChild(el('div', { id: 'as-pane-overview' }));
    list.appendChild(el('div', { id: 'as-pane-indices', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-sectors', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-flows', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-sentiment', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-news', style: { display: 'none' } }));
  }

  function metaFrom(data) {
    if (!data) return '';
    var src = data.source === 'db_snapshot' ? '快照' : (data._cached ? '缓存' : '实时');
    return src + (data.fetched_at ? ' · ' + data.fetched_at : '') + (data.trade_date ? ' · 交易日 ' + data.trade_date : '');
  }

  async function loadOverview() {
    var host = $('as-pane-overview');
    if (host) showLoading(host, '加载总览…');
    try {
      var data = await api('composite/a-share-overview', { timeoutMs: 45000 });
      renderOverview(data);
      setMeta(metaFrom(data));
    } catch (err) {
      if (host) showError(host, (err && err.message) || '总览失败');
    }
  }

  async function loadIndices() {
    var host = $('as-pane-indices');
    if (host) showLoading(host, '加载指数估值…');
    try {
      renderIndices(await api('composite/a-share-indices', { timeoutMs: 45000 }));
    } catch (err) {
      if (host) showError(host, (err && err.message) || '指数估值失败');
    }
  }

  async function loadSectors() {
    var host = $('as-pane-sectors');
    if (host) showLoading(host, '加载行业…');
    try {
      renderSectors(await api('composite/a-share-sectors', { timeoutMs: 45000 }));
    } catch (err) {
      if (host) showError(host, (err && err.message) || '行业失败');
    }
  }

  async function loadFlows() {
    var host = $('as-pane-flows');
    if (host) showLoading(host, '加载资金…');
    try {
      renderFlows(await api('composite/a-share-flows', { timeoutMs: 45000 }));
    } catch (err) {
      if (host) showError(host, (err && err.message) || '资金失败');
    }
  }

  async function loadSentiment() {
    var host = $('as-pane-sentiment');
    if (host) showLoading(host, '加载情绪…');
    try {
      renderSentiment(await api('composite/a-share-sentiment', { timeoutMs: 45000 }));
    } catch (err) {
      if (host) showError(host, (err && err.message) || '情绪失败');
    }
  }

  async function loadNews() {
    var host = $('as-pane-news');
    if (host) showLoading(host, '加载资讯…');
    try {
      renderNews(await api('composite/a-share-news', { timeoutMs: 45000 }));
    } catch (err) {
      if (host) showError(host, (err && err.message) || '资讯失败');
    }
  }

  function refreshAll() {
    return Promise.all([
      loadOverview(),
      loadIndices(),
      loadSectors(),
      loadFlows(),
      loadSentiment(),
      loadNews()
    ]);
  }

  function init() {
    var list = ensureDom();
    if (!list) return function () {};
    buildShell(list);
    var btn = $('a-share-refresh-btn');
    if (btn && !btn._asBound) {
      btn._asBound = true;
      btn.addEventListener('click', function () { refreshAll(); });
    }
    refreshAll();
    return function cleanup() {
      disposeCharts();
    };
  }

  FD.registerPage('a-share-market', init);
})();
