/**
 * fin-data 债券看板（MVP 阶段一）
 * 后端：/api/v1/composite/bond-overview|bond-summary|bond-curve|bond-credit-curve|bond-spreads|bond-macro-ext|bond-news-sentiment|bond-credit-spread-history|bond-macro-history|bond-etf-history
 * 模式：IIFE + FD.registerPage('bond', init)，原生 ES5 风格（var / function / async）
 * 色标：涨红跌绿（A 股习惯，收益率上行亦标红），全页一致
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var $ = FD.$, el = FD.el, api = FD.api;
  var formatTime = FD.formatTime;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;

  var NEWS_POLL_MS = 60000;
  var OVERVIEW_POLL_MS = 60000;
  var CN_10Y_ALERT_BP = 3;
  var US_10Y_ALERT_BP = 5;
  var MOVE_DEBOUNCE_MS = 10 * 60 * 1000;
  var MOVE_BAR_MS = 60000;
  var BOND_NEWS_KEYS = [
    '国债', '利率债', '信用债', '央行', 'MLF', '逆回购', '降准', '降息',
    'LPR', '美债', '收益率曲线', '地方债', '城投', '中票', '短融', '债券', '固收',
  ];
  var BOND_NEWS_EXCLUDE = ['金银花', '基金定投', '保险产品'];

  var _charts = [];
  var _pendingEls = [];
  var _resizeHandler = null;
  var _visObs = null;
  var _newsTimer = null;
  var _newsController = null;
  var _newsSeq = 0;
  var _overviewTimer = null;
  var _moveBarTimer = null;
  var _moveAlertAt = {};
  var _prevCn10y = null;
  var _prevUs10y = null;
  var _curveKind = 'cn';
  var _creditKind = 'mtn_aaa';
  var _showCompare = true;
  var _overview = null;
  var _summary = null;
  var _macroPackPromise = null;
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
    var now = bjNow();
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
    var hint = '总览 60 秒 · 整页 5 分钟';
    if (asOf) return '数据时间 ' + asOf + ' · ' + hint;
    return hint;
  }

  function ensureRefreshBadge() {
    var node = $('bond-refresh-badge');
    if (node) return node;
    node = el('span', { className: 'badge badge-muted', id: 'bond-refresh-badge', style: { fontSize: '12px' } });
    var after = $('bond-meta');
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
    if (!isBondVisible()) return false;
    if (!hashOnPage('bond')) return false;
    if (!inRefreshWindow()) return false;
    return true;
  }

  function onSlowTick() {
    if (!canAutoRefresh()) return;
    _slowTickCount += 1;
    _silentRefresh = true;
    Promise.resolve(loadAll(false)).then(function () {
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
      window.__fdBondRefresh = {
        slowMs: resolveIntervalMs(SLOW_REFRESH_MS),
        liveMs: OVERVIEW_POLL_MS,
        getSlowTimer: function () { return _slowTimer; },
        getLiveTimer: function () { return _overviewTimer; },
        getTickCount: function () { return _slowTickCount; },
        tick: onSlowTick
      };
    } catch (e) { /* ignore */ }
  }

  function stopSlowRefresh() {
    if (_slowTimer) { clearInterval(_slowTimer); _slowTimer = null; }
  }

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

  function chgText(v, digits, suffix) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    var sign = n > 0 ? '+' : '';
    return sign + n.toFixed(digits == null ? 2 : digits) + (suffix || '');
  }

  function fmtDate(d) {
    var s = String(d || '');
    if (/^\d{8}$/.test(s)) return s.slice(0, 4) + '-' + s.slice(4, 6) + '-' + s.slice(6, 8);
    return s || '—';
  }

  function findTerm(arr, term) {
    if (!arr || !arr.length) return null;
    var i;
    for (i = 0; i < arr.length; i++) {
      if (arr[i] && arr[i].term === term) return arr[i];
    }
    return null;
  }

  function findFut(arr, code) {
    if (!arr || !arr.length) return null;
    var i;
    for (i = 0; i < arr.length; i++) {
      if (arr[i] && arr[i].code === code) return arr[i];
    }
    return null;
  }

  function findEtf(arr, symbol) {
    if (!arr || !arr.length) return null;
    var i;
    for (i = 0; i < arr.length; i++) {
      if (arr[i] && String(arr[i].symbol).indexOf(symbol) === 0) return arr[i];
    }
    return null;
  }

  function findByCode(arr, code) {
    if (!arr || !arr.length) return null;
    var i;
    for (i = 0; i < arr.length; i++) {
      if (arr[i] && String(arr[i].code) === String(code)) return arr[i];
    }
    return null;
  }

  function futPrevCloseNote(f) {
    var td = f && (f.trade_date || f.date);
    var s = String(td || '').replace(/-/g, '');
    if (/^\d{8}$/.test(s)) {
      return '昨收 ' + parseInt(s.slice(4, 6), 10) + '/' + parseInt(s.slice(6, 8), 10) + '（无盘中源）';
    }
    return '昨收（无盘中源）';
  }

  function replaceSection(id, node, list) {
    var old = document.getElementById(id);
    if (old) {
      var hosts = old.querySelectorAll('.pm-echart-box');
      var i;
      for (i = 0; i < hosts.length; i++) disposeChartEl(hosts[i]);
      if (old.parentNode) old.parentNode.replaceChild(node, old);
      return node;
    }
    if (list) list.appendChild(node);
    return node;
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
      up: dark ? '#DC4446' : '#FF4D4F',
      down: dark ? '#3C8618' : '#389E0D',
    };
  }

  function ensureEcharts() {
    var e = window.echarts;
    return (e && typeof e.init === 'function') ? e : null;
  }

  function isBondVisible() {
    var page = document.getElementById('page-bond');
    if (!page || !page.classList.contains('page-active')) return false;
    return page.offsetWidth > 0 || page.offsetHeight > 0;
  }

  function onBondHashChange() {
    if (isBondVisible()) flushPendingAndResize();
  }

  function bindVisibility() {
    if (_visObs) return;
    var page = document.getElementById('page-bond');
    if (page && window.MutationObserver) {
      _visObs = new MutationObserver(function () {
        if (isBondVisible()) flushPendingAndResize();
      });
      _visObs.observe(page, { attributes: true, attributeFilter: ['class'] });
    }
    window.addEventListener('hashchange', onBondHashChange);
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
        console.error('[bond] echart pending init:', err);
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

  function disposeChartEl(node) {
    var lib = ensureEcharts();
    if (!lib || !node) return;
    var inst = lib.getInstanceByDom(node);
    if (!inst) return;
    try { inst.dispose(); } catch (e) { /* ignore */ }
    _charts = _charts.filter(function (c) {
      return c !== inst && c && !c.isDisposed();
    });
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
    window.removeEventListener('hashchange', onBondHashChange);
  }

  function initBondChart(node, option) {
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
    if (!isBondVisible()) {
      queuePending(node);
      return lib.getInstanceByDom(node) || null;
    }
    return apply();
  }

  function metricCell(label, value, change, hint) {
    var chgCls = clsChg(change);
    var colorCls = chgCls === 'up' ? 'badge-danger' : (chgCls === 'down' ? 'badge-success' : 'badge-muted');
    return el('div', { className: 'card', style: { padding: '10px 12px', minWidth: '0' } },
      el('div', { className: 'text-muted', style: { fontSize: '12px' } }, label),
      el('div', { className: 'precious-card-price ' + chgCls, style: { fontSize: '20px', fontWeight: '600' } }, value),
      el('div', { className: 'precious-card-change ' + chgCls, style: { fontSize: '12px' } },
        change == null || change === '' ? '—' : el('span', { className: 'badge ' + colorCls }, chgText(change, 2, hint || ''))
      )
    );
  }

  function ensureDom() {
    var page = document.getElementById('page-bond');
    if (!page) return null;
    var list = $('bond-list');
    if (list) return list;
    list = el('div', { id: 'bond-list' });
    page.appendChild(list);
    return list;
  }

  function scrollToId(id) {
    var node = document.getElementById(id);
    if (node && node.scrollIntoView) node.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function renderTicker(items) {
    var bar = el('div', {
      id: 'bond-ticker',
      className: 'stat-grid',
      style: { marginBottom: '12px', cursor: 'pointer' },
    });
    items.forEach(function (it) {
      var chip = el('div', { className: 'card', style: { padding: '8px 10px' } },
        el('div', { className: 'text-muted', style: { fontSize: '11px' } }, it.label),
        el('div', { className: 'precious-card-price ' + clsChg(it.chg), style: { fontSize: '16px', fontWeight: '600' } }, it.value)
      );
      chip.addEventListener('click', function () { if (it.target) scrollToId(it.target); });
      bar.appendChild(chip);
    });
    return bar;
  }

  function sparkOption(points) {
    var c = themeColors();
    var dates = [];
    var vals = [];
    var i;
    for (i = 0; i < (points || []).length; i++) {
      dates.push(fmtDate(points[i].date).slice(5));
      vals.push(points[i].value);
    }
    return {
      backgroundColor: 'transparent',
      animation: false,
      grid: { top: 8, left: 36, right: 8, bottom: 22 },
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg,
        borderColor: c.tipBorder,
        textStyle: { color: c.tipText, fontSize: 12 },
      },
      xAxis: {
        type: 'category',
        data: dates,
        boundaryGap: false,
        axisLabel: { color: c.axis, fontSize: 10 },
        axisLine: { lineStyle: { color: c.split } },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: c.axis, fontSize: 10 },
        splitLine: { lineStyle: { color: c.split } },
      },
      series: [{
        type: 'line',
        data: vals,
        showSymbol: false,
        lineStyle: { color: c.accent, width: 1.6 },
        areaStyle: { color: c.accent, opacity: 0.12 },
      }],
    };
  }

  function curveOption(mainPoints, compare, title) {
    var c = themeColors();
    var terms = [];
    var i, j;
    for (i = 0; i < (mainPoints || []).length; i++) terms.push(mainPoints[i].term);
    var series = [{
      name: '最新',
      type: 'line',
      data: (mainPoints || []).map(function (p) { return p.value; }),
      symbol: 'circle',
      symbolSize: 7,
      lineStyle: { color: c.accent, width: 2 },
      itemStyle: { color: c.accent },
    }];
    var colors = [c.line2, c.line3];
    if (_showCompare && compare && compare.length) {
      for (j = 0; j < compare.length; j++) {
        var cmap = {};
        var pts = compare[j].points || [];
        for (i = 0; i < pts.length; i++) cmap[pts[i].term] = pts[i].value;
        series.push({
          name: compare[j].label || ('对比' + (j + 1)),
          type: 'line',
          data: terms.map(function (t) { return cmap[t] == null ? null : cmap[t]; }),
          symbol: 'circle',
          symbolSize: 5,
          lineStyle: { color: colors[j % colors.length], width: 1.4, type: 'dashed' },
          itemStyle: { color: colors[j % colors.length] },
        });
      }
    }
    return {
      backgroundColor: 'transparent',
      animation: false,
      title: { text: title || '', left: 0, textStyle: { color: c.axis, fontSize: 12, fontWeight: 400 } },
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg,
        borderColor: c.tipBorder,
        textStyle: { color: c.tipText, fontSize: 12 },
      },
      legend: { top: 0, textStyle: { color: c.axis, fontSize: 11 } },
      grid: { top: 36, left: 44, right: 16, bottom: 28 },
      xAxis: {
        type: 'category',
        data: terms,
        axisLabel: { color: c.axis, fontSize: 11 },
        axisLine: { lineStyle: { color: c.split } },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: c.axis, fontSize: 10, formatter: '{value}%' },
        splitLine: { lineStyle: { color: c.split } },
      },
      series: series,
    };
  }

  function spreadOption(spreads) {
    var c = themeColors();
    function pack(arr) {
      var map = {};
      var i;
      for (i = 0; i < (arr || []).length; i++) map[arr[i].date] = arr[i].value;
      return map;
    }
    var a = pack(spreads && spreads.cn_10y_2y);
    var b = pack(spreads && spreads.cn_30y_10y);
    var d = pack(spreads && spreads.cn_us_10y);
    var dates = [];
    var seen = {};
    function addDates(arr) {
      var i, dt;
      for (i = 0; i < (arr || []).length; i++) {
        dt = arr[i].date;
        if (!seen[dt]) { seen[dt] = 1; dates.push(dt); }
      }
    }
    addDates(spreads && spreads.cn_10y_2y);
    addDates(spreads && spreads.cn_30y_10y);
    addDates(spreads && spreads.cn_us_10y);
    dates.sort();
    var labels = dates.map(function (x) { return fmtDate(x).slice(5); });
    return {
      backgroundColor: 'transparent',
      animation: false,
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg,
        borderColor: c.tipBorder,
        textStyle: { color: c.tipText, fontSize: 12 },
      },
      legend: {
        data: ['10Y-2Y', '30Y-10Y', '中美10Y'],
        top: 0,
        textStyle: { color: c.axis, fontSize: 11 },
      },
      grid: { top: 30, left: 44, right: 16, bottom: 28 },
      xAxis: {
        type: 'category',
        data: labels,
        axisLabel: { color: c.axis, fontSize: 10 },
        axisLine: { lineStyle: { color: c.split } },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: c.axis, fontSize: 10 },
        splitLine: { lineStyle: { color: c.split } },
      },
      series: [
        { name: '10Y-2Y', type: 'line', showSymbol: false, data: dates.map(function (x) { return a[x] == null ? null : a[x]; }), lineStyle: { color: c.accent } },
        { name: '30Y-10Y', type: 'line', showSymbol: false, data: dates.map(function (x) { return b[x] == null ? null : b[x]; }), lineStyle: { color: c.line2 } },
        { name: '中美10Y', type: 'line', showSymbol: false, data: dates.map(function (x) { return d[x] == null ? null : d[x]; }), lineStyle: { color: c.line3 } },
      ],
    };
  }

  function twoCol(nodes) {
    var wrap = el('div', { className: 'stat-grid' });
    nodes.forEach(function (n) { if (n) wrap.appendChild(n); });
    return wrap;
  }

  function sectionCard(id, title, extra, body, interpKey) {
    var head = el('div', { className: 'card-header' },
      el('h4', { className: 'card-title' }, title),
      extra || el('span')
    );
    var interpEl = interpKey ? el('div', {
      id: 'bond-interp-' + interpKey,
      className: 'gold-miner-messages',
      style: { marginTop: '0', marginBottom: '8px' },
    }, el('div', { className: 'text-muted' }, '—')) : null;
    return el('div', { className: 'card', id: id, style: { marginTop: '12px' } }, head, interpEl, body);
  }

  function toneColor(tone) {
    var c = themeColors();
    if (tone === 'bullish') return c.down;
    if (tone === 'bearish') return c.up;
    return c.axis;
  }

  function interpLine(block, compact) {
    var tone = (block && block.tone) || 'neutral';
    var label = (block && block.label) ? String(block.label) : '';
    var text = (block && block.text) ? String(block.text) : '—';
    var dot = el('span', {
      style: {
        display: 'inline-block',
        width: '8px',
        height: '8px',
        borderRadius: '50%',
        background: toneColor(tone),
        marginRight: '6px',
        marginTop: '4px',
        flexShrink: '0',
      },
    });
    return el('div', {
      style: {
        display: 'flex',
        alignItems: 'flex-start',
        fontSize: compact ? '12px' : '13px',
        lineHeight: '1.45',
      },
    },
      dot,
      el('span', {},
        label ? el('span', { style: { fontWeight: '600', marginRight: '4px' } }, label + '：') : null,
        el('span', {}, text)
      )
    );
  }

  function pickSummaryBlocks(blocks, card) {
    var out = [];
    var i;
    for (i = 0; i < (blocks || []).length; i++) {
      if (blocks[i] && blocks[i].card === card) out.push(blocks[i]);
    }
    return out;
  }

  function fillInterpHost(host, blocks, compact) {
    if (!host) return;
    host.innerHTML = '';
    if (!blocks || !blocks.length) {
      host.appendChild(el('div', { className: 'text-muted' }, '—'));
      return;
    }
    var i;
    for (i = 0; i < blocks.length; i++) {
      host.appendChild(interpLine(blocks[i], compact));
    }
  }

  function applyBondSummary(summary) {
    var blocks = (summary && summary.success !== false && summary.blocks) ? summary.blocks : [];
    var sit = $('bond-situation-bar');
    if (sit) {
      sit.innerHTML = '';
      sit.className = 'gold-miner-messages';
      sit.appendChild(el('div', {
        style: { fontWeight: '600', fontSize: '13px', marginBottom: '4px' },
      }, '今日形势'));
      var keys = ['overview', 'curve', 'funding', 'us'];
      var i, j, picked, any = false;
      for (i = 0; i < keys.length; i++) {
        picked = pickSummaryBlocks(blocks, keys[i]);
        for (j = 0; j < picked.length; j++) {
          any = true;
          sit.appendChild(interpLine(picked[j], true));
        }
      }
      if (!any) sit.appendChild(el('div', { className: 'text-muted' }, '—'));
    }
    fillInterpHost($('bond-interp-overview'), pickSummaryBlocks(blocks, 'overview'), false);
    fillInterpHost($('bond-interp-curve'), pickSummaryBlocks(blocks, 'curve'), false);
    fillInterpHost($('bond-interp-funding'), pickSummaryBlocks(blocks, 'funding'), false);
    fillInterpHost($('bond-interp-us'), pickSummaryBlocks(blocks, 'us'), false);
  }

  function pickMacroNum(obj, keys) {
    if (!obj) return null;
    var i, n;
    for (i = 0; i < keys.length; i++) {
      if (obj[keys[i]] == null || obj[keys[i]] === '') continue;
      n = Number(obj[keys[i]]);
      if (isFinite(n)) return n;
    }
    return null;
  }

  function pickCn10y() {
    var items = _overview && _overview.items;
    var cn = items && items.cn_curve;
    var p = findTerm(cn, '10Y');
    if (!p || p.value == null) return null;
    var n = Number(p.value);
    return isFinite(n) ? n : null;
  }

  function pickUsdcny() {
    var fx = _overview && _overview.items && _overview.items.fx;
    if (!fx || !fx.usdcny) return null;
    var n = Number(fx.usdcny.price);
    return isFinite(n) ? n : null;
  }

  function cpiLagNote(cpi) {
    if (!cpi) return '数据缺失';
    var raw = cpi.dateLabel || cpi.date || '';
    var s = String(raw).replace(/-/g, '').replace(/\//g, '');
    if (s.length < 6) return '数据滞后';
    var y = parseInt(s.slice(0, 4), 10);
    var m = parseInt(s.slice(4, 6), 10);
    if (!y || !m) return '数据滞后';
    var now = new Date();
    var lag = (now.getFullYear() - y) * 12 + (now.getMonth() + 1 - m);
    if (lag > 2) return '滞后至 ' + y + '-' + (m < 10 ? '0' : '') + m;
    return '';
  }

  function realRateInfo(cn10y, infl, kind) {
    if (cn10y == null || infl == null || !isFinite(Number(infl))) return null;
    var rr = cn10y - Number(infl);
    var tone = 'neutral';
    var text;
    if (rr <= 0) {
      tone = 'bullish';
      text = '10Y-' + kind + ' 实际利率 ' + rr.toFixed(2) + '%，实际利率为负/低位，债市友好';
    } else if (rr > 1) {
      tone = 'neutral';
      text = '10Y-' + kind + ' 实际利率 ' + rr.toFixed(2) + '%，实际利率中性';
    } else {
      tone = 'bullish';
      text = '10Y-' + kind + ' 实际利率 ' + rr.toFixed(2) + '%，实际利率偏低，债市偏友好';
    }
    return { rr: rr, tone: tone, text: text };
  }

  function fxLinkInfo(cn10y, usdcny) {
    if (usdcny == null) {
      return { text: 'USDCNY —（汇率暂缺）', tone: 'neutral', missing: true };
    }
    var tone = 'neutral';
    var text;
    if (usdcny > 7.2) {
      tone = 'bearish';
      text = 'USDCNY ' + usdcny.toFixed(4) + ' 升破 7.2，人民币贬值压力，外资流出债市承压';
    } else if (usdcny < 7.0) {
      tone = 'bullish';
      text = 'USDCNY ' + usdcny.toFixed(4) + ' <7.0，人民币偏强，债市外资友好';
    } else {
      text = 'USDCNY ' + usdcny.toFixed(4) + ' 处于 7.0–7.2，汇率中性';
    }
    if (cn10y != null) text = '10Y 中债 ' + cn10y.toFixed(4) + '% vs ' + text;
    return { text: text, tone: tone, missing: false, usdcny: usdcny };
  }

  function applyMacroInterp(cpi, ppi, m2, sf, cn10y) {
    var host = $('bond-interp-macro');
    if (!host) return;
    var blocks = [];
    var ppiVal = pickMacroNum(ppi, ['value']);
    var cpiVal = pickMacroNum(cpi, ['value']);
    var m2yoy = pickMacroNum(m2, ['m2_yoy', 'm2yoy']);
    var m2lvl = pickMacroNum(m2, ['m2']);
    var sfyoy = pickMacroNum(sf, ['inc_yoy', 'yoy', 'sf_yoy', 'inc_month_yoy']);
    var sflvl = pickMacroNum(sf, ['inc_month']);
    if (ppiVal != null) {
      if (ppiVal <= 2) {
        blocks.push({
          card: 'macro', label: 'PPI', tone: 'bullish',
          text: 'PPI ' + ppiVal.toFixed(1) + '% 低位，通胀温和，债市友好',
        });
      } else {
        blocks.push({
          card: 'macro', label: 'PPI', tone: 'neutral',
          text: 'PPI ' + ppiVal.toFixed(1) + '%，通胀回升需关注',
        });
      }
    }
    if (cpiVal != null && cpiVal <= 2) {
      blocks.push({
        card: 'macro', label: 'CPI', tone: 'bullish',
        text: 'CPI ' + cpiVal.toFixed(1) + '% 温和，实际利率为正，货币宽松空间仍在',
      });
    }
    if (m2 && sf) {
      var x = m2yoy != null ? m2yoy : m2lvl;
      var y = sfyoy != null ? sfyoy : sflvl;
      if (x != null && y != null) {
        var tone = 'neutral';
        if (m2yoy != null && sfyoy != null) {
          if (sfyoy > m2yoy) tone = 'bearish';
          else if (sfyoy < m2yoy) tone = 'bullish';
        }
        var xTxt = m2yoy != null ? (m2yoy.toFixed(1) + '%') : String(Math.round(m2lvl));
        var yTxt = sfyoy != null ? (sfyoy.toFixed(1) + '%') : (String(Math.round(sflvl)) + '亿');
        blocks.push({
          card: 'macro', label: '社融', tone: tone,
          text: 'M2 ' + xTxt + ' vs 社融 ' + yTxt + '：社融-M2 增速差反映融资需求',
        });
      }
    }
    var ppiRr = realRateInfo(cn10y, ppiVal, 'PPI');
    if (ppiRr) {
      blocks.push({ card: 'macro', label: 'PPI实际利率', tone: ppiRr.tone, text: ppiRr.text });
    }
    var cpiRr = realRateInfo(cn10y, cpiVal, 'CPI');
    if (cpiRr) {
      var lag = cpiLagNote(cpi);
      blocks.push({
        card: 'macro', label: 'CPI口径实际利率', tone: cpiRr.tone,
        text: cpiRr.text + (lag ? '（CPI ' + lag + '）' : ''),
      });
    }
    if (!blocks.length) {
      host.innerHTML = '';
      host.appendChild(el('div', { className: 'text-muted' }, '—（宏观数据未更新）'));
      return;
    }
    fillInterpHost(host, blocks, false);
  }

  function applyValuationInterp(cpi, ppi, cn10y, usdcny) {
    var host = $('bond-interp-valuation');
    if (!host) return;
    var blocks = [];
    var ppiRr = realRateInfo(cn10y, pickMacroNum(ppi, ['value']), 'PPI');
    if (ppiRr) blocks.push({ card: 'valuation', label: '实际利率', tone: ppiRr.tone, text: ppiRr.text });
    var cpiRr = realRateInfo(cn10y, pickMacroNum(cpi, ['value']), 'CPI');
    if (cpiRr) {
      var lag = cpiLagNote(cpi);
      blocks.push({
        card: 'valuation', label: 'CPI口径', tone: cpiRr.tone,
        text: cpiRr.text + (lag ? '（CPI ' + lag + '）' : ''),
      });
    }
    var fx = fxLinkInfo(cn10y, usdcny);
    blocks.push({ card: 'valuation', label: '债汇', tone: fx.tone, text: fx.text });
    fillInterpHost(host, blocks, false);
  }

  function applyNewsInterp(sum) {
    var host = $('bond-interp-news');
    if (!host) return;
    var bull = sum && sum.bullish != null ? Number(sum.bullish) : 0;
    var bear = sum && sum.bearish != null ? Number(sum.bearish) : 0;
    var neu = sum && sum.neutral != null ? Number(sum.neutral) : 0;
    if (!isFinite(bull)) bull = 0;
    if (!isFinite(bear)) bear = 0;
    if (!isFinite(neu)) neu = 0;
    var net = sum && sum.net_score != null ? Number(sum.net_score) : null;
    var counts = '利空 ' + bear + ' 条/中性 ' + neu + ' 条/利多 ' + bull + ' 条';
    var extra = (net != null && isFinite(net) && Math.abs(net) >= 15) ? '，情绪显著' : '';
    var dom = sum && sum.dominant;
    var block;
    if (dom === '利空') {
      block = {
        card: 'news', label: '快讯情绪', tone: 'bearish',
        text: '今日债券快讯情绪偏空（' + counts + '），关注风险因素' + extra,
      };
    } else if (dom === '利多') {
      block = {
        card: 'news', label: '快讯情绪', tone: 'bullish',
        text: '今日债券快讯情绪偏多（' + counts + '），关注积极因素' + extra,
      };
    } else {
      block = {
        card: 'news', label: '快讯情绪', tone: 'neutral',
        text: '今日快讯情绪中性（' + counts + '）' + extra,
      };
    }
    fillInterpHost(host, [block], false);
  }

  async function loadBondSummary() {
    try {
      var data = await api('composite/bond-summary', { timeoutMs: 20000 });
      _summary = data;
      applyBondSummary(data);
    } catch (err) {
      console.warn('[bond] summary skip:', err);
      applyBondSummary(null);
    }
  }

  function renderOverview(list, data) {
    var items = (data && data.items) || {};
    var cn = items.cn_curve || [];
    var us = items.us_tycr || {};
    var sh = items.shibor || {};
    var lpr = items.lpr || {};
    var futs = items.futures || [];
    var etfs = items.etf || [];
    var hist = items.cn_10y_hist || [];

    var cn10 = findTerm(cn, '10Y');
    var us10 = us.y10;
    var spread = (cn10 && cn10.value != null && us10 != null) ? (Number(cn10.value) - Number(us10)) : null;
    var tMain = findFut(futs, 'T');
    var tlt = findEtf(etfs, 'TLT');
    var funding = items.funding || {};
    var dr007 = funding.dr007_latest;

    var ticker = renderTicker([
      { label: '10Y 中债', value: cn10 ? dash(cn10.value, 4) + '%' : '—', target: 'bond-overview-card' },
      { label: '10Y 美债', value: us10 != null ? dash(us10, 2) + '%' : '—', target: 'bond-overview-card' },
      { label: '中美利差', value: spread != null ? dash(spread, 2) + 'pct' : '—', target: 'bond-intl-card' },
      { label: 'DR007', value: dr007 && dr007.value != null ? dash(dr007.value, 4) + '%' : '—', target: 'bond-funding-card' },
      { label: 'Shibor 3M', value: sh['3m'] != null ? dash(sh['3m'], 4) + '%' : '—', target: 'bond-funding-card' },
      { label: 'T 主力 ' + futPrevCloseNote(tMain), value: tMain && tMain.close != null ? dash(tMain.close, 3) : '—', chg: tMain && tMain.pct, target: 'bond-overview-card' },
      { label: 'TLT', value: tlt && tlt.change_pct != null ? chgText(tlt.change_pct, 2, '%') : '—', chg: tlt && tlt.change_pct, target: 'bond-intl-card' },
    ]);

    var cells = [];
    ['1Y', '2Y', '5Y', '10Y', '30Y'].forEach(function (t) {
      var p = findTerm(cn, t);
      cells.push(metricCell('中债 ' + t, p ? dash(p.value, 4) + '%' : '—', null));
    });
    [['2Y', 'y2'], ['5Y', 'y5'], ['10Y', 'y10'], ['30Y', 'y30']].forEach(function (pair) {
      cells.push(metricCell('美债 ' + pair[0], us[pair[1]] != null ? dash(us[pair[1]], 2) + '%' : '—', null));
    });
    [['o/n', 'on'], ['1W', '1w'], ['1M', '1m'], ['3M', '3m']].forEach(function (pair) {
      cells.push(metricCell('Shibor ' + pair[0], sh[pair[1]] != null ? dash(sh[pair[1]], 4) + '%' : '—', null));
    });
    cells.push(metricCell('LPR 1Y', lpr['1y'] != null ? dash(lpr['1y'], 2) + '%' : '—', null));
    cells.push(metricCell('LPR 5Y', lpr['5y'] != null ? dash(lpr['5y'], 2) + '%' : '—', null));
    ['T', 'TF', 'TS'].forEach(function (code) {
      var f = findFut(futs, code);
      cells.push(metricCell(
        code + ' ' + ((f && f.ts_code) || '主力') + ' · ' + futPrevCloseNote(f),
        f && f.close != null ? dash(f.close, 3) : '—',
        f && f.pct,
        '%'
      ));
    });
    ['TLT', 'IEF', 'SHY'].forEach(function (sym) {
      var e = findEtf(etfs, sym);
      cells.push(metricCell(sym, e && e.price != null ? dash(e.price, 2) : '—', e && e.change_pct, '%'));
    });
    var cnEtfs = items.bond_etf || [];
    ['sh511010', 'sh511260', 'sh511090', 'sh511220'].forEach(function (code) {
      var e = findByCode(cnEtfs, code);
      var nm = (e && e.name) ? e.name : code;
      cells.push(metricCell(
        nm,
        e && e.last != null ? dash(e.last, 3) : '—',
        e && e.change_pct,
        '%'
      ));
    });

    var sparkHost = el('div', { className: 'pm-echart-box', style: { width: '100%', height: '160px' } });
    var ovBody = el('div', {},
      twoCol(cells),
      el('div', { className: 'text-muted', style: { margin: '10px 0 4px', fontSize: '12px' } }, '10Y 中债近 30 日（最新点=中债官网-到期；序列条数以实际上游返回为准）'),
      sparkHost
    );
    var ov = sectionCard('bond-overview-card', '行情总览',
      el('span', { className: 'text-muted', style: { fontSize: '12px' } },
        (data.date_label || '') + ((data.sources && data.sources.cn) ? ' · ' + data.sources.cn : '')
      ),
      ovBody,
      'overview'
    );

    replaceSection('bond-ticker', ticker, list);
    if (!$('bond-situation-bar')) {
      list.appendChild(el('div', {
        id: 'bond-situation-bar',
        className: 'gold-miner-messages',
        style: { marginBottom: '0' },
      }, el('div', { className: 'text-muted' }, '今日形势')));
    }
    replaceSection('bond-overview-card', ov, list);
    if (hist.length) initBondChart(sparkHost, sparkOption(hist));
    else {
      sparkHost.textContent = '— 近 30 日序列暂不可用';
      sparkHost.className = 'text-muted';
    }
  }

  function driftColor(bp) {
    var n = Number(bp);
    var c = themeColors();
    if (!isFinite(n)) return '';
    if (n > 30) return c.up;
    if (n > 10) return '#C47B2B';
    return c.down;
  }

  function renderFunding(list, data) {
    var items = (data && data.items) || {};
    var funding = items.funding || {};
    var sh = items.shibor || {};
    var lpr = items.lpr || {};
    var futs = items.futures || [];
    var tMain = findFut(futs, 'T');
    var latest = funding.dr007_latest || null;
    var pol = funding.policy_rate || null;
    var drift = funding.drift_bp;
    var hist = funding.dr007_hist || [];
    var color = driftColor(drift);
    var bigStyle = { fontSize: '28px', fontWeight: '700' };
    if (color) bigStyle.color = color;
    var big = el('div', {
      id: 'bond-funding-dr007',
      className: 'precious-card-price',
      style: bigStyle,
    }, latest && latest.value != null ? dash(latest.value, 4) + '%' : '—');
    var polVal = pol && pol.value != null ? dash(pol.value, 1) + '%' : '—';
    var driftTxt = (drift != null && isFinite(Number(drift)))
      ? ((Number(drift) > 0 ? '+' : '') + dash(drift, 1) + 'bp')
      : '—';
    var sub = el('div', {
      id: 'bond-funding-sub',
      className: 'text-muted',
      style: { fontSize: '12px', marginTop: '4px' },
    }, '政策 7D OMO ' + polVal + ' · 偏离 ' + driftTxt + ' · 问财');
    var dateStr = fmtDate((latest && latest.date) || (pol && pol.date) || '');
    var metrics = twoCol([
      metricCell('Shibor O/N', sh.on != null ? dash(sh.on, 4) + '%' : '—', null),
      metricCell('Shibor 3M', sh['3m'] != null ? dash(sh['3m'], 4) + '%' : '—', null),
      metricCell('LPR 1Y', lpr['1y'] != null ? dash(lpr['1y'], 2) + '%' : '—', null),
      metricCell('LPR 5Y', lpr['5y'] != null ? dash(lpr['5y'], 2) + '%' : '—', null),
      metricCell('T 主力 · ' + futPrevCloseNote(tMain), tMain && tMain.close != null ? dash(tMain.close, 3) : '—', tMain && tMain.pct, '%'),
    ]);
    var repos = items.repo_interday || [];
    ['sh204001', 'sh204007', 'sz131810', 'sz131800'].forEach(function (code) {
      var r = findByCode(repos, code);
      var nm = (r && r.name) ? r.name : code;
      metrics.appendChild(metricCell(
        nm,
        r && r.last != null ? dash(r.last, 3) + '%' : '—',
        null
      ));
    });
    var sparkHost = el('div', {
      id: 'bond-funding-spark',
      className: 'pm-echart-box',
      style: { width: '100%', height: '140px' },
    });
    var body = el('div', {},
      big,
      sub,
      el('div', { className: 'text-muted', style: { margin: '10px 0 4px', fontSize: '12px' } }, 'DR007 近 10 日'),
      sparkHost,
      metrics,
      el('div', {
        id: 'bond-funding-date',
        className: 'text-muted',
        style: { marginTop: '8px', fontSize: '12px' },
      }, '数据日期 ' + (dateStr || '—'))
    );
    replaceSection('bond-funding-card', sectionCard('bond-funding-card', '资金面与流动性',
      el('span', { className: 'text-muted', style: { fontSize: '12px' } }, dateStr || ''),
      body,
      'funding'
    ), list);
    var chron = hist.slice().sort(function (a, b) {
      return String(a.date).localeCompare(String(b.date));
    });
    if (chron.length) initBondChart(sparkHost, sparkOption(chron));
    else {
      sparkHost.textContent = '— DR007 近 10 日暂不可用';
      sparkHost.className = 'text-muted';
    }
  }

  function renderIntl(list, data) {
    var items = (data && data.items) || {};
    var cn = items.cn_curve || [];
    var us = items.us_tycr || {};
    var etfs = items.etf || [];
    var fx = items.fx || {};
    var tips = items.us_trycr || {};
    var cn10 = findTerm(cn, '10Y');
    var us10 = us.y10;
    var spread = (cn10 && cn10.value != null && us10 != null) ? (Number(cn10.value) - Number(us10)) : null;
    var intlCells = [];
    intlCells.push(metricCell('TIPS 10Y', tips.y10 != null ? dash(tips.y10, 2) + '%' : '—', null));
    intlCells.push(metricCell('中美 10Y 利差', spread != null ? dash(spread, 2) + 'pct' : '—', null));
    intlCells.push(metricCell('DXY', fx.dxy && fx.dxy.price != null ? dash(fx.dxy.price, 2) : '—', fx.dxy && fx.dxy.change_pct, '%'));
    intlCells.push(metricCell(
      'USDCNY' + (fx.usdcny && fx.usdcny.source ? ' · ' + fx.usdcny.source : ''),
      fx.usdcny && fx.usdcny.price != null ? dash(fx.usdcny.price, 4) : '—',
      fx.usdcny && fx.usdcny.change_pct,
      '%'
    ));
    var etfRows = el('div', { style: { marginTop: '8px' } });
    ['TLT', 'IEF', 'SHY', 'HYG', 'LQD'].forEach(function (sym) {
      var e = findEtf(etfs, sym);
      var unavailable = !!(e && e.available === false);
      var priceTxt = (!unavailable && e && e.price != null) ? dash(e.price, 2) : '—';
      var chgTxt = unavailable ? '' : ('  ' + (e ? chgText(e.change_pct, 2, '%') : '—'));
      var rowAttrs = {
        style: { display: 'flex', justifyContent: 'space-between', padding: '4px 0', borderBottom: '1px solid var(--border, #eee)' },
      };
      if (unavailable) rowAttrs.title = '限频未取到';
      var row = el('div', rowAttrs,
        el('span', {}, sym),
        el('span', { className: unavailable ? 'text-muted' : clsChg(e && e.change_pct) },
          priceTxt + chgTxt
        )
      );
      etfRows.appendChild(row);
    });
    replaceSection('bond-intl-card', sectionCard('bond-intl-card', '美债国际',
      el('span', { className: 'text-muted', style: { fontSize: '12px' } }, 'TIPS / 利差 / DXY / USDCNY'),
      el('div', {}, twoCol(intlCells), etfRows),
      'us'
    ), list);
  }

  async function loadCurveInto(host, noteEl) {
    showLoading(host);
    try {
      var data = await api('composite/bond-curve?curve=' + encodeURIComponent(_curveKind) + '&days=1', { timeoutMs: 45000 });
      host.innerHTML = '';
      var chartEl = el('div', { className: 'pm-echart-box', style: { width: '100%', height: '280px' } });
      host.appendChild(chartEl);
      var pts = (data && data.points) || [];
      if (!pts.length) {
        showEmpty(host, '曲线暂不可用');
      } else {
        initBondChart(chartEl, curveOption(pts, data.compare || [], _curveKind === 'us' ? '美债 11 点' : '中债 5 点'));
      }
      if (noteEl) noteEl.textContent = (data && data.note) ? data.note : (data && data.source ? data.source : '');
    } catch (err) {
      showError(host, '曲线加载失败：' + err.message);
      if (noteEl) noteEl.textContent = '加载失败';
    }
  }

  async function loadSpreadsInto(host, noteEl) {
    showLoading(host);
    try {
      var data = await api('composite/bond-spreads?days=90', { timeoutMs: 45000 });
      host.innerHTML = '';
      var chartEl = el('div', { className: 'pm-echart-box', style: { width: '100%', height: '240px' } });
      host.appendChild(chartEl);
      var spreads = (data && data.spreads) || {};
      var n = 0;
      ['cn_10y_2y', 'cn_30y_10y', 'cn_us_10y'].forEach(function (k) {
        if (spreads[k] && spreads[k].length) n += spreads[k].length;
      });
      if (!n) {
        showEmpty(host, '利差序列暂不可用');
      } else {
        initBondChart(chartEl, spreadOption(spreads));
      }
      if (noteEl) noteEl.textContent = (data && data.note) ? data.note : '';
    } catch (err) {
      showError(host, '利差加载失败：' + err.message);
    }
  }

  function renderCurveCard(list) {
    var tabs = el('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap' } });
    var note = el('span', { className: 'text-muted', style: { fontSize: '12px' } });
    var main = el('div', { id: 'bond-curve-main' });
    var sub = el('div', { id: 'bond-spread-main', style: { marginTop: '8px' } });
    function mkTab(kind, label) {
      var btn = el('button', { className: 'btn btn-secondary btn-sm' + (_curveKind === kind ? ' btn-primary' : ''), type: 'button' }, label);
      btn.addEventListener('click', function () {
        _curveKind = kind;
        var nodes = tabs.querySelectorAll('button');
        var i;
        for (i = 0; i < nodes.length; i++) {
          if (nodes[i].dataset.kind) {
            nodes[i].className = 'btn btn-secondary btn-sm' + (_curveKind === nodes[i].dataset.kind ? ' btn-primary' : '');
          }
        }
        loadCurveInto(main, note);
      });
      btn.dataset.kind = kind;
      return btn;
    }
    tabs.appendChild(mkTab('cn', '中债 5 点'));
    tabs.appendChild(mkTab('us', '美债 11 点'));
    var cmpBtn = el('button', { className: 'btn btn-secondary btn-sm', type: 'button' }, _showCompare ? '隐藏对比' : '显示对比');
    cmpBtn.addEventListener('click', function () {
      _showCompare = !_showCompare;
      cmpBtn.textContent = _showCompare ? '隐藏对比' : '显示对比';
      loadCurveInto(main, note);
    });
    tabs.appendChild(cmpBtn);
    tabs.appendChild(note);
    list.appendChild(sectionCard('bond-curve-card', '收益率曲线', tabs, el('div', {}, main, sub), 'curve'));
    loadCurveInto(main, note);
    loadSpreadsInto(sub, note);
  }

  function termYears(term) {
    var n = parseFloat(String(term || '').replace(/[Yy年]/g, ''));
    return isFinite(n) ? n : 0;
  }

  function packTermMap(arr) {
    var map = {};
    var i;
    for (i = 0; i < (arr || []).length; i++) {
      if (arr[i] && arr[i].term) map[arr[i].term] = arr[i].value;
    }
    return map;
  }

  function unionTerms(govPts, creditPts) {
    var terms = [];
    var seen = {};
    function add(arr) {
      var i, t;
      for (i = 0; i < (arr || []).length; i++) {
        t = arr[i] && arr[i].term;
        if (t && !seen[t]) { seen[t] = 1; terms.push(t); }
      }
    }
    add(govPts);
    add(creditPts);
    terms.sort(function (a, b) { return termYears(a) - termYears(b); });
    return terms;
  }

  function creditOption(govPts, creditPts) {
    var c = themeColors();
    var terms = unionTerms(govPts, creditPts);
    var gmap = packTermMap(govPts);
    var cmap = packTermMap(creditPts);
    var spreads = terms.map(function (t) {
      if (gmap[t] == null || cmap[t] == null) return null;
      return Number(((Number(cmap[t]) - Number(gmap[t])) * 100).toFixed(1));
    });
    return {
      backgroundColor: 'transparent',
      animation: false,
      title: { text: '信用债 vs 国债（中债官网-到期）', left: 0, textStyle: { color: c.axis, fontSize: 12, fontWeight: 400 } },
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg,
        borderColor: c.tipBorder,
        textStyle: { color: c.tipText, fontSize: 12 },
      },
      legend: { top: 0, textStyle: { color: c.axis, fontSize: 11 } },
      grid: { top: 36, left: 44, right: 48, bottom: 28 },
      xAxis: {
        type: 'category',
        data: terms,
        axisLabel: { color: c.axis, fontSize: 11 },
        axisLine: { lineStyle: { color: c.split } },
      },
      yAxis: [
        {
          type: 'value',
          scale: true,
          axisLabel: { color: c.axis, fontSize: 10, formatter: '{value}%' },
          splitLine: { lineStyle: { color: c.split } },
        },
        {
          type: 'value',
          scale: true,
          axisLabel: { color: c.axis, fontSize: 10, formatter: '{value}bp' },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: '国债',
          type: 'line',
          data: terms.map(function (t) { return gmap[t] == null ? null : gmap[t]; }),
          symbol: 'circle',
          symbolSize: 6,
          lineStyle: { color: c.line3, width: 1.6 },
          itemStyle: { color: c.line3 },
        },
        {
          name: '信用债',
          type: 'line',
          data: terms.map(function (t) { return cmap[t] == null ? null : cmap[t]; }),
          symbol: 'circle',
          symbolSize: 7,
          lineStyle: { color: c.accent, width: 2 },
          itemStyle: { color: c.accent },
        },
        {
          name: '利差',
          type: 'bar',
          yAxisIndex: 1,
          data: spreads,
          barMaxWidth: 14,
          itemStyle: { color: c.line2, opacity: 0.55 },
        },
      ],
    };
  }

  function pickHistoryTerm(creditPts) {
    var allowed = { 1: 1, 2: 1, 5: 1, 10: 1, 30: 1 };
    var max = 0;
    var i, y, rounded;
    for (i = 0; i < (creditPts || []).length; i++) {
      y = termYears(creditPts[i] && creditPts[i].term);
      rounded = Math.round(y);
      if (allowed[rounded] && Math.abs(y - rounded) < 0.05 && rounded > max) max = rounded;
    }
    return max;
  }

  function creditSpreadHistOption(points, currentBp) {
    var c = themeColors();
    var dates = [];
    var vals = [];
    var i, lastIdx;
    for (i = 0; i < (points || []).length; i++) {
      dates.push(fmtDate(points[i].date).slice(5));
      vals.push(points[i].spread_bp);
    }
    lastIdx = vals.length ? (vals.length - 1) : 0;
    var mark = [];
    if (vals.length && currentBp != null && isFinite(Number(currentBp))) {
      mark.push({
        name: '当前',
        coord: [dates[lastIdx], vals[lastIdx]],
        value: Number(currentBp),
        symbol: 'circle',
        symbolSize: 8,
        itemStyle: { color: c.accent },
        label: {
          show: true,
          formatter: dash(currentBp, 1) + 'bp',
          color: c.tipText,
          fontSize: 11,
        },
      });
    }
    return {
      backgroundColor: 'transparent',
      animation: false,
      title: { text: '利差历史', left: 0, textStyle: { color: c.axis, fontSize: 12, fontWeight: 400 } },
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg,
        borderColor: c.tipBorder,
        textStyle: { color: c.tipText, fontSize: 12 },
        valueFormatter: function (v) { return v == null ? '—' : (Number(v).toFixed(1) + 'bp'); },
      },
      grid: { top: 28, left: 44, right: 16, bottom: 22 },
      xAxis: {
        type: 'category',
        data: dates,
        boundaryGap: false,
        axisLabel: { color: c.axis, fontSize: 10 },
        axisLine: { lineStyle: { color: c.split } },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: c.axis, fontSize: 10, formatter: '{value}bp' },
        splitLine: { lineStyle: { color: c.split } },
      },
      series: [{
        type: 'line',
        data: vals,
        showSymbol: false,
        lineStyle: { color: c.accent, width: 1.6 },
        areaStyle: { color: c.accent, opacity: 0.10 },
        markPoint: mark.length ? { data: mark } : undefined,
      }],
    };
  }

  async function loadCreditSpreadHistory(host, curve, term) {
    if (!host) return;
    if (!term) {
      host.textContent = '—';
      host.className = 'text-muted';
      return;
    }
    try {
      var data = await api(
        'composite/bond-credit-spread-history?curve=' + encodeURIComponent(curve) +
          '&term=' + encodeURIComponent(String(term)) + '&days=250',
        { timeoutMs: 20000 }
      );
      var pts = (data && data.points) || [];
      if (!pts.length) {
        host.textContent = '—';
        host.className = 'text-muted';
        return;
      }
      var last = pts[pts.length - 1];
      var currentBp = last && last.spread_bp != null ? Number(last.spread_bp) : null;
      host.className = 'pm-echart-box';
      initBondChart(host, creditSpreadHistOption(pts, currentBp));
    } catch (err) {
      console.warn('[bond] credit spread history skip:', err);
      host.textContent = '—';
      host.className = 'text-muted';
    }
  }

  function creditInterpText(govPts, creditPts) {
    var gmap = packTermMap(govPts);
    var cmap = packTermMap(creditPts);
    var terms = unionTerms(govPts, creditPts);
    var bps = [];
    var i, t, bp;
    for (i = 0; i < terms.length; i++) {
      t = terms[i];
      if (gmap[t] == null || cmap[t] == null) continue;
      bps.push((Number(cmap[t]) - Number(gmap[t])) * 100);
    }
    if (!bps.length) {
      return { tone: 'neutral', label: '信用利差', text: '利差暂不可算（缺并排期限）' };
    }
    var sum = 0;
    for (i = 0; i < bps.length; i++) sum += bps[i];
    var mean = sum / bps.length;
    var y10 = (gmap['10Y'] != null && cmap['10Y'] != null)
      ? (Number(cmap['10Y']) - Number(gmap['10Y'])) * 100
      : null;
    var ref = y10 != null ? y10 : mean;
    var tone = 'neutral';
    var judge = '中性';
    if (ref > 80) { tone = 'bearish'; judge = '信用利差走阔，风险偏好谨慎'; }
    else if (ref < 50) { tone = 'bullish'; judge = '信用利差压缩'; }
    var y10txt = y10 != null ? dash(y10, 1) + 'bp' : '无10Y（短端）';
    return {
      tone: tone,
      label: '信用利差',
      text: '利差均值 ' + dash(mean, 1) + 'bp · 10Y 利差 ' + y10txt + ' → ' + judge,
    };
  }

  async function loadCreditInto(host, noteEl) {
    showLoading(host);
    try {
      var data = await api('composite/bond-credit-curve?curve=' + encodeURIComponent(_creditKind) + '&days=1', { timeoutMs: 45000 });
      host.innerHTML = '';
      var chartEl = el('div', { className: 'pm-echart-box', style: { width: '100%', height: '280px' } });
      host.appendChild(chartEl);
      var creditPts = (data && (data.credit_points || data.points)) || [];
      var govPts = (data && data.gov_points) || [];
      if (!creditPts.length) {
        showEmpty(host, '信用曲线暂不可用');
      } else {
        initBondChart(chartEl, creditOption(govPts, creditPts));
      }
      var histTerm = pickHistoryTerm(creditPts);
      var histCap = el('div', {
        className: 'text-muted',
        style: { margin: '10px 0 4px', fontSize: '12px' },
      }, histTerm ? ('利差历史 ' + histTerm + 'Y（库）') : '利差历史 —');
      var histHost = el('div', {
        className: 'pm-echart-box',
        style: { width: '100%', height: '160px' },
      });
      host.appendChild(histCap);
      host.appendChild(histHost);
      if (histTerm) loadCreditSpreadHistory(histHost, _creditKind, histTerm);
      else {
        histHost.textContent = '—';
        histHost.className = 'text-muted';
      }
      if (noteEl) noteEl.textContent = (data && data.note) ? data.note : ((data && data.source) || '');
      fillInterpHost($('bond-interp-credit'), [creditInterpText(govPts, creditPts)], false);
    } catch (err) {
      showError(host, '信用利差加载失败：' + err.message);
      if (noteEl) noteEl.textContent = '加载失败';
    }
  }

  function renderCreditCard(list) {
    var tabs = el('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap' } });
    var note = el('span', { className: 'text-muted', style: { fontSize: '12px' } });
    var main = el('div', { id: 'bond-credit-main' });
    function mkTab(kind, label) {
      var btn = el('button', { className: 'btn btn-secondary btn-sm' + (_creditKind === kind ? ' btn-primary' : ''), type: 'button' }, label);
      btn.addEventListener('click', function () {
        _creditKind = kind;
        var nodes = tabs.querySelectorAll('button');
        var i;
        for (i = 0; i < nodes.length; i++) {
          if (nodes[i].dataset.kind) {
            nodes[i].className = 'btn btn-secondary btn-sm' + (_creditKind === nodes[i].dataset.kind ? ' btn-primary' : '');
          }
        }
        loadCreditInto(main, note);
      });
      btn.dataset.kind = kind;
      return btn;
    }
    tabs.appendChild(mkTab('mtn_aaa', '中票AAA'));
    tabs.appendChild(mkTab('mtn_aaplus', '中票AA+'));
    tabs.appendChild(mkTab('mtn_aa', '中票AA'));
    tabs.appendChild(mkTab('chengtou_aaa', '城投AAA'));
    tabs.appendChild(note);
    list.appendChild(sectionCard('bond-credit-card', '信用利差', tabs, main, 'credit'));
    loadCreditInto(main, note);
  }

  function pickMacroRow(payload) {
    var items = (payload && payload.items) || [];
    return items[0] || null;
  }

  // 问财宏观行 → {value, dateLabel}（时间字段可能是 '时间' 或 'date'）
  function pickIwcRow(payload) {
    var datas = (payload && payload.datas) || [];
    var row = datas[0];
    if (!row) { return null; }
    var raw = row['指标值'] != null ? row['指标值'] : row.value;
    var t = row['时间'] != null ? String(row['时间']) : (row.date || '');
    return {
      value: typeof raw === 'number' ? raw : parseFloat(String(raw).replace(/,/g, '').replace('%', '')),
      dateLabel: t ? (t.slice(0, 4) + '-' + t.slice(4, 6)) : '—'
    };
  }

  function macroCell(label, value, extra, tip) {
    var attrs = { className: 'card', style: { padding: '10px 12px' } };
    if (tip) attrs.title = tip;
    return el('div', attrs,
      el('div', { className: 'text-muted', style: { fontSize: '12px' } }, label),
      el('div', { style: { fontSize: '18px', fontWeight: '600' } }, value == null || value === '' ? '—' : String(value)),
      extra ? el('div', { className: 'text-muted', style: { fontSize: '12px' } }, extra) : null
    );
  }

  function pickExtItem(ext, key) {
    var items = (ext && ext.items) || [];
    var i;
    for (i = 0; i < items.length; i++) {
      if (items[i] && items[i].key === key) return items[i];
    }
    return null;
  }

  function extItemAsIwc(item) {
    if (!item || item.value == null || !isFinite(Number(item.value))) return null;
    return {
      value: Number(item.value),
      dateLabel: item.date ? fmtDate(item.date) : '—',
      note: item.note || '',
    };
  }

  function macroSrcTag(note) {
    return note && String(note).indexOf('库') >= 0 ? '库' : '问财';
  }

  function extMacroCell(ext, key, label, digits) {
    var item = pickExtItem(ext, key);
    var notes = (ext && ext.notes) || [];
    if (!item || item.value == null || !isFinite(Number(item.value))) {
      var reason = (item && item.note) || notes[0] || '问财未返回';
      return macroCell(label, '—', '', reason);
    }
    var unit = item.unit || '';
    var valTxt = dash(item.value, digits) + (unit === '%' ? '%' : (unit ? ' ' + unit : ''));
    var tag = macroSrcTag(item.note);
    return macroCell(label, valTxt, item.date ? (fmtDate(item.date) + '（' + tag + '）') : '');
  }

  function fetchMacroPack() {
    var now = new Date();
    var y = now.getFullYear();
    var startM = String(y - 1) + '01';
    var endM = String(y) + (now.getMonth() + 1 < 10 ? '0' : '') + String(now.getMonth() + 1);
    var startQ = String(y - 2) + 'Q1';
    var endQ = String(y) + 'Q4';
    return Promise.all([
      api('tushare/macro/gdp?start_q=' + startQ + '&end_q=' + endQ + '&limit=3', { timeoutMs: 20000 }).catch(function () { return null; }),
      api('tushare/macro/sf?start_m=' + startM + '&end_m=' + endM + '&limit=3', { timeoutMs: 20000 }).catch(function () { return null; }),
      api('tushare/macro/m?start_m=' + startM + '&end_m=' + endM + '&limit=3', { timeoutMs: 20000 }).catch(function () { return null; }),
      api('tushare/macro/pmi?start_m=' + startM + '&end_m=' + endM + '&limit=3', { timeoutMs: 20000 }).catch(function () { return null; }),
      api('macro/query', { method: 'POST', body: JSON.stringify({ query: 'CPI同比 最新' }), timeoutMs: 15000 }).catch(function () { return null; }),
      api('macro/query', { method: 'POST', body: JSON.stringify({ query: 'PPI同比 最新' }), timeoutMs: 15000 }).catch(function () { return null; }),
      api('composite/bond-macro-ext', { timeoutMs: 20000 }).catch(function () { return null; }),
    ]).then(function (pack) {
      return {
        gdp: pickMacroRow(pack[0]),
        sf: pickMacroRow(pack[1]),
        m2: pickMacroRow(pack[2]),
        pmi: pickMacroRow(pack[3]),
        cpi: pickIwcRow(pack[4]) || extItemAsIwc(pickExtItem(pack[6], 'cpi')),
        ppi: pickIwcRow(pack[5]) || extItemAsIwc(pickExtItem(pack[6], 'ppi')),
        ext: pack[6],
      };
    });
  }

  async function renderMacro(list) {
    var body = el('div', { id: 'bond-macro-body' });
    var card = sectionCard('bond-macro-card', '宏观政策',
      el('span', { className: 'text-muted', style: { fontSize: '12px' } }, '月度/季度数据 · CPI/PPI 无 tushare/macro 端点'),
      body,
      'macro'
    );
    list.appendChild(card);
    showLoading(body);
    _macroPackPromise = fetchMacroPack();
    try {
      var pack = await _macroPackPromise;
      var gdp = pack.gdp;
      var sf = pack.sf;
      var m2 = pack.m2;
      var pmi = pack.pmi;
      var cpi = pack.cpi;
      var ppi = pack.ppi;
      var ext = pack.ext;
      var lpr = _overview && _overview.items && _overview.items.lpr;
      var cn10y = pickCn10y();
      body.innerHTML = '';
      var pmiNum = pmi ? pickMacroNum(pmi, ['PMI020101', 'pmi020101', 'PMI010000', 'pmi010000']) : null;
      body.appendChild(twoCol([
        macroCell('CPI', cpi ? dash(cpi.value, 1) + '%' : '—', cpi ? (cpi.dateLabel + ' 同比（' + macroSrcTag(cpi.note) + '）') : '问财未返回'),
        macroCell('PPI', ppi ? dash(ppi.value, 1) + '%' : '—', ppi ? (ppi.dateLabel + ' 同比（' + macroSrcTag(ppi.note) + '）') : '问财未返回'),
        macroCell('社融增量', sf && sf.inc_month != null ? dash(sf.inc_month, 0) + ' 亿' : '—', sf ? ('月份 ' + (sf.month || '—')) : ''),
        macroCell('M2', m2 && m2.m2 != null ? dash(m2.m2, 0) : '—', m2 && m2.m2_mom != null ? ('环比 ' + chgText(m2.m2_mom, 2, '%')) : ''),
        macroCell('PMI', pmiNum != null ? dash(pmiNum, 1) : '—', pmi ? ('月份 ' + (pmi.MONTH || pmi.month || '—')) : ''),
        macroCell('LPR 1Y/5Y', lpr ? (dash(lpr['1y'], 2) + ' / ' + dash(lpr['5y'], 2)) : '—', lpr ? ('日期 ' + fmtDate(lpr.date)) : ''),
        macroCell('GDP', gdp && gdp.gdp != null ? dash(gdp.gdp, 0) : '—', gdp ? ((gdp.quarter || '') + ' 同比 ' + dash(gdp.gdp_yoy, 1) + '%') : '季度'),
        extMacroCell(ext, 'iavg', '工业增加值', 1),
        extMacroCell(ext, 'retail', '社零', 1),
        extMacroCell(ext, 'fai', '固投', 1),
        extMacroCell(ext, 'm1', 'M1', 1),
        extMacroCell(ext, 'loan', '新增贷款', 0),
      ]));
      applyMacroInterp(cpi, ppi, m2, sf, cn10y);
    } catch (err) {
      showError(body, '宏观加载失败：' + err.message);
      applyMacroInterp(null, null, null, null, pickCn10y());
    }
  }

  function pad2(n) {
    return (n < 10 ? '0' : '') + n;
  }

  function lastWeekdayOfMonth(y, m) {
    var d = new Date(y, m, 0);
    var w = d.getDay();
    if (w === 0) d.setDate(d.getDate() - 2);
    else if (w === 6) d.setDate(d.getDate() - 1);
    return d;
  }

  function addMonthsNum(y, m, n) {
    var t = y * 12 + (m - 1) + n;
    return { y: Math.floor(t / 12), m: (t % 12) + 1 };
  }

  function fmtYmd(d) {
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
  }

  function nextReleaseText(kind) {
    var t = new Date();
    var y = t.getFullYear();
    var m = t.getMonth() + 1;
    var day = t.getDate();
    var nxt;
    if (kind === 'pmi') {
      var end = lastWeekdayOfMonth(y, m);
      if (t.getTime() > end.getTime()) {
        nxt = addMonthsNum(y, m, 1);
        end = lastWeekdayOfMonth(nxt.y, nxt.m);
      }
      return fmtYmd(end) + '（月末最后交易日）';
    }
    if (kind === 'cpi' || kind === 'ppi') {
      if (day < 9) return y + '-' + pad2(m) + '-09 前后';
      nxt = addMonthsNum(y, m, 1);
      return nxt.y + '-' + pad2(nxt.m) + '-09 前后';
    }
    if (kind === 'sf' || kind === 'm2') {
      if (day <= 15) return y + '-' + pad2(m) + '-10~15';
      nxt = addMonthsNum(y, m, 1);
      return nxt.y + '-' + pad2(nxt.m) + '-10~15';
    }
    if (kind === 'gdp') {
      var months = [1, 4, 7, 10];
      var i, yy, mm;
      for (i = 0; i < 8; i++) {
        yy = y + Math.floor((m - 1 + i) / 12);
        mm = ((m - 1 + i) % 12) + 1;
        if (months.indexOf(mm) < 0) continue;
        if (i === 0 && day > 17) continue;
        return yy + '-' + pad2(mm) + '-17 前后';
      }
    }
    return '—';
  }

  function parseDataDate(raw) {
    if (raw == null || raw === '') return { text: '—', sort: 0 };
    var q = String(raw).match(/^(\d{4})Q([1-4])$/i);
    if (q) {
      return { text: q[1] + 'Q' + q[2], sort: parseInt(q[1], 10) * 100 + parseInt(q[2], 10) * 3 };
    }
    var s = String(raw).replace(/-/g, '').replace(/\//g, '');
    if (/^\d{8}$/.test(s)) {
      return { text: s.slice(0, 4) + '-' + s.slice(4, 6) + '-' + s.slice(6, 8), sort: parseInt(s, 10) };
    }
    if (/^\d{6}$/.test(s)) {
      return { text: s.slice(0, 4) + '-' + s.slice(4, 6), sort: parseInt(s + '01', 10) };
    }
    if (/^\d{4}-\d{2}$/.test(String(raw))) {
      return { text: String(raw), sort: parseInt(String(raw).replace('-', '') + '01', 10) };
    }
    return { text: String(raw), sort: 0 };
  }

  function calDir(kind, val) {
    if (val == null || !isFinite(Number(val))) return { tone: 'neutral', text: '对债市中性' };
    var n = Number(val);
    if (kind === 'ppi') {
      return n <= 2 ? { tone: 'bullish', text: '对债市利多' } : { tone: 'neutral', text: '对债市中性' };
    }
    if (kind === 'cpi') {
      return n <= 2 ? { tone: 'bullish', text: '对债市利多' } : { tone: 'bearish', text: '对债市利空' };
    }
    if (kind === 'pmi') {
      if (n < 50) return { tone: 'bullish', text: '对债市利多' };
      if (n > 50) return { tone: 'bearish', text: '对债市利空' };
      return { tone: 'neutral', text: '对债市中性' };
    }
    return { tone: 'neutral', text: '对债市中性' };
  }

  function buildCalendarRows(pack) {
    var pmiVal = pack.pmi ? pickMacroNum(pack.pmi, ['PMI020101', 'pmi020101', 'PMI010000', 'pmi010000']) : null;
    var rows = [
      { kind: 'cpi', label: 'CPI', dateRaw: pack.cpi && pack.cpi.dateLabel, val: pickMacroNum(pack.cpi, ['value']) },
      { kind: 'ppi', label: 'PPI', dateRaw: pack.ppi && pack.ppi.dateLabel, val: pickMacroNum(pack.ppi, ['value']) },
      { kind: 'pmi', label: 'PMI', dateRaw: pack.pmi && (pack.pmi.MONTH || pack.pmi.month), val: pmiVal },
      { kind: 'sf', label: '社融', dateRaw: pack.sf && pack.sf.month, val: pickMacroNum(pack.sf, ['inc_yoy', 'yoy', 'sf_yoy']) },
      { kind: 'm2', label: 'M2', dateRaw: pack.m2 && (pack.m2.month || pack.m2.MONTH), val: pickMacroNum(pack.m2, ['m2_yoy', 'm2yoy']) },
      { kind: 'gdp', label: 'GDP', dateRaw: pack.gdp && pack.gdp.quarter, val: pickMacroNum(pack.gdp, ['gdp_yoy']) },
    ];
    var i, parsed;
    for (i = 0; i < rows.length; i++) {
      parsed = parseDataDate(rows[i].dateRaw);
      rows[i].dateText = parsed.text;
      rows[i].sort = parsed.sort;
      rows[i].next = nextReleaseText(rows[i].kind);
      rows[i].dir = calDir(rows[i].kind, rows[i].val);
    }
    var dated = [];
    var undated = [];
    for (i = 0; i < rows.length; i++) {
      if (rows[i].sort) dated.push(rows[i]);
      else undated.push(rows[i]);
    }
    dated.sort(function (a, b) { return b.sort - a.sort; });
    var out = dated.slice(0, 4);
    i = 0;
    while (out.length < 4 && i < undated.length) {
      out.push(undated[i]);
      i++;
    }
    var soonest = null;
    for (i = 0; i < rows.length; i++) {
      if (!soonest || String(rows[i].next) < String(soonest.next)) soonest = rows[i];
    }
    if (soonest) {
      var dup = false;
      for (i = 0; i < out.length; i++) {
        if (out[i].kind === soonest.kind) { dup = true; break; }
      }
      if (!dup) out.push(soonest);
    }
    return out;
  }

  function valMetric(label, value, extra) {
    return el('div', { style: { marginBottom: '10px' } },
      el('div', { className: 'text-muted', style: { fontSize: '12px' } }, label),
      el('div', { style: { fontSize: '18px', fontWeight: '600' } }, value == null || value === '' ? '—' : String(value)),
      extra ? el('div', { className: 'text-muted', style: { fontSize: '12px', marginTop: '2px' } }, extra) : null
    );
  }

  async function renderValCal(list) {
    var body = el('div', { id: 'bond-valcal-body' });
    list.appendChild(sectionCard(
      'bond-valcal-card',
      '比价与日历',
      el('span', { className: 'text-muted', style: { fontSize: '12px' } }, '10Y-PPI/CPI · 债汇 · 公布惯例'),
      body,
      'valuation'
    ));
    showLoading(body);
    try {
      var pack = _macroPackPromise ? await _macroPackPromise : { cpi: null, ppi: null, sf: null, m2: null, pmi: null, gdp: null };
      var cn10y = pickCn10y();
      var usdcny = pickUsdcny();
      var ppiVal = pickMacroNum(pack.ppi, ['value']);
      var cpiVal = pickMacroNum(pack.cpi, ['value']);
      var ppiRr = realRateInfo(cn10y, ppiVal, 'PPI');
      var cpiRr = realRateInfo(cn10y, cpiVal, 'CPI');
      var fx = fxLinkInfo(cn10y, usdcny);
      var left = el('div', { style: { flex: '1', minWidth: '240px' } },
        el('div', { style: { fontWeight: '600', fontSize: '13px', marginBottom: '8px' } }, '比价'),
        valMetric(
          '10Y-PPI 实际利率',
          ppiRr ? (ppiRr.rr.toFixed(2) + '%') : '—',
          ppiRr ? ppiRr.text : (cn10y == null ? '缺 10Y' : '缺 PPI')
        ),
        valMetric(
          '10Y-CPI 实际利率',
          cpiRr ? (cpiRr.rr.toFixed(2) + '%') : '—',
          (cpiRr ? cpiRr.text : (cn10y == null ? '缺 10Y' : '缺 CPI')) + (cpiLagNote(pack.cpi) ? ' · CPI ' + cpiLagNote(pack.cpi) : '')
        ),
        valMetric(
          '债汇联动',
          (cn10y != null ? dash(cn10y, 4) + '%' : '—') + ' / ' + (usdcny != null ? dash(usdcny, 4) : '—'),
          fx.missing ? 'USDCNY —' : fx.text
        )
      );
      var calRows = buildCalendarRows(pack);
      var table = el('div', {});
      table.appendChild(el('div', {
        className: 'text-muted',
        style: { display: 'flex', fontSize: '11px', marginBottom: '6px', gap: '8px' },
      },
        el('span', { style: { flex: '1.1' } }, '指标'),
        el('span', { style: { flex: '1.2' } }, '数据日期'),
        el('span', { style: { flex: '1.6' } }, '下次预计'),
        el('span', { style: { flex: '1' } }, '方向')
      ));
      calRows.forEach(function (row) {
        table.appendChild(el('div', {
          style: { display: 'flex', fontSize: '12px', lineHeight: '1.6', gap: '8px', alignItems: 'flex-start' },
        },
          el('span', { style: { flex: '1.1', fontWeight: '600' } }, row.label),
          el('span', { style: { flex: '1.2' } }, row.dateText || '—'),
          el('span', { style: { flex: '1.6' } }, row.next || '—'),
          el('span', { style: { flex: '1', color: toneColor(row.dir.tone) } }, row.dir.text)
        ));
      });
      var right = el('div', { style: { flex: '1', minWidth: '260px' } },
        el('div', { style: { fontWeight: '600', fontSize: '13px', marginBottom: '8px' } }, '宏观数据日历'),
        table
      );
      body.innerHTML = '';
      body.appendChild(el('div', { style: { display: 'flex', gap: '20px', flexWrap: 'wrap' } }, left, right));
      applyValuationInterp(pack.cpi, pack.ppi, cn10y, usdcny);
    } catch (err) {
      showError(body, '比价日历加载失败：' + err.message);
      applyValuationInterp(null, null, pickCn10y(), pickUsdcny());
    }
  }

  function matchNews(item) {
    var text = String((item && item.title) || '') + String((item && item.summary) || '');
    var i, hit = false;
    for (i = 0; i < BOND_NEWS_KEYS.length; i++) {
      if (text.indexOf(BOND_NEWS_KEYS[i]) !== -1) { hit = true; break; }
    }
    if (!hit) return false;
    for (i = 0; i < BOND_NEWS_EXCLUDE.length; i++) {
      if (text.indexOf(BOND_NEWS_EXCLUDE[i]) !== -1) return false;
    }
    return true;
  }

  function newsLabel(item) {
    if (item && item.verdict) return item.verdict;
    if (item && item.sentiment === 'bullish') return '利多';
    if (item && item.sentiment === 'bearish') return '利空';
    return '中性';
  }

  function newsVerdictCls(verdict) {
    if (verdict === '利多') return 'badge-danger';
    if (verdict === '利空') return 'badge-success';
    return 'badge-muted';
  }

  function renderNews(box, records) {
    box.innerHTML = '';
    if (!records.length) {
      showEmpty(box, '暂无匹配债券快讯');
      return;
    }
    var list = el('div', { className: 'pm-news-list' });
    records.forEach(function (item) {
      var verdict = newsLabel(item);
      list.appendChild(
        el('div', { className: 'pm-news-item' },
          el('div', { className: 'pm-news-time text-muted' },
            el('span', {}, item.time ? (formatTime ? formatTime(item.time) : item.time) : '—'),
            el('span', { className: 'badge ' + newsVerdictCls(verdict), style: { marginLeft: '8px' } }, verdict)
          ),
          el('div', { className: 'pm-news-title' }, item.title || '—'),
          item.summary ? el('div', { className: 'text-muted', style: { fontSize: '12px' } }, String(item.summary).slice(0, 160)) : null
        )
      );
    });
    box.appendChild(list);
  }

  function applyNewsMeta(meta, data, filtered, rawCount, viaFallback) {
    if (!meta) return;
    var sum = (data && data.summary) || {};
    var filt = (data && data.filter) || {};
    if (!viaFallback && data && data.success !== false) {
      meta.textContent = '利多 ' + (sum.bullish || 0) +
        ' / 利空 ' + (sum.bearish || 0) +
        ' / 中性 ' + (sum.neutral || 0) +
        ' · 筛选 ' + (filt.returned != null ? filt.returned : filtered.length) +
        '/' + (filt.raw_count != null ? filt.raw_count : rawCount) +
        ' · 60s 刷新';
      return;
    }
    meta.textContent = '筛选 ' + filtered.length + '/' + rawCount + ' · 60s 刷新（兜底）';
  }

  async function loadNewsFallback(signal) {
    var data = await api('aspd/news/global?limit=30', {
      signal: signal,
      timeoutMs: 15000,
    });
    var records = (data && (data.records || data.items)) || [];
    return { records: records.filter(matchNews), rawCount: records.length };
  }

  async function loadNews(fullRebuild) {
    var box = $('bond-news-content');
    var meta = $('bond-news-meta');
    if (!box) return;
    if (_newsController) _newsController.abort();
    _newsController = new AbortController();
    var seq = ++_newsSeq;
    if (fullRebuild) {
      if (meta) meta.textContent = '查询中…';
      showLoading(box);
    }
    try {
      var usedFallback = false;
      var filtered = [];
      var rawCount = 0;
      var data = null;
      try {
        data = await api('composite/bond-news-sentiment?limit=30', {
          signal: _newsController.signal,
          timeoutMs: 15000,
        });
      } catch (sentErr) {
        data = null;
      }
      if (data && data.success !== false && data.items) {
        filtered = data.items;
        rawCount = (data.filter && data.filter.raw_count != null) ? data.filter.raw_count : filtered.length;
      } else {
        usedFallback = true;
        var fb = await loadNewsFallback(_newsController.signal);
        filtered = fb.records;
        rawCount = fb.rawCount;
      }
      if (seq !== _newsSeq) return;
      renderNews(box, filtered);
      applyNewsMeta(meta, data, filtered, rawCount, usedFallback);
      applyNewsInterp((!usedFallback && data && data.summary) ? data.summary : null);
    } catch (err) {
      if (seq !== _newsSeq) return;
      if (meta) meta.textContent = '查询失败';
      if (fullRebuild) showError(box, '债券资讯加载失败：' + err.message);
      applyNewsInterp(null);
    } finally {
      if (seq === _newsSeq) _newsController = null;
    }
  }

  function histDailyBp(hist) {
    if (!hist || hist.length < 2) return null;
    var rows = hist.slice().filter(function (r) {
      return r && r.date && r.value != null && isFinite(Number(r.value));
    }).sort(function (a, b) {
      return String(a.date).localeCompare(String(b.date));
    });
    if (rows.length < 2) return null;
    return (Number(rows[rows.length - 1].value) - Number(rows[rows.length - 2].value)) * 100;
  }

  function hideBondMoveBar() {
    if (_moveBarTimer) { clearTimeout(_moveBarTimer); _moveBarTimer = null; }
    var bar = $('bond-move-alert-bar');
    if (bar && bar.parentNode) bar.parentNode.removeChild(bar);
  }

  function showBondMoveBar(text) {
    var page = document.getElementById('page-bond');
    if (!page) return;
    hideBondMoveBar();
    var closeBtn = el('button', { className: 'btn btn-secondary btn-sm', type: 'button' }, '关闭');
    var bar = el('div', {
      id: 'bond-move-alert-bar',
      className: 'gold-move-attr-bar',
      style: { background: '#FFF3CD', border: '1px solid #F0C36D', color: '#7A5B00' },
    },
      el('span', { className: 'badge badge-muted' }, '异动'),
      el('span', { className: 'gold-move-attr-text' }, text),
      closeBtn
    );
    closeBtn.addEventListener('click', hideBondMoveBar);
    var header = page.querySelector('.page-header');
    if (header && header.nextSibling) page.insertBefore(bar, header.nextSibling);
    else page.insertBefore(bar, page.firstChild);
    _moveBarTimer = setTimeout(hideBondMoveBar, MOVE_BAR_MS);
  }

  function maybeAlertMove(key, text) {
    var now = Date.now();
    if (_moveAlertAt[key] && now - _moveAlertAt[key] < MOVE_DEBOUNCE_MS) return;
    _moveAlertAt[key] = now;
    showBondMoveBar(text);
  }

  function fmtSignedBp(bp) {
    var n = Number(bp);
    if (!isFinite(n)) return '--';
    var sign = n > 0 ? '+' : '';
    return sign + n.toFixed(1) + 'bp';
  }

  function checkBondMoveAlert(data) {
    var items = (data && data.items) || {};
    var cn10 = findTerm(items.cn_curve || [], '10Y');
    var us = items.us_tycr || {};
    var cnBp = histDailyBp(items.cn_10y_hist || []);
    if (cnBp == null && cn10 && cn10.value != null && _prevCn10y != null) {
      cnBp = (Number(cn10.value) - _prevCn10y) * 100;
    }
    if (cnBp != null && isFinite(cnBp) && Math.abs(cnBp) >= CN_10Y_ALERT_BP) {
      maybeAlertMove('cn10y', '10Y 中债日变动 ' + fmtSignedBp(cnBp) + '（中债官网-到期）');
    }
    if (_prevUs10y != null && us && us.y10 != null && isFinite(Number(us.y10))) {
      var usBp = (Number(us.y10) - _prevUs10y) * 100;
      if (isFinite(usBp) && Math.abs(usBp) >= US_10Y_ALERT_BP) {
        maybeAlertMove('us10y', '10Y 美债变动 ' + fmtSignedBp(usBp));
      }
    }
    if (cn10 && cn10.value != null && isFinite(Number(cn10.value))) {
      _prevCn10y = Number(cn10.value);
    }
    if (us && us.y10 != null && isFinite(Number(us.y10))) {
      _prevUs10y = Number(us.y10);
    }
  }

  function startOverviewPoll() {
    stopOverviewPoll();
    _overviewTimer = setInterval(function () {
      if (!canAutoRefresh()) return;
      loadAll(false);
    }, OVERVIEW_POLL_MS);
  }

  function stopOverviewPoll() {
    if (_overviewTimer) { clearInterval(_overviewTimer); _overviewTimer = null; }
  }

  function startNews() {
    stopNews();
    loadNews(true);
    _newsTimer = setInterval(function () {
      if (pageHidden() || !isBondVisible()) return;
      loadNews(false);
    }, NEWS_POLL_MS);
  }

  function stopNews() {
    if (_newsTimer) { clearInterval(_newsTimer); _newsTimer = null; }
    if (_newsController) { _newsController.abort(); _newsController = null; }
  }

  function renderNewsCard(list) {
    var meta = el('span', { className: 'text-muted', id: 'bond-news-meta', style: { fontSize: '12px' } });
    var btn = el('button', { className: 'btn btn-secondary btn-sm', id: 'bond-news-refresh-btn', type: 'button' }, '刷新');
    btn.addEventListener('click', function () { loadNews(true); });
    var body = el('div', { id: 'bond-news-content' });
    list.appendChild(sectionCard('bond-news-card', '债券资讯', el('div', { style: { display: 'flex', gap: '8px', alignItems: 'center' } }, meta, btn), body, 'news'));
  }

  async function loadAll(fullRebuild) {
    var list = ensureDom();
    var meta = $('bond-meta');
    if (!list) return;
    if (fullRebuild) {
      disposeCharts();
      bindVisibility();
      list.innerHTML = '';
      if (meta) meta.textContent = '查询中…';
      showLoading(list);
    }
    try {
      var data = await api('composite/bond-overview', { timeoutMs: 45000 });
      _overview = data;
      if (fullRebuild) list.innerHTML = '';
      if (!data || data.success === false) {
        if (meta) meta.textContent = '上游失败：' + ((data && (data.error || data.detail)) || '—');
        if (fullRebuild) showEmpty(list, '债券总览暂不可用，指标将显示 —');
      } else {
        checkBondMoveAlert(data);
      }
      if (fullRebuild) {
        renderOverview(list, data || { items: {} });
        renderFunding(list, data || { items: {} });
        renderCurveCard(list);
        renderCreditCard(list);
        renderIntl(list, data || { items: {} });
        renderMacro(list);
        renderValCal(list);
        renderNewsCard(list);
        startNews();
        startOverviewPoll();
      } else if ($('bond-overview-card')) {
        renderOverview(list, data || { items: {} });
        renderFunding(list, data || { items: {} });
        renderIntl(list, data || { items: {} });
      }
      await loadBondSummary();
      if (meta) {
        var notes = (data && data.notes) || [];
        meta.textContent = (data && data.date_label ? data.date_label : '') +
          (notes.length ? ' · ' + notes[0] : '') +
          (data && data._cached ? ' · 缓存' : '');
      }
    } catch (err) {
      console.error('[bond] load error:', err);
      if (_silentRefresh) return;
      if (meta) meta.textContent = '查询失败';
      if (fullRebuild) {
        list.innerHTML = '';
        showError(list, '加载失败：' + err.message + '（卡片显示 —，未伪造数据）');
        renderOverview(list, { items: {}, date_label: '—' });
        renderFunding(list, { items: {} });
        renderCurveCard(list);
        renderCreditCard(list);
        renderIntl(list, { items: {} });
        renderMacro(list);
        renderValCal(list);
        renderNewsCard(list);
        startNews();
        startOverviewPoll();
      }
      await loadBondSummary();
    }
  }

  function bindRefresh() {
    var btn = $('bond-refresh-btn');
    if (btn && !btn.dataset.bound) {
      btn.addEventListener('click', function () { loadAll(true); });
      btn.dataset.bound = '1';
    }
  }

  function init() {
    bindRefresh();
    bindVisibility();
    startSlowRefresh();
    startOverviewPoll();
    loadAll(true);
    return function cleanupBond() {
      stopNews();
      stopOverviewPoll();
      stopSlowRefresh();
      hideBondMoveBar();
      disposeCharts();
      _overview = null;
      _summary = null;
    };
  }

  FD.registerPage('bond', init);
})();
