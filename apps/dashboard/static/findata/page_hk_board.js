/**
 * fin-data 港股市场全貌看板
 * 后端：/api/v1/composite/hk-market-board/overview | ai-summary
 * 模式：IIFE + FD.registerPage('hk-board', init)，原生 ES5 风格（var / function / async）
 * 色标：涨红跌绿（up / down，A 股习惯）
 * 港股特性：南向资金（港股通净买入）、VHSI 波幅、板块为成分股均值代理、无涨跌幅限制提示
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

  var QUOTE_INDEX = [
    { key: 'HSI', symbol: 'hkHSI', name: '恒生指数' },
    { key: 'HSTECH', symbol: 'hkHSTECH', name: '恒生科技' },
    { key: 'HSCEI', symbol: 'hkHSCEI', name: '国企指数' }
  ];
  var QUOTE_VHSI = 'hkVHSI';
  var QUOTE_USDHKD = 'whUSDHKD';
  var SECTOR_POOL = {
    '科技': ['hk00700', 'hk09988', 'hk03690', 'hk01810', 'hk09618', 'hk01024'],
    '金融': ['hk00005', 'hk01299', 'hk00939', 'hk02318', 'hk00388'],
    '能源': ['hk00883', 'hk00857', 'hk00386'],
    '医药': ['hk02269', 'hk01093', 'hk06160'],
    '消费': ['hk02020', 'hk02331', 'hk09633'],
    '地产': ['hk00016', 'hk00012', 'hk01109'],
    '电信公用': ['hk00941', 'hk00728', 'hk00002']
  };
  var STOCK_POOL = [
    'hk00700', 'hk09988', 'hk03690', 'hk01810', 'hk09618', 'hk01024',
    'hk00005', 'hk01299', 'hk00939', 'hk02318', 'hk00388',
    'hk00883', 'hk00857', 'hk00386', 'hk02269', 'hk01093', 'hk06160',
    'hk02020', 'hk02331', 'hk09633', 'hk00016', 'hk00012', 'hk01109',
    'hk00941', 'hk00728', 'hk00002', 'hk09999', 'hk09626', 'hk09888'
  ];

  var _overviewTimer = null;
  var _quoteTimer = null;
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
    var seen = {};
    var out = [];
    function add(sym) {
      if (!sym || seen[sym]) return;
      seen[sym] = 1;
      out.push(sym);
    }
    var i, name, members;
    for (i = 0; i < QUOTE_INDEX.length; i++) add(QUOTE_INDEX[i].symbol);
    add(QUOTE_VHSI);
    add(QUOTE_USDHKD);
    for (name in SECTOR_POOL) {
      if (!Object.prototype.hasOwnProperty.call(SECTOR_POOL, name)) continue;
      members = SECTOR_POOL[name];
      for (i = 0; i < members.length; i++) add(members[i]);
    }
    for (i = 0; i < STOCK_POOL.length; i++) add(STOCK_POOL[i]);
    return out;
  }

  var QUOTE_SYMBOLS = quoteSymbolList().join(',');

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

  function itemsOf(data) {
    return (data && data.items && typeof data.items === 'object') ? data.items : {};
  }

  function arrOf(v) {
    return Array.isArray(v) ? v : [];
  }

  function blocksText(blocks) {
    var list = arrOf(blocks);
    return list.map(function (b) { return b.text || ''; }).filter(Boolean).join('；');
  }

  function isBoardVisible() {
    var page = document.getElementById('page-hk-board');
    if (!page) return false;
    if (page.classList.contains('page-active') || !document.querySelector('.page.page-active')) return true;
    return document.visibilityState === 'visible';
  }

  function startPoll() {
    if (!_overviewTimer) {
      _overviewTimer = setInterval(function () {
        if (isBoardVisible()) loadBoard(false, false);
      }, OVERVIEW_POLL_MS);
    }
    if (!_quoteTimer) {
      _quoteTimer = setInterval(function () {
        if (isBoardVisible()) loadQuotes();
      }, QUOTE_POLL_MS);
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
    if (_visHandler) return;
    _visHandler = function () { syncPoll(); };
    _hashHandler = function () { syncPoll(); };
    document.addEventListener('visibilitychange', _visHandler);
    window.addEventListener('hashchange', _hashHandler);
    var page = document.getElementById('page-hk-board');
    if (page && typeof MutationObserver === 'function') {
      _visObs = new MutationObserver(function () { syncPoll(); });
      _visObs.observe(page, { attributes: true, attributeFilter: ['class'] });
    }
  }

  function unbindVisibility() {
    if (_visHandler) document.removeEventListener('visibilitychange', _visHandler);
    if (_hashHandler) window.removeEventListener('hashchange', _hashHandler);
    if (_visObs) { _visObs.disconnect(); _visObs = null; }
    _visHandler = null;
    _hashHandler = null;
  }

  function ensureStyles() {
    if (document.getElementById('hk-board-styles')) return;
    var style = document.createElement('style');
    style.id = 'hk-board-styles';
    style.textContent = [
      '.fd-scope .hk-board{display:flex;flex-direction:column;gap:16px}',
      '.fd-scope .hk-board-ai{border-top:3px solid var(--accent)}',
      '.fd-scope .hk-board-ai-head{display:flex;align-items:center;gap:10px;margin-bottom:8px}',
      '.fd-scope .hk-board-ai-title{font-size:13px;font-weight:700;color:var(--accent-hover)}',
      '.fd-scope .hk-board-ai-tag{font-size:11px;color:var(--text-muted);border:1px solid var(--border);border-radius:999px;padding:1px 8px}',
      '.fd-scope .hk-board-ai-body{line-height:1.8;color:var(--text);font-size:13.5px}',
      '.fd-scope .hk-board-ai-note{margin-top:6px;font-size:11px;color:var(--text-muted)}',
      '.fd-scope .hk-board-idx-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}',
      '.fd-scope .hk-board-idx{display:flex;flex-direction:column;gap:6px;min-width:0}',
      '.fd-scope .hk-board-idx-name{display:flex;align-items:center;gap:6px;font-size:13px;color:var(--text-soft)}',
      '.fd-scope .hk-board-idx-name em{font-style:normal;font-size:11px;color:var(--text-muted);border:1px solid var(--border);border-radius:999px;padding:0 6px}',
      '.fd-scope .hk-board-idx-price{font-size:24px;font-weight:700;font-variant-numeric:tabular-nums}',
      '.fd-scope .hk-board-idx-pct{font-size:14px;font-weight:700;font-variant-numeric:tabular-nums}',
      '.fd-scope .hk-board-idx-sub{font-size:11px;color:var(--text-muted)}',
      '.fd-scope .hk-board-status-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}',
      '.fd-scope .hk-board-kv{display:flex;flex-direction:column;gap:4px;min-width:0}',
      '.fd-scope .hk-board-kv-k{font-size:12px;color:var(--text-soft)}',
      '.fd-scope .hk-board-kv-v{font-size:20px;font-weight:700;font-variant-numeric:tabular-nums;line-height:1.3}',
      '.fd-scope .hk-board-kv-s{font-size:11px;color:var(--text-muted);line-height:1.5}',
      '.fd-scope .hk-board-sb{grid-column:span 2}',
      '.fd-scope .hk-board-sb-bars{display:flex;align-items:flex-end;gap:6px;height:52px;margin-top:6px}',
      '.fd-scope .hk-board-sb-bar{flex:1;display:flex;flex-direction:column;justify-content:flex-end;gap:2px;min-width:0}',
      '.fd-scope .hk-board-sb-bar i{display:block;border-radius:3px 3px 0 0}',
      '.fd-scope .hk-board-sb-bar span{font-size:10px;color:var(--text-muted);text-align:center;white-space:nowrap;overflow:hidden}',
      '.fd-scope .hk-board-sb-top{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:10px}',
      '.fd-scope .hk-board-sb-col{display:flex;flex-direction:column;gap:5px;min-width:0}',
      '.fd-scope .hk-board-sb-col h5{margin:0;font-size:12px;color:var(--text-soft)}',
      '.fd-scope .hk-board-sb-row{display:flex;justify-content:space-between;gap:8px;font-size:12.5px;min-width:0}',
      '.fd-scope .hk-board-sb-row b{font-variant-numeric:tabular-nums}',
      '.fd-scope .hk-board-sector-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px}',
      '.fd-scope .hk-board-sector{display:flex;flex-direction:column;gap:4px;padding:10px;border:1px solid var(--border);border-radius:var(--radius-sm);background:var(--bg-subtle);min-width:0}',
      '.fd-scope .hk-board-sector .n{font-size:12px;color:var(--text-soft)}',
      '.fd-scope .hk-board-sector .p{font-size:15px;font-weight:700;font-variant-numeric:tabular-nums}',
      '.fd-scope .hk-board-stock-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px}',
      '.fd-scope .hk-board-stock-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px}',
      '.fd-scope .hk-board-stock-head h4{margin:0;font-size:13px;font-weight:700}',
      '.fd-scope .hk-board-stock-row{display:flex;justify-content:space-between;gap:10px;padding:7px 0;border-bottom:1px dashed var(--border);font-size:12.5px;min-width:0}',
      '.fd-scope .hk-board-stock-row:last-child{border-bottom:0}',
      '.fd-scope .hk-board-stock-row .nm{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.fd-scope .hk-board-stock-row .nm small{color:var(--text-muted);margin-left:4px}',
      '.fd-scope .hk-board-stock-row .pr{color:var(--text-soft);font-variant-numeric:tabular-nums}',
      '.fd-scope .hk-board-stock-row .pc{font-weight:700;font-variant-numeric:tabular-nums;min-width:76px;text-align:right}',
      '.fd-scope .hk-board-news{display:flex;flex-direction:column;gap:8px}',
      '.fd-scope .hk-board-news-item{padding:8px 0;border-bottom:1px dashed var(--border)}',
      '.fd-scope .hk-board-news-item:last-child{border-bottom:0}',
      '.fd-scope .hk-board-news-item .t{font-size:13px;line-height:1.55}',
      '.fd-scope .hk-board-news-item .s{font-size:12px;color:var(--text-muted);margin-top:2px;line-height:1.6}',
      '.fd-scope .hk-board-news-item .tm{font-size:11px;color:var(--text-muted);margin-top:2px}',
      '.fd-scope .hk-board-notes{font-size:11px;color:var(--text-muted);line-height:1.7}',
      '.fd-scope .hk-board-notes li{margin-left:14px}',
      '.fd-scope .hk-board-card-title{display:flex;align-items:center;gap:8px;margin-bottom:10px}',
      '.fd-scope .hk-board-card-title h4{margin:0;font-size:13.5px;font-weight:700}',
      '.fd-scope .hk-board-card-title span{font-size:11px;color:var(--text-muted)}',
      '.fd-scope .up{color:var(--up,#F5222D)}',
      '.fd-scope .down{color:var(--down,#389E0D)}',
      '@media (max-width:900px){.fd-scope .hk-board-sb{grid-column:span 1}.fd-scope .hk-board-sb-top{grid-template-columns:1fr}}',
    ].join('\n');
    document.head.appendChild(style);
  }

  function mmdd(v) {
    var s = String(v || '');
    if (s.length >= 10 && s.charAt(4) === '-') return s.slice(5, 10);
    if (s.length >= 8 && /^\d{8}/.test(s)) return s.slice(4, 6) + '-' + s.slice(6, 8);
    return s;
  }

  function renderMeta(data) {
    var meta = $('hk-board-meta');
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
      if (data.hk_trade_date) parts.push('数据日期 ' + data.hk_trade_date);
      if (data.daily_as_of && data.daily_as_of !== data.hk_trade_date) {
        parts.push('日线截至 ' + mmdd(data.daily_as_of));
      }
    }
    if (data.as_of) {
      var asOf = formatTime ? formatTime(data.as_of) : data.as_of;
      parts.push('刷新 ' + asOf);
    }
    parts.push('腾讯/Tushare/FRED');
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
    return el('div', { className: 'card hk-board-ai' },
      el('div', { className: 'hk-board-ai-head' },
        el('span', { className: 'hk-board-ai-title' }, 'AI 今日港股回顾'),
        fallback ? el('span', { className: 'hk-board-ai-tag' }, '规则摘要') : null
      ),
      el('div', { className: 'hk-board-ai-body' }, summary),
      note ? el('div', { className: 'hk-board-ai-note' }, note) : null
    );
  }

  function renderIndexCard(it) {
    var pct = it && it.change_pct;
    return el('div', { className: 'card hk-board-idx' },
      el('div', { className: 'hk-board-idx-name' },
        el('strong', {}, (it && it.name) || '—'),
        (it && it.key === 'HSTECH') ? el('em', {}, '科技') : null
      ),
      el('div', { className: 'hk-board-idx-price' }, fmtPrice(it && it.price)),
      el('div', { className: 'hk-board-idx-pct ' + clsChg(pct) }, fmtPct(pct)),
      el('div', { className: 'hk-board-idx-sub' },
        '5日 ' + fmtPct(it && it.pct_5d) + ' · 20日 ' + fmtPct(it && it.pct_20d) +
        ((it && it.pct_5d == null) ? ' · 仅当日' : '')
      )
    );
  }

  function renderIndices(items) {
    var list = arrOf(items.indices);
    var grid = el('div', { className: 'hk-board-idx-grid' });
    var i;
    if (!list.length) {
      grid.appendChild(el('div', { className: 'text-muted' }, '指数暂不可用'));
      return grid;
    }
    for (i = 0; i < list.length; i++) grid.appendChild(renderIndexCard(list[i] || {}));
    return grid;
  }

  function kvCard(label, value, sub, cls) {
    return el('div', { className: 'card hk-board-kv' },
      el('div', { className: 'hk-board-kv-k' }, label),
      el('div', { className: 'hk-board-kv-v' + (cls ? ' ' + cls : '') }, value == null || value === '' ? '—' : String(value)),
      sub ? el('div', { className: 'hk-board-kv-s' }, sub) : null
    );
  }

  function renderSouthboundBars(sb) {
    var hist = arrOf(sb.history).slice(-6);
    var maxAbs = 1;
    hist.forEach(function (h) {
      var a = Math.abs(Number(h.net) || 0);
      if (a > maxAbs) maxAbs = a;
    });
    var wrap = el('div', { className: 'hk-board-sb-bars' });
    hist.forEach(function (h) {
      var net = Number(h.net) || 0;
      var hgt = Math.max(6, Math.round(Math.abs(net) / maxAbs * 42));
      var bar = el('div', { className: 'hk-board-sb-bar' },
        el('i', { style: 'height:' + hgt + 'px;background:' + (net >= 0 ? 'var(--up,#F5222D)' : 'var(--down,#389E0D)') }),
        el('span', {}, String(h.date || '').slice(5))
      );
      bar.title = (h.date || '') + ' 净' + (net >= 0 ? '买入' : '卖出') + ' ' + Math.abs(net).toFixed(1) + ' 亿';
      wrap.appendChild(bar);
    });
    return wrap;
  }

  function renderSouthbound(items) {
    var sb = items.southbound && typeof items.southbound === 'object' ? items.southbound : {};
    if (!sb.available) {
      return kvCard('南向资金', '—', '港股通数据暂不可用');
    }
    var net = Number(sb.net_amount);
    var top = sb.top10 || {};
    var buys = arrOf(top.buy_top);
    var sells = arrOf(top.sell_top);
    var buyBox = el('div', { className: 'hk-board-sb-col' }, el('h5', {}, '十大成交 · 净买入'));
    var sellBox = el('div', { className: 'hk-board-sb-col' }, el('h5', {}, '十大成交 · 净卖出'));
    if (buys.length) {
      for (var i = 0; i < buys.length; i++) {
        var r = buys[i];
        buyBox.appendChild(el('div', { className: 'hk-board-sb-row' },
          el('b', {}, r.name || r.ts_code),
          el('span', { className: 'up' }, fmtSigned(r.net, 1, ' 亿'))
        ));
      }
    } else {
      buyBox.appendChild(el('div', { className: 'text-muted' }, '暂无数据'));
    }
    if (sells.length) {
      for (var j = 0; j < sells.length; j++) {
        var s = sells[j];
        sellBox.appendChild(el('div', { className: 'hk-board-sb-row' },
          el('b', {}, s.name || s.ts_code),
          el('span', { className: 'down' }, fmtSigned(s.net, 1, ' 亿'))
        ));
      }
    } else {
      sellBox.appendChild(el('div', { className: 'text-muted' }, '暂无数据'));
    }
    return el('div', { className: 'card hk-board-kv hk-board-sb' },
      el('div', { className: 'hk-board-card-title' },
        el('h4', {}, '南向资金（港股通）'),
        el('span', {}, (sb.trade_date || '') + ' · ' + (sb.source || ''))
      ),
      el('div', { className: 'hk-board-kv-v ' + clsChg(net) },
        fmtSigned(net, 1, ' 亿港元') + (net >= 0 ? '（净买入）' : '（净卖出）')
      ),
      el('div', { className: 'hk-board-kv-s' },
        '买入 ' + dash(sb.buy_amount, 1) + ' 亿 · 卖出 ' + dash(sb.sell_amount, 1) + ' 亿'
      ),
      renderSouthboundBars(sb),
      el('div', { className: 'hk-board-sb-top' }, buyBox, sellBox)
    );
  }

  function renderStatus(items) {
    var sent = items.sentiment && typeof items.sentiment === 'object' ? items.sentiment : {};
    var rates = items.rates && typeof items.rates === 'object' ? items.rates : {};
    var grid = el('div', { className: 'hk-board-status-grid' },
      renderSouthbound(items),
      kvCard('情绪温度', sent.available ? sent.score + ' / 100' : '—',
        sent.available ? (sent.zone || '') + ' · VHSI ' + dash(sent.vhsi, 1) : '暂不可用',
        sent.available ? clsChg((Number(sent.score) || 0) - 50) : ''),
      kvCard('VHSI 恒指波幅', dash(sent.vhsi, 2),
        (sent.vhsi != null && Number(sent.vhsi) < 20) ? '低位 · 情绪稳定' : (sent.vhsi != null && Number(sent.vhsi) >= 25) ? '偏高 · 谨慎' : '中性',
        clsChg(20 - (Number(sent.vhsi) || 20))),
      kvCard('美元兑港币', dash(rates.usd_hkd, 4),
        '联系汇率 7.75–7.85 区间' + (rates.usd_hkd != null && Number(rates.usd_hkd) > 7.85 ? ' · 强方附近' : ''),
        clsChg((Number(rates.usd_hkd) || 7.85) - 7.85)),
      kvCard('美债 10Y', rates.us10y != null ? rates.us10y.toFixed(2) + '%' : '—',
        (rates.us10y_date || '') + ' · ' + ((rates.us10y != null && Number(rates.us10y) >= 4.5) ? '高位压制估值' : '中性区间'),
        clsChg((Number(rates.us10y) || 4.5) - 4.5)),
      kvCard('美元指数 DXY', rates.dxy != null ? rates.dxy.toFixed(1) : '—',
        (rates.dxy_date || '') + ' · 滞后数据')
    );
    return grid;
  }

  function renderSectors(items) {
    var list = arrOf(items.sectors);
    var wrap = el('div', { className: 'card' },
      el('div', { className: 'hk-board-card-title' },
        el('h4', {}, '板块轮动'),
        el('span', {}, '成分股涨跌幅均值代理，非官方行业指数')
      ),
      el('div', { className: 'hk-board-sector-grid' })
    );
    var grid = wrap.querySelector('.hk-board-sector-grid');
    if (!list.length) {
      grid.appendChild(el('div', { className: 'text-muted' }, '板块数据暂不可用'));
      return wrap;
    }
    list.forEach(function (s) {
      var pct = s.change_pct;
      grid.appendChild(el('div', { className: 'hk-board-sector' },
        el('div', { className: 'n' }, s.name),
        el('div', { className: 'p ' + clsChg(pct) }, fmtPct(pct))
      ));
    });
    return wrap;
  }

  function renderStockRow(it) {
    return el('div', { className: 'hk-board-stock-row' },
      el('span', { className: 'nm' }, it.name || it.symbol,
        el('small', {}, it.symbol || '')),
      el('span', { className: 'pr' }, fmtPrice(it.price)),
      el('span', { className: 'pc ' + clsChg(it.change_pct) }, fmtPct(it.change_pct))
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
    return el('div', { className: 'card' },
      el('div', { className: 'hk-board-stock-head' }, el('h4', {}, title)),
      body
    );
  }

  function renderStocks(items) {
    var st = items.stocks && typeof items.stocks === 'object' ? items.stocks : {};
    return el('div', { className: 'hk-board-stock-grid' },
      renderStockCol('领涨', arrOf(st.gainers)),
      renderStockCol('领跌', arrOf(st.losers))
    );
  }

  function renderNews(items) {
    var list = arrOf(items.news);
    var wrap = el('div', { className: 'card' },
      el('div', { className: 'hk-board-card-title' },
        el('h4', {}, '港股快讯'),
        el('span', {}, '东财 7×24 快讯过滤')
      ),
      el('div', { className: 'hk-board-news' })
    );
    var box = wrap.querySelector('.hk-board-news');
    if (!list.length) {
      box.appendChild(el('div', { className: 'text-muted' }, '暂无相关快讯'));
      return wrap;
    }
    for (var i = 0; i < list.length; i++) {
      var n = list[i];
      box.appendChild(el('div', { className: 'hk-board-news-item' },
        el('div', { className: 't' }, n.title),
        n.summary ? el('div', { className: 's' }, n.summary) : null,
        el('div', { className: 'tm' }, n.time || '')
      ));
    }
    return wrap;
  }

  function renderNotes(data) {
    var notes = arrOf(data && data.notes);
    if (!notes.length) return null;
    var list = el('ul', {});
    for (var i = 0; i < notes.length; i++) list.appendChild(el('li', {}, notes[i]));
    return el('div', { className: 'hk-board-notes' },
      el('strong', {}, '数据说明'),
      list
    );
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

  function buildLiveSectors(map) {
    var out = [];
    var name, members, i, pcts, total, q, pct;
    for (name in SECTOR_POOL) {
      if (!Object.prototype.hasOwnProperty.call(SECTOR_POOL, name)) continue;
      members = SECTOR_POOL[name];
      pcts = [];
      total = 0;
      for (i = 0; i < members.length; i++) {
        q = map[members[i]];
        pct = q ? Number(q.change_percent) : NaN;
        if (isFinite(pct)) {
          pcts.push(pct);
          total += pct;
        }
      }
      out.push({
        name: name,
        change_pct: pcts.length ? Math.round(total / pcts.length * 100) / 100 : null,
        member_count: pcts.length || members.length,
        avg: pcts.length ? true : null
      });
    }
    return out;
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
    var i, it, q;
    for (i = 0; i < indices.length; i++) {
      it = indices[i];
      q = it && map[it.symbol];
      if (!q) continue;
      if (q.last != null) it.price = q.last;
      if (q.change != null) it.change = q.change;
      if (q.change_percent != null) it.change_pct = q.change_percent;
    }
    var liveSectors = buildLiveSectors(map);
    var liveStocks = buildLiveStocks(map);
    if (liveSectors.some(function (s) { return s.change_pct != null; })) items.sectors = liveSectors;
    if (liveStocks.gainers && liveStocks.gainers.length) items.stocks = liveStocks;
    if (items.sentiment && map[QUOTE_VHSI] && map[QUOTE_VHSI].last != null) {
      items.sentiment.vhsi = map[QUOTE_VHSI].last;
    }
    if (items.rates && map[QUOTE_USDHKD] && map[QUOTE_USDHKD].last != null) {
      items.rates.usd_hkd = map[QUOTE_USDHKD].last;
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
    if (!root.querySelector('.hk-board')) {
      root.innerHTML = '';
      root.appendChild(el('div', { className: 'hk-board' },
        el('div', { id: 'hk-board-ai-slot' }),
        el('div', { id: 'hk-board-idx-slot' }),
        el('div', { id: 'hk-board-status-slot' }),
        el('div', { id: 'hk-board-sec-slot' }),
        el('div', { id: 'hk-board-stk-slot' }),
        el('div', { id: 'hk-board-news-slot' }),
        el('div', { id: 'hk-board-notes-slot' })
      ));
    }
    if (!quoteOnly) {
      fillSlot('hk-board-ai-slot', renderAiCard(data, ai));
      fillSlot('hk-board-news-slot', renderNews(items));
      fillSlot('hk-board-notes-slot', renderNotes(data));
    }
    fillSlot('hk-board-idx-slot', renderIndices(items));
    fillSlot('hk-board-status-slot', renderStatus(items));
    fillSlot('hk-board-sec-slot', renderSectors(items));
    fillSlot('hk-board-stk-slot', renderStocks(items));
  }

  async function loadBoard(withAi, showSpin) {
    var root = $('hk-board-root');
    if (!root) return;
    var seq = ++_loadSeq;
    if (showSpin) {
      if (!_overview) showLoading(root);
      else {
        var spinningMeta = $('hk-board-meta');
        if (spinningMeta) spinningMeta.textContent = '刷新中…';
      }
    }
    var ovP = api('composite/hk-market-board/overview', { timeoutMs: API_TIMEOUT });
    var aiP = withAi ? api('composite/hk-market-board/ai-summary', { timeoutMs: API_TIMEOUT }) : null;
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
      console.error('[hk-board] overview error:', err);
      if (!_overview) {
        var meta = $('hk-board-meta');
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
        console.error('[hk-board] ai-summary error:', err);
        _aiTried = true;
        _aiSummary = { success: false, note: 'AI 回顾加载失败，已改用规则摘要' };
        renderBoard(root, mergedOverview(), _aiSummary, false);
      }
    }
    syncPoll();
  }

  async function loadQuotes() {
    var root = $('hk-board-root');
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
      console.error('[hk-board] quotes error:', err);
    }
  }

  function bindRefresh() {
    var btn = $('hk-board-refresh-btn');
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
    var meta = $('hk-board-meta');
    if (meta && !_overview) meta.textContent = '加载中…';
    loadBoard(true, true);
    return function cleanupHkBoard() {
      stopPoll();
      unbindVisibility();
    };
  }

  FD.registerPage('hk-board', init);
})();
