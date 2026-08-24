/**
 * fin-data 美股市场一览看板
 * 后端：/api/v1/composite/us-market-board/overview | ai-summary
 * 模式：IIFE + FD.registerPage('us-board', init)，原生 ES5 风格（var / function / async）
 * 色标：涨红跌绿（up / down，A 股习惯）
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var $ = FD.$, el = FD.el, api = FD.api;
  var formatTime = FD.formatTime;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;

  var OVERVIEW_POLL_MS = 60000;
  var QUOTE_POLL_MS = 5000;
  var API_TIMEOUT = 30000;
  var QUOTE_TIMEOUT = 8000;
  var NEWS_LIMIT = 8;

  var QUOTE_INDEX = [
    { key: 'DJI', symbol: 'usDJI' },
    { key: 'SPX', symbol: 'usINX' },
    { key: 'IXIC', symbol: 'usIXIC' },
    { key: 'NDX', symbol: 'usNDX' },
    { key: 'RUT', symbol: 'usIWM' },
    { key: 'SOX', symbol: 'usSMH' }
  ];
  var QUOTE_SECTORS = [
    'usXLK', 'usXLF', 'usXLE', 'usXLV', 'usXLY', 'usXLP',
    'usXLI', 'usXLU', 'usXLRE', 'usXLC', 'usXLB'
  ];
  var QUOTE_EXTRA = ['usTLT', 'usHYG'];
  var STOCK_POOL = [
    'usAAPL', 'usMSFT', 'usNVDA', 'usGOOGL', 'usAMZN', 'usMETA',
    'usTSLA', 'usAVGO', 'usJPM', 'usLLY', 'usBRK.B', 'usWMT', 'usXOM', 'usNFLX'
  ];

  var _overviewTimer = null;
  var _quoteTimer = null;
  var _quotePollMs = QUOTE_POLL_MS;
  var _visHandler = null;
  var _hashHandler = null;
  var _visObs = null;
  var _loadSeq = 0;
  var _quoteSeq = 0;
  var _overview = null;
  var _liveQuotes = null;
  var _aiSummary = null;
  var _aiTried = false;

  function quoteSymbolList() {
    var out = [];
    var i;
    for (i = 0; i < QUOTE_INDEX.length; i++) out.push(QUOTE_INDEX[i].symbol);
    for (i = 0; i < QUOTE_SECTORS.length; i++) out.push(QUOTE_SECTORS[i]);
    for (i = 0; i < QUOTE_EXTRA.length; i++) out.push(QUOTE_EXTRA[i]);
    for (i = 0; i < STOCK_POOL.length; i++) out.push(STOCK_POOL[i]);
    return out;
  }

  var QUOTE_SYMBOLS = quoteSymbolList().join(',');

  function isUsMarketOpenLocal() {
    if (_overview && typeof _overview.market_open === 'boolean') return !!_overview.market_open;
    var now = new Date();
    var wd = now.getDay();
    var hm = now.getHours() * 60 + now.getMinutes();
    if (hm >= 21 * 60 + 30) return wd === 0 || (wd >= 1 && wd <= 5);
    if (hm < 4 * 60) return wd >= 1 && wd <= 6;
    return false;
  }

  function currentQuotePollMs() {
    return isUsMarketOpenLocal() ? QUOTE_POLL_MS : OVERVIEW_POLL_MS;
  }

  function dash(v, digits) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    return typeof digits === 'number' ? n.toFixed(digits) : String(n);
  }

  function fmtPrice(v) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    if (Math.abs(n) >= 1000) {
      return n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    }
    return n.toFixed(2);
  }

  function fmtPct(v, digits) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    var sign = n > 0 ? '+' : '';
    return sign + n.toFixed(digits == null ? 2 : digits) + '%';
  }

  function fmtSigned(v, digits, suffix) {
    if (v == null || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    var sign = n > 0 ? '+' : '';
    return sign + n.toFixed(digits == null ? 2 : digits) + (suffix || '');
  }

  function clsChg(v) {
    var n = Number(v);
    if (!isFinite(n) || n === 0) return '';
    return n > 0 ? 'up' : 'down';
  }

  function zoneLabel(z) {
    if (z == null || z === '') return '—';
    if (typeof z === 'string') return z;
    if (typeof z === 'object') return z.label || z.key || z.zone || '—';
    return String(z);
  }

  function itemsOf(data) {
    return (data && data.items && typeof data.items === 'object') ? data.items : {};
  }

  function arrOf(v) {
    return Array.isArray(v) ? v : [];
  }

  function blocksText(blocks) {
    var list = arrOf(blocks);
    var parts = [];
    var i;
    for (i = 0; i < list.length; i++) {
      if (list[i] && list[i].text) parts.push(list[i].text);
    }
    return parts.join('；');
  }

  function indexDisplayName(it) {
    var name = (it && it.name) || (it && it.key) || '—';
    if (it && it.key === 'SOX' && String(name).indexOf('*') < 0) name += '*';
    return name;
  }

  function isBoardVisible() {
    var page = document.getElementById('page-us-board');
    if (!page || !page.classList.contains('page-active')) return false;
    if (typeof document.hidden === 'boolean' && document.hidden) return false;
    return page.offsetWidth > 0 || page.offsetHeight > 0;
  }

  function startPoll() {
    if (!_overviewTimer) {
      _overviewTimer = setInterval(function () {
        if (isBoardVisible()) loadBoard(false, false);
      }, OVERVIEW_POLL_MS);
    }
    var want = currentQuotePollMs();
    if (_quoteTimer && _quotePollMs !== want) {
      clearInterval(_quoteTimer);
      _quoteTimer = null;
    }
    if (!_quoteTimer) {
      _quotePollMs = want;
      _quoteTimer = setInterval(function () {
        if (isBoardVisible()) loadQuotes();
      }, _quotePollMs);
    }
  }

  function stopPoll() {
    if (_overviewTimer) {
      clearInterval(_overviewTimer);
      _overviewTimer = null;
    }
    if (_quoteTimer) {
      clearInterval(_quoteTimer);
      _quoteTimer = null;
    }
  }

  function syncPoll() {
    if (isBoardVisible()) startPoll();
    else stopPoll();
  }

  function bindVisibility() {
    if (!_visHandler) {
      _visHandler = function () { syncPoll(); };
      document.addEventListener('visibilitychange', _visHandler);
    }
    if (!_hashHandler) {
      _hashHandler = function () { syncPoll(); };
      window.addEventListener('hashchange', _hashHandler);
    }
    if (!_visObs) {
      var page = document.getElementById('page-us-board');
      if (page && window.MutationObserver) {
        _visObs = new MutationObserver(function () { syncPoll(); });
        _visObs.observe(page, { attributes: true, attributeFilter: ['class'] });
      }
    }
  }

  function unbindVisibility() {
    if (_visHandler) {
      document.removeEventListener('visibilitychange', _visHandler);
      _visHandler = null;
    }
    if (_hashHandler) {
      window.removeEventListener('hashchange', _hashHandler);
      _hashHandler = null;
    }
    if (_visObs) {
      _visObs.disconnect();
      _visObs = null;
    }
  }

  function ensureStyles() {
    if (document.getElementById('fd-us-board-style')) return;
    var style = document.createElement('style');
    style.id = 'fd-us-board-style';
    style.textContent = [
      '.fd-scope .us-board{display:flex;flex-direction:column;gap:14px}',
      '.fd-scope .us-board .up{color:var(--rise)!important}',
      '.fd-scope .us-board .down{color:var(--fall)!important}',
      '.fd-scope .us-board-ai{padding:14px 16px}',
      '.fd-scope .us-board-ai-head{display:flex;align-items:center;gap:8px;margin-bottom:8px}',
      '.fd-scope .us-board-ai-title{font-size:13px;font-weight:700;color:var(--text)}',
      '.fd-scope .us-board-ai-tag{display:inline-flex;align-items:center;padding:1px 7px;border-radius:999px;border:1px solid var(--border);font-size:11px;color:var(--text-muted)}',
      '.fd-scope .us-board-ai-body{font-size:14px;line-height:1.75;color:var(--text)}',
      '.fd-scope .us-board-ai-note{margin-top:8px;font-size:12px;color:var(--text-muted)}',
      '.fd-scope .us-board-idx-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px}',
      '.fd-scope .us-board-idx{padding:12px 12px 10px;min-width:0}',
      '.fd-scope .us-board-idx-name{display:flex;align-items:baseline;gap:6px;flex-wrap:wrap;font-size:12px;color:var(--text-muted)}',
      '.fd-scope .us-board-idx-name strong{font-size:13px;color:var(--text);font-weight:700}',
      '.fd-scope .us-board-idx-name em{font-style:normal;font-size:11px;color:var(--text-muted)}',
      '.fd-scope .us-board-idx-price{margin-top:4px;font-family:var(--font-serif);font-size:18px;font-weight:600;font-variant-numeric:tabular-nums}',
      '.fd-scope .us-board-idx-pct{margin-top:2px;font-size:22px;font-weight:700;line-height:1.15;font-variant-numeric:tabular-nums}',
      '.fd-scope .us-board-idx-sub{margin-top:6px;font-size:11px;color:var(--text-muted);font-variant-numeric:tabular-nums}',
      '.fd-scope .us-board-status{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}',
      '.fd-scope .us-board-kv{padding:10px 12px;min-width:0}',
      '.fd-scope .us-board-kv-k{font-size:12px;color:var(--text-muted)}',
      '.fd-scope .us-board-kv-v{margin-top:4px;font-size:18px;font-weight:700;font-variant-numeric:tabular-nums}',
      '.fd-scope .us-board-kv-s{margin-top:3px;font-size:11px;color:var(--text-muted);line-height:1.45}',
      '.fd-scope .us-board-sec{padding:12px 14px}',
      '.fd-scope .us-board-sec-title,.fd-scope .us-board-col-title{font-size:13px;font-weight:700;margin-bottom:10px}',
      '.fd-scope .us-board-sec-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(96px,1fr));gap:8px}',
      '.fd-scope .us-board-sec-item{padding:8px 8px 7px;border:1px solid var(--border);border-radius:var(--radius-sm);background:var(--bg-subtle);min-width:0}',
      '.fd-scope .us-board-sec-name{font-size:12px;color:var(--text-soft);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
      '.fd-scope .us-board-sec-pct{margin-top:2px;font-size:16px;font-weight:700;font-variant-numeric:tabular-nums}',
      '.fd-scope .us-board-sec-rel{margin-top:2px;font-size:11px;color:var(--text-muted);font-variant-numeric:tabular-nums}',
      '.fd-scope .us-board-two{display:grid;grid-template-columns:1fr 1fr;gap:12px}',
      '.fd-scope .us-board-col{padding:12px 14px;min-width:0}',
      '.fd-scope .us-board-stock{display:flex;align-items:baseline;justify-content:space-between;gap:10px;padding:6px 0;border-bottom:1px dashed var(--border-soft)}',
      '.fd-scope .us-board-stock:last-child{border-bottom:0}',
      '.fd-scope .us-board-stock-left{min-width:0}',
      '.fd-scope .us-board-stock-sym{font-weight:700;font-size:13px}',
      '.fd-scope .us-board-stock-name{margin-left:6px;font-size:12px;color:var(--text-muted)}',
      '.fd-scope .us-board-stock-right{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}',
      '.fd-scope .us-board-stock-px{font-size:12px;color:var(--text-soft)}',
      '.fd-scope .us-board-stock-pct{font-size:14px;font-weight:700}',
      '.fd-scope .us-board-rates{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px}',
      '.fd-scope .us-board-news{padding:12px 14px}',
      '.fd-scope .us-board-news-item{display:flex;justify-content:space-between;gap:12px;padding:7px 0;border-bottom:1px dashed var(--border-soft);cursor:default}',
      '.fd-scope .us-board-news-item:last-child{border-bottom:0}',
      '.fd-scope .us-board-news-title{font-size:13px;line-height:1.5;color:var(--text)}',
      '.fd-scope .us-board-news-time{flex:0 0 auto;font-size:12px;color:var(--text-muted);white-space:nowrap}',
      '.fd-scope .us-board-notes{padding:4px 2px 8px}',
      '.fd-scope .us-board-note{font-size:11px;color:var(--text-muted);line-height:1.6}',
      '.fd-scope .us-board-legal{margin-top:6px;font-size:12px;color:var(--text-muted)}',
      '@media (max-width:720px){.fd-scope .us-board-two{grid-template-columns:1fr}.fd-scope .us-board-idx-pct{font-size:20px}}',
    ].join('');
    document.head.appendChild(style);
  }

  function mmdd(v) {
    var s = String(v || '');
    if (s.length >= 10 && s.charAt(4) === '-') return s.slice(5, 10);
    if (s.length >= 8 && /^\d{8}/.test(s)) return s.slice(4, 6) + '-' + s.slice(6, 8);
    return s;
  }

  function renderMeta(data) {
    var meta = $('us-board-meta');
    if (!meta) return;
    if (!data) {
      meta.textContent = '加载中…';
      return;
    }
    var parts = [];
    if (data.market_open) {
      parts.push('行情实时');
      if (data.daily_as_of) parts.push('日线截至 ' + mmdd(data.daily_as_of));
    } else {
      if (data.us_trade_date) parts.push('数据日期 ' + data.us_trade_date);
      parts.push('已收盘');
      if (data.daily_as_of && data.daily_as_of !== data.us_trade_date) {
        parts.push('日线截至 ' + mmdd(data.daily_as_of));
      }
    }
    if (data.as_of) {
      var asOf = formatTime ? formatTime(data.as_of) : data.as_of;
      parts.push('刷新 ' + asOf);
    }
    parts.push('腾讯/Tushare/FRED/CBOE');
    if (data._cached) parts.push('缓存');
    meta.textContent = parts.join(' · ');
  }

  function renderAiCard(data, ai) {
    var summary = '';
    var fallback = false;
    var note = '';
    if (ai && ai.success !== false && ai.summary) {
      summary = String(ai.summary);
      fallback = !!ai.fallback;
      note = ai.note || '';
    } else {
      summary = blocksText(data && data.blocks);
      fallback = true;
      note = (ai && ai.note) || (summary ? '规则摘要（AI 回顾暂不可用）' : '');
    }
    if (!summary) {
      if (!_aiTried) summary = '市场回顾生成中…';
      else summary = '暂无市场回顾';
    }
    return el('div', { className: 'card us-board-ai' },
      el('div', { className: 'us-board-ai-head' },
        el('span', { className: 'us-board-ai-title' }, 'AI 市场回顾'),
        fallback ? el('span', { className: 'us-board-ai-tag' }, '规则摘要') : null
      ),
      el('div', { className: 'us-board-ai-body' }, summary),
      note ? el('div', { className: 'us-board-ai-note' }, note) : null
    );
  }

  function renderIndexCard(it) {
    var pct = it && it.change_pct;
    var nameEl = el('div', { className: 'us-board-idx-name' },
      el('strong', {}, indexDisplayName(it))
    );
    if (it && it.key === 'SOX') {
      nameEl.appendChild(el('em', {}, 'SMH 代理'));
    }
    return el('div', { className: 'card us-board-idx' },
      nameEl,
      el('div', { className: 'us-board-idx-price' }, fmtPrice(it && it.price)),
      el('div', { className: 'us-board-idx-pct ' + clsChg(pct) }, fmtPct(pct)),
      el('div', { className: 'us-board-idx-sub' },
        '5日 ' + fmtPct(it && it.pct_5d) + ' · 20日 ' + fmtPct(it && it.pct_20d)
      )
    );
  }

  function renderIndices(items) {
    var list = arrOf(items.indices);
    var grid = el('div', { className: 'us-board-idx-grid' });
    var i;
    if (!list.length) {
      grid.appendChild(el('div', { className: 'text-muted' }, '指数暂不可用'));
      return grid;
    }
    for (i = 0; i < list.length; i++) grid.appendChild(renderIndexCard(list[i] || {}));
    return grid;
  }

  function kvCard(label, value, sub, cls) {
    return el('div', { className: 'card us-board-kv' },
      el('div', { className: 'us-board-kv-k' }, label),
      el('div', { className: 'us-board-kv-v' + (cls ? ' ' + cls : '') }, value == null || value === '' ? '—' : String(value)),
      sub ? el('div', { className: 'us-board-kv-s' }, sub) : null
    );
  }

  function renderStatus(items) {
    var temp = items.temperature && typeof items.temperature === 'object' ? items.temperature : {};
    var vix = items.vix && typeof items.vix === 'object' ? items.vix : {};
    var pcr = items.pcr && typeof items.pcr === 'object' ? items.pcr : {};
    var rates = items.rates && typeof items.rates === 'object' ? items.rates : {};
    var tempVal = temp.available === false ? '—' : dash(temp.temperature, 0);
    var tempSub = [];
    if (temp.zone_label) tempSub.push(temp.zone_label);
    var sent = zoneLabel(temp.sentiment_zone);
    if (sent && sent !== '—') tempSub.push(sent);
    var vixVal = vix.available === false ? '—' : dash(vix.value, 2);
    var vixSub = [];
    if (vix.percentile_5y != null) vixSub.push('5年分位 ' + dash(vix.percentile_5y, 1) + '%');
    if (vix.zone) vixSub.push(zoneLabel(vix.zone));
    var dxySub = rates.dxy_date ? String(rates.dxy_date) : '';
    return el('div', { className: 'us-board-status' },
      kvCard('温度', tempVal === '—' ? '—' : tempVal + ' 分', tempSub.join(' · ') || '—'),
      kvCard('VIX', vixVal, vixSub.join(' · ') || '—'),
      kvCard('Put/Call', dash(pcr.pcr_ratio, 2), pcr.date ? String(pcr.date) : '—'),
      kvCard('美债10Y', rates.y10 == null ? '—' : dash(rates.y10, 2) + '%', rates.date ? String(rates.date) : '—'),
      kvCard('DXY', dash(rates.dxy, 2), dxySub || '—')
    );
  }

  function renderSectors(items) {
    var list = arrOf(items.sectors);
    var grid = el('div', { className: 'us-board-sec-grid' });
    var i, it, rel;
    if (!list.length) {
      grid.appendChild(el('div', { className: 'text-muted' }, '板块暂不可用'));
    } else {
      for (i = 0; i < list.length; i++) {
        it = list[i] || {};
        rel = it.rel_spx;
        grid.appendChild(el('div', { className: 'us-board-sec-item' },
          el('div', { className: 'us-board-sec-name' }, it.name || it.symbol || '—'),
          el('div', { className: 'us-board-sec-pct ' + clsChg(it.change_pct) }, fmtPct(it.change_pct)),
          el('div', { className: 'us-board-sec-rel ' + clsChg(rel) }, '相对标普 ' + fmtSigned(rel, 2))
        ));
      }
    }
    return el('div', { className: 'card us-board-sec' },
      el('div', { className: 'us-board-sec-title' }, '板块轮动'),
      grid
    );
  }

  function renderStockRow(it) {
    return el('div', { className: 'us-board-stock' },
      el('div', { className: 'us-board-stock-left' },
        el('span', { className: 'us-board-stock-sym' }, (it && it.symbol) || '—'),
        el('span', { className: 'us-board-stock-name' }, (it && it.name) || '')
      ),
      el('div', { className: 'us-board-stock-right' },
        el('div', { className: 'us-board-stock-px' }, fmtPrice(it && it.price)),
        el('div', { className: 'us-board-stock-pct ' + clsChg(it && it.change_pct) }, fmtPct(it && it.change_pct))
      )
    );
  }

  function renderStockCol(title, rows) {
    var list = arrOf(rows);
    var body = el('div', {});
    var i;
    if (!list.length) {
      body.appendChild(el('div', { className: 'text-muted' }, '暂无数据'));
    } else {
      for (i = 0; i < list.length; i++) body.appendChild(renderStockRow(list[i]));
    }
    return el('div', { className: 'card us-board-col' },
      el('div', { className: 'us-board-col-title' }, title),
      body
    );
  }

  function renderStocks(items) {
    var stocks = items.stocks && typeof items.stocks === 'object' ? items.stocks : {};
    return el('div', { className: 'us-board-two' },
      renderStockCol('领涨个股', stocks.gainers),
      renderStockCol('领跌个股', stocks.losers)
    );
  }

  function renderRates(items) {
    var rates = items.rates && typeof items.rates === 'object' ? items.rates : {};
    var grid = el('div', { className: 'us-board-rates' },
      kvCard('2Y', rates.y2 == null ? '—' : dash(rates.y2, 2) + '%'),
      kvCard('10Y', rates.y10 == null ? '—' : dash(rates.y10, 2) + '%'),
      kvCard('30Y', rates.y30 == null ? '—' : dash(rates.y30, 2) + '%'),
      kvCard('10Y-2Y', rates.spread_10_2 == null ? '—' : dash(rates.spread_10_2, 2) + 'pct', '', clsChg(rates.spread_10_2)),
      kvCard('TLT', fmtPct(rates.tlt_pct), '当日', clsChg(rates.tlt_pct)),
      kvCard('HYG', fmtPct(rates.hyg_pct), '当日', clsChg(rates.hyg_pct))
    );
    return el('div', { className: 'card us-board-sec' },
      el('div', { className: 'us-board-sec-title' }, '利率与美元'),
      grid
    );
  }

  function renderNews(items) {
    var list = arrOf(items.news).slice(0, NEWS_LIMIT);
    var body = el('div', {});
    var i, it;
    if (!list.length) {
      body.appendChild(el('div', { className: 'text-muted' }, '暂无快讯'));
    } else {
      for (i = 0; i < list.length; i++) {
        it = list[i] || {};
        body.appendChild(el('div', { className: 'us-board-news-item' },
          el('div', { className: 'us-board-news-title' }, it.title || '—'),
          el('div', { className: 'us-board-news-time' }, it.time || '')
        ));
      }
    }
    return el('div', { className: 'card us-board-news' },
      el('div', { className: 'us-board-sec-title' }, '美股快讯'),
      body
    );
  }

  function renderNotes(data) {
    var notes = arrOf(data && data.notes);
    var box = el('div', { className: 'us-board-notes' });
    var i;
    for (i = 0; i < notes.length; i++) {
      if (notes[i]) box.appendChild(el('div', { className: 'us-board-note' }, String(notes[i])));
    }
    box.appendChild(el('div', { className: 'us-board-legal' }, '数据仅供参考，不构成投资建议'));
    return box;
  }

  function quoteMap(resp) {
    var map = {};
    var list = arrOf(resp && resp.items);
    var i, it, sym;
    for (i = 0; i < list.length; i++) {
      it = list[i];
      sym = it && it.symbol;
      if (sym) map[sym] = it;
    }
    return map;
  }

  function buildLiveStocks(map) {
    var rows = [];
    var i, tsym, q, pct, price;
    for (i = 0; i < STOCK_POOL.length; i++) {
      tsym = STOCK_POOL[i];
      q = map[tsym];
      if (!q) continue;
      pct = Number(q.change_percent);
      price = Number(q.last);
      if (!isFinite(pct) || !isFinite(price)) continue;
      rows.push({
        symbol: tsym.slice(2),
        name: q.name || tsym.slice(2),
        price: price,
        change_pct: pct
      });
    }
    rows.sort(function (a, b) { return b.change_pct - a.change_pct; });
    return {
      gainers: rows.slice(0, 5),
      losers: rows.length >= 5 ? rows.slice(-5).reverse() : rows.slice().reverse()
    };
  }

  function applyLiveQuotes(data, quotesResp) {
    if (!data || !quotesResp) return data;
    var map = quoteMap(quotesResp);
    var items = itemsOf(data);
    var indices = arrOf(items.indices);
    var i, it, q, spxPct, sectors, tsym, rel;
    spxPct = null;
    for (i = 0; i < indices.length; i++) {
      it = indices[i];
      q = it && map[it.symbol];
      if (q) {
        if (q.last != null) it.price = q.last;
        if (q.change != null) it.change = q.change;
        if (q.change_percent != null) it.change_pct = q.change_percent;
      }
      if (it && it.key === 'SPX') spxPct = Number(it.change_pct);
    }
    sectors = arrOf(items.sectors);
    for (i = 0; i < sectors.length; i++) {
      it = sectors[i];
      tsym = it && it.symbol ? ('us' + it.symbol) : '';
      q = tsym ? map[tsym] : null;
      if (!q) continue;
      if (q.last != null) it.price = q.last;
      if (q.change_percent != null) it.change_pct = q.change_percent;
      if (isFinite(spxPct) && q.change_percent != null) {
        rel = Number(q.change_percent) - spxPct;
        it.rel_spx = Math.round(rel * 100) / 100;
      }
    }
    var liveStocks = buildLiveStocks(map);
    if (liveStocks.gainers && liveStocks.gainers.length) items.stocks = liveStocks;
    if (items.rates) {
      if (map.usTLT && map.usTLT.change_percent != null) items.rates.tlt_pct = map.usTLT.change_percent;
      if (map.usHYG && map.usHYG.change_percent != null) items.rates.hyg_pct = map.usHYG.change_percent;
    }
    return data;
  }

  function mergedOverview() {
    if (!_overview) return null;
    if (!_liveQuotes) return _overview;
    return applyLiveQuotes(_overview, _liveQuotes);
  }

  function fillSlot(id, node) {
    var slot = document.getElementById(id);
    if (!slot) return;
    slot.innerHTML = '';
    if (node) slot.appendChild(node);
  }

  function renderBoard(root, data, ai, quoteOnly) {
    var items = itemsOf(data);
    renderMeta(data);
    if (!root.querySelector('.us-board')) {
      root.innerHTML = '';
      root.appendChild(el('div', { className: 'us-board' },
        el('div', { id: 'us-board-ai-slot' }),
        el('div', { id: 'us-board-idx-slot' }),
        el('div', { id: 'us-board-status-slot' }),
        el('div', { id: 'us-board-sec-slot' }),
        el('div', { id: 'us-board-stk-slot' }),
        el('div', { id: 'us-board-rates-slot' }),
        el('div', { id: 'us-board-news-slot' }),
        el('div', { id: 'us-board-notes-slot' })
      ));
    }
    if (!quoteOnly) {
      fillSlot('us-board-ai-slot', renderAiCard(data, ai));
      fillSlot('us-board-status-slot', renderStatus(items));
      fillSlot('us-board-news-slot', renderNews(items));
      fillSlot('us-board-notes-slot', renderNotes(data));
    }
    fillSlot('us-board-idx-slot', renderIndices(items));
    fillSlot('us-board-sec-slot', renderSectors(items));
    fillSlot('us-board-stk-slot', renderStocks(items));
    fillSlot('us-board-rates-slot', renderRates(items));
  }

  async function loadBoard(withAi, showSpin) {
    var root = $('us-board-root');
    if (!root) return;
    var seq = ++_loadSeq;
    if (showSpin) {
      if (!_overview) showLoading(root);
      else {
        var spinningMeta = $('us-board-meta');
        if (spinningMeta) spinningMeta.textContent = '刷新中…';
      }
    }
    var ovP = api('composite/us-market-board/overview', { timeoutMs: API_TIMEOUT });
    var aiP = withAi ? api('composite/us-market-board/ai-summary', { timeoutMs: API_TIMEOUT }) : null;
    try {
      var ov = await ovP;
      if (seq !== _loadSeq) return;
      if (!ov || ov.success === false) {
        renderMeta(ov);
        if (!_overview) {
          showError(root, '总览暂不可用：' + ((ov && (ov.error || ov.detail)) || '上游失败'));
        }
        return;
      }
      _overview = ov;
      renderBoard(root, mergedOverview(), _aiSummary, false);
    } catch (err) {
      if (seq !== _loadSeq) return;
      console.error('[us-board] overview error:', err);
      if (!_overview) {
        var meta = $('us-board-meta');
        if (meta) meta.textContent = '查询失败';
        showError(root, '加载失败：' + ((err && err.message) || '请稍后重试'));
      }
      return;
    }

    if (aiP) {
      try {
        var ai = await aiP;
        if (seq !== _loadSeq) return;
        _aiTried = true;
        _aiSummary = ai;
        renderBoard(root, mergedOverview(), _aiSummary, false);
      } catch (err) {
        if (seq !== _loadSeq) return;
        console.error('[us-board] ai-summary error:', err);
        _aiTried = true;
        _aiSummary = { success: false, note: 'AI 回顾加载失败，已改用规则摘要' };
        renderBoard(root, mergedOverview(), _aiSummary, false);
      }
    }
    syncPoll();
  }

  async function loadQuotes() {
    var root = $('us-board-root');
    if (!root || !_overview) return;
    var seq = ++_quoteSeq;
    try {
      var resp = await api('realtime/quotes?symbols=' + QUOTE_SYMBOLS, { timeoutMs: QUOTE_TIMEOUT });
      if (seq !== _quoteSeq) return;
      if (!resp || !arrOf(resp.items).length) return;
      _liveQuotes = resp;
      renderBoard(root, mergedOverview(), _aiSummary, true);
    } catch (err) {
      if (seq !== _quoteSeq) return;
      console.error('[us-board] quotes error:', err);
    }
  }

  function bindRefresh() {
    var btn = $('us-board-refresh-btn');
    if (btn && !btn.dataset.bound) {
      btn.addEventListener('click', function () {
        loadBoard(true, true);
      });
      btn.dataset.bound = '1';
    }
  }

  function init() {
    ensureStyles();
    bindRefresh();
    bindVisibility();
    var meta = $('us-board-meta');
    if (meta && !_overview) meta.textContent = '加载中…';
    loadBoard(true, true);
    return function cleanupUsBoard() {
      stopPoll();
      unbindVisibility();
    };
  }

  FD.registerPage('us-board', init);
})();
