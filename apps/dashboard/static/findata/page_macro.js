/**
 * fin-data 宏观分析看板（阶段 1+2+3）
 * 后端：/api/v1/composite/macro-overview|growth|inflation|employment|money
 *                 |fiscal|property|external|fincond|leading
 *                 |attribution|diagnostics|brief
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
  var SLOW_REFRESH_MS = 5 * 60 * 1000;
  var _slowTimer = null;
  var _silentRefresh = false;
  var _lastAsOf = '';
  var _slowTickCount = 0;

  var apiRaw = FD.api;
  api = function (path, opts) {
    return apiRaw(path, opts).then(function (data) {
      try { noteAsOf(data); } catch (e) { /* ignore */ }
      return data;
    });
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
    var node = $('macro-refresh-badge');
    if (node) return node;
    node = el('span', { className: 'badge badge-muted', id: 'macro-refresh-badge', style: { fontSize: '12px' } });
    var after = $('macro-board-meta');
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
    if (!isMacroVisible()) return false;
    if (!hashOnPage('macro-board')) return false;
    if (!inRefreshWindow()) return false;
    return true;
  }

  function onSlowTick() {
    if (!canAutoRefresh()) return;
    _slowTickCount += 1;
    _silentRefresh = true;
    Promise.resolve(refreshAll()).then(function () {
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
      window.__fdMacroRefresh = {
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
    { key: 'attribution', label: '异动', path: 'composite/macro-attribution' },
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
      accent: dark ? '#1677FF' : '#1677FF',
      line2: dark ? '#3C8618' : '#389E0D',
      line3: dark ? '#4096FF' : '#1677FF',
      axis: dark ? '#7D7D7D' : '#8C8C8C',
      split: dark ? '#424242' : '#D9D9D9',
      tipBg: dark ? '#1F1F1F' : '#ffffff',
      tipBorder: dark ? '#424242' : '#D9D9D9',
      tipText: dark ? '#E5E5E5' : '#1F1F1F',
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
      var w = node.clientWidth, h = node.clientHeight;
      if (!w || !h) {
        // 容器尚无尺寸（页面刚切换/布局未完成）：不 init，等可见后 flush；
        // 若 class 无变化（observer 不触发），250ms 后自检一次
        queuePending(node);
        setTimeout(function () {
          try { if (node._pmApply) node._pmApply(); } catch (e) { /* ignore */ }
        }, 250);
        return null;
      }
      if (!inst) {
        inst = lib.init(node);
        _charts.push(inst);
        ensureResizeListener();
      }
      inst.setOption(option, true);
      try { if (!inst.isDisposed()) inst.resize(); } catch (e) { /* ignore */ }
      // 自愈：容器 0 尺寸时 init 会导致 painter 无 canvas（resize 无法恢复），dispose 重建
      if (!node.querySelector('canvas') && !node.querySelector('svg')) {
        try { inst.dispose(); } catch (e2) { /* ignore */ }
        inst = lib.init(node);
        _charts.push(inst);
        inst.setOption(option, true);
        try { inst.resize(); } catch (e3) { /* ignore */ }
      }
      return inst;
    }
    node._pmApply = apply;
    if (!isMacroVisible()) {
      queuePending(node);
      // 直达 #macro-board 时 hashchange 早于监听，observer 可能漏触发；轮询重试兜底
      setTimeout(function () {
        try { if (node._pmApply) node._pmApply(); } catch (e) { /* ignore */ }
      }, 250);
      setTimeout(function () {
        try { if (node._pmApply) node._pmApply(); } catch (e) { /* ignore */ }
      }, 1000);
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

  function renderScoreBoard(data) {
    var host = $('macro-score-board');
    if (!host) return;
    host.innerHTML = '';
    if (!data) {
      host.style.display = 'none';
      return;
    }
    host.style.display = '';
    var us = data.us || {};
    var cn = data.cn || {};
    var mx = data.matrix || {};
    var usMx = mx.us || us.matrix || {};
    var cnMx = mx.cn || cn.matrix || {};
    var grid = el('div', { className: 'stat-grid' });
    function badgeCard(title, score, level, text) {
      var lv = level || '—';
      var cls = (lv === '过热' || lv === '滞胀') ? 'badge-danger'
        : (lv === '复苏' ? 'badge-success' : 'badge-muted');
      return el('div', { className: 'card', style: { padding: '10px 12px' } },
        el('div', { className: 'text-muted', style: { fontSize: '12px' } }, title),
        el('div', { style: { fontSize: '22px', fontWeight: '600' } }, dash(score, 1)),
        el('div', { style: { marginTop: '4px' } },
          el('span', { className: 'badge ' + cls }, lv)
        ),
        el('div', { className: 'text-muted', style: { fontSize: '11px', marginTop: '6px' } }, text || '')
      );
    }
    grid.appendChild(badgeCard('综合评分', data.score, data.level, '中美分位均值 · 规则引擎'));
    grid.appendChild(badgeCard('中国象限', cn.score, cnMx.quadrant || cn.level, cnMx.text || cnMx.note || ''));
    grid.appendChild(badgeCard('美国象限', us.score, usMx.quadrant || us.level, usMx.text || usMx.note || ''));
    host.appendChild(grid);
    var charts = el('div', { style: { display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px', marginTop: '12px' } });
    var radarEl = el('div', { id: 'macro-radar-chart', style: { height: '260px' } });
    var quadEl = el('div', { id: 'macro-quad-chart', style: { height: '260px' } });
    charts.appendChild(radarEl);
    charts.appendChild(quadEl);
    host.appendChild(charts);
    renderRadar(radarEl, data);
    renderQuadrant(quadEl, usMx, cnMx);
    var brief = data.brief || {};
    if (brief.available && brief.url) {
      host.appendChild(el('div', { style: { marginTop: '8px', fontSize: '12px' } },
        el('a', { href: brief.url, target: '_blank', rel: 'noopener' },
          '今日简报 ' + (brief.filename || brief.date || '')
        )
      ));
    } else {
      host.appendChild(el('div', { className: 'text-muted', style: { marginTop: '8px', fontSize: '12px' } },
        (brief.note || '简报尚未生成') + ' · 每日 08:55 落盘'
      ));
    }
  }

  function renderRadar(node, data) {
    if (!node || !data) return;
    var usR = (data.us && data.us.radar) || (data.radar && data.radar.us) || {};
    var cnR = (data.cn && data.cn.radar) || (data.radar && data.radar.cn) || {};
    var inds = usR.indicators || cnR.indicators || ['增长', '通胀', '就业', '货币信用', '外部'];
    function nums(arr) {
      var out = [];
      var i, n;
      for (i = 0; i < inds.length; i++) {
        n = arr && arr[i] != null ? Number(arr[i]) : 0;
        out.push(isFinite(n) ? n : 0);
      }
      return out;
    }
    var c = themeColors();
    initMacroChart(node, {
      tooltip: { backgroundColor: c.tipBg, borderColor: c.tipBorder, textStyle: { color: c.tipText, fontSize: 12 } },
      legend: { data: ['中国', '美国'], textStyle: { color: c.axis, fontSize: 11 } },
      radar: {
        indicator: inds.map(function (name) { return { name: name, max: 100 }; }),
        axisName: { color: c.axis, fontSize: 11 },
        splitLine: { lineStyle: { color: c.split } },
        splitArea: { areaStyle: { color: ['transparent', 'transparent'] } },
      },
      series: [{
        type: 'radar',
        data: [
          { name: '中国', value: nums(cnR.values), lineStyle: { color: c.line2 } },
          { name: '美国', value: nums(usR.values), lineStyle: { color: c.accent } },
        ],
      }],
    });
  }

  function renderQuadrant(node, usMx, cnMx) {
    if (!node) return;
    var c = themeColors();
    function pt(mx, name) {
      if (!mx || mx.growth_delta == null || mx.inflation_delta == null) return null;
      return {
        name: name + ' ' + (mx.quadrant || ''),
        value: [Number(mx.growth_delta), Number(mx.inflation_delta)],
      };
    }
    var data = [];
    var a = pt(cnMx, '中国');
    var b = pt(usMx, '美国');
    if (a) data.push(a);
    if (b) data.push(b);
    initMacroChart(node, {
      tooltip: { backgroundColor: c.tipBg, borderColor: c.tipBorder, textStyle: { color: c.tipText, fontSize: 12 } },
      grid: { left: 48, right: 16, top: 28, bottom: 32 },
      xAxis: {
        type: 'value', name: '增长Δ',
        axisLabel: { color: c.axis },
        splitLine: { lineStyle: { color: c.split } },
        axisLine: { lineStyle: { color: c.axis } },
      },
      yAxis: {
        type: 'value', name: '通胀Δ',
        axisLabel: { color: c.axis },
        splitLine: { lineStyle: { color: c.split } },
        axisLine: { lineStyle: { color: c.axis } },
      },
      series: [{
        type: 'scatter',
        symbolSize: 16,
        data: data,
        itemStyle: { color: c.accent },
        label: { show: true, formatter: '{b}', color: c.axis, fontSize: 11, position: 'right' },
        markLine: {
          silent: true,
          symbol: 'none',
          lineStyle: { type: 'dashed', color: c.axis },
          data: [{ xAxis: 0 }, { yAxis: 0 }],
        },
      }],
    });
  }

  function renderAttrList(host, items, note) {
    if (!host) return;
    host.innerHTML = '';
    host.appendChild(el('div', { style: { fontWeight: '600', fontSize: '13px', marginBottom: '8px' } },
      '数据异动'));
    if (note) {
      host.appendChild(el('div', { className: 'text-muted', style: { fontSize: '12px', marginBottom: '8px' } }, note));
    }
    if (!items || !items.length) {
      host.appendChild(el('div', { className: 'text-muted' }, '近 7 日无超阈值异动'));
      return;
    }
    var i, it, chg, news0;
    for (i = 0; i < items.length; i++) {
      it = items[i];
      chg = it.change == null ? null : Number(it.change);
      news0 = (it.news && it.news[0] && it.news[0].title) ? it.news[0].title : '';
      host.appendChild(el('div', { className: 'card', style: { padding: '8px 10px', marginBottom: '6px' } },
        el('div', { style: { fontSize: '13px' } },
          (it.country === 'us' ? '美 · ' : '中 · ') + (it.label || it.indicator) +
          '  ' + dash(it.value, 2) + '（Δ' + (chg == null ? '—' : ((chg > 0 ? '+' : '') + dash(chg, 2))) + '）'
        ),
        el('div', { className: 'text-muted', style: { fontSize: '11px' } },
          (it.note || '') + (news0 ? ' · ' + news0 : '')
        )
      ));
    }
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
    var colors = [c.accent, c.line2, c.line3, '#FAAD14', '#722ED1', '#13C2C2'];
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
    if (data && data.kind === 'attribution') {
      var attrHost = $('macro-attr-panel');
      if (attrHost) attrHost.style.display = '';
      if (chartEl) chartEl.style.display = 'none';
      renderAttrList(attrHost, data.items, data.note);
      return;
    }
    var attrHost2 = $('macro-attr-panel');
    if (attrHost2 && _tab !== 'attribution') attrHost2.style.display = 'none';
    if (chartEl) chartEl.style.display = '';
    if (!chartEl) return;
    if (!data || !data.items || !data.items.length) {
      showEmpty(chartEl, '暂无序列');
      return;
    }
    // 先 dispose 旧实例（DOM 仍完整，dispose 安全），再让 initMacroChart 全新 init
    try {
      var oldInst = window.echarts && window.echarts.getInstanceByDom(chartEl);
      if (oldInst && !oldInst.isDisposed()) oldInst.dispose();
    } catch (eOld) { /* ignore */ }
    chartEl.innerHTML = '';
    chartEl.style.height = '360px';
    initMacroChart(chartEl, chartOption(data.items));
  }

  function heatColor(pct, tightWhen) {
    if (pct == null || !isFinite(Number(pct))) return '#8C8C8C';
    var n = Number(pct);
    var tight = tightWhen === 'low' ? (100 - n) : n;
    if (tight >= 75) return '#FAAD14';
    if (tight >= 50) return '#1677FF';
    if (tight >= 25) return '#389E0D';
    return '#4096FF';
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
        inRange: { color: ['#4096FF', '#52C41A', '#FA8C16', '#FAAD14'] },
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
    if (cards && !_silentRefresh) showLoading(cards);
    try {
      var data = await api('composite/macro-overview', { timeoutMs: 45000 });
      if (meta) {
        meta.textContent = (data && data._cached ? '缓存 · ' : '') + ((data && data.note) || '');
      }
      renderScoreBoard(data);
      renderTags(data && data.tags);
      if (summary) summary.textContent = (data && data.summary) || '—';
      renderOverview(data);
      var peek = $('macro-attr-peek');
      if (peek) {
        try {
          var attr = await api('composite/macro-attribution?days=7', { timeoutMs: 30000 });
          renderAttrList(peek, attr && attr.items, attr && attr.note);
        } catch (e2) {
          peek.innerHTML = '';
          peek.appendChild(el('div', { className: 'text-muted' }, '异动列表暂不可用'));
        }
      }
    } catch (err) {
      if (_silentRefresh) {
        console.error('[macro] silent refresh overview:', err);
        return;
      }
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
    var meta = $('macro-module-meta');
    if (meta && !_silentRefresh) meta.textContent = '加载中…';
    // 注意：不对 chartEl 调 showLoading/清空 innerHTML——会删除 ECharts canvas 且实例未 dispose，
    // 悬空实例后续 init 会抛错。loading 提示走 meta。
    try {
      var data = _moduleCache[key] || await api(spec.path, { timeoutMs: 45000 });
      _moduleCache[key] = data;
      renderModule(data);
    } catch (err) {
      if (_silentRefresh) {
        console.error('[macro] silent refresh module:', err);
        return;
      }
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
    list.appendChild(el('div', { className: 'card', style: { marginBottom: '12px', padding: '12px' }, id: 'macro-score-board' }));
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
    list.appendChild(el('div', { id: 'macro-attr-peek', className: 'card', style: { margin: '12px 0', padding: '12px' } }));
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
      el('div', { id: 'macro-attr-panel', style: { display: 'none' } }),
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

  FD.registerPage('macro-board', init);
})();
