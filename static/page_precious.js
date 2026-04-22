/**
 * fin-data 贵金属行情页（实时查询）
 * 后端：/api/v1/realtime/precious-metals（服务端带 0.8s TTL 缓存）
 * 数据源：黄金价格网 res.huangjinjiage.com.cn/jin.js
 *
 * 特性
 * - 进入页面后 1 秒轮询自动刷新；离开页面立刻停止
 * - 价格变化时给卡片加红/绿闪烁背景（A 股习惯：红涨绿跌）
 */
(function () {
  var FD = window.FD;
  var $ = FD.$, el = FD.el, api = FD.api;
  var formatTime = FD.formatTime;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;

  var POLL_MS = 1000;                   // 轮询间隔
  var _pollTimer = null;
  var _loading = false;
  var _lastPrices = {};                 // { product_key: last_price }  用于比对触发闪烁
  var _cardByKey = {};                  // { product_key: DOM }        复用卡片避免闪烁重建

  function init() {
    bindRefreshBtn();
    loadPrecious(true);  // 首次：重建所有卡片
    startPolling();
    // 页面离开时自动停止轮询，避免后台空跑
    window.addEventListener('hashchange', onHashChange);
  }

  function onHashChange() {
    var hash = location.hash.replace('#', '').split('?')[0];
    if (hash !== 'precious') {
      stopPolling();
    } else if (!_pollTimer) {
      startPolling();
    }
  }

  function startPolling() {
    stopPolling();
    _pollTimer = setInterval(function () {
      loadPrecious(false);
    }, POLL_MS);
  }

  function stopPolling() {
    if (_pollTimer) {
      clearInterval(_pollTimer);
      _pollTimer = null;
    }
  }

  function bindRefreshBtn() {
    var btn = $('precious-refresh-btn');
    if (btn) btn.addEventListener('click', function () { loadPrecious(true); });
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
        meta.textContent = '共 ' + items.length + ' 条' +
          (data.source ? ' · 来源 ' + data.source : '') +
          (ts ? ' · 更新于 ' + ts : '');
      }

      if (fullRebuild || Object.keys(_cardByKey).length === 0) {
        rebuildGrid(list, items);
      } else {
        updateGrid(items);
      }
    } catch (err) {
      console.error('[precious] load error:', err);
      if (meta) meta.textContent = '查询失败';
      if (fullRebuild) showError(list, '加载失败：' + err.message);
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
      (current != null ? Number(current).toFixed(2) : '--'));
    setClass(card, '.precious-card-price', 'precious-card-price ' + upDown);

    var sign = (changeAmt != null && Number(changeAmt) >= 0) ? '+' : '';
    var chgText = changeAmt != null && !isNaN(changeAmt) ? sign + Number(changeAmt).toFixed(2) : '--';
    var pctText = '';
    if (changePct != null && !isNaN(changePct)) {
      var pv = Number(changePct);
      pctText = (pv >= 0 ? '+' : '') + pv.toFixed(2) + '%';
    }
    setText(card, '.precious-card-change', chgText + (pctText ? '  ' + pctText : ''));
    setClass(card, '.precious-card-change', 'precious-card-change ' + upDown);

    // 单位保持 current_price 所在的 span 不动
    setText(card, '.kv-open', openP != null ? Number(openP).toFixed(2) : '--');
    setText(card, '.kv-high', highP != null ? Number(highP).toFixed(2) : '--');
    setText(card, '.kv-low',  lowP  != null ? Number(lowP).toFixed(2)  : '--');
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
    var typeLabel = item.product_type_label || '';
    var current = item.current_price;
    var unit = item.unit || '';
    var changeAmt = item.change != null ? item.change : item.change_amount;
    var changePct = item.change_percent;
    var openP  = item.open_price;
    var highP  = item.high_price;
    var lowP   = item.low_price;
    var ts     = item.update_time || item.date || '';

    var upDown = 'text-flat';
    if (changeAmt != null && !isNaN(changeAmt)) {
      upDown = Number(changeAmt) > 0 ? 'rise' : Number(changeAmt) < 0 ? 'fall' : 'text-flat';
    }

    var sign = (changeAmt != null && Number(changeAmt) >= 0) ? '+' : '';
    var chgText = changeAmt != null && !isNaN(changeAmt) ? sign + Number(changeAmt).toFixed(2) : '--';
    var pctText = '';
    if (changePct != null && !isNaN(changePct)) {
      var pv = Number(changePct);
      pctText = (pv >= 0 ? '+' : '') + pv.toFixed(2) + '%';
    }

    var priceEl = el('div', { className: 'precious-card-price ' + upDown },
      current != null ? Number(current).toFixed(2) : '--',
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
        renderKV('今开', 'kv-open', openP != null ? Number(openP).toFixed(2) : '--'),
        renderKV('最高', 'kv-high', highP != null ? Number(highP).toFixed(2) : '--'),
        renderKV('最低', 'kv-low',  lowP  != null ? Number(lowP).toFixed(2)  : '--'),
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

  FD.registerPage('precious', init);
})();
