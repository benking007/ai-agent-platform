/**
 * fin-data 贵金属行情页（实时查询）
 * 后端：/api/v1/realtime/precious-metals
 * 数据源：黄金价格网 res.huangjinjiage.com.cn/jin.js
 */
(function () {
  var FD = window.FD;
  var $ = FD.$, el = FD.el, api = FD.api;
  var formatNumber = FD.formatNumber, formatTime = FD.formatTime;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;

  var loaded = false;
  var loading = false;

  function init() {
    bindRefreshBtn();
    loadPrecious();
  }

  function bindRefreshBtn() {
    var btn = $('precious-refresh-btn');
    if (btn) btn.addEventListener('click', loadPrecious);
  }

  async function loadPrecious() {
    if (loading) return;
    loading = true;

    var meta = $('precious-meta');
    var list = $('precious-list');
    if (!list) { loading = false; return; }

    if (meta) meta.textContent = '查询中…';
    showLoading(list);

    try {
      var data = await api('realtime/precious-metals');

      // 后端正常返回 { success, source, timestamp, items, data, total_products }
      // 失败返回 { success:false, error, detail, items:[] }
      var items = data.items || [];

      if (data.success === false) {
        if (meta) meta.textContent = '上游失败：' + (data.detail || data.error || '--');
        list.innerHTML = '';
        showEmpty(list, '上游数据暂不可用（' + (data.source || '') + '）');
        loaded = true;
        return;
      }

      if (!items.length) {
        if (meta) meta.textContent = '共 0 条';
        showEmpty(list, '暂无贵金属行情');
        loaded = true;
        return;
      }

      if (meta) {
        var ts = data.timestamp ? formatTime(data.timestamp) : '';
        meta.textContent = '共 ' + items.length + ' 条' +
          (data.source ? ' · 来源 ' + data.source : '') +
          (ts ? ' · 更新于 ' + ts : '');
      }

      list.innerHTML = '';
      list.append(renderGrid(items));

      loaded = true;
    } catch (err) {
      console.error('[precious] load error:', err);
      if (meta) meta.textContent = '查询失败';
      showError(list, '加载失败：' + err.message);
    } finally {
      loading = false;
    }
  }

  function renderGrid(items) {
    var grid = el('div', { className: 'precious-grid' });
    items.forEach(function (item) {
      grid.append(renderItem(item));
    });
    return grid;
  }

  function renderItem(item) {
    var name = item.name || '--';
    var typeLabel = item.product_type_label || '';
    var current = item.current_price;
    var unit = item.unit || '';
    var changeAmt = item.change_amount;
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
    var chgText = changeAmt != null ? sign + Number(changeAmt).toFixed(2) : '--';
    var pctText = '';
    if (changePct != null && !isNaN(changePct)) {
      var pv = Number(changePct);
      pctText = (pv >= 0 ? '+' : '') + pv.toFixed(2) + '%';
    }

    return el('div', { className: 'card precious-card' },
      el('div', { className: 'precious-card-head' },
        el('div', { className: 'precious-card-name' }, name),
        typeLabel
          ? el('span', { className: 'badge badge-muted' }, typeLabel)
          : null,
      ),
      el('div', { className: 'precious-card-price ' + upDown },
        current != null ? Number(current).toFixed(2) : '--',
        unit ? el('span', { className: 'precious-unit' }, ' ' + unit) : null,
      ),
      el('div', { className: 'precious-card-change ' + upDown },
        chgText + (pctText ? '  ' + pctText : ''),
      ),
      el('div', { className: 'precious-card-extra' },
        renderKV('今开', openP != null ? Number(openP).toFixed(2) : '--'),
        renderKV('最高', highP != null ? Number(highP).toFixed(2) : '--'),
        renderKV('最低', lowP  != null ? Number(lowP).toFixed(2)  : '--'),
      ),
      ts ? el('div', { className: 'precious-card-ts text-muted' }, '更新 ' + ts) : null,
    );
  }

  function renderKV(k, v) {
    return el('div', { className: 'kv' },
      el('span', { className: 'kv-k' }, k),
      el('span', { className: 'kv-v' }, v),
    );
  }

  FD.registerPage('precious', init);
})();
