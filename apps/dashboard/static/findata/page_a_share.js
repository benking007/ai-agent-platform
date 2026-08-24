/**
 * fin-data A 股市场看板（阶段 3）
 * 后端：/api/v1/composite/a-share-{overview|indices|sectors|flows|sentiment|news
 *   |screener|dragon-tiger|valuation-risk|supply-demand|insights
 *   |ai-daily-brief|ai-limit-review|ai-rotation-map|ai-sentiment-cycle}
 * 盘中：交易日 09:15–16:15；行情 tab（总览/指数/情绪）5s 刷当前 tab，
 *   其余 tab 60s；hidden/非 a-share hash 跳过。init 幂等，不重复注册 interval
 * 模式：IIFE + FD.registerPage('a-share-market', init)，原生 ES5
 * ECharts：先 dispose 再动 DOM，禁止对图表容器 innerHTML 清空后再复用旧实例
 * 2026-08-24：行业/筛选/洞察 freshness 角标从响应 note/as_of 提取（不硬编码日期）；
 *   智能日报三版本（盘初/收盘/盘后）优先展示最新 stage + 生成时间，可切换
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

  function linkifyStockText(text) {
    var raw = String(text == null ? '' : text);
    if (!raw) return raw;
    var m = raw.match(/^(.+?)\s*[（(](\d{6})[）)]\s*$/);
    if (m) return stockLink(m[2], raw);
    var trimmed = raw.replace(/^\s+|\s+$/g, '');
    if (/^\d{6}(?:\.[A-Za-z]+)?$/.test(trimmed)) return stockLink(trimmed, raw);
    var re = /([^\s，、。；;:：]{1,20})[（(](\d{6})[）)]|((?:00|30|60|68|83|87|88)\d{4})(?!\d)/g;
    var last = 0;
    var parts = [];
    var hit;
    var found = false;
    while ((hit = re.exec(raw))) {
      found = true;
      if (hit.index > last) parts.push(raw.slice(last, hit.index));
      if (hit[2]) parts.push(stockLink(hit[2], hit[0]));
      else parts.push(stockLink(hit[3], hit[3]));
      last = hit.index + hit[0].length;
    }
    if (!found) return raw;
    if (last < raw.length) parts.push(raw.slice(last));
    var wrap = el('span', {});
    var i;
    for (i = 0; i < parts.length; i++) {
      wrap.appendChild(typeof parts[i] === 'string' ? document.createTextNode(parts[i]) : parts[i]);
    }
    return wrap;
  }

  var _tab = 'overview';
  var _charts = [];
  var _pendingEls = [];
  var _resizeHandler = null;
  var _visObs = null;
  var _asRefreshTimer = null;
  var _asRefreshMs = 0;
  var _asRefreshWarned = false;
  var _briefStage = '';
  var _briefCache = {};
  var QUOTE_TABS = { overview: true, indices: true, sentiment: true };
  var BRIEF_STAGE_LABEL = { preview: '盘初', close: '收盘', evening: '盘后' };
  var BRIEF_STAGE_RANK = { preview: 1, close: 2, evening: 3 };
  var BRIEF_STAGE_KEYS = ['preview', 'close', 'evening'];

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
    },
    {
      title: '筛选与深度',
      tabs: [
        { key: 'screener', label: '个股筛选' },
        { key: 'dragon-tiger', label: '龙虎榜' },
        { key: 'valuation-risk', label: '估值风险' },
        { key: 'supply-demand', label: '供需行动' },
        { key: 'insights', label: '智能洞察' }
      ]
    },
    {
      title: 'AI 洞察',
      tabs: [
        { key: 'ai-brief', label: '智能日报' },
        { key: 'ai-limit', label: '涨停复盘' },
        { key: 'ai-rotation', label: '轮动地图' },
        { key: 'ai-cycle', label: '情绪周期' }
      ]
    }
  ];
  var TABS = TAB_GROUPS[0].tabs.concat(TAB_GROUPS[1].tabs).concat(TAB_GROUPS[2].tabs).concat(TAB_GROUPS[3].tabs);
  var SW_L1 = [
    '农林牧渔', '基础化工', '钢铁', '有色金属', '电子', '汽车',
    '家用电器', '食品饮料', '纺织服饰', '轻工制造', '医药生物',
    '公用事业', '交通运输', '房地产', '商贸零售', '社会服务',
    '银行', '非银金融', '综合', '建筑材料', '建筑装饰', '电力设备',
    '机械设备', '国防军工', '计算机', '传媒', '通信', '煤炭',
    '石油石化', '环保', '美容护理'
  ];
  var PANE_KEYS = TABS.map(function (t) { return t.key; });

  function dash(v, digits) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return String(v);
    return typeof digits === 'number' ? n.toFixed(digits) : String(n);
  }

  function countOrDash(v) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    return String(n);
  }

  function clsChg(v) {
    var n = Number(v);
    if (!isFinite(n) || n === 0) return '';
    return n > 0 ? 'rise' : 'fall';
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
          el('span', {
            id: 'a-share-data-time',
            className: 'a-share-live-badge',
            style: {
              display: 'none',
              fontSize: '12px',
              padding: '2px 8px',
              borderRadius: '10px',
              background: 'rgba(22,119,255,0.12)',
              color: '#1677FF',
              whiteSpace: 'nowrap'
            }
          }),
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

  function cornerBadge(text, kind) {
    var live = kind === 'live';
    return el('span', {
      className: 'badge ' + (live ? 'badge-primary' : 'badge-muted') + ' as-corner-badge',
      style: {
        fontSize: '11px',
        marginLeft: '6px',
        padding: '1px 7px',
        borderRadius: '10px',
        background: live ? 'rgba(22,119,255,0.12)' : 'rgba(140,140,140,0.16)',
        color: live ? '#1677FF' : '#8C8C8C',
        whiteSpace: 'nowrap',
        fontWeight: '600'
      }
    }, text || '');
  }

  function titleWithBadge(text, badge, kind) {
    var row = el('h4', {
      className: 'card-title',
      style: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: '4px' }
    }, text);
    if (badge) row.appendChild(cornerBadge(badge, kind));
    return row;
  }

  function metricCard(label, value, sub, cls, badge, badgeKind) {
    var lab = el('div', {
      className: 'text-muted',
      style: { fontSize: '12px', display: 'flex', alignItems: 'center', flexWrap: 'wrap' }
    }, label);
    if (badge) lab.appendChild(cornerBadge(badge, badgeKind));
    return el('div', { className: 'card', style: { padding: '10px 12px', minWidth: '0' } },
      lab,
      el('div', { className: 'precious-card-price ' + (cls || ''), style: { fontSize: '20px', fontWeight: '600' } }, value),
      el('div', { className: 'text-muted ' + (cls || ''), style: { fontSize: '11px', marginTop: '4px' } }, sub || '')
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

  function extractYmd(text) {
    var s = String(text == null ? '' : text);
    var m = s.match(/(\d{4}-\d{2}-\d{2})/);
    if (m) return m[1];
    m = s.match(/(\d{4}\/\d{1,2}\/\d{1,2})/);
    if (m) {
      var p = m[1].split('/');
      return p[0] + '-' + (p[1].length < 2 ? '0' + p[1] : p[1]) + '-' + (p[2].length < 2 ? '0' + p[2] : p[2]);
    }
    m = s.match(/(\d{8})/);
    if (m) return m[1].slice(0, 4) + '-' + m[1].slice(4, 6) + '-' + m[1].slice(6, 8);
    return '';
  }

  function pickFreshnessClause(note, hintRe) {
    var raw = String(note == null ? '' : note);
    if (!raw) return '';
    var parts = raw.split(/[；;]/);
    var i, p;
    for (i = 0; i < parts.length; i++) {
      p = String(parts[i] || '').replace(/^\s+|\s+$/g, '');
      if (p && hintRe.test(p)) return p;
    }
    p = raw.replace(/^\s+|\s+$/g, '');
    if (p && p.length <= 48 && hintRe.test(p)) return p;
    return '';
  }

  function sectorStampText(data) {
    var note = data && data.note ? String(data.note) : '';
    if (data && data.sector_realtime) {
      var d = (data && data.sector_date) || extractYmd(note) || '';
      return '行业涨跌幅盘中实时 · PE/PB 分位截至 ' + (d || '—');
    }
    var hit = pickFreshnessClause(note, /行业截至|16:30|行业数据截至/);
    if (hit) return hit;
    var d = (data && data.sector_date) || extractYmd(note) || extractYmd(data && data.as_of);
    if (d) return '行业截至 ' + d + ' · 当日 16:30 更新';
    return '行业数据日频 · 当日 16:30 更新';
  }

  function screenerStampText(data) {
    var note = data && data.note ? String(data.note) : '';
    var hit = pickFreshnessClause(note, /估值\/财务截至|财务\/估值截至|T\+1|行情非当日/);
    if (hit) return hit;
    var d = (data && (data.basic_date || data.trade_date)) || extractYmd(note) || extractYmd(data && data.as_of);
    if (d) return '估值/财务截至 ' + d + '（T+1）· 行情非当日';
    return '估值/财务截至 —（T+1）· 行情非当日';
  }

  function freshnessStamp(text) {
    return el('div', {
      className: 'text-muted as-freshness-stamp',
      style: { fontSize: '12px', margin: '0 0 8px', lineHeight: '1.5' }
    }, text || '');
  }

  function briefStageOf(data) {
    var s = data && (data.stage || data.brief_stage);
    if (s === 'preview' || s === 'close' || s === 'evening') return s;
    var blob = String((data && (data.title || data.note || data.brief_md)) || '');
    if (blob.indexOf('盘初') >= 0) return 'preview';
    if (blob.indexOf('盘后') >= 0 || blob.indexOf('定稿') >= 0) return 'evening';
    if (blob.indexOf('收盘') >= 0) return 'close';
    return '';
  }

  function briefTimeOf(data) {
    return (data && (data.generated_at || data.as_of || data.fetched_at)) || '';
  }

  function briefVersionText(data) {
    var stage = briefStageOf(data);
    var label = stage && BRIEF_STAGE_LABEL[stage] ? ('版本：' + BRIEF_STAGE_LABEL[stage]) : '';
    var t = briefTimeOf(data);
    if (label && t) return label + ' · ' + t;
    if (label) return label;
    if (t) return '数据时间 ' + t;
    return '数据时间 —';
  }

  function sameBrief(a, b) {
    if (!a || !b) return false;
    return String(a.as_of || '') === String(b.as_of || '') &&
      String(a.generated_at || '') === String(b.generated_at || '') &&
      String(a.summary_llm || '') === String(b.summary_llm || '') &&
      String(a.brief_md || '').slice(0, 80) === String(b.brief_md || '').slice(0, 80);
  }

  function pickLatestBrief(list) {
    var best = null;
    var bestRank = -1;
    var bestT = '';
    var i, d, rank, t;
    for (i = 0; i < (list || []).length; i++) {
      d = list[i];
      if (!d || d.success === false) continue;
      rank = BRIEF_STAGE_RANK[briefStageOf(d)] || 0;
      t = briefTimeOf(d);
      if (!best || rank > bestRank || (rank === bestRank && t && t > bestT)) {
        best = d;
        bestRank = rank;
        bestT = t;
      }
    }
    return best;
  }

  function heatColor(pctile) {
    var n = Number(pctile);
    if (!isFinite(n)) return 'transparent';
    n = Math.max(0, Math.min(100, n));
    if (n < 20) return 'rgba(22,119,255,0.28)';
    if (n < 40) return 'rgba(82,196,26,0.28)';
    if (n < 60) return 'rgba(140,140,140,0.22)';
    if (n < 80) return 'rgba(250,140,22,0.32)';
    return 'rgba(255,77,79,0.38)';
  }

  function heatGrid(items) {
    var wrap = el('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(140px, 1fr))', gap: '6px' } });
    var i, it, cell, pct;
    if (!items || !items.length) {
      wrap.appendChild(el('div', { className: 'text-muted' }, '行业估值热力图暂缺'));
      return wrap;
    }
    for (i = 0; i < items.length; i++) {
      it = items[i];
      pct = it.pe_pctile;
      cell = el('div', {
        style: {
          padding: '8px 10px',
          borderRadius: '6px',
          background: heatColor(pct),
          border: '1px solid var(--border, #D9D9D9)'
        }
      },
        el('div', { style: { fontSize: '12px', fontWeight: '600' } }, it.name || it.ts_code || '—'),
        el('div', { className: 'text-muted', style: { fontSize: '11px', marginTop: '2px' } },
          'PE ' + dash(it.pe, 1) + ' · 分位 ' + (pct != null ? dash(pct, 0) + '%' : '—'))
      );
      wrap.appendChild(cell);
    }
    return wrap;
  }

  function setMeta(text) {
    var meta = $('a-share-meta');
    if (meta) meta.textContent = text || '';
  }

  function isIntradayWindow() {
    var d = new Date();
    var wd = d.getDay();
    if (wd === 0 || wd === 6) return false;
    var m = d.getHours() * 60 + d.getMinutes();
    return m >= (9 * 60 + 15) && m <= (16 * 60 + 15);
  }

  function isAShareRelatedHash() {
    var h = String(location.hash || '').toLowerCase();
    return h.indexOf('a-share') !== -1;
  }

  function shouldSkipAutoRefresh() {
    if (document.hidden) return true;
    if (!isAShareRelatedHash()) return true;
    return false;
  }

  function isQuoteTab(key) {
    return !!QUOTE_TABS[key];
  }

  function refreshIntervalMs() {
    if (!isIntradayWindow()) return 0;
    return isQuoteTab(_tab) ? 5000 : 60000;
  }

  function updateLiveBadge(data) {
    var badge = $('a-share-data-time');
    if (!badge) return;
    if (data && data.intraday && data.data_time && isIntradayWindow()) {
      badge.style.display = '';
      badge.textContent = '数据时间 ' + data.data_time + ' · 自动刷新中 ' + (isQuoteTab(_tab) ? '5s' : '60s');
    } else {
      badge.style.display = 'none';
      badge.textContent = '';
    }
  }

  function pollActiveTab(quiet) {
    var q = !!quiet;
    if (_tab === 'overview') return loadOverview(q);
    if (_tab === 'indices') return loadIndices(q);
    if (_tab === 'sentiment') return loadSentiment(q);
    if (_tab === 'flows') return loadFlows(q);
    if (_tab === 'news') return loadNews(q);
    if (_tab === 'sectors') return loadSectors(q);
    if (_tab === 'screener') return loadScreener(false, q);
    if (_tab === 'dragon-tiger') return loadDragonTiger(q);
    if (_tab === 'valuation-risk') return loadValuationRisk(q);
    if (_tab === 'supply-demand') return loadSupplyDemand(q);
    if (_tab === 'insights') return loadInsights(q);
    if (_tab === 'ai-brief') return loadAiBrief(q);
    if (_tab === 'ai-limit') return loadAiLimit(q);
    if (_tab === 'ai-rotation') return loadAiRotation(q);
    if (_tab === 'ai-cycle') return loadAiCycle(q);
    return null;
  }

  function tickAutoRefresh() {
    if (!isIntradayWindow()) {
      stopIntradayAutoRefresh();
      return;
    }
    if (shouldSkipAutoRefresh()) return;
    var p = pollActiveTab(true);
    if (p && typeof p.then === 'function') {
      p.then(undefined, function (err) {
        if (!_asRefreshWarned) {
          _asRefreshWarned = true;
          console.warn('[a-share] auto refresh fail', err);
        }
      });
    }
  }

  function ensureIntradayRefresh() {
    var ms = refreshIntervalMs();
    if (!ms) {
      stopIntradayAutoRefresh();
      return;
    }
    if (_asRefreshTimer && _asRefreshMs === ms) return;
    stopIntradayAutoRefresh();
    _asRefreshMs = ms;
    _asRefreshTimer = setInterval(tickAutoRefresh, ms);
  }

  function startIntradayAutoRefresh() {
    ensureIntradayRefresh();
  }

  function stopIntradayAutoRefresh() {
    if (_asRefreshTimer) {
      clearInterval(_asRefreshTimer);
      _asRefreshTimer = null;
    }
    _asRefreshMs = 0;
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
          background: n < 30 ? '#4096FF' : (n < 55 ? '#52C41A' : (n < 70 ? '#FA8C16' : '#FF4D4F')),
          borderRadius: '8px'
        } })
      ),
      el('div', { className: 'text-muted', style: { fontSize: '11px', marginTop: '6px' } }, '0 冰点 · 50 中性 · 100 过热')
    );
    return wrap;
  }

  var _prevIdxClose = {};
  function indexStrip(indices) {
    var grid = el('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '8px' } });
    var i, it, pct, cls, card, sym;
    for (i = 0; i < (indices || []).length; i++) {
      it = indices[i];
      pct = it.pct_chg;
      cls = clsChg(pct);
      sym = it.symbol || it.ts_code || it.name || ('i' + i);
      card = metricCard(
        it.name || it.ts_code || '—',
        dash(it.last, 2),
        signed(it.change, 2) + '  ' + signed(pct, 2) + '%',
        cls
      );
      // 行情卡片数据更新时闪一下（值变化才闪；涨闪红/跌闪绿，复用贵金属 flash 动画）
      if (_prevIdxClose[sym] != null && Number(it.last) !== _prevIdxClose[sym]) {
        card.classList.add(Number(it.change) >= 0 ? 'flash-up' : 'flash-down');
      }
      _prevIdxClose[sym] = Number(it.last);
      grid.appendChild(card);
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
      metricCard('涨停 / 跌停', countOrDash(b.limit_up) + ' / ' + countOrDash(b.limit_down), '家'),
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
    if (data.industry_heatmap && data.industry_heatmap.length) {
      host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
        el('h4', { className: 'card-title' }, '行业估值热力图（PE 分位，蓝低红高）'),
        heatGrid(data.industry_heatmap)
      ));
    }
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
    host.appendChild(freshnessStamp(sectorStampText(data)));
    host.appendChild(el('div', { className: 'card', style: { padding: '12px' } },
      el('h4', { className: 'card-title' }, '涨幅 Top10（' + ((data.sector_realtime ? '盘中实时' : '截至 ' + (data.sector_date || '—'))) + '）'),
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
    var dts = data.dates || {};
    // 主力资金（盘中实时·同花顺）
    var ff = data.fund_flow || null;
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px' }
    },
      metricCard('北向净流入', signed(h.north_money_yi, 1) + ' 亿', '沪 ' + dash(h.hgt_yi, 1) + ' / 深 ' + dash(h.sgt_yi, 1) + ' · 截至 ' + (dts.hsgt || '—')),
      metricCard('融资余额', dash(m.rzye_yi, 0) + ' 亿', '融券 ' + dash(m.rqye_yi, 0) + ' · 截至 ' + (dts.margin || '—')),
      metricCard('龙虎榜', dash(dt.length, 0) + ' 条', '截至 ' + (dts.dragon || '—')),
      metricCard('大宗 Top', dash(bk.length, 0) + ' 笔', '截至 ' + (dts.block || '—'))
    ));
    if (ff) {
      host.appendChild(el('div', {
        className: 'stat-grid',
        style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px', marginTop: '12px' }
      },
        metricCard('主力净流入', signed(ff.market_net_yi, 1) + ' 亿', '同花顺 · 盘中实时'),
        metricCard('主力流入', dash(ff.market_inflow_yi, 1) + ' 亿', '覆盖 ' + dash(ff.count, 0) + ' 只'),
        metricCard('主力流出', dash(ff.market_outflow_yi, 1) + ' 亿', '净额 = 超大单+大单')
      ));
      host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
        el('h4', { className: 'card-title' }, '主力净流入 Top10（盘中实时）'),
        simpleTable(['代码', '名称', '涨跌%', '净流入', '成交额', '换手'], ff.top_in.map(function (r) {
          return [r.code, stockName(r.code, r.name || '—'), el('span', { className: clsChg(r.pct >= 0 ? 'rise' : 'fall') }, signed(r.pct, 2)), signed(r.net_yi, 2) + ' 亿', dash(r.amount_yi, 2) + ' 亿', dash(r.turnover, 2) + '%'];
        }))
      ));
      host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
        el('h4', { className: 'card-title' }, '主力净流出 Top10（盘中实时）'),
        simpleTable(['代码', '名称', '涨跌%', '净流出', '成交额', '换手'], ff.top_out.map(function (r) {
          return [r.code, stockName(r.code, r.name || '—'), el('span', { className: clsChg(r.pct >= 0 ? 'rise' : 'fall') }, signed(r.pct, 2)), signed(r.net_yi, 2) + ' 亿', dash(r.amount_yi, 2) + ' 亿', dash(r.turnover, 2) + '%'];
        }))
      ));
      var s = ff.sectors || {};
      host.appendChild(el('div', {
        className: 'stat-grid',
        style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px', marginTop: '12px' }
      },
        metricCard('行业净流入前5', (s.top_in || []).map(function (x) { return x.name; }).join(' · ') || '—', '申万 L1 聚合'),
        metricCard('行业净流出前5', (s.top_out || []).map(function (x) { return x.name; }).join(' · ') || '—', '申万 L1 聚合')
      ));
    }
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '北向十大成交'),
      simpleTable(['代码', '名称', '涨跌%', '净买'], (data.hsgt_top10 || []).map(function (r) {
        return [stockName(r.ts_code, r.ts_code || '—'), stockName(r.ts_code, r.name || '—'), el('span', { className: clsChg(r.pct_chg) }, signed(r.pct_chg, 2)), dash(r.net_amount, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '龙虎榜净买 Top10'),
      simpleTable(['代码', '名称', '净买', '买入', '卖出'], dt.map(function (r) {
        return [stockName(r.ts_code, r.ts_code || '—'), stockName(r.ts_code, r.name || '—'), dash(r.net_buy, 2), dash(r.buy_amt, 2), dash(r.sell_amt, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '大宗成交 Top10'),
      simpleTable(['代码', '名称', '成交额', '买方', '卖方'], bk.map(function (r) {
        return [stockName(r.ts_code, r.ts_code || '—'), stockName(r.ts_code, r.name || '—'), dash(r.amount, 2), r.buyer || '—', r.seller || '—'];
      }))
    ));
    var etf = data.etf || {};
    var inflow = etf.share_inflow || [];
    var outflow = etf.share_outflow || [];
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: '10px', marginTop: '12px' }
    },
      metricCard('ETF 只数', dash(etf.etf_count, 0), '规模 ' + dash(etf.etf_scale, 0) + ' 亿'),
      metricCard('份额流入', dash(inflow.length, 0) + ' 只', '近10日'),
      metricCard('份额流出', dash(outflow.length, 0) + ' 只', '近10日')
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, 'ETF 份额流入'),
      simpleTable(['代码', '名称', '份额变动'], inflow.map(function (r) {
        return [r.ts_code || r.fund_code || '—', fundLink(r.ts_code || r.fund_code, r.name || '—'), dash(r.share_chg, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, 'ETF 份额流出'),
      simpleTable(['代码', '名称', '份额变动'], outflow.map(function (r) {
        return [r.ts_code || r.fund_code || '—', fundLink(r.ts_code || r.fund_code, r.name || '—'), dash(r.share_chg, 2)];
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
      metricCard('涨停', countOrDash(lim.up), '炸板 ' + countOrDash(lim.zha)),
      metricCard('跌停', countOrDash(lim.down), ''),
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
        return [stockName(r.ts_code, r.ts_code || '—'), stockName(r.ts_code, r.name || '—'), dash(r.nums, 0)];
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
    grid.appendChild(col('全球资讯', (data.global || []).map(function (r) {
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

  function fieldVal(id) {
    var n = $(id);
    return n ? String(n.value || '').trim() : '';
  }

  function inputEl(id, placeholder, value) {
    var n = el('input', { className: 'input', id: id, placeholder: placeholder || '' });
    n.setAttribute('type', 'text');
    n.style.width = '88px';
    n.style.padding = '4px 6px';
    if (value != null && value !== '') n.value = String(value);
    return n;
  }

  function renderScreener(data) {
    var host = $('as-pane-screener');
    if (!host) return;
    var keep = {
      industry: fieldVal('as-sc-industry'),
      min_mv: fieldVal('as-sc-min-mv'),
      max_mv: fieldVal('as-sc-max-mv'),
      min_pe: fieldVal('as-sc-min-pe'),
      max_pe: fieldVal('as-sc-max-pe'),
      min_pct: fieldVal('as-sc-min-pct'),
      max_pct: fieldVal('as-sc-max-pct'),
      min_turnover: fieldVal('as-sc-min-to'),
      top_n: fieldVal('as-sc-topn')
    };
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '筛选加载失败');
      return;
    }
    var f = data.filters || {};
    var inds = data.industries && data.industries.length ? data.industries : SW_L1;
    var sel = el('select', { id: 'as-sc-industry', className: 'input' });
    sel.appendChild(el('option', { value: '' }, '全部行业'));
    var i, opt, curInd = keep.industry || f.industry || '';
    for (i = 0; i < inds.length; i++) {
      opt = el('option', { value: inds[i] }, inds[i]);
      if (inds[i] === curInd) opt.selected = true;
      sel.appendChild(opt);
    }
    host.appendChild(freshnessStamp(screenerStampText(data)));
    var form = el('div', { className: 'card', style: { padding: '12px' } },
      el('h4', { className: 'card-title' }, '筛选条件（交易日 ' + (data.trade_date || '—') + '）'),
      el('div', { style: { display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center' } },
        sel,
        inputEl('as-sc-min-mv', '市值min亿', keep.min_mv || f.min_mv),
        inputEl('as-sc-max-mv', '市值max亿', keep.max_mv || f.max_mv),
        inputEl('as-sc-min-pe', 'PE min', keep.min_pe || f.min_pe),
        inputEl('as-sc-max-pe', 'PE max', keep.max_pe || f.max_pe),
        inputEl('as-sc-min-pct', '涨跌min%', keep.min_pct || f.min_pct),
        inputEl('as-sc-max-pct', '涨跌max%', keep.max_pct || f.max_pct),
        inputEl('as-sc-min-to', '换手min', keep.min_turnover || f.min_turnover),
        inputEl('as-sc-topn', 'topN', keep.top_n || f.top_n || 30),
        el('button', { className: 'btn btn-primary btn-sm', id: 'as-sc-go', type: 'button' }, '筛选')
      )
    );
    host.appendChild(form);
    var go = $('as-sc-go');
    if (go) go.addEventListener('click', function () { loadScreener(true); });
    var rows = (data.items || []).map(function (r) {
      return [
        stockName(r.ts_code, r.ts_code || '—'),
        stockName(r.ts_code, r.name || '—'),
        r.industry || '—',
        dash(r.close, 2),
        el('span', { className: clsChg(r.pct_chg) }, signed(r.pct_chg, 2)),
        dash(r.pe_ttm, 2),
        dash(r.pb, 2),
        dash(r.total_mv_yi, 1),
        dash(r.turnover_rate, 2)
      ];
    });
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '结果 ' + dash(data.count, 0) + ' 条'),
      simpleTable(['代码', '名称', '行业', '收盘', '涨跌%', 'PE_TTM', 'PB', '市值亿', '换手%'], rows)
    ));
    host.appendChild(noteLine('口径：申万一 + daily_basic 当日。' + (data.note || '')));
  }

  function renderDragonTiger(data) {
    var host = $('as-pane-dragon-tiger');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '龙虎榜加载失败');
      return;
    }
    var s = data.summary || {};
    var yt = data.youzi_top || {};
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '10px' }
    },
      metricCard('上榜家数', dash(s.count, 0), (s.trade_date || '') + ' 涨' + dash(s.up_n, 0) + '/跌' + dash(s.down_n, 0)),
      metricCard('机构净买合计', signed(data.org_net_yi, 2) + ' 亿', data.org_date || ''),
      metricCard('游资净买 Top', yt.name || '—', signed(yt.net_buy_yi, 2) + ' 亿'),
      metricCard('近5日机构', dash((data.org_trend || []).length, 0) + ' 日', '趋势见下表')
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '机构净买 Top'),
      simpleTable(['代码', '名称', '净买亿', '涨跌%', '理由'], (data.org_items || []).map(function (r) {
        return [stockName(r.ts_code, r.ts_code || '—'), stockName(r.ts_code, r.name || '—'), signed(r.net_buy_yi, 2), el('span', { className: clsChg(r.pct_chg) }, signed(r.pct_chg, 2)), r.explanation || '—'];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '游资席位'),
      simpleTable(['游资/席位', '净买亿'], (data.youzi || []).map(function (r) {
        return [r.name || '—', signed(r.net_buy_yi, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '近 5 日机构净买'),
      simpleTable(['日期', '净买亿', '家数'], (data.org_trend || []).map(function (r) {
        return [r.date || '—', signed(r.net_buy_yi, 2), dash(r.count, 0)];
      }))
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderValuationRisk(data) {
    var host = $('as-pane-valuation-risk');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '估值风险加载失败');
      return;
    }
    var c = data.cheap_stats || {};
    var eb = data.equity_bond || {};
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '10px' }
    },
      metricCard('破净', dash(c.pb_below1, 0) + ' 家', 'PB<1'),
      metricCard('低价<3元', dash(c.low_price3, 0) + ' 家', data.trade_date || ''),
      metricCard('低价<5元', dash(c.low_price5, 0) + ' 家', ''),
      metricCard('股债性价比', eb.spread_pct != null ? dash(eb.spread_pct, 2) + 'pp' : '—',
        (eb.name || '') + ' EY ' + dash(eb.earnings_yield_pct, 2) + ' − 10Y ' + dash(eb.cn_10y_pct, 2))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '行业估值热力图（PE 分位）'),
      heatGrid(data.industry_heatmap)
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderSupplyDemand(data) {
    var host = $('as-pane-supply-demand');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '供需加载失败');
      return;
    }
    var ipo = data.ipo || {};
    var un = data.unlock || {};
    var ht = data.holder_trade || {};
    var rp = data.repurchase || {};
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '10px' }
    },
      metricCard('IPO 申购', dash(ipo.count, 0) + ' 只', (data.window && data.window.ipo) || '未来30日'),
      metricCard('解禁市值', dash(un.float_mv_yi, 1) + ' 亿', dash(un.count, 0) + ' 家'),
      metricCard('减持 Top', dash((ht.de_top || []).length, 0), '近10日 DE ' + dash(ht.de_count, 0)),
      metricCard('回购', dash(rp.count, 0) + ' 条', '近30日')
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, 'IPO 申购日历'),
      simpleTable(['名称', '申购日', '发行价', 'PE', '募资亿'], (ipo.items || []).map(function (r) {
        return [stockName(r.ts_code, r.name || r.ts_code || '—'), r.ipo_date || '—', dash(r.price, 2), dash(r.pe, 1), dash(r.funds_yi, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '解禁 Top5'),
      simpleTable(['代码', '持有人', '解禁日', '解禁市值亿'], (un.items || []).map(function (r) {
        return [stockName(r.ts_code, r.ts_code || '—'), r.name || '—', r.float_date || '—', dash(r.float_mv_yi, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '减持金额 Top5'),
      simpleTable(['代码', '股东', '公告日', '金额亿'], (ht.de_top || []).map(function (r) {
        return [stockName(r.ts_code, r.ts_code || '—'), r.name || '—', r.ann_date || '—', dash(r.amount_yi, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '回购 Top5'),
      simpleTable(['代码', '公告日', '金额亿', '进度'], (rp.items || []).map(function (r) {
        return [stockName(r.ts_code, r.ts_code || '—'), r.ann_date || '—', dash(r.amount_yi, 2), r.proc || '—'];
      }))
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderInsights(data) {
    var host = $('as-pane-insights');
    if (!host) return;
    disposeNodeChart($('as-emotion-chart'));
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '洞察加载失败');
      return;
    }
    var rot = data.rotation || {};
    var yd = data.yesterday_limit || {};
    var live = !!(data && data.intraday);
    var yLive = live || !!(yd && yd.intraday);
    var limLive = live || !!(data.limit_review && data.limit_review.intraday);
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '10px' }
    },
      metricCard('昨涨停今表现', yd.avg_pct != null ? signed(yd.avg_pct, 2) + '%' : '—',
        '红盘率 ' + (yd.red_rate != null ? dash(yd.red_rate * 100, 1) + '%' : '—') + ' · ' + (yd.prev_date || ''),
        '', yLive ? '盘中实时' : '', yLive ? 'live' : ''),
      metricCard('昨涨停家数', countOrDash(yd.limit_up_n), '今日命中 ' + countOrDash(yd.matched)),
      metricCard('涨停复盘', countOrDash(data.limit_review && data.limit_review.count) + ' 家', data.trade_date || '',
        '', limLive ? '盘中实时' : '', limLive ? 'live' : '')
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      titleWithBadge('行业轮动（排名上升）', '日频'),
      simpleTable(['行业', '今日排名', '5日前', '名次Δ', '今日涨跌%'], (rot.up || []).map(function (r) {
        return [r.name || '—', dash(r.rank_now, 0), dash(r.rank_prev, 0), signed(r.rank_delta, 0), signed(r.pct_now, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      titleWithBadge('行业轮动（排名下降）', '日频'),
      simpleTable(['行业', '今日排名', '5日前', '名次Δ', '今日涨跌%'], (rot.down || []).map(function (r) {
        return [r.name || '—', dash(r.rank_now, 0), dash(r.rank_prev, 0), signed(r.rank_delta, 0), signed(r.pct_now, 2)];
      }))
    ));
    var chartCard = el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      titleWithBadge('情绪趋势（近 20 日）', '日频'),
      el('div', { id: 'as-emotion-chart', style: { height: '280px' } })
    );
    host.appendChild(chartCard);
    var trend = data.emotion_trend || [];
    var dates = [], w = [], lu = [], j;
    for (j = 0; j < trend.length; j++) {
      dates.push(trend[j].date);
      w.push(trend[j].breadth20 != null ? Number(trend[j].breadth20) * 100 : null);
      lu.push(trend[j].limit_up);
    }
    if (dates.length) {
      initLineChart($('as-emotion-chart'), [
        { name: '宽度%(站上MA20)', dates: dates, values: w },
        { name: '涨停家数', dates: dates, values: lu }
      ]);
    }
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '涨停板复盘 Top10'),
      simpleTable(['代码', '名称', '行业', '连板', '成交额'], ((data.limit_review && data.limit_review.items) || []).map(function (r) {
        return [stockName(r.ts_code, r.ts_code || '—'), stockName(r.ts_code, r.name || '—'), r.industry || '—', dash(r.limit_times, 0), dash(r.amount, 0)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '连板分布'),
      simpleTable(['连板', '家数'], ((data.limit_review && data.limit_review.dist) || []).map(function (r) {
        return [r.label || (String(r.nums) + '板'), dash(r.count, 0)];
      }))
    ));
    host.appendChild(noteLine(data.note));
  }

  function renderAiBrief(data) {
    var host = $('as-pane-ai-brief');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '智能日报加载失败');
      return;
    }
    var curStage = briefStageOf(data) || _briefStage || '';
    var switchBar = el('div', {
      style: { display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center', marginBottom: '10px' }
    });
    switchBar.appendChild(el('div', { className: 'text-muted', style: { fontSize: '12px' } }, briefVersionText(data)));
    var keys = [];
    var k;
    for (k = 0; k < BRIEF_STAGE_KEYS.length; k++) {
      if (_briefCache[BRIEF_STAGE_KEYS[k]]) keys.push(BRIEF_STAGE_KEYS[k]);
    }
    if (keys.length > 1) {
      var si, btn, sk;
      for (si = 0; si < keys.length; si++) {
        sk = keys[si];
        btn = el('button', {
          className: 'btn btn-sm' + (sk === curStage ? ' btn-primary' : ''),
          type: 'button'
        }, BRIEF_STAGE_LABEL[sk] || sk);
        btn.setAttribute('data-brief-stage', sk);
        btn.addEventListener('click', (function (stageKey) {
          return function () {
            _briefStage = stageKey;
            if (_briefCache[stageKey]) renderAiBrief(_briefCache[stageKey]);
            else loadAiBrief(false);
          };
        })(sk));
        switchBar.appendChild(btn);
      }
    }
    host.appendChild(switchBar);
    if (data.summary_llm) {
      host.appendChild(el('div', { className: 'card', style: { padding: '12px', marginBottom: '12px' } },
        el('h4', { className: 'card-title' }, 'LLM 摘要' + (data.llm_used ? ' · DeepSeek' : '')),
        el('div', { style: { fontSize: '13px', lineHeight: '1.7' } }, linkifyStockText(data.summary_llm))
      ));
    } else {
      host.appendChild(el('div', { className: 'card', style: { padding: '12px', marginBottom: '12px' } },
        el('h4', { className: 'card-title' }, 'LLM 摘要'),
        el('div', { className: 'text-muted', style: { fontSize: '13px' } },
          data.llm_used ? '摘要为空' : '未调用或已降级（规则 6 节仍可用）')
      ));
    }
    var secs = data.sections || [];
    var i, j, sec, ul, li;
    for (i = 0; i < secs.length; i++) {
      sec = secs[i] || {};
      ul = el('ul', { style: { margin: '0', paddingLeft: '18px', lineHeight: '1.7', fontSize: '13px' } });
      for (j = 0; j < (sec.lines || []).length; j++) {
        li = el('li', {}, linkifyStockText(sec.lines[j]));
        ul.appendChild(li);
      }
      host.appendChild(el('div', { className: 'card', style: { padding: '12px', marginTop: i ? '10px' : '0' } },
        el('h4', { className: 'card-title' }, sec.title || ('第' + (i + 1) + '节')),
        ul
      ));
    }
    host.appendChild(el('div', { className: 'text-muted', style: { fontSize: '12px', marginTop: '8px' } },
      briefVersionText(data) + (data.trade_date ? ' · 交易日 ' + data.trade_date : '')));
    host.appendChild(noteLine(data.note));
  }

  function renderAiLimit(data) {
    var host = $('as-pane-ai-limit');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '涨停复盘加载失败');
      return;
    }
    var yd = data.yesterday || {};
    var ladder = data.ladder || {};
    var top = data.ladder_top || [];
    var highest = top.length ? top[0].nums : null;
    var br = data.break_rate;
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '10px' }
    },
      metricCard('涨停', countOrDash(data.limit_up_count) + ' 家', '跌停 ' + countOrDash(data.limit_down_count)),
      metricCard('炸板率', br != null ? dash(br * 100, 1) + '%' : '—', '炸板 ' + countOrDash(data.break_count)),
      metricCard('连板最高', highest != null ? String(highest) + ' 板' : '—', top.length ? ((top[0].name || '') + '') : ''),
      metricCard('昨涨停今表现', yd.avg_pct != null ? signed(yd.avg_pct, 2) + '%' : '—',
        '红盘率 ' + (yd.up_ratio != null ? dash(yd.up_ratio * 100, 1) + '%' : '—'))
    ));
    var pools = data.pools || {};
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '涨停池 Top20'),
      simpleTable(['名称', '行业', '封单', '开板', '连板'], (pools.up || []).map(function (r) {
        return [stockName(r.ts_code, r.name || r.ts_code || '—'), r.industry || '—', dash(r.fd_amount, 0), dash(r.open_times, 0), dash(r.limit_times, 0)];
      }))
    ));
    var keys = ['2板', '3板', '4板', '5板', '6板', '7板'];
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '连板天梯'),
      simpleTable(['连板', '家数'], keys.map(function (k) {
        return [k, dash(ladder[k], 0)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '最强板块 Top5'),
      simpleTable(['板块', '涨停家数', '连板天数'], (pools.cpt || []).map(function (r) {
        return [r.name || r.ts_code || '—', dash(r.up_nums, 0), dash(r.days, 0)];
      }))
    ));
    host.appendChild(noteLine(data.note));
  }

  function rankBg(rank, n) {
    var r = Number(rank);
    if (!isFinite(r) || !n) return 'transparent';
    var p = (n - r) / Math.max(n - 1, 1) * 100;
    return heatColor(p);
  }

  function renderAiRotation(data) {
    var host = $('as-pane-ai-rotation');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '轮动地图加载失败');
      return;
    }
    var matrix = data.matrix || [];
    var strong = 0;
    var weak = 0;
    var i;
    for (i = 0; i < matrix.length; i++) {
      if (matrix[i].state === '强') strong += 1;
      else if (matrix[i].state === '弱') weak += 1;
    }
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '10px' }
    },
      metricCard('行业数', dash(matrix.length, 0), '历史 ' + dash(data.hist_days, 0) + ' 日'),
      metricCard('偏强', dash(strong, 0), '近20日涨幅≥均值'),
      metricCard('偏弱', dash(weak, 0), '近20日涨幅<均值')
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '流入方向 Top5（近20日排名上升）'),
      simpleTable(['行业', '名次Δ', '今排名', '20日涨跌%'], (data.inflow_top || []).map(function (r) {
        return [r.industry || '—', signed(r.rank_delta, 0), dash(r.rank_now, 0), signed(r.pct20d, 2)];
      }))
    ));
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '流出方向 Top5（近20日排名下降）'),
      simpleTable(['行业', '名次Δ', '今排名', '20日涨跌%'], (data.outflow_top || []).map(function (r) {
        return [r.industry || '—', signed(r.rank_delta, 0), dash(r.rank_now, 0), signed(r.pct20d, 2)];
      }))
    ));
    var n = matrix.length;
    host.appendChild(el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '轮动矩阵（行业 × 1/5/20/60 日排名，色阶按名次）'),
      simpleTable(['行业', '1日', '5日', '20日', '60日', '1日%', '20日%', '状态'], matrix.map(function (r) {
        return [
          r.industry || '—',
          el('span', { style: { background: rankBg(r.r1d, n), padding: '2px 6px', borderRadius: '4px' } }, dash(r.r1d, 0)),
          el('span', { style: { background: rankBg(r.r5d, n), padding: '2px 6px', borderRadius: '4px' } }, dash(r.r5d, 0)),
          el('span', { style: { background: rankBg(r.r20d, n), padding: '2px 6px', borderRadius: '4px' } }, dash(r.r20d, 0)),
          el('span', { style: { background: rankBg(r.r60d, n), padding: '2px 6px', borderRadius: '4px' } }, dash(r.r60d, 0)),
          el('span', { className: clsChg(r.pct1d) }, signed(r.pct1d, 2)),
          el('span', { className: clsChg(r.pct20d) }, signed(r.pct20d, 2)),
          r.state || '—'
        ];
      }))
    ));
    host.appendChild(noteLine(data.note));
  }

  function signalColor(level) {
    if (level === '极冷' || level === '低位机会') return 'rgba(22,119,255,0.22)';
    if (level === '极热' || level === '高位风险') return 'rgba(255,77,79,0.22)';
    if (level === '无') return 'rgba(140,140,140,0.18)';
    return 'rgba(82,196,26,0.22)';
  }

  function renderAiCycle(data) {
    var host = $('as-pane-ai-cycle');
    if (!host) return;
    host.innerHTML = '';
    if (!data || data.success === false) {
      showError(host, (data && (data.note || data.error)) || '情绪周期加载失败');
      return;
    }
    var th = data.thermometer || {};
    var val = data.valuation || {};
    var br = data.breadth || {};
    host.appendChild(el('div', { style: { marginBottom: '12px' } }, thermoBar(th.score, th.level)));
    host.appendChild(el('div', {
      className: 'stat-grid',
      style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '10px' }
    },
      metricCard('估值位置', val.level || '—', val.percentile != null ? '分位 ' + dash(val.percentile, 1) + '%' : ''),
      metricCard('宽度', br.breadth20 != null ? dash(br.breadth20 * 100, 1) + '%' : '—', '站上20日均线')
    ));
    var idxs = val.indices || [];
    var box = el('div', { className: 'card', style: { marginTop: '12px', padding: '12px' } },
      el('h4', { className: 'card-title' }, '指数估值分位')
    );
    var j, it, pct, bar;
    for (j = 0; j < idxs.length; j++) {
      it = idxs[j];
      pct = Number(it.percentile);
      if (!isFinite(pct)) pct = 0;
      bar = el('div', { style: { marginTop: '8px' } },
        el('div', { style: { display: 'flex', justifyContent: 'space-between', fontSize: '12px' } },
          el('span', {}, it.name || it.ts_code || '—'),
          el('span', { className: 'text-muted' }, 'PE ' + dash(it.pe_ttm, 2) + ' · ' + dash(it.percentile, 1) + '%')
        ),
        el('div', { style: { height: '8px', background: 'var(--bg-soft, #eee)', borderRadius: '6px', overflow: 'hidden', marginTop: '4px' } },
          el('div', { style: { width: Math.max(0, Math.min(100, pct)) + '%', height: '100%', background: heatColor(pct) } })
        )
      );
      box.appendChild(bar);
    }
    host.appendChild(box);
    var sigWrap = el('div', { style: { marginTop: '12px', display: 'grid', gap: '8px' } });
    var s, sigs = data.signals || [];
    for (s = 0; s < sigs.length; s++) {
      sigWrap.appendChild(el('div', {
        className: 'card',
        style: { padding: '10px 12px', background: signalColor(sigs[s].level) }
      },
        el('div', { style: { fontSize: '12px', fontWeight: '600' } }, sigs[s].level || sigs[s].type || '信号'),
        el('div', { style: { fontSize: '13px', marginTop: '4px' } }, sigs[s].text || '')
      ));
    }
    host.appendChild(sigWrap);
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
    if (key === 'indices' || key === 'insights') flushPendingAndResize();
    ensureIntradayRefresh();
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
    if (FD.bindFundLinkDelegation) FD.bindFundLinkDelegation(list);
    list.appendChild(tabBar);
    list.appendChild(el('div', { id: 'as-pane-overview' }));
    list.appendChild(el('div', { id: 'as-pane-indices', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-sectors', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-flows', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-sentiment', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-news', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-screener', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-dragon-tiger', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-valuation-risk', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-supply-demand', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-insights', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-ai-brief', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-ai-limit', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-ai-rotation', style: { display: 'none' } }));
    list.appendChild(el('div', { id: 'as-pane-ai-cycle', style: { display: 'none' } }));
  }

  function metaFrom(data) {
    if (!data) return '';
    var src = data.intraday ? '盘中实时' : (data.source === 'db_snapshot' ? '快照' : (data._cached ? '缓存' : '实时'));
    return src + (data.fetched_at ? ' · ' + data.fetched_at : '') + (data.trade_date ? ' · 交易日 ' + data.trade_date : '');
  }

  async function loadOverview(quiet) {
    var host = $('as-pane-overview');
    if (host && !quiet) showLoading(host, '加载总览…');
    try {
      var data = await api('composite/a-share-overview', { timeoutMs: 45000 });
      renderOverview(data);
      setMeta(metaFrom(data));
      updateLiveBadge(data);
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '总览失败');
    }
  }

  async function loadIndices(quiet) {
    var host = $('as-pane-indices');
    if (host && !quiet) showLoading(host, '加载指数估值…');
    try {
      renderIndices(await api('composite/a-share-indices', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '指数估值失败');
    }
  }

  async function loadSectors(quiet) {
    var host = $('as-pane-sectors');
    if (host && !quiet) showLoading(host, '加载行业…');
    try {
      renderSectors(await api('composite/a-share-sectors', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '行业失败');
    }
  }

  async function loadFlows(quiet) {
    var host = $('as-pane-flows');
    if (host && !quiet) showLoading(host, '加载资金…');
    try {
      renderFlows(await api('composite/a-share-flows', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '资金失败');
    }
  }

  async function loadSentiment(quiet) {
    var host = $('as-pane-sentiment');
    if (host && !quiet) showLoading(host, '加载情绪…');
    try {
      renderSentiment(await api('composite/a-share-sentiment', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '情绪失败');
    }
  }

  async function loadNews(quiet) {
    var host = $('as-pane-news');
    if (host && !quiet) showLoading(host, '加载资讯…');
    try {
      renderNews(await api('composite/a-share-news', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '资讯失败');
    }
  }

  function screenerPath(fromForm) {
    if (!fromForm) return 'composite/a-share-screener';
    var q = [];
    function add(k, id) {
      var v = fieldVal(id);
      if (v) q.push(k + '=' + encodeURIComponent(v));
    }
    add('industry', 'as-sc-industry');
    add('min_mv', 'as-sc-min-mv');
    add('max_mv', 'as-sc-max-mv');
    add('min_pe', 'as-sc-min-pe');
    add('max_pe', 'as-sc-max-pe');
    add('min_pct', 'as-sc-min-pct');
    add('max_pct', 'as-sc-max-pct');
    add('min_turnover', 'as-sc-min-to');
    add('top_n', 'as-sc-topn');
    return 'composite/a-share-screener' + (q.length ? '?' + q.join('&') : '');
  }

  async function loadScreener(fromForm, quiet) {
    var host = $('as-pane-screener');
    if (host && !fromForm && !quiet) showLoading(host, '加载筛选…');
    try {
      renderScreener(await api(screenerPath(!!fromForm), { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '筛选失败');
    }
  }

  async function loadDragonTiger(quiet) {
    var host = $('as-pane-dragon-tiger');
    if (host && !quiet) showLoading(host, '加载龙虎榜…');
    try {
      renderDragonTiger(await api('composite/a-share-dragon-tiger', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '龙虎榜失败');
    }
  }

  async function loadValuationRisk(quiet) {
    var host = $('as-pane-valuation-risk');
    if (host && !quiet) showLoading(host, '加载估值风险…');
    try {
      renderValuationRisk(await api('composite/a-share-valuation-risk', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '估值风险失败');
    }
  }

  async function loadSupplyDemand(quiet) {
    var host = $('as-pane-supply-demand');
    if (host && !quiet) showLoading(host, '加载供需…');
    try {
      renderSupplyDemand(await api('composite/a-share-supply-demand', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '供需失败');
    }
  }

  async function loadInsights(quiet) {
    var host = $('as-pane-insights');
    if (host && !quiet) showLoading(host, '加载洞察…');
    try {
      renderInsights(await api('composite/a-share-insights', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '洞察失败');
    }
  }

  async function fetchBriefByStage(stage) {
    var path = stage
      ? ('composite/a-share-ai-daily-brief?stage=' + encodeURIComponent(stage))
      : 'composite/a-share-ai-daily-brief';
    try {
      return await api(path, { timeoutMs: 45000 });
    } catch (err) {
      return null;
    }
  }

  async function loadAiBrief(quiet) {
    var host = $('as-pane-ai-brief');
    if (host && !quiet) showLoading(host, '加载智能日报…');
    try {
      var main = await api('composite/a-share-ai-daily-brief', { timeoutMs: 45000 });
      var list = [];
      var i, extra, st, shown, cached, canProbe;
      if (main && main.success !== false) list.push(main);
      if (main && main.versions && main.versions.length) {
        for (i = 0; i < main.versions.length; i++) {
          if (main.versions[i] && main.versions[i].success !== false) list.push(main.versions[i]);
        }
      }
      canProbe = !!(main && (main.stage || main.brief_stage ||
        (main.available_stages && main.available_stages.length) ||
        (main.versions && main.versions.length)));
      if (canProbe) {
        extra = await Promise.all([
          fetchBriefByStage('preview'),
          fetchBriefByStage('close'),
          fetchBriefByStage('evening')
        ]);
        for (i = 0; i < extra.length; i++) {
          if (extra[i] && extra[i].success !== false) list.push(extra[i]);
        }
      }
      _briefCache = {};
      for (i = 0; i < list.length; i++) {
        st = briefStageOf(list[i]) || (list[i] === main ? 'close' : '');
        if (!st) continue;
        cached = _briefCache[st];
        if (!cached || !sameBrief(cached, list[i])) _briefCache[st] = list[i];
      }
      shown = (_briefStage && _briefCache[_briefStage]) || pickLatestBrief(list) || main;
      if (shown && shown.success !== false) {
        st = briefStageOf(shown);
        if (st) _briefStage = st;
      }
      renderAiBrief(shown);
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '智能日报失败');
    }
  }

  async function loadAiLimit(quiet) {
    var host = $('as-pane-ai-limit');
    if (host && !quiet) showLoading(host, '加载涨停复盘…');
    try {
      renderAiLimit(await api('composite/a-share-ai-limit-review', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '涨停复盘失败');
    }
  }

  async function loadAiRotation(quiet) {
    var host = $('as-pane-ai-rotation');
    if (host && !quiet) showLoading(host, '加载轮动地图…');
    try {
      renderAiRotation(await api('composite/a-share-ai-rotation-map', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '轮动地图失败');
    }
  }

  async function loadAiCycle(quiet) {
    var host = $('as-pane-ai-cycle');
    if (host && !quiet) showLoading(host, '加载情绪周期…');
    try {
      renderAiCycle(await api('composite/a-share-ai-sentiment-cycle', { timeoutMs: 45000 }));
    } catch (err) {
      if (quiet) throw err;
      if (host) showError(host, (err && err.message) || '情绪周期失败');
    }
  }

  function refreshAll(quiet) {
    var q = !!quiet;
    var p = Promise.all([
      loadOverview(q),
      loadIndices(q),
      loadSectors(q),
      loadFlows(q),
      loadSentiment(q),
      loadNews(q),
      loadScreener(false, q),
      loadDragonTiger(q),
      loadValuationRisk(q),
      loadSupplyDemand(q),
      loadInsights(q),
      loadAiBrief(q),
      loadAiLimit(q),
      loadAiRotation(q),
      loadAiCycle(q)
    ]);
    if (!q) return p;
    return p.then(undefined, function (err) {
      if (!_asRefreshWarned) {
        _asRefreshWarned = true;
        console.warn('[a-share] auto refresh fail', err);
      }
    });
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
    startIntradayAutoRefresh();
    return function cleanup() {
      stopIntradayAutoRefresh();
      disposeCharts();
    };
  }

  FD.registerPage('a-share-market', init);
})();
