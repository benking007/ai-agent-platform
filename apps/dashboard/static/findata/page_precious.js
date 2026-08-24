/**
 * fin-data 贵金属行情页（实时查询）
 * 后端：/api/v1/realtime/precious-metals（服务端 60s 短缓存）
 * 数据源：黄金价格网 res.huangjinjiage.com.cn/jin.js
 *
 * 特性
 * - 活跃时段（工作日 9:00–次日 3:00）60s 自动刷新；document.hidden / 切走暂停
 * - 顶栏数据时间 + 「自动刷新中」徽标；自动刷新失败静默
 * - 价格变化时给卡片加红/绿闪烁背景（A 股习惯：红涨绿跌）
 */

(function () {
  var FD = window.FD;
  var $ = FD.$, el = FD.el, api = FD.api;
  var formatTime = FD.formatTime;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;

  var POLL_MS = 60000;                  // 盘中 60s 轮询，对齐服务端短缓存
  var _pollTimer = null;
  var _pollVisHandler = null;
  var _pollHashHandler = null;
  var _loading = false;
  var _lastPrices = {};                 // { product_key: last_price }  用于比对触发闪烁
  var _moveBasePrices = {};             // 60 秒前价格快照，用于 ≥0.5% 异动归因
  var _moveBaseAt = 0;
  var _moveAlertAt = {};                // { up|down: ts } 同向 10 分钟防抖
  var _moveBarTimer = null;
  var _moveAttrSeq = 0;
  var _cardByKey = {};                  // { product_key: DOM }        复用卡片避免闪烁重建
  var _contextTimer = null;
  var _contextController = null;
  var _contextRequestSeq = 0;
  var _contextActive = false;
  var _macroTimer = null;
  var _macroController = null;
  var _macroRequestSeq = 0;
  var _macroActive = false;
  var _auAuxTimer = null;
  var _auAuxController = null;
  var _auAuxRequestSeq = 0;
  var _auAuxActive = false;
  var _auMainCode = null;               // 沪金主力合约（动态，取自 gold-spread.au_main_ts）
  var _newsTimer = null;
  var _newsController = null;
  var _newsRequestSeq = 0;
  var _newsActive = false;
  var _extraTimer = null;
  var _extraController = null;
  var _extraRequestSeq = 0;
  var _extraActive = false;
  var _minerTimer = null;
  var MINER_POLL_MS = 60000;
  var _lastPmItems = [];
  var _extraChartMetric = 'gld';
  var _extraChartSeq = 0;
  var EXTRA_METRIC_META = {
    gld: { title: 'GLD 持仓', unit: '吨' },
    slv: { title: 'SLV 持仓', unit: '吨' },
    dxy: { title: '美元指数', unit: '' },
    au_wh: { title: '沪金仓单', unit: '千克' },
    ag_wh: { title: '沪银仓单', unit: '千克' },
    gsr: { title: '金银比', unit: '' },
    xau_usd: { title: '伦敦金', unit: '美元/盎司' },
    xag_usd: { title: '伦敦银', unit: '美元/盎司' },
    tips_10y: { title: 'TIPS 10Y', unit: '%' },
  };
  var _goldContextCache = null;
  var _crossCache = null;
  var _spxClose = null;
  var PM_NEWS_KEYS = ['黄金', '金价', '贵金属', '伦敦金', '白银', '银价', '铂金', '钯金', '央行', '美联储', '非农', 'CPI', '通胀', '降息', '加息', '金条'];
  // 命中包含词但命中排除词时剔除（避免「金」误匹配金融/银行/基金等）
  var PM_NEWS_EXCLUDE = ['金融', '银行', '基金', '金银花'];

  function fmtFixed(v, digits) {
    var n = Number(v);
    return Number.isFinite(n) ? n.toFixed(digits) : '--';
  }

  function init() {
    bindRefreshBtn();
    bindSgeRefreshBtn();
    bindGoldSpreadRefreshBtn();
    ensurePreciousMvpDom();
    bindGoldMinerRefreshBtn();
    bindMacroRefreshBtn();
    bindAuFutRefreshBtn();
    bindPmNewsRefreshBtn();
    bindPmRatioRefreshBtn();
    bindExtraRefreshBtn();
    bindPmVisibility();
    bindPreciousPollVisibility();
    ensurePreciousAutoBadge();
    loadPrecious(true);  // 首次：重建所有卡片
    loadGoldMinerSpread();
    startContextRefresh();
    startPolling();
    startMacroRefresh();
    startAuAuxRefresh();
    startPmNewsRefresh();
    startExtraRefresh();
    startMinerPoll();
    return function cleanupPrecious() {
      stopPolling();
      unbindPreciousPollVisibility();
      stopContextRefresh();
      stopMacroRefresh();
      stopAuAuxRefresh();
      stopPmNewsRefresh();
      stopExtraRefresh();
      stopMinerPoll();
      hideMoveAttributionBar();
      disposePmCharts();
      _extraChartMetric = 'gld';
      _loading = false;
    };
  }

  /* 工作日 9:00–次日 3:00 视为活跃（伦敦金可全天、T+D 夜盘到 2:30，简化口径） */
  function isPreciousActiveHours(now) {
    now = now || bjNow();
    var day = now.getDay();
    var minutes = now.getHours() * 60 + now.getMinutes();
    if (day >= 1 && day <= 5 && minutes >= 9 * 60) return true;
    if (day >= 2 && day <= 6 && minutes < 3 * 60) return true;
    return false;
  }

  function isPreciousPageVisible() {
    var page = document.getElementById('page-precious');
    if (!page || !page.classList.contains('page-active')) return false;
    if (typeof document.hidden === 'boolean' && document.hidden) return false;
    return page.offsetWidth > 0 || page.offsetHeight > 0;
  }

  function shouldAutoRefresh() {
    return isPreciousPageVisible() && isPreciousActiveHours();
  }

  function ensurePreciousAutoBadge() {
    if ($('precious-auto-badge')) return;
    var meta = $('precious-meta');
    var badge = el('span', { id: 'precious-auto-badge', className: 'badge badge-muted' }, '自动刷新暂停');
    if (meta && meta.parentNode) meta.parentNode.insertBefore(badge, meta);
  }

  function updatePreciousAutoBadge(active) {
    ensurePreciousAutoBadge();
    var badge = $('precious-auto-badge');
    if (!badge) return;
    var on = !!active;
    badge.className = on ? 'badge badge-success' : 'badge badge-muted';
    badge.textContent = on ? '自动刷新中' : '自动刷新暂停';
  }

  function startPolling() {
    stopPolling();
    if (!shouldAutoRefresh()) {
      updatePreciousAutoBadge(false);
      return;
    }
    _pollTimer = setInterval(function () {
      if (!shouldAutoRefresh()) {
        stopPolling();
        updatePreciousAutoBadge(false);
        return;
      }
      loadPrecious(false);
    }, POLL_MS);
    updatePreciousAutoBadge(true);
  }

  function stopPolling() {
    if (_pollTimer) {
      clearInterval(_pollTimer);
      _pollTimer = null;
    }
  }

  function bindPreciousPollVisibility() {
    if (!_pollVisHandler) {
      _pollVisHandler = function () {
        if (shouldAutoRefresh()) loadPrecious(false);
        startPolling();
      };
      document.addEventListener('visibilitychange', _pollVisHandler);
    }
    if (!_pollHashHandler) {
      _pollHashHandler = function () { startPolling(); };
      window.addEventListener('hashchange', _pollHashHandler);
    }
  }

  function unbindPreciousPollVisibility() {
    if (_pollVisHandler) {
      document.removeEventListener('visibilitychange', _pollVisHandler);
      _pollVisHandler = null;
    }
    if (_pollHashHandler) {
      window.removeEventListener('hashchange', _pollHashHandler);
      _pollHashHandler = null;
    }
  }

  function bindGoldMinerRefreshBtn() {
    var btn = $('gold-miner-refresh-btn');
    if (btn && !btn.dataset.bound) {
      btn.addEventListener('click', function () { loadGoldMinerSpread(btn); });
      btn.dataset.bound = '1';
    }
  }

  function bindSgeRefreshBtn() {
    var btn = $('sge-spot-refresh-btn');
    if (btn && !btn.dataset.bound) {
      btn.addEventListener('click', function () { loadSgeSpot(btn); });
      btn.dataset.bound = '1';
    }
  }

  function bindGoldSpreadRefreshBtn() {
    var btn = $('gold-spread-refresh-btn');
    if (btn && !btn.dataset.bound) {
      btn.addEventListener('click', function () { loadGoldSpread(btn); });
      btn.dataset.bound = '1';
    }
  }

  function bindRefreshBtn() {
    var btn = $('precious-refresh-btn');
    if (btn && !btn.dataset.bound) {
      btn.addEventListener('click', function () { loadPrecious(true); });
      btn.dataset.bound = '1';
    }
  }

  async function loadPrecious(fullRebuild) {
    if (_loading) return;
    _loading = true;

    var meta = $('precious-meta');
    var list = $('precious-list');
    if (!list) { _loading = false; return; }

    if (fullRebuild) {
      if (meta) meta.textContent = '查询中…';
      showLoading(list);
    }

    try {
      var data = await api('realtime/precious-metals');
      var items = data.items || [];

      if (data.success === false) {
        if (meta) meta.textContent = '上游失败：' + (data.detail || data.error || '--');
        if (fullRebuild) {
          list.innerHTML = '';
          showEmpty(list, '上游数据暂不可用（' + (data.source || '') + '）');
        }
        return;
      }

      if (!items.length) {
        if (meta) meta.textContent = '共 0 条';
        if (fullRebuild) showEmpty(list, '暂无贵金属行情');
        return;
      }

      if (meta) {
        var ts = data.timestamp ? formatTime(data.timestamp) : '';
        var itemTs = '';
        var i;
        for (i = 0; i < items.length; i++) {
          if (items[i] && items[i].update_time) { itemTs = items[i].update_time; break; }
        }
        var now = new Date();
        var hh = now.getHours();
        var mm = now.getMinutes();
        var ss = now.getSeconds();
        var pad = function (n) { return n < 10 ? '0' + n : String(n); };
        var localTs = pad(hh) + ':' + pad(mm) + ':' + pad(ss);
        meta.textContent = '共 ' + items.length + ' 条' +
          (data.source ? ' · 来源 ' + data.source : '') +
          (ts ? ' · 数据时间 ' + ts : '') +
          (itemTs ? ' · 盘口 ' + itemTs : '') +
          (data._cached ? ' · 缓存' : '') +
          ' · 上次刷新 ' + localTs;
      }
      updatePreciousAutoBadge(shouldAutoRefresh());

      if (fullRebuild || Object.keys(_cardByKey).length === 0) {
        rebuildGrid(list, items);
      } else {
        updateGrid(items);
      }
      _lastPmItems = items;
      overlayExtraSpots(items);
    } catch (err) {
      console.error('[precious] load error:', err);
      if (fullRebuild) {
        if (meta) meta.textContent = '查询失败';
        showError(list, '加载失败：' + err.message);
      }
    } finally {
      _loading = false;
    }
  }

  function rebuildGrid(list, items) {
    _cardByKey = {};
    _lastPrices = {};
    list.innerHTML = '';
    var grid = el('div', { className: 'precious-grid' });
    items.forEach(function (item) {
      var card = renderItem(item);
      grid.append(card);
      if (item.product_key) {
        _cardByKey[item.product_key] = card;
        if (item.current_price != null) _lastPrices[item.product_key] = Number(item.current_price);
      }
    });
    list.append(grid);
    if (!_moveBaseAt) snapshotMoveBase(Date.now());
  }

  function updateGrid(items) {
    items.forEach(function (item) {
      var key = item.product_key;
      if (!key) return;
      var card = _cardByKey[key];
      if (!card) return;

      // 更新内容（保留节点以避免整体重绘闪屏）
      patchCardValues(card, item);

      // 闪烁比对
      var prev = _lastPrices[key];
      var now  = item.current_price != null ? Number(item.current_price) : null;
      if (prev != null && now != null && prev !== now) {
        flashCard(card, now > prev ? 'flash-up' : 'flash-down');
      }
      if (now != null) _lastPrices[key] = now;
    });
    maybeCheckGoldMove();
  }

  function snapshotMoveBase(nowTs) {
    var keys = ['hf_XAU', 'hf_XAG'];
    var i;
    for (i = 0; i < keys.length; i++) {
      var k = keys[i];
      if (_lastPrices[k] != null) _moveBasePrices[k] = _lastPrices[k];
    }
    _moveBaseAt = nowTs || Date.now();
  }

  function maybeCheckGoldMove() {
    var now = Date.now();
    if (!_moveBaseAt) {
      snapshotMoveBase(now);
      return;
    }
    var keys = ['hf_XAU', 'hf_XAG'];
    var best = null;
    var i;
    for (i = 0; i < keys.length; i++) {
      var k = keys[i];
      var base = _moveBasePrices[k];
      var cur = _lastPrices[k];
      if (base == null || cur == null || !Number.isFinite(base) || !Number.isFinite(cur) || base === 0) continue;
      var pct = (cur - base) / base * 100;
      if (Math.abs(pct) >= 0.5) {
        if (!best || Math.abs(pct) > Math.abs(best.pct)) {
          best = { pct: pct, dir: pct > 0 ? 'up' : 'down' };
        }
      }
    }
    if (best) {
      var dir = best.dir;
      if (!(_moveAlertAt[dir] && now - _moveAlertAt[dir] < 10 * 60 * 1000)) {
        _moveAlertAt[dir] = now;
        fetchMoveAttribution(Math.abs(best.pct), dir);
      }
    }
    if (now - _moveBaseAt >= 60000) snapshotMoveBase(now);
  }

  function hideMoveAttributionBar() {
    if (_moveBarTimer) { clearTimeout(_moveBarTimer); _moveBarTimer = null; }
    var bar = $('gold-move-attribution-bar');
    if (bar && bar.parentNode) bar.parentNode.removeChild(bar);
  }

  function showMoveAttributionBar(data) {
    var page = document.getElementById('page-precious');
    if (!page) return;
    hideMoveAttributionBar();
    var dir = data.direction === 'down' ? '下跌' : '上涨';
    var pct = Number(data.move_pct);
    var pctText = Number.isFinite(pct) ? pct.toFixed(2) + '%' : '--';
    var drivers = data.drivers || [];
    var bits = [];
    var i;
    for (i = 0; i < drivers.length && i < 4; i++) {
      bits.push(drivers[i].title || drivers[i].detail || '');
    }
    var text = (data.note || ('金/银价' + dir + ' ' + pctText)) + (bits.length ? ' · ' + bits.join('；') : '');
    var closeBtn = el('button', { className: 'btn btn-secondary btn-sm', type: 'button' }, '关闭');
    var bar = el('div', { id: 'gold-move-attribution-bar', className: 'gold-move-attr-bar' },
      el('span', { className: 'badge ' + (data.direction === 'down' ? 'badge-success' : 'badge-danger') }, dir + ' ' + pctText),
      el('span', { className: 'gold-move-attr-text' }, text),
      closeBtn
    );
    closeBtn.addEventListener('click', hideMoveAttributionBar);
    var header = page.querySelector('.page-header');
    if (header && header.nextSibling) page.insertBefore(bar, header.nextSibling);
    else page.insertBefore(bar, page.firstChild);
    _moveBarTimer = setTimeout(hideMoveAttributionBar, 5 * 60 * 1000);
  }

  function fetchMoveAttribution(movePct, direction) {
    var seq = ++_moveAttrSeq;
    api('composite/gold-move-attribution?move_pct=' + encodeURIComponent(movePct) +
      '&direction=' + encodeURIComponent(direction) + '&minutes=60', { timeoutMs: 20000 })
      .then(function (data) {
        if (seq !== _moveAttrSeq) return;
        showMoveAttributionBar(data || {});
      })
      .catch(function (err) {
        console.error('[precious] move attribution error:', err);
      });
  }

  function flashCard(card, cls) {
    // 移除同名 class 重触发动画
    card.classList.remove('flash-up', 'flash-down');
    // 强制 reflow 让 CSS 动画重启
    // eslint-disable-next-line no-unused-expressions
    void card.offsetWidth;
    card.classList.add(cls);
    setTimeout(function () { card.classList.remove(cls); }, 900);
  }

  function patchCardValues(card, item) {
    var changeAmt = item.change != null ? item.change : item.change_amount;
    var changePct = item.change_percent;
    if ((changePct == null || isNaN(changePct)) && item.current_price != null && (item.last_close || item.settlement)) {
      var _ref = item.last_close || item.settlement;
      if (_ref > 0) changePct = ((item.current_price - _ref) / _ref) * 100;
    }
    var current   = item.current_price;
    var openP     = item.open_price;
    var highP     = item.high_price;
    var lowP      = item.low_price;
    var ts        = item.update_time || item.date || '';

    var upDown = 'text-flat';
    if (changeAmt != null && !isNaN(changeAmt)) {
      upDown = Number(changeAmt) > 0 ? 'rise' : Number(changeAmt) < 0 ? 'fall' : 'text-flat';
    }

    setText(card, '.precious-card-price',
      fmtFixed(current, 2));
    setClass(card, '.precious-card-price', 'precious-card-price ' + upDown);

    var sign = (changeAmt != null && Number(changeAmt) >= 0) ? '+' : '';
    var chgText = changeAmt != null && !isNaN(changeAmt) ? sign + fmtFixed(changeAmt, 2) : '--';
    var pctText = '';
    if (changePct != null && !isNaN(changePct)) {
      var pv = Number(changePct);
      pctText = (pv >= 0 ? '+' : '') + pv.toFixed(2) + '%';
    }
    setText(card, '.precious-card-change', chgText + (pctText ? '  ' + pctText : ''));
    setClass(card, '.precious-card-change', 'precious-card-change ' + upDown);

    // 单位保持 current_price 所在的 span 不动
    setText(card, '.kv-open', fmtFixed(openP, 2));
    setText(card, '.kv-high', fmtFixed(highP, 2));
    setText(card, '.kv-low',  fmtFixed(lowP, 2));
    setText(card, '.precious-card-ts', ts ? '更新 ' + ts : '');
  }

  function setText(card, sel, text) {
    var n = card.querySelector(sel);
    if (n) n.textContent = text;
  }
  function setClass(card, sel, cls) {
    var n = card.querySelector(sel);
    if (n) n.className = cls;
  }

  function renderItem(item) {
    var name = item.name || '--';
    var typeLabel = item.product_type_label || item.type || '';
    var current = item.current_price;
    var unit = item.unit || '';
    var changeAmt = item.change != null ? item.change : item.change_amount;
    var changePct = item.change_percent;
    if ((changePct == null || isNaN(changePct)) && item.current_price != null && (item.last_close || item.settlement)) {
      var _ref2 = item.last_close || item.settlement;
      if (_ref2 > 0) changePct = ((item.current_price - _ref2) / _ref2) * 100;
    }
    var openP  = item.open_price;
    var highP  = item.high_price;
    var lowP   = item.low_price;
    var ts     = item.update_time || item.date || '';

    var upDown = 'text-flat';
    if (changeAmt != null && !isNaN(changeAmt)) {
      upDown = Number(changeAmt) > 0 ? 'rise' : Number(changeAmt) < 0 ? 'fall' : 'text-flat';
    }

    var sign = (changeAmt != null && Number(changeAmt) >= 0) ? '+' : '';
    var chgText = changeAmt != null && !isNaN(changeAmt) ? sign + fmtFixed(changeAmt, 2) : '--';
    var pctText = '';
    if (changePct != null && !isNaN(changePct)) {
      var pv = Number(changePct);
      pctText = (pv >= 0 ? '+' : '') + pv.toFixed(2) + '%';
    }

    var priceEl = el('div', { className: 'precious-card-price ' + upDown },
      fmtFixed(current, 2),
      unit ? el('span', { className: 'precious-unit' }, ' ' + unit) : null,
    );

    var changeEl = el('div', { className: 'precious-card-change ' + upDown },
      chgText + (pctText ? '  ' + pctText : ''),
    );

    return el('div', { className: 'card precious-card' },
      el('div', { className: 'precious-card-head' },
        el('div', { className: 'precious-card-name' }, name),
        typeLabel
          ? el('span', { className: 'badge badge-muted' }, typeLabel)
          : null,
      ),
      priceEl,
      changeEl,
      el('div', { className: 'precious-card-extra' },
        renderKV('今开', 'kv-open', fmtFixed(openP, 2)),
        renderKV('最高', 'kv-high', fmtFixed(highP, 2)),
        renderKV('最低', 'kv-low',  fmtFixed(lowP, 2)),
      ),
      el('div', { className: 'precious-card-ts text-muted' }, ts ? '更新 ' + ts : ''),
    );
  }

  function renderKV(k, valueClass, v) {
    return el('div', { className: 'kv' },
      el('span', { className: 'kv-k' }, k),
      el('span', { className: 'kv-v ' + valueClass }, v),
    );
  }

  function startContextRefresh() {
    stopContextRefresh();
    _contextActive = true;
    loadPreciousContext().finally(scheduleContextRefresh);
  }

  function stopContextRefresh() {
    _contextActive = false;
    if (_contextTimer) {
      clearTimeout(_contextTimer);
      _contextTimer = null;
    }
    _contextRequestSeq += 1;
    if (_contextController) {
      _contextController.abort();
      _contextController = null;
    }
  }

  function scheduleContextRefresh() {
    if (!_contextActive) return;
    _contextTimer = setTimeout(function () {
      _contextTimer = null;
      loadPreciousContext().finally(scheduleContextRefresh);
    }, 30 * 1000);
  }

  async function loadPreciousContext() {
    if (_contextController) _contextController.abort();
    _contextController = new AbortController();
    var seq = ++_contextRequestSeq;
    await Promise.allSettled([
      loadSgeSpot(null, _contextController.signal, seq),
      loadGoldSpread(null, _contextController.signal, seq),
    ]);
    if (seq === _contextRequestSeq) _contextController = null;
  }

  async function loadSgeSpot(btn, signal, seq) {
    var box = $('sge-spot-content');
    if (!box) return;
    var origText = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '刷新中…'; }
    showLoading(box);
    try {
      var data = await api('realtime/sge?products=AU9999,AU9995,iAu995,PT9995', {
        signal: signal,
        timeoutMs: 12000,
      });
      if (seq && seq !== _contextRequestSeq) return;
      var rows = data.items || data || [];
      if (!rows.length) {
        showEmpty(box, '暂无上金所现货报价');
        return;
      }
      renderSgeSpot(box, rows, data);
    } catch (err) {
      if (seq && seq !== _contextRequestSeq) return;
      console.error('[precious] sge spot error:', err);
      showError(box, '上金所现货加载失败：' + err.message);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = origText || '刷新'; }
    }
  }

  function renderSgeSpot(box, rows, data) {
    box.innerHTML = '';
    FD.renderTable(box, [
      { key: 'product_key', label: '合约', width: '90px' },
      { key: 'name', label: '名称', width: '120px' },
      { key: 'current_price', label: '现价', align: 'right', width: '90px',
        render: function (v) { return fmtFixed(v, 2); } },
      { key: 'change', label: '涨跌', align: 'right', width: '80px',
        render: function (v) { return signedText(v, 2); } },
      { key: 'change_percent', label: '涨跌幅', align: 'right', width: '80px',
        render: function (v) { return signedPct(v); } },
      { key: 'update_time', label: '更新时间', render: function (v) { return v || ''; } },
    ], rows, { emptyText: '暂无上金所现货报价' });
    var ts = data.timestamp ? formatTime(data.timestamp) : '';
    if (ts) {
      box.append(el('div', { className: 'text-muted', style: { fontSize: '12px', marginTop: '8px' } },
        '更新 ' + ts));
    }
  }

  async function loadGoldSpread(btn, signal, seq) {
    var box = $('gold-spread-content');
    if (!box) return;
    var origText = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '刷新中…'; }
    showLoading(box);
    try {
      var data = await api('composite/gold-spread', {
        signal: signal,
        timeoutMs: 25000,
      });
      if (seq && seq !== _contextRequestSeq) return;
      renderGoldSpread(box, data || {});
    } catch (err) {
      if (seq && seq !== _contextRequestSeq) return;
      console.error('[precious] gold spread error:', err);
      showError(box, '沪金价差加载失败：' + err.message);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = origText || '刷新'; }
    }
  }

  function renderGoldSpread(box, data) {
    box.innerHTML = '';
    if (data.error) {
      showEmpty(box, data.detail || data.error);
      return;
    }
    var spread = data.spread || {};
    var fut = data.fut_spread_ref || {};
    var oi = data.oi_summary || {};
    var summary = data.summary || {};
    var metrics = el('div', { className: 'gold-miner-metrics' });
    metrics.append(
      metricCell('现货价差', spread.available ? signedUsd(spread.spread_usd_per_oz) : '--', summary.spread_flag),
      metricCell('沪金等效美元', spread.available ? fmtFixed(spread.au_equiv_usd_per_oz, 2) : '--', summary.spread_flag),
      metricCell('伦敦金', data.xau_spot_usd_per_oz != null ? fmtFixed(data.xau_spot_usd_per_oz, 2) : '--', 'XAU'),
      metricCell('COMEX GC', data.gc_fut_usd_per_oz != null ? fmtFixed(data.gc_fut_usd_per_oz, 2) : '--', 'GC'),
      metricCell('AU期货参考差', fut.available ? signedUsd(fut.fut_spread_usd_per_oz) : '--', 'REF'),
      metricCell('OI 信号', oi.available ? String(oi.flag || '--') : '--', summary.oi_flag),
    );
    box.append(metrics);
    var lines = data.interpretation || [];
    if (lines.length) {
      var list = el('div', { className: 'gold-miner-messages', style: { marginTop: '12px' } });
      lines.slice(0, 4).forEach(function (line) { list.append(el('div', {}, line)); });
      box.append(list);
    }
  }

  function signedText(v, digits) {
    var n = Number(v);
    if (!Number.isFinite(n)) return '--';
    var cls = n > 0 ? 'rise' : n < 0 ? 'fall' : 'text-flat';
    return el('span', { className: cls }, (n >= 0 ? '+' : '') + n.toFixed(digits == null ? 2 : digits));
  }

  function signedPct(v) {
    var n = Number(v);
    if (!Number.isFinite(n)) return '--';
    var cls = n > 0 ? 'rise' : n < 0 ? 'fall' : 'text-flat';
    return el('span', { className: cls }, (n >= 0 ? '+' : '') + n.toFixed(2) + '%');
  }

  function signedUsd(v) {
    var n = Number(v);
    if (!Number.isFinite(n)) return '--';
    return (n >= 0 ? '+' : '') + n.toFixed(2) + ' USD/oz';
  }

  function startMinerPoll() {
    stopMinerPoll();
    _minerTimer = setInterval(function () {
      if (!isPreciousPageVisible()) return;
      loadGoldMinerSpread(null, { silent: true });
      fetchCrossRatios();
    }, MINER_POLL_MS);
  }

  function stopMinerPoll() {
    if (_minerTimer) { clearInterval(_minerTimer); _minerTimer = null; }
  }

  function overlayExtraSpots(items) {
    var xau = null;
    var xag = null;
    var i;
    for (i = 0; i < (items || []).length; i++) {
      if (!items[i]) continue;
      if (items[i].product_key === 'hf_XAU') xau = items[i];
      if (items[i].product_key === 'hf_XAG') xag = items[i];
    }
    patchExtraSpotTab('xau_usd', xau);
    patchExtraSpotTab('xag_usd', xag);
  }

  function patchExtraSpotTab(metric, item) {
    var box = $('gold-extra-content');
    if (!box || !item || item.current_price == null) return;
    var tab = box.querySelector('[data-extra-metric="' + metric + '"]');
    if (!tab) return;
    var price = Number(item.current_price);
    if (!Number.isFinite(price)) return;
    var pct = item.change_percent;
    var valEl = tab.querySelector('.gold-miner-metric-value');
    var noteEl = tab.querySelector('.text-muted');
    var badge = tab.querySelector('.badge');
    if (valEl) valEl.textContent = fmtFixed(price, 2) + ' USD/oz';
    if (noteEl) {
      noteEl.textContent = (pct != null && !isNaN(pct) ? signedPctText(pct) + ' · ' : '') +
        'realtime/precious-metals overlay';
    }
    if (badge) {
      badge.className = 'badge ' + (Number(pct) < 0 ? 'badge-warning' : 'badge-success');
      badge.textContent = Number.isFinite(Number(pct)) ? tonFlag(pct) : 'OK';
    }
  }

  async function loadGoldMinerSpread(btn, opts) {
    var box = $('gold-miner-spread-content');
    if (!box) return;
    opts = opts || {};
    var silent = !!opts.silent;
    var origText = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '刷新中…'; }
    if (!silent) showLoading(box);
    try {
      var data = await api('composite/gold-miner-spread?window=90', { timeoutMs: 18000 });
      renderGoldMinerSpread(box, data || {});
    } catch (err) {
      console.error('[precious] gold miner spread error:', err);
      if (!silent) showError(box, '金矿背离数据加载失败：' + err.message);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = origText || '刷新'; }
    }
  }

  function renderGoldMinerSpread(box, data) {
    box.innerHTML = '';
    var alert = data.alert || {};
    var level = alert.level || 'UNAVAILABLE';
    var badgeCls = level === 'DANGER' ? 'badge-danger'
      : level === 'WARN' ? 'badge-warning'
      : level === 'OK' ? 'badge-success'
      : 'badge-muted';

    var head = el('div', {
      style: { display: 'flex', gap: '10px', flexWrap: 'wrap', alignItems: 'center', marginBottom: '12px' },
    },
      el('span', { className: 'badge ' + badgeCls }, level),
      el('span', { className: 'text-muted', style: { fontSize: '12px' } },
        data.as_of ? '更新 ' + formatTime(data.as_of) : ''),
      data.xau_spot_usd_per_oz != null
        ? el('span', { className: 'badge badge-primary' }, '伦敦金 ' + fmtFixed(data.xau_spot_usd_per_oz, 2))
        : null,
    );
    box.append(head);

    var messages = alert.messages || [];
    if (messages.length) {
      var msgList = el('div', { className: 'gold-miner-messages' });
      messages.slice(0, 4).forEach(function (m) {
        msgList.append(el('div', {}, m));
      });
      box.append(msgList);
    }

    var idx = data.index_divergence || {};
    var fund = data.fund_tracking || {};
    var metrics = el('div', { className: 'gold-miner-metrics' });
    metrics.append(
      metricCell('指数 5日相关', idx.available ? fmtCorr(idx.corr_5d) : '--', idx.corr_5d_flag),
      metricCell('指数 20日相关', idx.available ? fmtCorr(idx.corr_20d) : '--', idx.corr_5d_flag),
      metricCell('指数累积偏离', idx.available ? fmtSignedPct(idx.cumulative_divergence_pct) : '--', divergenceFlag(idx.cumulative_divergence_pct)),
      metricCell('基金 5日相关', fund.available ? fmtCorr(fund.corr_5d) : '--', fund.corr_5d_flag),
    );
    box.append(metrics);

    var stocks = (data.stock_divergence || [])
      .filter(function (s) { return s && s.available; })
      .slice()
      .sort(function (a, b) {
        return Math.abs(Number(b.cumulative_divergence_pct) || 0) -
          Math.abs(Number(a.cumulative_divergence_pct) || 0);
      })
      .slice(0, 6);
    if (stocks.length) {
      var tableWrap = el('div', { style: { marginTop: '12px' } });
      box.append(tableWrap);
      FD.renderTable(tableWrap, [
        { key: 'code', label: '代码', width: '90px' },
        { key: 'name', label: '名称', width: '100px' },
        { key: 'corr_5d', label: '5日相关', align: 'right', render: function (v) { return fmtCorr(v); } },
        { key: 'corr_20d', label: '20日相关', align: 'right', render: function (v) { return fmtCorr(v); } },
        { key: 'cumulative_divergence_pct', label: '累积偏离', align: 'right', render: function (v) {
          return el('span', { className: Number(v) < 0 ? 'fall' : Number(v) > 0 ? 'rise' : 'text-flat' }, fmtSignedPct(v));
        } },
      ], stocks, { emptyText: '暂无个股背离数据' });
    }
  }

  function metricCell(label, value, flag) {
    var cls = flag === 'DANGER' ? 'badge-danger'
      : flag === 'WARN' ? 'badge-warning'
      : flag === 'OK' ? 'badge-success'
      : 'badge-muted';
    return el('div', { className: 'gold-miner-metric' },
      el('div', { className: 'gold-miner-metric-label' }, label),
      el('div', { className: 'gold-miner-metric-value' }, value),
      el('span', { className: 'badge ' + cls }, flag || 'NA'),
    );
  }

  function divergenceFlag(v) {
    var n = Number(v);
    if (!Number.isFinite(n)) return 'UNAVAILABLE';
    if (n < -5) return 'WARN';
    return 'OK';
  }

  function fmtCorr(v) {
    var n = Number(v);
    return Number.isFinite(n) ? n.toFixed(2) : '--';
  }

  function fmtSignedPct(v) {
    var n = Number(v);
    return Number.isFinite(n) ? (n >= 0 ? '+' : '') + n.toFixed(2) + '%' : '--';
  }

  function ensurePreciousMvpDom() {
    var page = document.getElementById('page-precious');
    if (!page) return;
    if (!$('precious-disclaimer')) {
      var header = page.querySelector('.page-header');
      var note = el('div', { id: 'precious-disclaimer', className: 'text-muted precious-disclaimer' },
        '伦敦金 USD/oz · 上金所/沪金 元/克 · 数据仅供参考');
      if (header && header.nextSibling) page.insertBefore(note, header.nextSibling);
      else if (header) header.insertAdjacentElement('afterend', note);
      else page.insertBefore(note, page.firstChild);
    }
    ensureGoldMinerSpreadCard(page);
    if ($('gold-macro-content')) return;
    page.append(
      extraCard('gold-macro-card', '宏观驱动', 'gold-macro-meta', 'gold-macro-refresh-btn', 'gold-macro-content'),
      extraCard('au-fut-card', '沪金期货主力', 'au-fut-meta', 'au-fut-refresh-btn', 'au-fut-content'),
      extraCard('pm-news-card', '贵金属快讯', 'pm-news-meta', 'pm-news-refresh-btn', 'pm-news-content'),
      extraCard('pm-ratio-card', '比价', 'pm-ratio-meta', 'pm-ratio-refresh-btn', 'pm-ratio-content'),
      extraCard('pm-vol-card', '金价波动率指数', 'pm-vol-meta', 'pm-vol-refresh-btn', 'pm-vol-content'),
      extraCard('gold-extra-card', '资金持仓与库存', 'gold-extra-meta', 'gold-extra-refresh-btn', 'gold-extra-content'),
    );
  }

  function ensureGoldMinerSpreadCard(page) {
    if ($('gold-miner-spread-content')) return;
    var card = el('div', { className: 'card', id: 'gold-miner-spread-card', style: { marginTop: '12px' } },
      el('div', { className: 'card-header' },
        el('h4', { className: 'card-title' }, '金矿股 vs 金价背离'),
        el('button', { className: 'btn btn-secondary btn-sm', id: 'gold-miner-refresh-btn' }, '刷新'),
      ),
      el('div', { id: 'gold-miner-spread-content' }),
    );
    var list = $('precious-list');
    var sge = $('sge-spot-card');
    var anchor = sge || list;
    if (anchor && anchor.parentNode === page) {
      if (anchor.nextSibling) page.insertBefore(card, anchor.nextSibling);
      else page.appendChild(card);
    } else {
      page.appendChild(card);
    }
  }

  function extraCard(cardId, title, metaId, btnId, contentId) {
    return el('div', { className: 'card', id: cardId, style: { marginTop: '12px' } },
      el('div', { className: 'card-header' },
        el('h4', { className: 'card-title' }, title),
        el('div', { style: { display: 'flex', gap: '8px', alignItems: 'center' } },
          el('span', { className: 'text-muted', id: metaId }),
          el('button', { className: 'btn btn-secondary btn-sm', id: btnId }, '刷新'),
        ),
      ),
      el('div', { id: contentId }),
    );
  }

  function bindOnce(id, handler) {
    var btn = $(id);
    if (btn && !btn.dataset.bound) {
      btn.addEventListener('click', handler);
      btn.dataset.bound = '1';
    }
  }

  function bindMacroRefreshBtn() {
    bindOnce('gold-macro-refresh-btn', function () { loadGoldMacro(true); });
  }

  function bindAuFutRefreshBtn() {
    bindOnce('au-fut-refresh-btn', function () { loadAuFut(true); });
  }

  function bindPmNewsRefreshBtn() {
    bindOnce('pm-news-refresh-btn', function () { loadPmNews(true); });
  }

  function bindPmRatioRefreshBtn() {
    bindOnce('pm-ratio-refresh-btn', function () { loadPmRatio(true); });
    bindOnce('pm-vol-refresh-btn', function () { loadGoldVol(true); });
  }

  function startMacroRefresh() {
    stopMacroRefresh();
    _macroActive = true;
    loadGoldMacro(true).finally(scheduleMacroRefresh);
  }

  function stopMacroRefresh() {
    _macroActive = false;
    if (_macroTimer) { clearTimeout(_macroTimer); _macroTimer = null; }
    _macroRequestSeq += 1;
    if (_macroController) { _macroController.abort(); _macroController = null; }
  }

  function scheduleMacroRefresh() {
    if (!_macroActive) return;
    _macroTimer = setTimeout(function () {
      _macroTimer = null;
      loadGoldMacro(false).finally(scheduleMacroRefresh);
    }, 30 * 60 * 1000);
  }

  function startAuAuxRefresh() {
    stopAuAuxRefresh();
    _auAuxActive = true;
    loadAuAux(true).finally(scheduleAuAuxRefresh);
  }

  function stopAuAuxRefresh() {
    _auAuxActive = false;
    if (_auAuxTimer) { clearTimeout(_auAuxTimer); _auAuxTimer = null; }
    _auAuxRequestSeq += 1;
    if (_auAuxController) { _auAuxController.abort(); _auAuxController = null; }
  }

  function scheduleAuAuxRefresh() {
    if (!_auAuxActive) return;
    _auAuxTimer = setTimeout(function () {
      _auAuxTimer = null;
      loadAuAux(false).finally(scheduleAuAuxRefresh);
    }, 5 * 60 * 1000);
  }

  function startPmNewsRefresh() {
    stopPmNewsRefresh();
    _newsActive = true;
    loadPmNews(true).finally(schedulePmNewsRefresh);
  }

  function stopPmNewsRefresh() {
    _newsActive = false;
    if (_newsTimer) { clearTimeout(_newsTimer); _newsTimer = null; }
    _newsRequestSeq += 1;
    if (_newsController) { _newsController.abort(); _newsController = null; }
  }

  function schedulePmNewsRefresh() {
    if (!_newsActive) return;
    _newsTimer = setTimeout(function () {
      _newsTimer = null;
      loadPmNews(false).finally(schedulePmNewsRefresh);
    }, 30 * 1000);
  }

  function flagBadgeCls(flag) {
    var f = String(flag || '').toUpperCase();
    if (f === 'DANGER') return 'badge-danger';
    if (f === 'WARN') return 'badge-warning';
    if (f === 'OK' || f === 'NORMAL') return 'badge-success';
    return 'badge-muted';
  }

  function pctNote(pct) {
    var n = Number(pct);
    return Number.isFinite(n) ? '窗口分位 ' + fmtFixed(n, 2) + '%' : '';
  }

  function asOfNote(asOf) {
    return asOf ? '截至 ' + formatTime(asOf) : '';
  }

  function joinNotes(parts) {
    return parts.filter(function (s) { return !!s; }).join(' · ');
  }

  function macroMetricCell(label, value, flag, note) {
    return el('div', { className: 'gold-miner-metric' },
      el('div', { className: 'gold-miner-metric-label' }, label),
      el('div', { className: 'gold-miner-metric-value' }, value),
      el('span', { className: 'badge ' + flagBadgeCls(flag) }, flag || 'NA'),
      note ? el('div', { className: 'text-muted gold-macro-note' }, note) : null,
    );
  }

  async function loadGoldMacro(fullRebuild) {
    var box = $('gold-macro-content');
    var meta = $('gold-macro-meta');
    if (!box) return;
    if (_macroController) _macroController.abort();
    _macroController = new AbortController();
    var seq = ++_macroRequestSeq;
    if (fullRebuild) {
      if (meta) meta.textContent = '查询中…';
      showLoading(box);
    }
    try {
      var data = await api('composite/gold-context', {
        signal: _macroController.signal,
        timeoutMs: 20000,
      });
      if (seq !== _macroRequestSeq) return;
      _goldContextCache = data || {};
      renderGoldMacro(box, _goldContextCache);
      if (meta) meta.textContent = '每 30 分钟更新';
      renderPmRatio();
    } catch (err) {
      if (seq !== _macroRequestSeq) return;
      console.error('[precious] gold-context error:', err);
      if (meta) meta.textContent = '查询失败';
      if (fullRebuild) showError(box, '宏观驱动加载失败：' + err.message);
    } finally {
      if (seq === _macroRequestSeq) _macroController = null;
    }
  }

  function renderGoldMacro(box, data) {
    box.innerHTML = '';
    if (!data || data.error) {
      showEmpty(box, (data && (data.detail || data.error)) || '暂无宏观驱动数据');
      return;
    }
    var gsr = data.gold_silver_ratio || {};
    var pp = data.price_percentile || {};
    var rr = data.real_rate_tips_10y || {};
    var cot = data.cftc_cot_gold || {};
    var metrics = el('div', { className: 'gold-miner-metrics' });
    metrics.append(
      macroMetricCell(
        '金银比',
        fmtFixed(gsr.current_ratio, 2),
        gsr.flag,
        joinNotes([gsr.note, pctNote(gsr.pct_in_window)]),
      ),
      macroMetricCell(
        '伦敦金分位',
        fmtFixed(pp.current_usd_per_oz, 2) + ' USD/oz',
        pp.flag,
        pctNote(pp.pct_in_window),
      ),
      macroMetricCell(
        '10Y TIPS 实际利率',
        fmtFixed(rr.tips_10y_pct, 2) + '%',
        rr.flag,
        joinNotes([pctNote(rr.pct_in_window), asOfNote(rr.as_of)]),
      ),
      macroMetricCell(
        'CFTC 非商业净持仓',
        fmtFixed(cot.noncomm_net, 2),
        cot.flag,
        joinNotes([
          Number.isFinite(Number(cot.weekly_net_change))
            ? '周变动 ' + fmtFixed(cot.weekly_net_change, 2)
            : '',
          pctNote(cot.net_pct_in_window),
          asOfNote(cot.as_of),
        ]),
      ),
    );
    box.append(metrics);
    var lines = data.interpretation || [];
    if (lines.length) {
      var list = el('div', { className: 'gold-miner-messages', style: { marginTop: '12px' } });
      lines.slice(0, 5).forEach(function (line) {
        list.append(el('div', {}, String(line)));
      });
      box.append(list);
    }
  }

  async function loadAuAux(fullRebuild) {
    if (_auAuxController) _auAuxController.abort();
    _auAuxController = new AbortController();
    var seq = ++_auAuxRequestSeq;
    await Promise.allSettled([
      loadAuFut(fullRebuild, _auAuxController.signal, seq),
      loadPmRatio(fullRebuild, _auAuxController.signal, seq),
      loadGoldVol(fullRebuild, _auAuxController.signal, seq),
    ]);
    if (seq === _auAuxRequestSeq) _auAuxController = null;
  }

  // 从 gold-spread 取当前沪金主力合约（如 AU2610.SHF），失败返回 null
  async function ensureAuMainCode(signal) {
    if (_auMainCode) return _auMainCode;
    try {
      var d = await api('composite/gold-spread', { signal: signal, timeoutMs: 25000 });
      var code = d && d.au_main_ts;
      if (code && /^AU\d{4}\.SHF$/.test(code)) _auMainCode = code;
    } catch (err) {
      console.warn('[precious] fetch au main code failed:', err.message);
    }
    return _auMainCode;
  }

  async function loadAuFut(fullRebuild, signal, seq) {
    var box = $('au-fut-content');
    var meta = $('au-fut-meta');
    if (!box) return;
    if (fullRebuild) {
      disposePmChartsIn(box);
      if (meta) meta.textContent = '查询中…';
      showLoading(box);
    }
    try {
      var code = await ensureAuMainCode(signal) || 'AU2610.SHF';
      var data = await api('tushare/fut/daily?ts_code=' + encodeURIComponent(code) + '&limit=30', {
        signal: signal,
        timeoutMs: 20000,
      });
      if (seq && seq !== _auAuxRequestSeq) return;
      var rows = (data && (data.items || data.data)) || [];
      if (!rows.length) {
        disposePmChartsIn(box);
        if (meta) meta.textContent = '共 0 条';
        showEmpty(box, '暂无沪金期货日线');
        return;
      }
      renderAuFut(box, rows);
      if (meta) meta.textContent = code.replace('.SHF', '') + ' · 最近 ' + rows.length + ' 个交易日 · 每 5 分钟更新';
    } catch (err) {
      if (seq && seq !== _auAuxRequestSeq) return;
      console.error('[precious] au fut error:', err);
      if (meta) meta.textContent = '查询失败';
      if (fullRebuild) showError(box, '沪金期货加载失败：' + err.message);
    }
  }

  function sortByTradeDate(rows) {
    return rows.slice().sort(function (a, b) {
      return String(a.trade_date || '').localeCompare(String(b.trade_date || ''));
    });
  }

  function signedCls(v) {
    var n = Number(v);
    if (!Number.isFinite(n) || n === 0) return 'text-flat';
    return n > 0 ? 'rise' : 'fall';
  }

  function signedFixed(v) {
    var n = Number(v);
    if (!Number.isFinite(n)) return '--';
    return (n >= 0 ? '+' : '') + n.toFixed(2);
  }

  function renderAuFut(box, rows) {
    var sorted = sortByTradeDate(rows);
    var latest = sorted[sorted.length - 1] || {};
    var dates = [];
    var closes = [];
    var ois = [];
    var i;
    for (i = 0; i < sorted.length; i++) {
      dates.push(fmtTradeDate(sorted[i].trade_date));
      closes.push(toFiniteNum(sorted[i].close));
      ois.push(toFiniteNum(sorted[i].oi));
    }

    var stale = box.querySelector('.state-loading, .state-empty, .state-error');
    if (stale && stale.parentNode) stale.parentNode.removeChild(stale);

    var metrics = el('div', { className: 'gold-miner-metrics au-fut-metrics' });
    metrics.append(
      metricCell('收盘', fmtFixed(latest.close, 2), latest.trade_date || '收盘'),
      metricCell('结算', fmtFixed(latest.settle, 2), '结算'),
      metricCell('成交量', fmtFixed(latest.vol, 2), 'VOL'),
      metricCell('持仓量 OI', fmtFixed(latest.oi, 2), 'OI'),
    );
    var oiCell = el('div', { className: 'gold-miner-metric' },
      el('div', { className: 'gold-miner-metric-label' }, 'OI 变化'),
      el('div', { className: 'gold-miner-metric-value ' + signedCls(latest.oi_chg) }, signedFixed(latest.oi_chg)),
      el('span', { className: 'badge badge-muted' }, latest.change1 != null ? '涨跌 ' + signedFixed(latest.change1) : 'OI'),
    );
    metrics.append(oiCell);
    var oldMetrics = box.querySelector('.au-fut-metrics');
    if (oldMetrics) box.replaceChild(metrics, oldMetrics);
    else box.insertBefore(metrics, box.firstChild);

    var interpLines = buildAuFutInterp(latest, sorted);
    var oldList = box.querySelector('.au-fut-interp');
    var list = null;
    if (interpLines.length) {
      list = el('div', { className: 'gold-miner-messages au-fut-interp', style: { marginTop: '12px' } });
      interpLines.slice(0, 4).forEach(function (line) {
        list.append(el('div', {}, String(line)));
      });
    }
    if (oldList && list) box.replaceChild(list, oldList);
    else if (oldList && !list && oldList.parentNode) oldList.parentNode.removeChild(oldList);
    else if (list) {
      var chartEl = box.querySelector('[data-pm-chart-wrap="au-fut"]') || box.querySelector('.au-fut-chart');
      if (chartEl) box.insertBefore(list, chartEl);
      else box.appendChild(list);
    }

    renderAuFutChart(box, dates, closes, ois);
  }

  function buildAuFutInterp(latest, sorted) {
    var lines = [];
    var oiChg = Number(latest.oi_chg);
    var chg = Number(latest.change1);
    var oi = Number(latest.oi);
    var oiNearZero = Number.isFinite(oiChg) && (
      oiChg === 0 ||
      Math.abs(oiChg) < 1 ||
      (Number.isFinite(oi) && oi > 0 && Math.abs(oiChg) / oi < 0.002)
    );
    var pxNearZero = Number.isFinite(chg) && Math.abs(chg) < 0.01;
    if (Number.isFinite(oiChg) && Number.isFinite(chg)) {
      if (oiNearZero || pxNearZero) {
        lines.push('持仓变化有限，方向信号中性');
      } else if (oiChg > 0 && chg > 0) {
        lines.push('增仓上行：多头主动进场，趋势偏强');
      } else if (oiChg > 0 && chg < 0) {
        lines.push('增仓下行：空头施压，趋势偏弱');
      } else if (oiChg < 0 && chg > 0) {
        lines.push('减仓上行：空头回补推动，反弹持续性待观察');
      } else if (oiChg < 0 && chg < 0) {
        lines.push('减仓下行：多头离场，跌势或趋缓');
      }
    }

    var finiteCloses = [];
    var i;
    for (i = 0; i < sorted.length; i++) {
      var c = Number(sorted[i].close);
      if (Number.isFinite(c)) finiteCloses.push(c);
    }
    var lastClose = Number(latest.close);
    if (Number.isFinite(lastClose) && finiteCloses.length >= 2) {
      var hi = Math.max.apply(null, finiteCloses);
      var lo = Math.min.apply(null, finiteCloses);
      var posPct = hi === lo ? 50 : (lastClose - lo) / (hi - lo) * 100;
      if (posPct > 80) {
        lines.push('收盘价处于近 30 日高位区（' + posPct.toFixed(0) + '%），追高需谨慎');
      } else if (posPct < 20) {
        lines.push('收盘价处于近 30 日低位区（' + posPct.toFixed(0) + '%）');
      } else {
        lines.push('收盘价处于近 30 日区间中部（' + posPct.toFixed(0) + '%）');
      }
    }

    var settle = Number(latest.settle);
    if (Number.isFinite(lastClose) && Number.isFinite(settle) && settle !== 0) {
      var diff = lastClose - settle;
      var diffPct = Math.abs(diff) / Math.abs(settle) * 100;
      if (diffPct > 1) {
        lines.push('收盘 vs 结算价偏离 ' + diff.toFixed(2) + ' 元（' + diffPct.toFixed(1) + '%），尾盘波动较大');
      }
    }
    return lines;
  }

  var _pmCharts = [];
  var _pmPendingEls = [];
  var _pmResizeHandler = null;
  var _pmVisObs = null;

  function ensureEcharts() {
    var e = window.echarts;
    return (e && typeof e.init === 'function') ? e : null;
  }

  function toFiniteNum(v) {
    var n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function fmtTradeDate(d) {
    var s = String(d || '');
    if (/^\d{8}$/.test(s)) return s.slice(0, 4) + '-' + s.slice(4, 6) + '-' + s.slice(6, 8);
    return s;
  }

  function shortTradeDate(d) {
    var s = fmtTradeDate(d);
    return s.length >= 10 ? s.slice(5) : s;
  }

  function pmThemeColors() {
    var dark = document.documentElement.getAttribute('data-theme') === 'dark';
    return {
      accent: dark ? '#1677FF' : '#1677FF',
      oi: dark ? '#3C8618' : '#389E0D',
      axis: dark ? '#7D7D7D' : '#8C8C8C',
      split: dark ? '#424242' : '#D9D9D9',
      tipBg: dark ? '#1F1F1F' : '#ffffff',
      tipBorder: dark ? '#424242' : '#D9D9D9',
      tipText: dark ? '#E5E5E5' : '#1F1F1F',
    };
  }

  function isPreciousVisible() {
    var page = document.getElementById('page-precious');
    if (!page || !page.classList.contains('page-active')) return false;
    return page.offsetWidth > 0 || page.offsetHeight > 0;
  }

  function onPmHashChange() {
    if (isPreciousVisible()) flushPmPendingAndResize();
  }

  function bindPmVisibility() {
    if (_pmVisObs) return;
    var page = document.getElementById('page-precious');
    if (page && window.MutationObserver) {
      _pmVisObs = new MutationObserver(function () {
        if (isPreciousVisible()) flushPmPendingAndResize();
      });
      _pmVisObs.observe(page, { attributes: true, attributeFilter: ['class'] });
    }
    window.addEventListener('hashchange', onPmHashChange);
  }

  function queuePmPending(el) {
    var i;
    for (i = 0; i < _pmPendingEls.length; i++) {
      if (_pmPendingEls[i] === el) return;
    }
    _pmPendingEls.push(el);
  }

  function flushPmPendingAndResize() {
    var els = _pmPendingEls.slice();
    _pmPendingEls = [];
    var i;
    for (i = 0; i < els.length; i++) {
      try {
        if (els[i] && typeof els[i]._pmApply === 'function') els[i]._pmApply();
      } catch (err) {
        console.error('[precious] echart pending init:', err);
      }
    }
    resizePmCharts();
  }

  function resizePmCharts() {
    var i;
    for (i = 0; i < _pmCharts.length; i++) {
      try {
        if (_pmCharts[i] && !_pmCharts[i].isDisposed()) _pmCharts[i].resize();
      } catch (e) { /* ignore disposed */ }
    }
  }

  function ensurePmResizeListener() {
    if (_pmResizeHandler) return;
    _pmResizeHandler = function () { resizePmCharts(); };
    window.addEventListener('resize', _pmResizeHandler);
  }

  function disposePmChartEl(node) {
    var echartsLib = ensureEcharts();
    if (!echartsLib || !node) return;
    var inst = echartsLib.getInstanceByDom(node);
    if (!inst) return;
    try { inst.dispose(); } catch (e) { /* ignore */ }
    _pmCharts = _pmCharts.filter(function (c) {
      return c !== inst && c && !c.isDisposed();
    });
  }

  function disposePmChartsIn(box) {
    if (!box) return;
    var hosts = box.querySelectorAll('.pm-echart-box');
    var i;
    for (i = 0; i < hosts.length; i++) disposePmChartEl(hosts[i]);
  }

  function disposePmCharts() {
    var i;
    for (i = 0; i < _pmCharts.length; i++) {
      try {
        if (_pmCharts[i] && !_pmCharts[i].isDisposed()) _pmCharts[i].dispose();
      } catch (e) { /* ignore */ }
    }
    _pmCharts = [];
    _pmPendingEls = [];
    if (_pmResizeHandler) {
      window.removeEventListener('resize', _pmResizeHandler);
      _pmResizeHandler = null;
    }
    if (_pmVisObs) {
      _pmVisObs.disconnect();
      _pmVisObs = null;
    }
    window.removeEventListener('hashchange', onPmHashChange);
  }

  function initPmChart(el, option) {
    var echartsLib = ensureEcharts();
    if (!echartsLib || !el) return null;
    bindPmVisibility();
    function apply() {
      var inst = echartsLib.getInstanceByDom(el);
      if (!inst) {
        inst = echartsLib.init(el);
        _pmCharts.push(inst);
        ensurePmResizeListener();
      }
      inst.setOption(option, true);
      try { if (!inst.isDisposed()) inst.resize(); } catch (e) { /* ignore */ }
      return inst;
    }
    el._pmApply = apply;
    if (!isPreciousVisible()) {
      queuePmPending(el);
      return echartsLib.getInstanceByDom(el) || null;
    }
    return apply();
  }

  function buildAuFutOption(dates, closes, ois) {
    var c = pmThemeColors();
    var labels = [];
    var i;
    for (i = 0; i < dates.length; i++) labels.push(shortTradeDate(dates[i]));
    return {
      backgroundColor: 'transparent',
      animation: false,
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg,
        borderColor: c.tipBorder,
        textStyle: { color: c.tipText, fontSize: 12 },
        formatter: function (params) {
          if (!params || !params.length) return '';
          var idx = params[0].dataIndex;
          var lines = [dates[idx] || params[0].axisValue];
          var j;
          for (j = 0; j < params.length; j++) {
            var p = params[j];
            var v = p.value;
            lines.push(p.marker + p.seriesName + '：' + (v == null || v === '' ? '--' : v));
          }
          return lines.join('<br/>');
        },
      },
      legend: {
        data: ['收盘', 'OI'],
        top: 0,
        textStyle: { color: c.axis, fontSize: 11 },
      },
      grid: { top: 30, left: 50, right: 50, bottom: 30 },
      xAxis: {
        type: 'category',
        data: labels,
        boundaryGap: false,
        axisLabel: { color: c.axis, fontSize: 10, rotate: 45, interval: 'auto' },
        axisLine: { lineStyle: { color: c.split } },
      },
      yAxis: [
        {
          type: 'value',
          name: '收盘',
          scale: true,
          axisLabel: { color: c.axis, fontSize: 10 },
          splitLine: { lineStyle: { color: c.split } },
          nameTextStyle: { color: c.axis, fontSize: 10 },
        },
        {
          type: 'value',
          name: 'OI',
          scale: true,
          axisLabel: { color: c.axis, fontSize: 10 },
          splitLine: { show: false },
          nameTextStyle: { color: c.axis, fontSize: 10 },
        },
      ],
      series: [
        {
          name: '收盘',
          type: 'line',
          yAxisIndex: 0,
          data: closes,
          showSymbol: false,
          lineStyle: { width: 1.8, color: c.accent },
          itemStyle: { color: c.accent },
        },
        {
          name: 'OI',
          type: 'line',
          yAxisIndex: 1,
          data: ois,
          showSymbol: false,
          lineStyle: { width: 1.4, color: c.oi },
          itemStyle: { color: c.oi },
        },
      ],
    };
  }

  function buildGldOption(dates, tons, changes) {
    var echartsLib = ensureEcharts();
    var c = pmThemeColors();
    var labels = [];
    var i;
    for (i = 0; i < dates.length; i++) labels.push(shortTradeDate(dates[i]));
    var areaColor = 'rgba(22, 119, 255, 0.22)';
    if (echartsLib && echartsLib.graphic && echartsLib.graphic.LinearGradient) {
      areaColor = new echartsLib.graphic.LinearGradient(0, 0, 0, 1, [
        { offset: 0, color: 'rgba(22, 119, 255, 0.35)' },
        { offset: 1, color: 'rgba(22, 119, 255, 0.02)' },
      ]);
    }
    return {
      backgroundColor: 'transparent',
      animation: false,
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg,
        borderColor: c.tipBorder,
        textStyle: { color: c.tipText, fontSize: 12 },
        formatter: function (params) {
          var p = params && params[0];
          if (!p) return '';
          var idx = p.dataIndex;
          var chg = changes[idx];
          var chgText = chg == null ? '--' : ((chg >= 0 ? '+' : '') + chg.toFixed(2));
          return (dates[idx] || p.axisValue) +
            '<br/>持仓：' + (p.value == null ? '--' : p.value) + ' 吨' +
            '<br/>日变化：' + chgText + ' 吨';
        },
      },
      legend: { show: false },
      grid: { top: 30, left: 50, right: 50, bottom: 30 },
      xAxis: {
        type: 'category',
        data: labels,
        boundaryGap: false,
        axisLabel: { color: c.axis, fontSize: 10, rotate: 45, interval: 'auto' },
        axisLine: { lineStyle: { color: c.split } },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: c.axis, fontSize: 10 },
        splitLine: { lineStyle: { color: c.split } },
      },
      series: [
        {
          name: 'GLD 持仓',
          type: 'line',
          data: tons,
          showSymbol: false,
          lineStyle: { width: 1.8, color: c.accent },
          itemStyle: { color: c.accent },
          areaStyle: { color: areaColor },
        },
      ],
    };
  }

  function renderAuFutChart(box, dates, closes, ois) {
    if (ensureEcharts()) {
      var wrap = box.querySelector('[data-pm-chart-wrap="au-fut"]');
      var host;
      if (!wrap) {
        var oldSvg = box.querySelector('.au-fut-chart');
        if (oldSvg && oldSvg.parentNode) oldSvg.parentNode.removeChild(oldSvg);
        host = el('div', {
          className: 'pm-echart-box',
          dataset: { pmChart: 'au-fut' },
          style: { height: '220px', width: '100%' },
        });
        wrap = el('div', {
          className: 'au-fut-chart pm-echart-wrap',
          dataset: { pmChartWrap: 'au-fut' },
        }, host);
        box.appendChild(wrap);
      } else {
        host = wrap.querySelector('.pm-echart-box');
      }
      initPmChart(host, buildAuFutOption(dates, closes, ois));
      return;
    }
    var eWrap = box.querySelector('[data-pm-chart-wrap="au-fut"]');
    if (eWrap) {
      disposePmChartsIn(eWrap);
      if (eWrap.parentNode) eWrap.parentNode.removeChild(eWrap);
    }
    var prev = box.querySelector('.au-fut-chart');
    if (prev && prev.parentNode) prev.parentNode.removeChild(prev);
    var chart = renderDualSparkline(closes, ois);
    if (chart) box.appendChild(chart);
  }

  function renderGldEtfChart(box, points) {
    if (!box) return;
    var dates = [];
    var tons = [];
    var changes = [];
    var i;
    for (i = 0; i < points.length; i++) {
      dates.push(fmtTradeDate(points[i].trade_date));
      tons.push(toFiniteNum(points[i].tons));
      changes.push(toFiniteNum(points[i].change_tons));
    }
    if (ensureEcharts()) {
      var wrap = box.querySelector('[data-pm-chart-wrap="gld"]');
      var host;
      if (!wrap) {
        var oldSvg = box.querySelector('.gld-etf-chart');
        if (oldSvg && oldSvg.parentNode) oldSvg.parentNode.removeChild(oldSvg);
        host = el('div', {
          className: 'pm-echart-box',
          dataset: { pmChart: 'gld' },
          style: { height: '220px', width: '100%' },
        });
        wrap = el('div', {
          className: 'gld-etf-chart au-fut-chart pm-echart-wrap',
          dataset: { pmChartWrap: 'gld' },
        },
          el('div', { className: 'au-fut-legend text-muted' },
            el('span', { className: 'au-fut-legend-close' }, 'GLD 持仓（吨）'),
          ),
          host,
        );
        var metrics = box.querySelector('.gold-miner-metrics');
        if (metrics && metrics.nextSibling) box.insertBefore(wrap, metrics.nextSibling);
        else box.appendChild(wrap);
      } else {
        host = wrap.querySelector('.pm-echart-box');
      }
      initPmChart(host, buildGldOption(dates, tons, changes));
      return;
    }
    var eWrap = box.querySelector('[data-pm-chart-wrap="gld"]');
    if (eWrap) {
      disposePmChartsIn(eWrap);
      if (eWrap.parentNode) eWrap.parentNode.removeChild(eWrap);
    }
    var chart = renderSparkline(tons);
    if (!chart) return;
    var old = box.querySelector('.gld-etf-chart');
    if (old && old.parentNode) old.parentNode.removeChild(old);
    var metrics2 = box.querySelector('.gold-miner-metrics');
    if (metrics2 && metrics2.nextSibling) box.insertBefore(chart, metrics2.nextSibling);
    else box.appendChild(chart);
  }

  function svgNode(tag, attrs) {
    var node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (attrs[k] != null) node.setAttribute(k, String(attrs[k]));
    });
    return node;
  }

  function seriesPath(values, width, height, padY) {
    var arr = [];
    var i;
    for (i = 0; i < values.length; i++) {
      var n = Number(values[i]);
      arr.push(Number.isFinite(n) ? n : null);
    }
    var finite = arr.filter(function (n) { return n != null; });
    if (finite.length < 2) return '';
    var min = Math.min.apply(null, finite);
    var max = Math.max.apply(null, finite);
    var span = max - min || 1;
    var innerH = height - padY * 2;
    var n = arr.length;
    var parts = [];
    var started = false;
    for (i = 0; i < n; i++) {
      if (arr[i] == null) continue;
      var x = (i / (n - 1)) * width;
      var y = padY + (1 - (arr[i] - min) / span) * innerH;
      if (!started) {
        parts.push('M' + x.toFixed(2) + ' ' + y.toFixed(2));
        started = true;
      } else {
        parts.push('L' + x.toFixed(2) + ' ' + y.toFixed(2));
      }
    }
    return parts.join(' ');
  }

  function renderSparkline(values, opts) {
    opts = opts || {};
    var w = opts.width || 320;
    var h = opts.height || 56;
    var path = seriesPath(values, w, h, 6);
    if (!path) return null;
    var svg = svgNode('svg', {
      viewBox: '0 0 ' + w + ' ' + h,
      preserveAspectRatio: 'none',
      class: 'gld-etf-sparkline au-fut-sparkline',
      width: '100%',
      height: String(h),
      role: 'img',
    });
    svg.setAttribute('aria-label', opts.label || 'GLD 90 日持仓');
    svg.appendChild(svgNode('path', {
      d: path,
      fill: 'none',
      stroke: 'currentColor',
      'stroke-width': '1.8',
      class: 'au-fut-line-close',
    }));
    return el('div', { className: 'gld-etf-chart au-fut-chart' },
      el('div', { className: 'au-fut-legend text-muted' },
        el('span', { className: 'au-fut-legend-close' }, opts.legend || 'GLD 持仓（吨）'),
      ),
      svg,
    );
  }

  async function loadGldEtfSpark(box, seq) {
    try {
      var data = await api('composite/gold-etf-history?product=GLD&days=90', { timeoutMs: 15000 });
      if (seq && seq !== _extraChartSeq) return;
      var points = (data && data.points) || [];
      if (points.length < 2) {
        showExtraChartHint(box, '历史数据积累中（每日采集后自动补充）');
        return;
      }
      renderGldEtfChart(box, points);
    } catch (err) {
      console.error('[precious] gld etf history error:', err);
    }
  }

  function renderDualSparkline(closeArr, oiArr) {
    var closePath = seriesPath(closeArr, 320, 80, 6);
    var oiPath = seriesPath(oiArr, 320, 80, 6);
    if (!closePath && !oiPath) return null;
    var svg = svgNode('svg', {
      viewBox: '0 0 320 80',
      preserveAspectRatio: 'none',
      class: 'au-fut-sparkline',
      width: '100%',
      height: '80',
      role: 'img',
    });
    svg.setAttribute('aria-label', '沪金 30 日收盘价与持仓量');
    if (oiPath) {
      var oiEl = svgNode('path', {
        d: oiPath,
        fill: 'none',
        stroke: 'currentColor',
        'stroke-width': '1.4',
        class: 'au-fut-line-oi',
      });
      svg.appendChild(oiEl);
    }
    if (closePath) {
      var closeEl = svgNode('path', {
        d: closePath,
        fill: 'none',
        stroke: 'currentColor',
        'stroke-width': '1.8',
        class: 'au-fut-line-close',
      });
      svg.appendChild(closeEl);
    }
    var wrap = el('div', { className: 'au-fut-chart' },
      el('div', { className: 'au-fut-legend text-muted' },
        el('span', { className: 'au-fut-legend-close' }, '收盘价'),
        el('span', { className: 'au-fut-legend-oi' }, '持仓量 OI'),
      ),
      svg,
    );
    return wrap;
  }

  async function loadPmNews(fullRebuild) {
    var box = $('pm-news-content');
    var meta = $('pm-news-meta');
    if (!box) return;
    if (_newsController) _newsController.abort();
    _newsController = new AbortController();
    var seq = ++_newsRequestSeq;
    if (fullRebuild) {
      if (meta) meta.textContent = '查询中…';
      showLoading(box);
    }
    try {
      var data = await api('composite/gold-news-sentiment?limit=20', {
        signal: _newsController.signal,
        timeoutMs: 15000,
      });
      if (seq !== _newsRequestSeq) return;
      var items = (data && data.items) || [];
      if (!items.length) {
        if (meta) meta.textContent = '筛选后 0 条';
        showEmpty(box, '暂无匹配贵金属快讯');
        return;
      }
      renderPmNews(box, items);
      var sum = (data && data.summary) || {};
      if (meta) {
        meta.textContent = '利多 ' + (sum.bullish || 0) +
          ' / 利空 ' + (sum.bearish || 0) +
          ' / 中性 ' + (sum.neutral || 0) +
          ' · 每 30 秒更新';
      }
    } catch (err) {
      if (seq !== _newsRequestSeq) return;
      console.error('[precious] pm news error:', err);
      if (meta) meta.textContent = '查询失败';
      if (fullRebuild) showError(box, '贵金属快讯加载失败：' + err.message);
    } finally {
      if (seq === _newsRequestSeq) _newsController = null;
    }
  }

  function matchPmNews(item) {
    var text = String((item && item.title) || '') + String((item && item.summary) || '');
    var i;
    var hit = false;
    for (i = 0; i < PM_NEWS_KEYS.length; i++) {
      if (text.indexOf(PM_NEWS_KEYS[i]) !== -1) { hit = true; break; }
    }
    if (!hit) return false;
    for (i = 0; i < PM_NEWS_EXCLUDE.length; i++) {
      if (text.indexOf(PM_NEWS_EXCLUDE[i]) !== -1) return false;
    }
    return true;
  }

  function newsVerdictCls(verdict) {
    if (verdict === '利多') return 'badge-danger';
    if (verdict === '利空') return 'badge-success';
    return 'badge-muted';
  }

  function renderPmNews(box, records) {
    box.innerHTML = '';
    var list = el('div', { className: 'pm-news-list' });
    records.forEach(function (item) {
      var summary = item.summary ? String(item.summary) : '';
      var verdict = item.verdict || '中性';
      var row = el('div', { className: 'pm-news-item' + (summary ? ' pm-news-expandable' : '') },
        el('div', { className: 'pm-news-time text-muted' },
          el('span', {}, item.time ? formatTime(item.time) : '--'),
          el('span', { className: 'badge ' + newsVerdictCls(verdict), style: { marginLeft: '8px' } }, verdict),
        ),
        el('div', { className: 'pm-news-title' }, item.title || '--'),
        summary ? el('div', { className: 'pm-news-summary' }, summary) : null,
      );
      if (summary) {
        row.addEventListener('click', function () {
          row.classList.toggle('open');
        });
      }
      list.append(row);
    });
    box.append(list);
  }

  function fetchCrossRatios(signal, seq) {
    api('composite/gold-cross-ratios', { signal: signal, timeoutMs: 10000 })
      .then(function (data) {
        if (seq && seq !== _auAuxRequestSeq) return;
        _crossCache = data || {};
        renderPmRatio();
      })
      .catch(function (err) {
        if (seq && seq !== _auAuxRequestSeq) return;
        console.error('[precious] gold-cross-ratios error:', err);
      });
  }

  async function loadPmRatio(fullRebuild, signal, seq) {
    var box = $('pm-ratio-content');
    var meta = $('pm-ratio-meta');
    if (!box) return;
    if (fullRebuild) {
      if (meta) meta.textContent = '查询中…';
      showLoading(box);
    }
    fetchCrossRatios(signal, seq);
    try {
      var data = await api('tushare/index/quote/global?ts_code=SPX&limit=2', {
        signal: signal,
        timeoutMs: 20000,
      });
      if (seq && seq !== _auAuxRequestSeq) return;
      var rows = (data && (data.items || data.data)) || [];
      var sorted = sortByTradeDate(rows);
      var latest = sorted.length ? sorted[sorted.length - 1] : {};
      var close = latest.close != null ? Number(latest.close) : null;
      _spxClose = Number.isFinite(close) ? close : null;
      renderPmRatio();
      if (meta) meta.textContent = latest.trade_date ? ('标普 ' + latest.trade_date + ' · 每 5 分钟更新') : '每 5 分钟更新';
    } catch (err) {
      if (seq && seq !== _auAuxRequestSeq) return;
      console.error('[precious] pm ratio error:', err);
      if (meta) meta.textContent = '查询失败';
      if (fullRebuild) showError(box, '比价加载失败：' + err.message);
      else renderPmRatio();
    }
  }

  function renderPmRatio() {
    var box = $('pm-ratio-content');
    if (!box) return;
    var ctx = _goldContextCache || null;
    var gsr = (ctx && ctx.gold_silver_ratio) || {};
    var pp = (ctx && ctx.price_percentile) || {};
    var goldUsd = Number(pp.current_usd_per_oz);
    var ratio = Number(gsr.current_ratio);
    var goldSilver = ctx ? fmtFixed(ratio, 2) : '--';
    var goldSilverNote = ctx
      ? joinNotes([pctNote(gsr.pct_in_window), gsr.flag ? String(gsr.flag) : ''])
      : '等待宏观驱动数据';
    var goldSpx = '--';
    var goldSpxNote = '标普收盘 / 伦敦金 USD/oz · 每单位标普对应多少盎司金';
    if (_spxClose == null) {
      goldSpxNote = ctx ? '等待标普收盘价' : '等待宏观驱动与标普数据';
    } else if (!Number.isFinite(goldUsd) || goldUsd === 0) {
      goldSpxNote = '等待伦敦金价格（宏观驱动）';
    } else {
      goldSpx = fmtFixed(_spxClose / goldUsd, 2);
      goldSpxNote = '标普 ' + fmtFixed(_spxClose, 2) + ' / 伦敦金 ' +
        fmtFixed(goldUsd, 2) + ' · 每单位标普约合 ' + goldSpx + ' 盎司金';
    }
    box.innerHTML = '';
    var grid = el('div', { className: 'pm-ratio-grid' },
      el('div', { className: 'card pm-ratio-card' },
        el('div', { className: 'pm-ratio-label text-muted' }, '金银比'),
        el('div', { className: 'pm-ratio-value' }, goldSilver),
        el('div', { className: 'pm-ratio-note text-muted' }, goldSilverNote || '金价 / 银价'),
      ),
      el('div', { className: 'card pm-ratio-card' },
        el('div', { className: 'pm-ratio-label text-muted' }, '金 / 标普比价'),
        el('div', { className: 'pm-ratio-value' }, goldSpx),
        el('div', { className: 'pm-ratio-note text-muted' }, goldSpxNote),
      ),
    );
    box.append(grid);

    var cross = _crossCache || {};
    var ratios = cross.ratios || {};
    var miners = cross.miners || {};
    var sub = el('div', { className: 'gold-miner-metrics', style: { marginTop: '12px' } });
    sub.append(
      miniRatioCell('金铂比', ratios.gold_platinum, 'XAU / XPT'),
      miniRatioCell('金铜比', ratios.gold_copper, 'XAU / HG=F'),
      miniRatioCell('金油比', ratios.gold_oil, 'XAU / CL=F'),
    );
    box.append(sub);

    var minerRow = el('div', { className: 'gold-miner-metrics', style: { marginTop: '12px' } });
    ['GDX', 'GDXJ', 'SIL', 'SILJ'].forEach(function (sym) {
      minerRow.append(minerIndexCell(sym, miners[sym]));
    });
    box.append(minerRow);

    var interpLines = [];
    if (ctx && Number.isFinite(ratio)) {
      var gsPct = Number(gsr.pct_in_window);
      var gsFlag = gsr.flag ? String(gsr.flag) : '--';
      var gsLine = '金银比 ' + fmtFixed(ratio, 2);
      if (Number.isFinite(gsPct)) {
        gsLine += '，处于 3 年 ' + fmtFixed(gsPct, 0) + '% 分位（' + gsFlag + '）';
        if (gsPct < 20) gsLine += '（历史经验：<50 常对应牛市顶部区）';
        else if (gsPct > 80) gsLine += '（>80 常对应工业需求疲软/衰退预期）';
      } else {
        gsLine += '（' + gsFlag + '）';
      }
      interpLines.push(gsLine);
    }
    var backendLines = cross.interpretation || [];
    var bi;
    for (bi = 0; bi < backendLines.length; bi++) {
      if (backendLines[bi]) interpLines.push(String(backendLines[bi]));
    }
    if (_spxClose != null && Number.isFinite(goldUsd) && goldUsd > 0) {
      interpLines.push(
        '金/标普 ' + goldSpx + '：标普 ' + fmtFixed(_spxClose, 2) +
        ' ÷ 伦敦金 ' + fmtFixed(goldUsd, 2) + '（比值上升=避险占优）'
      );
    }
    if (interpLines.length) {
      var interpList = el('div', { className: 'gold-miner-messages', style: { marginTop: '12px' } });
      interpLines.slice(0, 5).forEach(function (line) {
        interpList.append(el('div', {}, String(line)));
      });
      box.append(interpList);
    }
  }

  function miniRatioCell(label, blk, fallbackNote) {
    blk = blk || {};
    var value = blk.available ? fmtFixed(blk.value, 2) : '--';
    var note = blk.available
      ? (blk.note || fallbackNote)
      : (blk.error || blk.note || fallbackNote || '暂不可用');
    return el('div', { className: 'gold-miner-metric' },
      el('div', { className: 'gold-miner-metric-label' }, label),
      el('div', { className: 'gold-miner-metric-value' }, value),
      el('div', { className: 'text-muted', style: { fontSize: '11px' } }, note),
    );
  }

  function minerIndexCell(sym, blk) {
    blk = blk || {};
    var price = blk.available ? fmtFixed(blk.price, 2) : '--';
    var pct = Number(blk.change_percent);
    var cls = blk.available ? signedCls(pct) : 'text-flat';
    var pctText = blk.available && Number.isFinite(pct) ? signedPctText(pct) : (blk.error || '--');
    return el('div', { className: 'gold-miner-metric' },
      el('div', { className: 'gold-miner-metric-label' }, sym),
      el('div', { className: 'gold-miner-metric-value ' + cls }, price),
      el('div', { className: 'precious-card-change ' + cls }, pctText),
    );
  }

  // ===== 金价波动率指数（gold-vol-index：已实现波动率代理 + 预留 GVZ 隐含） =====
  async function loadGoldVol(fullRebuild, signal, seq) {
    var box = $('pm-vol-content');
    var meta = $('pm-vol-meta');
    if (!box) return;
    if (fullRebuild) showLoading(box, '计算金价波动率…');
    try {
      var data = await api('composite/gold-vol-index', { signal: signal, timeoutMs: 12000 });
      if (meta) {
        meta.textContent = '数据截至 ' + (data.data_as_of || '--') + ' · 源 ' + ((data.sources && data.sources.gold_spot) || '');
      }
      box.innerHTML = '';
      var main = data.realized_30d;
      var mainEl = el('div', { className: 'gold-miner-metric' },
        el('div', { className: 'gold-miner-metric-label' }, '30日已实现波动率（年化）'),
        el('div', { className: 'gold-miner-metric-value' }, (main != null ? Number(main).toFixed(2) + '%' : '--')),
        el('div', { className: 'precious-card-change text-muted' }, '数据截至 ' + (data.data_as_of || '--')),
      );
      box.append(mainEl);
      var stats = [
        ['20日', data.realized_20d], ['60日', data.realized_60d],
        ['EWMA(0.94)', data.ewma_30d],
      ];
      var row = el('div', { style: { display: 'flex', gap: '12px', flexWrap: 'wrap', marginTop: '8px' } });
      stats.forEach(function (it) {
        row.append(el('span', { className: 'text-muted' },
          it[0] + ' ' + (it[1] != null ? Number(it[1]).toFixed(2) + '%' : '--')));
      });
      box.append(row);
      if (data.gvz != null) {
        box.append(el('div', { className: 'precious-card-change', style: { marginTop: '6px' } },
          'GVZ 指数 ' + Number(data.gvz).toFixed(2) + '（隐含波动率，期权链）'));
      } else {
        box.append(el('div', { className: 'text-muted', style: { marginTop: '6px', fontSize: '12px' } },
          '隐含 GVZ（期权链）暂不可得：' + ((data.sources && data.sources.option_chain) || '无源') + ' · 当前为已实现波动率代理'));
      }
      if (data.note) {
        box.append(el('div', { className: 'text-muted', style: { marginTop: '4px', fontSize: '12px' } }, data.note));
      }
    } catch (err) {
      console.error('[precious] gold-vol-index error:', err);
      if (fullRebuild) showError(box, '金价波动率加载失败：' + err.message);
    }
  }

  // ===== 资金持仓与库存（gold-market-extra：GLD/SLV ETF 持仓 + DXY + 上期所仓单） =====
  var EXTRA_REFRESH_MS = 30 * 60 * 1000;

  function bindExtraRefreshBtn() {
    var btn = $('gold-extra-refresh-btn');
    if (btn && !btn.dataset.bound) {
      btn.addEventListener('click', function () { loadGoldExtra(true); });
      btn.dataset.bound = '1';
    }
  }

  function startExtraRefresh() {
    stopExtraRefresh();
    _extraActive = true;
    loadGoldExtra(true).finally(scheduleExtraRefresh);
  }

  function stopExtraRefresh() {
    _extraActive = false;
    if (_extraTimer) { clearTimeout(_extraTimer); _extraTimer = null; }
    _extraRequestSeq += 1;
    _extraChartSeq += 1;
    if (_extraController) { _extraController.abort(); _extraController = null; }
  }

  function scheduleExtraRefresh() {
    if (!_extraActive) return;
    _extraTimer = setTimeout(function () {
      _extraTimer = null;
      loadGoldExtra(false).finally(scheduleExtraRefresh);
    }, EXTRA_REFRESH_MS);
  }

  async function loadGoldExtra(fullRebuild) {
    var box = $('gold-extra-content');
    var meta = $('gold-extra-meta');
    if (!box) return;
    if (_extraController) _extraController.abort();
    _extraController = new AbortController();
    var seq = ++_extraRequestSeq;
    if (fullRebuild) {
      disposePmChartsIn(box);
      if (meta) meta.textContent = '查询中…';
      showLoading(box);
    }
    try {
      var data = await api('composite/gold-market-extra', {
        signal: _extraController.signal,
        timeoutMs: 30000,
      });
      if (seq !== _extraRequestSeq) return;
      renderGoldExtra(box, data || {});
      loadExtraMetricChart(box, _extraChartMetric, ++_extraChartSeq);
      if (meta) meta.textContent = '每 30 分钟更新';
    } catch (err) {
      if (seq !== _extraRequestSeq) return;
      console.error('[precious] gold extra error:', err);
      if (meta) meta.textContent = '查询失败';
      if (fullRebuild) showError(box, '资金持仓加载失败：' + err.message);
    } finally {
      if (seq === _extraRequestSeq) _extraController = null;
    }
  }

  function fmtTons(v, digits) {
    var n = Number(v);
    return Number.isFinite(n) ? n.toLocaleString('zh-CN', {
      minimumFractionDigits: digits == null ? 2 : digits,
      maximumFractionDigits: digits == null ? 2 : digits,
    }) : '--';
  }

  function renderGoldExtra(box, data) {
    var chartWrap = box.querySelector('[data-pm-chart-wrap="gld"]') ||
      box.querySelector('[data-pm-chart-wrap="extra"]');
    var hint = box.querySelector('.pm-extra-chart-hint');
    if (chartWrap && chartWrap.parentNode) chartWrap.parentNode.removeChild(chartWrap);
    if (hint && hint.parentNode) hint.parentNode.removeChild(hint);
    box.innerHTML = '';
    if (!data || data.error) {
      if (chartWrap) disposePmChartsIn(chartWrap);
      showEmpty(box, (data && (data.detail || data.error)) || '暂无资金持仓数据');
      return;
    }
    var etf = data.etf || {};
    var gld = etf.gld || {};
    var slv = etf.slv || {};
    var dxy = data.dxy || {};
    var wh = data.warehouse || {};
    var au = wh.au || {};
    var ag = wh.ag || {};
    var xau = data.xau_usd || {};
    var xag = data.xag_usd || {};
    var xauPx = Number(xau.price);
    var xagPx = Number(xag.price);
    var xauOk = !!xau.available && Number.isFinite(xauPx) && xauPx > 0;
    var xagOk = !!xag.available && Number.isFinite(xagPx) && xagPx > 0;
    var gsrVal = (xauOk && xagOk) ? (xauPx / xagPx) : null;
    var gsrOk = gsrVal != null && Number.isFinite(gsrVal);

    var metrics = el('div', { className: 'gold-miner-metrics' });
    metrics.append(
      extraMetricCell('GLD 持仓',
        gld.available ? fmtTons(gld.tons) + ' 吨' : '--',
        gld.available ? tonFlag(gld.change_tons) : 'NA',
        gld.available
          ? ((gld.change_tons != null ? '较上日 ' + signedFixed(gld.change_tons) + ' 吨 · ' : '') + (gld.date || ''))
          : (gld.error || '不可用'),
        'gld'),
      extraMetricCell('SLV 持仓',
        slv.available ? fmtTons(slv.tons) + ' 吨' : '--',
        slv.available ? tonFlag(slv.change_tons) : 'NA',
        slv.available
          ? ((slv.change_tons != null ? '较上日 ' + signedFixed(slv.change_tons) + ' 吨 · ' : '日变化待更新 · ') + (slv.as_of || ''))
          : (slv.error || '不可用'),
        'slv'),
      extraMetricCell('美元指数',
        dxy.available ? fmtFixed(dxy.value, 2) : '--',
        dxy.available ? tonFlag(dxy.change_pct) : 'NA',
        dxy.available
          ? ((dxy.change_pct != null ? signedPctText(dxy.change_pct) + ' · ' : '') + (dxy.trade_date || ''))
          : (dxy.error || '不可用'),
        'dxy'),
      extraMetricCell('沪金仓单',
        au.available ? fmtTons(au.vol_kg, 0) + ' 千克' : '--',
        au.available ? tonFlag(au.vol_chg_kg) : 'NA',
        au.available
          ? ((au.vol_chg_kg != null ? signedFixed(au.vol_chg_kg) + ' · ' : '') + (au.trade_date || ''))
          : (au.error || '不可用'),
        'au_wh'),
      extraMetricCell('沪银仓单',
        ag.available ? fmtTons(ag.vol_kg, 0) + ' 千克' : '--',
        ag.available ? tonFlag(ag.vol_chg_kg) : 'NA',
        ag.available
          ? ((ag.vol_chg_kg != null ? signedFixed(ag.vol_chg_kg) + ' · ' : '') + (ag.trade_date || ''))
          : (ag.error || '不可用'),
        'ag_wh'),
      extraMetricCell('金银比',
        gsrOk ? fmtFixed(gsrVal, 2) : '--',
        gsrOk ? 'OK' : 'NA',
        gsrOk ? '伦敦金/伦敦银 · 点击查看走势' : '点击查看走势',
        'gsr'),
      extraMetricCell('伦敦金',
        xauOk ? (fmtFixed(xau.price, 2) + ' USD/oz') : '--',
        xauOk ? tonFlag(xau.change_pct) : 'NA',
        xauOk
          ? ((xau.change_pct != null ? signedPctText(xau.change_pct) + ' · ' : '') + (xau.note || '点击查看走势'))
          : (xau.note || '点击查看走势'),
        'xau_usd'),
      extraMetricCell('伦敦银',
        xagOk ? (fmtFixed(xag.price, 2) + ' USD/oz') : '--',
        xagOk ? tonFlag(xag.change_pct) : 'NA',
        xagOk
          ? ((xag.change_pct != null ? signedPctText(xag.change_pct) + ' · ' : '') + (xag.note || '点击查看走势'))
          : (xag.note || '点击查看走势'),
        'xag_usd'),
      extraMetricCell('TIPS 10Y', '--', 'NA', '点击查看走势', 'tips_10y'),
    );
    box.append(metrics);
    overlayExtraSpots(_lastPmItems);
    if (chartWrap) box.appendChild(chartWrap);
    if (hint) box.appendChild(hint);
    var lines = data.interpretation || [];
    if (lines.length) {
      var list = el('div', { className: 'gold-miner-messages', style: { marginTop: '12px' } });
      lines.slice(0, 6).forEach(function (line) {
        list.append(el('div', {}, String(line)));
      });
      box.append(list);
    }
  }

  function extraMetricCell(label, value, flag, note, metric) {
    var cls = 'gold-miner-metric pm-metric-tab';
    if (metric && metric === _extraChartMetric) cls += ' active';
    return el('div', {
      className: cls,
      dataset: { extraMetric: metric || '' },
      role: 'button',
      tabindex: '0',
      onclick: function () { onExtraMetricClick(metric); },
    },
      el('div', { className: 'gold-miner-metric-label' }, label),
      el('div', { className: 'gold-miner-metric-value' }, value),
      el('div', { className: 'text-muted', style: { fontSize: '11px', marginTop: '2px' } }, note || ''),
      el('span', { className: 'badge ' + (flag === 'OK' ? 'badge-success' : flag === 'WARN' ? 'badge-warning' : 'badge-muted') }, flag || 'NA'),
    );
  }

  function onExtraMetricClick(metric) {
    if (!metric || metric === _extraChartMetric) return;
    _extraChartMetric = metric;
    var box = $('gold-extra-content');
    if (!box) return;
    var tabs = box.querySelectorAll('.pm-metric-tab');
    var i;
    for (i = 0; i < tabs.length; i++) {
      if (tabs[i].getAttribute('data-extra-metric') === metric) tabs[i].classList.add('active');
      else tabs[i].classList.remove('active');
    }
    loadExtraMetricChart(box, metric, ++_extraChartSeq);
  }

  function insertAfterExtraMetrics(box, node) {
    var metrics = box.querySelector('.gold-miner-metrics');
    if (metrics && metrics.nextSibling) box.insertBefore(node, metrics.nextSibling);
    else box.appendChild(node);
  }

  function removeExtraChartVisuals(box) {
    if (!box) return;
    var wraps = box.querySelectorAll('[data-pm-chart-wrap]');
    var i;
    for (i = 0; i < wraps.length; i++) {
      disposePmChartsIn(wraps[i]);
      if (wraps[i].parentNode) wraps[i].parentNode.removeChild(wraps[i]);
    }
    var oldSvg = box.querySelector('.gld-etf-chart');
    if (oldSvg && oldSvg.parentNode) oldSvg.parentNode.removeChild(oldSvg);
    var hint = box.querySelector('.pm-extra-chart-hint');
    if (hint && hint.parentNode) hint.parentNode.removeChild(hint);
  }

  function showExtraChartHint(box, text) {
    removeExtraChartVisuals(box);
    insertAfterExtraMetrics(box, el('div', { className: 'pm-extra-chart-hint text-muted' },
      text || '历史数据积累中（每日采集后自动补充）'));
  }

  function buildExtraHistoryOption(title, dates, values, changes, unit) {
    var c = pmThemeColors();
    var labels = [];
    var i;
    for (i = 0; i < dates.length; i++) labels.push(shortTradeDate(dates[i]));
    return {
      backgroundColor: 'transparent',
      animation: false,
      title: {
        text: title,
        left: 0,
        top: 0,
        textStyle: { color: c.axis, fontSize: 11, fontWeight: 'normal' },
      },
      tooltip: {
        trigger: 'axis',
        backgroundColor: c.tipBg,
        borderColor: c.tipBorder,
        textStyle: { color: c.tipText, fontSize: 12 },
        formatter: function (params) {
          var p = params && params[0];
          if (!p) return '';
          var idx = p.dataIndex;
          var chg = changes[idx];
          var chgText = chg == null ? '--' : ((chg >= 0 ? '+' : '') + Number(chg).toFixed(2));
          var unitText = unit ? (' ' + unit) : '';
          return (dates[idx] || p.axisValue) +
            '<br/>value：' + (p.value == null ? '--' : p.value) + unitText +
            '<br/>change：' + chgText + unitText;
        },
      },
      legend: { show: false },
      grid: { top: 28, left: 50, right: 50, bottom: 30 },
      xAxis: {
        type: 'category',
        data: labels,
        boundaryGap: false,
        axisLabel: { color: c.axis, fontSize: 10, rotate: 45, interval: 'auto' },
        axisLine: { lineStyle: { color: c.split } },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: c.axis, fontSize: 10 },
        splitLine: { lineStyle: { color: c.split } },
      },
      series: [
        {
          name: title,
          type: 'line',
          data: values,
          showSymbol: false,
          lineStyle: { width: 1.8, color: c.accent },
          itemStyle: { color: c.accent },
        },
      ],
    };
  }

  function renderExtraHistoryChart(box, metric, points) {
    var meta = EXTRA_METRIC_META[metric] || { title: metric, unit: '' };
    var dates = [];
    var values = [];
    var changes = [];
    var i;
    for (i = 0; i < points.length; i++) {
      dates.push(fmtTradeDate(points[i].date || points[i].trade_date));
      values.push(toFiniteNum(points[i].value != null ? points[i].value : points[i].tons));
      changes.push(toFiniteNum(points[i].change != null ? points[i].change : points[i].change_tons));
    }
    var hint = box.querySelector('.pm-extra-chart-hint');
    if (hint && hint.parentNode) hint.parentNode.removeChild(hint);
    if (ensureEcharts()) {
      var wrap = box.querySelector('[data-pm-chart-wrap="gld"]') ||
        box.querySelector('[data-pm-chart-wrap="extra"]');
      var host;
      var legend;
      if (!wrap) {
        var oldSvg = box.querySelector('.gld-etf-chart');
        if (oldSvg && oldSvg.parentNode) oldSvg.parentNode.removeChild(oldSvg);
        host = el('div', {
          className: 'pm-echart-box',
          dataset: { pmChart: 'extra' },
          style: { height: '220px', width: '100%' },
        });
        wrap = el('div', {
          className: 'gld-etf-chart au-fut-chart pm-echart-wrap',
          dataset: { pmChartWrap: 'extra' },
        },
          el('div', { className: 'au-fut-legend text-muted' },
            el('span', { className: 'au-fut-legend-close' }, meta.title),
          ),
          host,
        );
        insertAfterExtraMetrics(box, wrap);
      } else {
        host = wrap.querySelector('.pm-echart-box');
        legend = wrap.querySelector('.au-fut-legend-close');
        if (legend) legend.textContent = meta.title;
        if (!host) {
          host = el('div', {
            className: 'pm-echart-box',
            dataset: { pmChart: 'extra' },
            style: { height: '220px', width: '100%' },
          });
          wrap.appendChild(host);
        }
      }
      initPmChart(host, buildExtraHistoryOption(meta.title, dates, values, changes, meta.unit));
      return;
    }
    var eWrap = box.querySelector('[data-pm-chart-wrap="gld"]') ||
      box.querySelector('[data-pm-chart-wrap="extra"]');
    if (eWrap) {
      disposePmChartsIn(eWrap);
      if (eWrap.parentNode) eWrap.parentNode.removeChild(eWrap);
    }
    var chart = renderSparkline(values, { legend: meta.title, label: meta.title });
    if (!chart) return;
    var old = box.querySelector('.gld-etf-chart');
    if (old && old.parentNode) old.parentNode.removeChild(old);
    insertAfterExtraMetrics(box, chart);
  }

  async function loadExtraMetricChart(box, metric, seq) {
    if (!box || !metric) return;
    if (metric === 'gld') {
      loadGldEtfSpark(box, seq);
      return;
    }
    try {
      var data = await api('composite/gold-extra-history?metric=' + encodeURIComponent(metric) + '&days=90', {
        timeoutMs: 20000,
      });
      if (seq && seq !== _extraChartSeq) return;
      var points = (data && data.points) || [];
      if (metric === 'slv' || points.length < 2) {
        showExtraChartHint(box, '历史数据积累中（每日采集后自动补充）');
        return;
      }
      renderExtraHistoryChart(box, metric, points);
    } catch (err) {
      if (seq && seq !== _extraChartSeq) return;
      console.error('[precious] extra history error:', err);
      showExtraChartHint(box, '历史数据积累中（每日采集后自动补充）');
    }
  }

  function tonFlag(v) {
    var n = Number(v);
    if (!Number.isFinite(n) || n === 0) return 'OK';
    return n > 0 ? 'OK' : 'WARN';
  }

  function signedPctText(v) {
    var n = Number(v);
    return Number.isFinite(n) ? (n >= 0 ? '+' : '') + n.toFixed(2) + '%' : '--';
  }

  FD.registerPage('precious', init);
})();
