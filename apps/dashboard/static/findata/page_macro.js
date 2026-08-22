/**
 * fin-data 宏观分析看板（阶段 1+2）
 * 后端：/api/v1/composite/macro-overview|growth|inflation|employment|money
 *                 |fiscal|property|external|fincond|leading
 * 模式：IIFE + FD.registerPage('macro-board', init)，原生 ES5
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var $ = FD.$, el = FD.el, api = FD.api;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;

  var _charts = [];
  var _pendingEls = [];
  var _resizeHandler = null;
  var _visObs = null;
  var _tab = 'growth';
  var _moduleCache = {};

  var TABS = [
    { key: 'growth', label: '增长', path: 'composite/macro-growth' },
    { key: 'inflation', label: '通胀', path: 'composite/macro-inflation' },
    { key: 'employment', label: '就业', path: 'composite/macro-employment' },
    { key: 'money', label: '货币信用', path: 'composite/macro-money' },
    { key: 'fiscal', label: '财政', path: 'composite/macro-fiscal' },
    { key: 'property', label: '房地产', path: 'composite/macro-property' },
    { key: 'external', label: '外部部门', path: 'composite/macro-external' },
    { key: 'fincond', label: '金融条件', path: 'composite/macro-fincond' },
    { key: 'leading', label: '领先预期', path: 'composite/macro-leading' },
  ];

  var CARD_GROUPS = [
    { key: 'growth', label: '增长' },
    { key: 'inflation', label: '通胀' },
    { key: 'employment', label: '就业' },
    { key: 'money', label: '货币' },
    { key: 'rate', label: '利率' },
    { key: 'fiscal', label: '财政' },
    { key: 'property', label: '房地产' },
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
      line3: dark ? '#6B9BD1' : '#3D6FA8',
      axis: dark ? '#A39E90' : '#8A8578',
      split: dark ? '#3A3832' : '#E5E1D8',
      tipBg: dark ? '#2A2824' : '#ffffff',
      tipBorder: dark ? '#3A3832' : '#E5E1D8',
      tipText: dark ? '#F5F3EE' : '#2D2B26',
    };
  }

  function ensureEcharts() {
    var e = window.echarts;
    return (e && typeof e.init === 'function') ? e : null;
  }

  function isMacroVisible() {
    var page = document.getElementById('page-macro-board');
    if (!page || !page.classList.contains('page-active')) return false;
    return page.offsetWidth > 0 || page.offsetHeight > 0;
  }

  function onMacroHashChange() {
    if (isMacroVisible()) flushPendingAndResize();
  }

  function bindVisibility() {
    if (_visObs) return;
    var page = document.getElementById('page-macro-board');
    if (page && window.MutationObserver) {
      _visObs = new MutationObserver(function () {
        if (isMacroVisible()) flushPendingAndResize();
      });
      _visObs.observe(page, { attributes: true, attributeFilter: ['class'] });
    }
    window.addEventListener('hashchange', onMacroHashChange);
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
        if (els[i] && typeof els[i]._pmApply === 'function') els[i]._pmApply();
      } catch (err) {
        console.error('[macro] echart pending init:', err);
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
    window.removeEventListener('hashchange', onMacroHashChange);
  }

  function initMacroChart(node, option) {
    var lib = ensureEcharts();
    if (!lib || !node) return null;
    bindVisibility();
    function apply() {
      var inst = lib.getInstanceByDom(node);
      if (!inst) {
        inst = lib.init(node);
        _charts.push(inst);
        ensureResizeListener();
      }
      inst.setOption(option, true);
      try { if (!inst.isDisposed()) inst.resize(); } catch (e) { /* ignore */ }
      return inst;
    }
    node._pmApply = apply;
    if (!isMacroVisible()) {
      queuePending(node);
      return lib.getInstanceByDom(node) || null;
    }
    return apply();
  }

  function ensureDom() {
    var page = document.getElementById('page-macro-board');
    if (!page) return null;
    var list = $('macro-board-list');
    if (list) return list;
    list = el('div', { id: 'macro-board-list' });
    page.appendChild(list);
    return list;
  }

  function countryBadge(country) {
    return country === 'us' ? '美国' : '中国';
  }

  function metricCard(item) {
    var chg = item && item.value != null && item.prev != null
      ? Number(item.value) - Number(item.prev) : null;
    var chgCls = clsChg(chg);
    var colorCls = chgCls === 'up' ? 'badge-danger' : (chgCls === 'down' ? 'badge-success' : 'badge-muted');
    return el('div', { className: 'card', style: { padding: '10px 12px', minWidth: '0' } },
      el('div', { className: 'text-muted', style: { fontSize: '12px' } },
        countryBadge(item.country) + ' · ' + (item.label || item.indicator)
      ),
      el('div', { className: 'precious-card-price ' + chgCls, style: { fontSize: '20px', fontWeight: '600' } },
        (item.arrow || '') + ' ' + dash(item.value, 2) + (item.unit ? ' ' + item.unit : '')
      ),
      el('div', { className: 'precious-card-change ' + chgCls, style: { fontSize: '12px' } },
        el('span', { className: 'badge ' + colorCls },
          chg == null ? '—' : ((chg > 0 ? '+' : '') + dash(chg, 2))
        )
      ),
      el('div', { className: 'text-muted', style: { fontSize: '11px', marginTop: '4px' } }, item.note || '')
    );
  }

  function renderOverview(data) {
    var host = $('macro-overview-cards');
    if (!host) return;
    host.innerHTML = '';
    if (!data || !data.cards) {
      showEmpty(host, '暂无总览数据');
      return;
    }
    var g, i, group, items, block, grid;
    for (g = 0; g < CARD_GROUPS.length; g++) {
      group = CARD_GROUPS[g];
      items = data.cards[group.key] || [];
      block = el('div', { style: { marginBottom: '12px' } },
        el('div', { style: { fontWeight: '600', fontSize: '13px', marginBottom: '8px' } }, group.label)
      );
      grid = el('div', { className: 'stat-grid' });
      for (i = 0; i < items.length; i++) {
        grid.appendChild(metricCard(items[i]));
      }
      if (!items.length) {
        grid.appendChild(el('div', { className: 'text-muted' }, '—'));
      }
      block.appendChild(grid);
      host.appendChild(block);
    }
  }

  function renderTags(tags) {
    var host = $('macro-tags');
    if (!host) return;
    host.innerHTML = '';
    if (!tags || !tags.length) {
      host.appendChild(el('span', { className: 'badge badge-muted' }, '暂无问题标签'));
      return;
    }
    var i;
    for (i = 0; i < tags.length; i++) {
      host.appendChild(el('span', { className: 'badge badge-danger', style: { marginRight: '6px' } }, tags[i]));
    }
  }

  function chartOption(items) {
    var c = themeColors();
    var colors = [c.accent, c.line2, c.line3, '#B45309', '#7C3AED', '#0F766E'];
    var series = [];
    var i, it, pts, j;
    for (i = 0; i < (items || []).length; i++) {
      it = items[i];
      pts = [];
      if (it && it.points) {
        for (j = 0; j < it.points.length; j++) {
          if (it.points[j] && it.points[j].date != null && it.points[j].value != null) {
            pts.push([it.points[j].date, Number(it.points[j].value)]);
          }
        }
      }
      if (!pts.length) continue;
      series.push({
        name: (it.country === 'us' ? '美 ' : '中 ') + (it.label || it.indicator),
        type: 'line',
        showSymbol: false,
        data: pts,
      });
    }
    return {
      color: colors,
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg,
        borderColor: c.tipBorder,
        textStyle: { color: c.tipText, fontSize: 12 },
      },
      legend: { type: 'scroll', textStyle: { color: c.axis, fontSize: 11 } },
      grid: { left: 48, right: 16, top: 36, bottom: 28 },
      xAxis: { type: 'time', axisLabel: { color: c.axis }, splitLine: { show: false } },
      yAxis: { type: 'value', axisLabel: { color: c.axis }, splitLine: { lineStyle: { color: c.split } } },
      series: series,
    };
  }

  function renderModule(data) {
    var chartEl = $('macro-module-chart');
    var meta = $('macro-module-meta');
    if (meta) meta.textContent = (data && data.note) || '';
    renderHeatmap(data && data.heatmap);
    renderInversion(data && data.inversion);
    if (!chartEl) return;
    if (!data || !data.items || !data.items.length) {
      showEmpty(chartEl, '暂无序列');
      return;
    }
    chartEl.innerHTML = '';
    chartEl.style.height = '360px';
    initMacroChart(chartEl, chartOption(data.items));
  }

  function heatColor(pct, tightWhen) {
    if (pct == null || !isFinite(Number(pct))) return '#8A8578';
    var n = Number(pct);
    var tight = tightWhen === 'low' ? (100 - n) : n;
    if (tight >= 75) return '#B45309';
    if (tight >= 50) return '#C96442';
    if (tight >= 25) return '#3F8559';
    return '#3D6FA8';
  }

  function renderHeatmap(rows) {
    var host = $('macro-fincond-heat');
    if (!host) return;
    host.innerHTML = '';
    if (!rows || !rows.length) {
      host.style.display = 'none';
      return;
    }
    host.style.display = '';
    host.appendChild(el('div', { style: { fontWeight: '600', fontSize: '13px', marginBottom: '8px' } },
      '金融条件热力图（1 年分位）'));
    var chartEl = el('div', { id: 'macro-heat-chart', style: { height: '280px' } });
    host.appendChild(chartEl);
    var c = themeColors();
    var yLabels = [];
    var data = [];
    var i, r, pct;
    for (i = 0; i < rows.length; i++) {
      r = rows[i];
      yLabels.push((r.country === 'us' ? '美 ' : '中 ') + (r.label || r.indicator));
      pct = r.percentile == null ? null : Number(r.percentile);
      data.push({
        value: [0, i, pct],
        itemStyle: { color: heatColor(pct, r.tight_when) },
      });
    }
    initMacroChart(chartEl, {
      tooltip: {
        trigger: 'item',
        backgroundColor: c.tipBg,
        borderColor: c.tipBorder,
        textStyle: { color: c.tipText, fontSize: 12 },
        formatter: function (p) {
          var idx = p && p.value ? p.value[1] : -1;
          var row = rows[idx] || {};
          var pv = row.percentile == null ? '—' : dash(row.percentile, 1) + '%';
          return (row.label || '') + '<br/>分位 ' + pv +
            '<br/>值 ' + dash(row.value, 2) + (row.unit ? ' ' + row.unit : '') +
            '<br/>' + (row.note || '');
        },
      },
      grid: { left: 110, right: 24, top: 12, bottom: 28 },
      xAxis: {
        type: 'category',
        data: ['1年分位'],
        axisLabel: { color: c.axis },
        splitLine: { show: false },
      },
      yAxis: {
        type: 'category',
        data: yLabels,
        axisLabel: { color: c.axis, fontSize: 11 },
      },
      visualMap: {
        min: 0,
        max: 100,
        calculable: false,
        orient: 'horizontal',
        left: 'center',
        bottom: 0,
        text: ['高', '低'],
        textStyle: { color: c.axis, fontSize: 11 },
        inRange: { color: ['#3D6FA8', '#3F8559', '#C96442', '#B45309'] },
      },
      series: [{
        type: 'heatmap',
        data: data,
        label: {
          show: true,
          formatter: function (p) {
            return p.value && p.value[2] != null ? Number(p.value[2]).toFixed(0) : '—';
          },
          color: '#fff',
          fontSize: 11,
        },
      }],
    });
  }

  function renderInversion(inv) {
    var host = $('macro-leading-inversion');
    if (!host) return;
    host.innerHTML = '';
    if (!inv || (!inv.t10y2y && !inv.t10y3m)) {
      host.style.display = 'none';
      return;
    }
    host.style.display = '';
    host.appendChild(el('div', { style: { fontWeight: '600', fontSize: '13px', marginBottom: '8px' } },
      '收益率曲线倒挂监控'));
    var grid = el('div', { className: 'stat-grid' });
    var keys = [
      { k: 't10y2y', label: '10Y-2Y' },
      { k: 't10y3m', label: '10Y-3M' },
    ];
    var i, spec, row, inverted, badge;
    for (i = 0; i < keys.length; i++) {
      spec = keys[i];
      row = inv[spec.k] || {};
      inverted = row.inverted === true;
      badge = inverted ? 'badge-danger' : 'badge-success';
      grid.appendChild(el('div', { className: 'card', style: { padding: '10px 12px' } },
        el('div', { className: 'text-muted', style: { fontSize: '12px' } }, spec.label),
        el('div', { style: { fontSize: '20px', fontWeight: '600' } },
          dash(row.current, 2) + ' pp'
        ),
        el('div', { style: { marginTop: '4px' } },
          el('span', { className: 'badge ' + badge }, inverted ? '倒挂' : '未倒挂')
        ),
        el('div', { className: 'text-muted', style: { fontSize: '11px', marginTop: '6px' } },
          '深度 ' + dash(row.depth, 2) + 'pp · 连续 ' +
          (row.days == null ? '—' : String(row.days)) + ' 天' +
          (row.since ? '（自 ' + row.since + '）' : '')
        ),
        el('div', { className: 'text-muted', style: { fontSize: '11px' } }, row.note || '')
      ));
    }
    host.appendChild(grid);
  }

  async function loadOverview() {
    var tags = $('macro-tags');
    var summary = $('macro-summary');
    var cards = $('macro-overview-cards');
    var meta = $('macro-board-meta');
    if (cards) showLoading(cards);
    try {
      var data = await api('composite/macro-overview', { timeoutMs: 45000 });
      if (meta) {
        meta.textContent = (data && data._cached ? '缓存 · ' : '') + ((data && data.note) || '');
      }
      renderTags(data && data.tags);
      if (summary) summary.textContent = (data && data.summary) || '—';
      renderOverview(data);
    } catch (err) {
      if (tags) showError(tags, '总览加载失败：' + err.message);
      if (cards) showError(cards, '总览加载失败：' + err.message);
    }
  }

  async function loadModule(key) {
    var spec = null;
    var i;
    for (i = 0; i < TABS.length; i++) {
      if (TABS[i].key === key) spec = TABS[i];
    }
    if (!spec) return;
    var chartEl = $('macro-module-chart');
    if (chartEl) showLoading(chartEl);
    try {
      var data = _moduleCache[key] || await api(spec.path, { timeoutMs: 45000 });
      _moduleCache[key] = data;
      renderModule(data);
    } catch (err) {
      if (chartEl) showError(chartEl, '模块加载失败：' + err.message);
    }
  }

  function setTab(key) {
    _tab = key;
    var tabs = $('macro-module-tabs');
    if (tabs) {
      var btns = tabs.querySelectorAll('.tab-item');
      var i;
      for (i = 0; i < btns.length; i++) {
        if (btns[i].getAttribute('data-tab') === key) btns[i].classList.add('active');
        else btns[i].classList.remove('active');
      }
    }
    loadModule(key);
  }

  function buildShell(list) {
    list.innerHTML = '';
    list.appendChild(el('div', { className: 'card', style: { marginBottom: '12px' } },
      el('div', { className: 'card-header' },
        el('h4', { className: 'card-title' }, '问题标签'),
        el('span', { className: 'text-muted', id: 'macro-tags-hint', style: { fontSize: '12px' } }, '规则引擎')
      ),
      el('div', { id: 'macro-tags', style: { padding: '4px 0' } })
    ));
    list.appendChild(el('div', { className: 'card', style: { marginBottom: '12px' } },
      el('h4', { className: 'card-title' }, '宏观摘要'),
      el('div', { id: 'macro-summary', style: { fontSize: '13px', lineHeight: '1.7' } })
    ));
    list.appendChild(el('div', { id: 'macro-overview-cards' }));
    var tabBar = el('div', { className: 'tabs', id: 'macro-module-tabs' });
    var i, btn;
    for (i = 0; i < TABS.length; i++) {
      btn = el('button', {
        className: 'tab-item' + (TABS[i].key === _tab ? ' active' : ''),
        type: 'button',
      }, TABS[i].label);
      btn.setAttribute('data-tab', TABS[i].key);
      btn.addEventListener('click', (function (k) {
        return function () { setTab(k); };
      })(TABS[i].key));
      tabBar.appendChild(btn);
    }
    list.appendChild(tabBar);
    list.appendChild(el('div', { id: 'macro-leading-inversion', className: 'card', style: { marginTop: '12px', display: 'none', padding: '12px' } }));
    list.appendChild(el('div', { id: 'macro-fincond-heat', className: 'card', style: { marginTop: '12px', display: 'none', padding: '12px' } }));
    list.appendChild(el('div', { className: 'card', style: { marginTop: '12px' } },
      el('div', { className: 'card-header' },
        el('h4', { className: 'card-title' }, '模块趋势'),
        el('span', { className: 'text-muted', id: 'macro-module-meta', style: { fontSize: '12px' } })
      ),
      el('div', { id: 'macro-module-chart', style: { height: '360px' } })
    ));
  }

  async function refreshAll() {
    _moduleCache = {};
    await loadOverview();
    await loadModule(_tab);
  }

  function init() {
    var list = ensureDom();
    if (!list) return;
    buildShell(list);
    var btn = $('macro-board-refresh-btn');
    if (btn) btn.addEventListener('click', refreshAll);
    refreshAll();
    return function () {
      disposeCharts();
      if (btn) btn.removeEventListener('click', refreshAll);
    };
  }

  FD.registerPage('macro-board', init);
})();
