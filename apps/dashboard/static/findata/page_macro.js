/**
 * fin-data 宏观分析看板（阶段 1 MVP）
 * 后端：/api/v1/composite/macro-overview|macro-growth|macro-inflation|macro-employment|macro-money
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
  ];

  var CARD_GROUPS = [
    { key: 'growth', label: '增长' },
    { key: 'inflation', label: '通胀' },
    { key: 'employment', label: '就业' },
    { key: 'money', label: '货币' },
    { key: 'rate', label: '利率' },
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
    if (!chartEl) return;
    if (!data || !data.items || !data.items.length) {
      showEmpty(chartEl, '暂无序列');
      return;
    }
    chartEl.innerHTML = '';
    chartEl.style.height = '360px';
    initMacroChart(chartEl, chartOption(data.items));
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
