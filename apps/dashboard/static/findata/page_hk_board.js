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

  var POLL_MS = 60000;
  var API_TIMEOUT = 30000;

  var _pollTimer = null;
  var _visHandler = null;
  var _hashHandler = null;
  var _visObs = null;
  var _loadSeq = 0;
  var _overview = null;
  var _aiSummary = null;
  var _aiTried = false;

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
    if (_pollTimer) return;
    _pollTimer = setInterval(function () {
      if (isBoardVisible()) loadBoard(false, false);
    }, POLL_MS);
  }

  function stopPoll() {
    if (_pollTimer) {
      clearInterval(_pollTimer);
      _pollTimer = null;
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

  function renderMeta(data) {
    var meta = $('hk-board-meta');
    if (!meta) return;
    if (!data) {
      meta.textContent = '加载中…';
      return;
    }
    var parts = [];
    if (data.hk_trade_date) parts.push('数据日期 ' + data.hk_trade_date);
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

  function renderBoard(root, data, ai) {
    var items = itemsOf(data);
    renderMeta(data);
    root.innerHTML = '';
    root.appendChild(el('div', { className: 'hk-board' },
      renderAiCard(data, ai),
      renderIndices(items),
      renderStatus(items),
      renderSectors(items),
      renderStocks(items),
      renderNews(items),
      renderNotes(data)
    ));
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
      renderBoard(root, _overview, _aiSummary);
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
        renderBoard(root, _overview, _aiSummary);
      } catch (err) {
        if (seq !== _loadSeq) return;
        console.error('[hk-board] ai-summary error:', err);
        _aiTried = true;
        _aiSummary = { success: false, note: 'AI 回顾加载失败，已改用规则摘要' };
        renderBoard(root, _overview, _aiSummary);
      }
    }
    syncPoll();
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
