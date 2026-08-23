/**
 * fin-data Dashboard 总览页
 */
(function () {
  const { $, el, api, formatNumber, formatPercent, formatPctValue, showLoading, showEmpty, showError, renderTable } = window.FD;
  const INDEX_SYMBOLS = 'sh000001,sz399001,sz399006,sh000688';
  const INDEX_REFRESH_MS = 30 * 1000;

  let indicesTimer = null;
  let indicesRequestSeq = 0;
  let indicesController = null;
  let indicesActive = false;
  let indicesLastRefresh = '';
  let indicesRefreshing = false;
  let hotTopicsRequestSeq = 0;
  let hotTopicsController = null;
  let hotTopicsRetryTimer = null;
  let marketPulseTimer = null;
  let marketPulseController = null;
  let marketPulseRequestSeq = 0;
  let marketPulseActive = false;

  function getDashAntd() {
    try {
      var rt = (window.FD && window.FD.antd) || window.__FD_ANTD || {};
      var React = rt.React || window.React;
      var ReactDOM = rt.ReactDOM || window.ReactDOM;
      var antd = rt.antd || window.antd;
      if (React && ReactDOM && antd
        && typeof React.createElement === 'function'
        && typeof ReactDOM.createRoot === 'function') {
        return { React: React, ReactDOM: ReactDOM, antd: antd };
      }
    } catch (err) { /* vendor 未就绪则走原生回退 */ }
    return null;
  }

  function dashAntdTheme(antdLib) {
    var dark = document.documentElement.getAttribute('data-theme') === 'dark';
    var algorithm = antdLib.theme
      ? (dark ? antdLib.theme.darkAlgorithm : antdLib.theme.defaultAlgorithm)
      : undefined;
    return {
      locale: (antdLib.locales && antdLib.locales.zh_CN) || undefined,
      theme: algorithm ? { algorithm: algorithm } : undefined,
    };
  }

  function quoteTone(change) {
    var n = Number(change);
    if (!isFinite(n) || n === 0) return { color: undefined, className: '' };
    if (n > 0) return { color: 'var(--rise)', className: 'rise' };
    return { color: 'var(--fall)', className: 'fall' };
  }

  function pctTone(pct) {
    var cls = pct && pct.className;
    if (cls === 'text-up' || cls === 'rise') return 'var(--rise)';
    if (cls === 'text-down' || cls === 'fall') return 'var(--fall)';
    return undefined;
  }

  function disposeDashAntdRoot(target) {
    if (!target) return;
    if (target.__fdAntdRoot) {
      try { target.__fdAntdRoot.unmount(); } catch (err) { /* ignore */ }
      target.__fdAntdRoot = null;
    }
    if (target.__fdAntdStateRoot) {
      try { target.__fdAntdStateRoot.unmount(); } catch (err) { /* ignore */ }
      target.__fdAntdStateRoot = null;
    }
    if (target.__fdTableRoot) {
      try { target.__fdTableRoot.unmount(); } catch (err) { /* ignore */ }
      target.__fdTableRoot = null;
    }
    target.__fdAntdMount = null;
    target.__fdAntdPaint = null;
  }

  function ensureDashAntdRoot(target) {
    var rt = getDashAntd();
    if (!rt || !target) return null;
    if (target.__fdAntdRoot && target.__fdAntdMount && target.contains(target.__fdAntdMount)) {
      return { rt: rt, root: target.__fdAntdRoot };
    }
    disposeDashAntdRoot(target);
    try {
      target.innerHTML = '';
      var mount = document.createElement('div');
      mount.className = 'fd-dash-antd-host';
      target.appendChild(mount);
      var root = rt.ReactDOM.createRoot(mount);
      target.__fdAntdRoot = root;
      target.__fdAntdMount = mount;
      return { rt: rt, root: root };
    } catch (err) {
      disposeDashAntdRoot(target);
      if (window.console) console.warn('[dashboard] antd root fallback:', err);
      return null;
    }
  }

  function initDashboard() {
    startIndicesAutoRefresh();
    loadAggregator();
    loadSentiment();
    loadKlineTop();
    loadFlashNews();
    bindHsgtRefresh();
    loadHsgtIntraday();
    loadHotTopics();
    startMarketPulseAutoRefresh();
    updateTime();
    // 主题切换（data-theme → antd darkAlgorithm）联动：重取数据触发 antd root 重渲
    window.addEventListener('fd-theme-change', themeRepaint);
    return cleanupDashboard;
  }

  function themeRepaint() {
    loadIndices({ showInitialLoading: false, silent: true });
    loadAggregator();
  }

  /* ---- 1. 四大指数行情 ---- */

  function formatClockTime(date) {
    return date.toLocaleTimeString('zh-CN', {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    });
  }

  function paintIndicesToolbarAntd() {
    var toolbar = $('dashboard-indices-toolbar');
    var paint = toolbar && toolbar.__fdAntdPaint;
    if (typeof paint !== 'function') return false;
    try {
      paint();
      return true;
    } catch (err) {
      if (window.console) console.warn('[dashboard] antd toolbar paint fallback:', err);
      return false;
    }
  }

  function mountIndicesToolbarAntd(toolbar) {
    var rt = getDashAntd();
    var Tag = rt && rt.antd.Tag;
    var Button = rt && rt.antd.Button;
    if (!rt || !Tag || !Button || !toolbar) return false;
    if (toolbar.dataset.antdMounted === '1' && typeof toolbar.__fdAntdPaint === 'function') return true;
    try {
      Array.prototype.forEach.call(toolbar.children, function (child) {
        if (child.className !== 'fd-dash-toolbar-antd') child.style.display = 'none';
      });
      var mount = toolbar.querySelector('.fd-dash-toolbar-antd');
      if (!mount) {
        mount = document.createElement('div');
        mount.className = 'fd-dash-toolbar-antd';
        mount.style.display = 'inline-flex';
        mount.style.alignItems = 'center';
        mount.style.gap = '8px';
        mount.style.flexWrap = 'wrap';
        toolbar.appendChild(mount);
      }
      if (toolbar.__fdAntdRoot) {
        try { toolbar.__fdAntdRoot.unmount(); } catch (err) { /* ignore */ }
      }
      var root = rt.ReactDOM.createRoot(mount);
      toolbar.__fdAntdRoot = root;
      var h = rt.React.createElement;
      function paint() {
        root.render(h(rt.antd.ConfigProvider, dashAntdTheme(rt.antd),
          h('span', {
            style: { display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' },
          },
            h(Tag, { color: indicesActive ? 'success' : 'default' },
              indicesActive ? '自动刷新中' : '自动刷新暂停'),
            h('span', {
              className: 'text-muted',
              style: { fontSize: 12, fontVariantNumeric: 'tabular-nums' },
            }, indicesRefreshing ? '刷新中…' : (indicesLastRefresh ? ('上次 ' + indicesLastRefresh) : '上次 --')),
            h(Button, {
              size: 'small',
              loading: !!indicesRefreshing,
              disabled: !!indicesRefreshing,
              onClick: function () { refreshIndicesNow(); },
            }, indicesRefreshing ? '刷新中…' : '刷新'),
          ),
        ));
      }
      toolbar.__fdAntdPaint = paint;
      paint();
      toolbar.dataset.antdMounted = '1';
      return true;
    } catch (err) {
      Array.prototype.forEach.call(toolbar.children, function (child) {
        if (child.className === 'fd-dash-toolbar-antd') return;
        child.style.display = '';
      });
      if (window.console) console.warn('[dashboard] antd toolbar fallback:', err);
      return false;
    }
  }

  function ensureIndicesToolbar() {
    const container = $('dashboard-indices');
    if (!container || !container.parentNode) return;

    let toolbar = $('dashboard-indices-toolbar');
    if (!toolbar) {
      toolbar = el('div', {
        id: 'dashboard-indices-toolbar',
        style: {
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'flex-start',
          gap: '8px',
          flexWrap: 'wrap',
          margin: '0',
        },
      },
        el('span', { id: 'dashboard-indices-auto-badge', className: 'badge badge-success' }, '自动刷新中'),
        el('span', {
          id: 'dashboard-indices-last-refresh',
          className: 'text-muted',
          style: { fontSize: '12px', fontVariantNumeric: 'tabular-nums' },
        }, '上次 --'),
        el('button', {
          id: 'dashboard-indices-refresh-btn',
          className: 'btn btn-secondary btn-sm',
          type: 'button',
          title: '刷新指数行情',
        }, '刷新'),
      );
      // 挂到 header 的 auto-container 中，与标题水平对齐（fd-scope 内查询，避开壳总览）
      var autoHdr = $('dashboard-indices-auto-container');
      if (autoHdr) {
        autoHdr.innerHTML = '';
        autoHdr.appendChild(toolbar);
      } else {
        container.parentNode.insertBefore(toolbar, container);
      }
    }

    const refreshBtn = $('dashboard-indices-refresh-btn');
    if (refreshBtn) {
      refreshBtn.onclick = function () { refreshIndicesNow(); };
    }
    mountIndicesToolbarAntd(toolbar);
  }

  function updateIndicesToolbarNative() {
    const badge = $('dashboard-indices-auto-badge');
    if (badge) {
      badge.className = indicesActive ? 'badge badge-success' : 'badge badge-muted';
      badge.textContent = indicesActive ? '自动刷新中' : '自动刷新暂停';
    }

    const last = $('dashboard-indices-last-refresh');
    if (last) {
      last.textContent = indicesRefreshing
        ? '刷新中…'
        : (indicesLastRefresh || '--');
    }

    const refreshBtn = $('dashboard-indices-refresh-btn');
    if (refreshBtn) {
      refreshBtn.disabled = indicesRefreshing;
      refreshBtn.textContent = indicesRefreshing ? '刷新中…' : '刷新';
    }
  }

  function updateIndicesToolbar() {
    updateIndicesToolbarNative();
    paintIndicesToolbarAntd();
  }

  function clearIndicesTimer() {
    if (indicesTimer) {
      clearTimeout(indicesTimer);
      indicesTimer = null;
    }
  }

  function scheduleNextIndicesRefresh() {
    clearIndicesTimer();
    if (!indicesActive) return;
    indicesTimer = setTimeout(function () {
      indicesTimer = null;
      loadIndices({ showInitialLoading: false }).finally(function () {
        loadAggregator();
        scheduleNextIndicesRefresh();
      });
    }, INDEX_REFRESH_MS);
  }

  function startIndicesAutoRefresh() {
    cleanupIndicesRefresh();
    indicesActive = true;
    ensureIndicesToolbar();
    updateIndicesToolbar();
    loadIndices({ showInitialLoading: true }).finally(scheduleNextIndicesRefresh);
  }

  function cleanupIndicesRefresh() {
    indicesActive = false;
    clearIndicesTimer();
    indicesRequestSeq += 1;
    if (indicesController) {
      indicesController.abort();
      indicesController = null;
    }
    indicesRefreshing = false;
    updateIndicesToolbar();
  }

  function cleanupDashboard() {
    window.removeEventListener('fd-theme-change', themeRepaint);
    cleanupIndicesRefresh();
    cleanupHotTopicsLoad();
    cleanupMarketPulseRefresh();
    disposeDashAntdRoot($('dashboard-indices'));
    disposeDashAntdRoot($('dashboard-aggregator-content'));
    var toolbar = $('dashboard-indices-toolbar');
    if (toolbar) {
      disposeDashAntdRoot(toolbar);
      toolbar.dataset.antdMounted = '';
    }
  }

  function refreshIndicesNow() {
    if (!indicesActive) return;
    clearIndicesTimer();
    loadIndices({ showInitialLoading: false }).finally(scheduleNextIndicesRefresh);
  }

  function renderIndicesNative(container, items) {
    container.innerHTML = '';
    items.forEach(function (item) {
      const change = Number(item.change) || 0;
      const colorClass = change > 0 ? 'rise' : change < 0 ? 'fall' : '';
      const sign = change >= 0 ? '+' : '';
      // 腾讯行情的 change_percent 已经是百分比数值（例：2.5 表示 2.5%）
      const pct = formatPctValue(item.changePercent || item.change_percent);
      const changeText = sign + Number(change).toFixed(2) + ' (' + pct.text + ')';

      // realtime_quotes 返回的现价字段是 last（price 是兜底）
      const lastPrice = item.last != null ? item.last : item.price;

      container.append(
        el('div', { className: 'stat-card' },
          el('div', { className: 'stat-card-label' }, item.name || '--'),
          el('div', { className: 'stat-card-value ' + colorClass }, formatNumber(lastPrice, 2)),
          el('div', { className: 'stat-card-change ' + colorClass }, changeText),
        ),
      );
    });
    container.dataset.hasIndexData = '1';
  }

  function renderIndicesAntd(container, items) {
    var host = ensureDashAntdRoot(container);
    if (!host) return false;
    var rt = host.rt;
    var Statistic = rt.antd.Statistic;
    var Card = rt.antd.Card;
    if (!Statistic) return false;
    try {
      var mount = container.__fdAntdMount;
      if (mount) {
        mount.style.display = 'grid';
        mount.style.gridTemplateColumns = 'repeat(auto-fit, minmax(180px, 1fr))';
        mount.style.gap = '14px';
        mount.style.gridColumn = '1 / -1';
        mount.style.width = '100%';
      }
      var h = rt.React.createElement;
      var cards = items.map(function (item, idx) {
        var change = Number(item.change) || 0;
        var tone = quoteTone(change);
        var pct = formatPctValue(item.changePercent || item.change_percent);
        var sign = change >= 0 ? '+' : '';
        var changeText = sign + Number(change).toFixed(2) + ' (' + pct.text + ')';
        var lastPrice = item.last != null ? item.last : item.price;
        var value = lastPrice != null && lastPrice !== '' && isFinite(Number(lastPrice))
          ? Number(lastPrice)
          : '--';
        var body = [
          h(Statistic, {
            title: item.name || '--',
            value: value,
            precision: value === '--' ? undefined : 2,
            valueStyle: { color: tone.color, fontVariantNumeric: 'tabular-nums' },
          }),
          h('div', {
            className: tone.className,
            style: { marginTop: 4, fontSize: 12, fontWeight: 600, color: tone.color || undefined },
          }, changeText),
        ];
        if (Card) {
          return h(Card, { key: 'idx-' + idx, size: 'small', bordered: true }, body);
        }
        return h('div', { key: 'idx-' + idx, className: 'stat-card' }, body);
      });
      host.root.render(h(rt.antd.ConfigProvider, dashAntdTheme(rt.antd),
        h(rt.React.Fragment, null, cards),
      ));
      container.dataset.hasIndexData = '1';
      return true;
    } catch (err) {
      if (window.console) console.warn('[dashboard] antd indices fallback:', err);
      return false;
    }
  }

  function renderIndices(container, items) {
    if (renderIndicesAntd(container, items)) return;
    disposeDashAntdRoot(container);
    renderIndicesNative(container, items);
  }

  async function loadIndices(options) {
    options = options || {};
    const container = $('dashboard-indices');
    if (!container || !indicesActive) return;
    ensureIndicesToolbar();

    if (indicesController) {
      indicesController.abort();
    }
    const controller = new AbortController();
    indicesController = controller;
    const seq = ++indicesRequestSeq;
    indicesRefreshing = true;
    updateIndicesToolbar();

    if (options.showInitialLoading && container.dataset.hasIndexData !== '1') {
      showLoading(container);
    }

    try {
      const data = await api('realtime/quotes?symbols=' + INDEX_SYMBOLS, {
        signal: controller.signal,
        timeoutMs: 15000,
      });
      if (seq !== indicesRequestSeq || !indicesActive || !container.isConnected) return;

      const items = data.items || data || [];
      if (!items.length) {
        showEmpty(container, '暂无指数数据');
        return;
      }
      renderIndices(container, items);
      indicesLastRefresh = formatClockTime(new Date());
      updateTime();
    } catch (err) {
      if (seq !== indicesRequestSeq || !indicesActive || !container.isConnected) return;
      console.error('[dashboard] indices error:', err);
      if (container.dataset.hasIndexData !== '1') {
        container.innerHTML = '';
        showEmpty(container, '实时行情暂不可用');
      }
    } finally {
      if (seq === indicesRequestSeq) {
        indicesController = null;
        indicesRefreshing = false;
        updateIndicesToolbar();
      }
    }
  }

  /* ---- 2. 关键数据聚合 ---- */

  function settledValue(results, idx) {
    var r = results[idx];
    return r && r.status === 'fulfilled' ? r.value : null;
  }

  function settledErrorCount(results) {
    return results.filter(function (r) { return r && r.status === 'rejected'; }).length;
  }

  function normalizedItems(data) {
    if (Array.isArray(data)) return data;
    if (data && Array.isArray(data.items)) return data.items;
    if (data && Array.isArray(data.data)) return data.data;
    return [];
  }

  function pickFirst(obj, keys) {
    for (var i = 0; i < keys.length; i++) {
      var v = obj && obj[keys[i]];
      if (v != null && v !== '') return v;
    }
    return null;
  }

  function miniQuoteRow(item) {
    var name = pickFirst(item, ['name', 'symbol', 'code']) || '--';
    var price = pickFirst(item, ['last', 'price', 'current_price', 'close']);
    var pct = formatPctValue(pickFirst(item, ['changePercent', 'change_percent', 'change_pct', 'pct_chg']));
    if ((!pct || pct.text === '--' || pct.text === '0.00%') && item.current_price) {
      var refPrice = item.last_close || item.settlement;
      if (refPrice && refPrice > 0) {
        var calcPct = ((item.current_price - refPrice) / refPrice) * 100;
        pct = { text: (calcPct >= 0 ? '+' : '') + calcPct.toFixed(2) + '%', className: calcPct >= 0 ? 'text-up' : 'text-down' };
      }
    }
    return el('div', {
      style: {
        display: 'grid',
        gridTemplateColumns: 'minmax(72px, 1fr) minmax(66px, 82px) minmax(58px, 72px)',
        gap: '8px',
        alignItems: 'center',
        padding: '6px 0',
        borderBottom: '1px solid var(--border)',
        fontSize: '13px',
      },
    },
      el('span', { style: { color: 'var(--text-primary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, name),
      el('span', { style: { textAlign: 'right', fontVariantNumeric: 'tabular-nums' } }, formatNumber(price, 2)),
      el('span', { className: pct.className, style: { textAlign: 'right', fontVariantNumeric: 'tabular-nums' } }, pct.text),
    );
  }

  function compactPanel(title, rows, emptyText) {
    var panel = el('div', { style: { minWidth: 0 } },
      el('div', {
        style: {
          fontSize: '12px',
          color: 'var(--text-muted)',
          marginBottom: '4px',
        },
      }, title),
    );
    if (!rows.length) {
      panel.append(el('div', { className: 'state-empty', style: { padding: '14px 10px' } }, emptyText || '暂无数据'));
      return panel;
    }
    rows.forEach(function (row) { panel.append(row); });
    return panel;
  }

  function aggregatorMetric(label, value, subText, color) {
    return el('div', {
      style: {
        minWidth: 0,
        padding: '0 0 10px',
        borderBottom: '1px solid var(--border)',
      },
    },
      el('div', { className: 'text-muted', style: { fontSize: '12px', marginBottom: '4px' } }, label),
      el('div', {
        style: {
          color: color || 'var(--text-primary)',
          fontSize: '20px',
          fontWeight: '700',
          lineHeight: '1.25',
          fontVariantNumeric: 'tabular-nums',
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        },
      }, value == null || value === '' ? '--' : String(value)),
      subText ? el('div', { className: 'text-muted', style: { fontSize: '12px', marginTop: '2px' } }, subText) : null,
    );
  }

  function pickLeadQuote(quotes, preferred) {
    var i;
    if (preferred && preferred.length) {
      for (i = 0; i < quotes.length; i++) {
        var usSymbol = String(pickFirst(quotes[i], ['symbol', 'code']) || '').toUpperCase();
        if (preferred.indexOf(usSymbol) >= 0) return quotes[i];
      }
    }
    return quotes[0] || {};
  }

  function quotePct(item, keys) {
    var pct = formatPctValue(pickFirst(item, keys));
    if ((!pct || pct.text === '--' || pct.text === '0.00%') && item && item.current_price) {
      var refPrice = item.last_close || item.settlement;
      if (refPrice && refPrice > 0) {
        var calcPct = ((item.current_price - refPrice) / refPrice) * 100;
        pct = {
          text: (calcPct >= 0 ? '+' : '') + calcPct.toFixed(2) + '%',
          className: calcPct >= 0 ? 'text-up' : 'text-down',
        };
      }
    }
    return pct;
  }

  function buildAggregatorModel(results) {
    var cnQuotes = normalizedItems(settledValue(results, 0));
    var hkQuotes = normalizedItems(settledValue(results, 2));
    var metals = normalizedItems(settledValue(results, 3));
    var usQuotes = normalizedItems(settledValue(results, 4));
    var cnLead = cnQuotes[0] || {};
    var hkLead = hkQuotes[0] || {};
    var metalLead = metals[0] || {};
    var usLead = pickLeadQuote(usQuotes, ['USINX', '.INX', 'SPX']);
    return {
      metrics: [
        {
          title: pickFirst(cnLead, ['name']) || '上证指数',
          value: pickFirst(cnLead, ['last', 'price', 'current_price']),
          pct: quotePct(cnLead, ['changePercent', 'change_percent', 'change_pct', 'pct_chg']),
        },
        {
          title: pickFirst(hkLead, ['name']) || '恒生指数',
          value: pickFirst(hkLead, ['last', 'price', 'current_price']),
          pct: quotePct(hkLead, ['changePercent', 'change_percent', 'change_pct', 'pct_chg']),
        },
        {
          title: pickFirst(usLead, ['name']) || '标普500',
          value: pickFirst(usLead, ['last', 'price', 'current_price', 'close']),
          pct: quotePct(usLead, ['changePercent', 'change_percent', 'change_pct', 'pct_chg']),
        },
        {
          title: pickFirst(metalLead, ['name']) || '伦敦金',
          value: pickFirst(metalLead, ['current_price', 'last', 'price']),
          pct: quotePct(metalLead, ['change_percent', 'change_pct']),
        },
      ],
      panels: [
        { title: 'A股指数', rows: cnQuotes, emptyText: '暂无指数' },
        { title: '港股指数', rows: hkQuotes, emptyText: '暂无港股指数' },
        { title: '美股指数', rows: usQuotes.slice(0, 3), emptyText: '暂无美股指数' },
        { title: '贵金属', rows: metals, emptyText: '暂无贵金属' },
      ],
      failed: settledErrorCount([results[0], results[2], results[3], results[4]]),
    };
  }

  function renderAggregatorNative(container, results) {
    var model = buildAggregatorModel(results);
    container.innerHTML = '';

    var metrics = el('div', {
      style: {
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
        gap: '14px',
        marginBottom: '14px',
      },
    });
    model.metrics.forEach(function (m) {
      metrics.append(aggregatorMetric(
        m.title,
        formatNumber(m.value, 2),
        m.pct.text,
        m.pct.className ? '' : null,
      ));
    });

    var detail = el('div', { className: 'dashboard-aggregator-detail' });
    model.panels.forEach(function (p) {
      detail.append(compactPanel(p.title, p.rows.map(miniQuoteRow), p.emptyText));
    });

    container.append(metrics, detail);

    if (model.failed) {
      container.append(el('div', {
        className: 'text-muted',
        style: { fontSize: '12px', marginTop: '10px' },
      }, model.failed + ' 个端点暂不可用，已展示可用数据'));
    }
  }

  function miniQuoteRowAntd(h, item) {
    var name = pickFirst(item, ['name', 'symbol', 'code']) || '--';
    var price = pickFirst(item, ['last', 'price', 'current_price', 'close']);
    var pct = quotePct(item, ['changePercent', 'change_percent', 'change_pct', 'pct_chg']);
    return h('div', {
      style: {
        display: 'grid',
        gridTemplateColumns: 'minmax(72px, 1fr) minmax(66px, 82px) minmax(58px, 72px)',
        gap: 8,
        alignItems: 'center',
        padding: '6px 0',
        borderBottom: '1px solid var(--border)',
        fontSize: 13,
      },
    },
      h('span', { style: { color: 'var(--text-primary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, name),
      h('span', { style: { textAlign: 'right', fontVariantNumeric: 'tabular-nums' } }, formatNumber(price, 2)),
      h('span', {
        className: pct.className,
        style: { textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: pctTone(pct) },
      }, pct.text),
    );
  }

  function renderAggregatorAntd(container, results) {
    var host = ensureDashAntdRoot(container);
    if (!host) return false;
    var rt = host.rt;
    var Statistic = rt.antd.Statistic;
    var Card = rt.antd.Card;
    var Empty = rt.antd.Empty;
    if (!Statistic || !Card) return false;
    try {
      var model = buildAggregatorModel(results);
      var h = rt.React.createElement;
      var metricCards = model.metrics.map(function (m, idx) {
        var color = pctTone(m.pct);
        var num = m.value != null && m.value !== '' && isFinite(Number(m.value)) ? Number(m.value) : '--';
        return h(Card, { key: 'agg-m-' + idx, size: 'small', bordered: true },
          h(Statistic, {
            title: m.title,
            value: num,
            precision: num === '--' ? undefined : 2,
            valueStyle: { color: color, fontVariantNumeric: 'tabular-nums' },
          }),
          h('div', {
            className: m.pct.className || '',
            style: { marginTop: 4, fontSize: 12, color: color || 'var(--text-muted)' },
          }, m.pct.text),
        );
      });
      var panels = model.panels.map(function (p, idx) {
        var body;
        if (!p.rows.length) {
          body = Empty
            ? h(Empty, { description: p.emptyText || '暂无数据', image: Empty.PRESENTED_IMAGE_SIMPLE })
            : h('div', { className: 'state-empty', style: { padding: '14px 10px' } }, p.emptyText || '暂无数据');
        } else {
          body = p.rows.map(function (row, ridx) {
            return h('div', { key: 'row-' + ridx }, miniQuoteRowAntd(h, row));
          });
        }
        return h(Card, {
          key: 'agg-p-' + idx,
          size: 'small',
          bordered: true,
          title: p.title,
          bodyStyle: { padding: '8px 12px' },
          headStyle: { minHeight: 36, fontSize: 12 },
        }, body);
      });
      var children = [
        h('div', {
          key: 'agg-metrics',
          style: {
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
            gap: 14,
            marginBottom: 14,
          },
        }, metricCards),
        h('div', { key: 'agg-detail', className: 'dashboard-aggregator-detail' }, panels),
      ];
      if (model.failed) {
        children.push(h('div', {
          key: 'agg-failed',
          className: 'text-muted',
          style: { fontSize: 12, marginTop: 10 },
        }, model.failed + ' 个端点暂不可用，已展示可用数据'));
      }
      host.root.render(h(rt.antd.ConfigProvider, dashAntdTheme(rt.antd),
        h('div', null, children),
      ));
      return true;
    } catch (err) {
      if (window.console) console.warn('[dashboard] antd aggregator fallback:', err);
      return false;
    }
  }

  function renderAggregator(container, results) {
    if (renderAggregatorAntd(container, results)) return;
    disposeDashAntdRoot(container);
    renderAggregatorNative(container, results);
  }

  function renderPopularPanel(popularData) {
    var container = $('popular-panel');
    if (!container) return;

    var rows = normalizedItems(popularData).slice(0, 5);
    container.innerHTML = '';

    var tableWrap = el('div', { className: 'popular-table-wrap' });
    var card = el('div', { className: 'card dashboard-popular-card' },
      el('h4', { className: 'card-title' }, '人气股 TOP5'),
      tableWrap,
    );
    container.append(card);

    renderTable(tableWrap, [
      {
        key: 'rank',
        label: '排名',
        width: '54px',
        render: function (v) { return v != null ? '#' + v : '-'; },
      },
      {
        key: 'symbol_name',
        label: '股票',
        render: function (_, row) {
          var code = pickFirst(row, ['symbol_code', 'symbol', 'code', 'ts_code', 'stock_code']);
          var name = pickFirst(row, ['symbol_name', 'name', 'stock_name']) || '--';
          return el('span', { className: 'popular-stock-name' },
            el('span', {}, name),
            code ? el('span', { className: 'text-muted' }, code) : null,
          );
        },
      },
      {
        key: 'last_price',
        label: '最新',
        align: 'right',
        width: '86px',
        render: function (v) { return formatNumber(v, 2); },
      },
      {
        key: 'last_pct',
        label: '涨跌',
        align: 'right',
        width: '76px',
        render: function (v, row) {
          var pct = formatPctValue(pickFirst(row, ['last_pct', 'change_percent', 'pct_chg']));
          return el('span', { className: pct.className }, pct.text);
        },
      },
    ], rows, { emptyText: '暂无人气股', className: 'dashboard-compact-table' });
  }

  function loadAggregator() {
    var container = $('dashboard-aggregator-content');
    if (!container) return;
    var popularContainer = $('popular-panel');
    showLoading(container);
    if (popularContainer) showLoading(popularContainer);

    Promise.allSettled([
      // A股指数：上证000001、深证399001、创业板399006、北证50 899050、上证50 000016、深证100 399330、沪深300 000300、中证500 000905、中证1000 000852、国债000012、企债000013、科创50 000688
      api('realtime/quotes?symbols=sh000001,sz399001,sz399006,sh000016,sz399330,sh000300,sh000905,sh000852,sh000012,sh000013,sh000688'),
      api('sources/sentiment_popular/latest?limit=5'),
      // 港股指数：恒生HSI、恒生科技HSTECH、国企HSCEI
      api('realtime/quotes?symbols=hkHSI,hkHSTECH,hkHSCEI'),
      api('realtime/precious-metals?products=hf_XAU,hf_XAG,hf_XPT,hf_XPD,gds_AUTD,gds_AGTD'),
      // 美股指数：道琼斯、纳斯达克、标普500（腾讯 realtime 支持 usINX 代表 .INX）
      api('realtime/quotes?symbols=usDJI,usIXIC,usINX'),
    ]).then(function (results) {
      if (!container.isConnected) return;
      renderAggregator(container, results);
      renderPopularPanel(settledValue(results, 1));
      updateTime();
    });
  }

  /* ---- 2. 市场情绪 ---- */

  function scoreColor(score) {
    if (score == null) return '';
    if (score >= 70) return 'var(--success)';
    if (score >= 40) return 'var(--warning)';
    return 'var(--danger)';
  }

  function scoreBarColor(score) {
    if (score >= 70) return 'success';
    if (score >= 40) return '';
    return 'danger';
  }

  function normalizeScore100(value) {
    if (value == null || value === '') return null;
    var n = Number(value);
    if (!isFinite(n)) return null;
    if (Math.abs(n) <= 1) n *= 100;
    return Math.round(Math.min(100, Math.max(0, n)));
  }

  function sentimentActionColor(action, direction) {
    var text = String(action || '') + ' ' + String(direction || '');
    if (/买入|加仓|做多|抄底|试探/.test(text)) return 'var(--rise)';
    if (/减仓|卖出|做空|止盈|清仓|谨慎/.test(text)) return 'var(--fall)';
    if (/观望/.test(text)) return 'var(--warning)';
    if (/持仓|持有|持股/.test(text)) return 'var(--text-secondary)';
    return 'var(--text-secondary)';
  }

  async function refreshSentiment(btn) {
    // 手动触发一次五因子分析（后端约 15-30 秒）
    var container = $('sentiment-content');
    if (!container) return;
    var origText = btn ? btn.textContent : '';
    if (btn) { btn.textContent = '分析中…(约 30s)'; btn.disabled = true; }
    try {
      await api('sentiment/refresh', { method: 'POST' });
      if (btn) { btn.textContent = '完成，加载中…'; }
      await loadSentiment();
    } catch (err) {
      console.error('[dashboard] sentiment refresh error:', err);
      showError(container, '刷新失败：' + err.message);
      if (btn) { btn.textContent = origText; btn.disabled = false; }
    }
  }

  function renderSentimentEmpty(container, reason) {
    container.innerHTML = '';
    var wrap = el('div', { className: 'state-empty', style: { flexDirection: 'column', gap: '12px', padding: '24px 12px' } });
    wrap.append(el('div', {}, reason || '暂无情绪数据'));
    var btn = el('button', { className: 'btn btn-primary btn-sm' }, '立即分析');
    btn.addEventListener('click', function () { refreshSentiment(btn); });
    wrap.append(btn);
    wrap.append(el('div', {
      className: 'text-muted',
      style: { fontSize: '11px', textAlign: 'center', maxWidth: '320px' },
    }, '或在 系统 → 定时任务 中添加 sentiment_analysis（建议 */15 9-15 * * 1-5）让它按时自动刷新'));
    container.append(wrap);
  }

  function renderStaleAlert(warning) {
    return el('div', {
      style: {
        background: 'var(--bg-subtle)',
        border: '1px dashed var(--border)',
        borderRadius: '6px',
        padding: '7px 10px',
        marginBottom: '10px',
        fontSize: '12px',
        color: 'var(--text-muted)',
      },
    }, '⏱ ' + warning);
  }

  async function loadSentiment() {
    const container = $('sentiment-content');
    if (!container) return;
    showLoading(container);
    try {
      const data = await api('sentiment/analysis');
      container.innerHTML = '';

      // _meta.warning 表示缓存过期等
      var meta = data._meta || {};
      if (meta.warning) {
        container.append(renderStaleAlert(meta.warning));
      }

      const score = data.composite_score;
      const level = data.level || '--';
      const advice = data.advice || {};
      // factors 后端返回的是 dict（按权重 key），转换为数组便于渲染
      const factorDict = data.factors || {};
      const FACTOR_LABELS = {
        text_sentiment: '社区情绪',
        fund_flow: '资金面',
        market_breadth: '市场面',
        technical: '技术面',
        emotion_strength: '情绪强度',
      };
      const factors = Object.keys(factorDict).map(function (k) {
        var f = factorDict[k] || {};
        return {
          key: k,
          name: FACTOR_LABELS[k] || k,
          score: normalizeScore100(f.score),
          weight: f.weight,
        };
      });

      // composite_score 是 0-1 的浮点（后端格式化为 :.0%），这里 ×100 显示为整数
      const score100 = normalizeScore100(score);
      const scoreEl = el('div', {
        className: 'sentiment-score',
        style: { fontSize: '36px', fontWeight: '700', color: scoreColor(score100), lineHeight: '1.2', marginBottom: '4px' },
      }, score100 != null ? String(score100) : '--');

      const levelEl = el('div', {
        style: { fontSize: '14px', color: 'var(--text-secondary)', marginBottom: '12px' },
      }, '情绪等级：' + level);

      const adviceNodes = [];

      // 完整 HTML 报告下载入口（调用 /sentiment/report/latest 拿最新文件名）
      var reportBtn = el('button', {
        className: 'btn btn-secondary btn-sm',
        style: { marginBottom: '12px' },
        title: '后端 sentiment/ 模块每次分析生成的 Jinja2 可视化报告',
      }, '📄 查看完整报告');
      reportBtn.addEventListener('click', async function () {
        reportBtn.disabled = true;
        var orig = reportBtn.textContent;
        reportBtn.textContent = '获取中…';
        try {
          var info = await api('sentiment/report/latest');
          // SECURITY: 协议白名单 — `download_url` 来自后端 JSON，若被
          // 污染成 `javascript:alert(1)` 会在 window.open 中执行。
          var url = info && info.download_url;
          if (url && /^(https?:|\/)/i.test(url)) {
            window.open(url, '_blank', 'noopener');
          } else if (url) {
            alert('报告链接被拒：协议非法');
          } else {
            alert('暂无报告文件');
          }
        } catch (err) {
          alert('无法获取报告：' + err.message);
        } finally {
          reportBtn.disabled = false;
          reportBtn.textContent = orig;
        }
      });
      adviceNodes.push(reportBtn);

      if (advice.action || advice.direction) {
        const actionColor = sentimentActionColor(advice.action, advice.direction);

        adviceNodes.push(
          el('div', { style: { fontSize: '13px', marginBottom: '14px' } },
            el('span', { style: { color: 'var(--text-secondary)' } }, '操作建议：'),
            el('span', { style: { fontWeight: '600', color: actionColor } }, advice.action || ''),
            advice.direction ? el('span', { style: { marginLeft: '6px', color: 'var(--text-muted)' } }, advice.direction) : null,
          ),
        );
      }

      const factorList = el('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px' } });
      factors.forEach(function (f) {
        const s = f.score == null ? 0 : f.score;
        const barCls = scoreBarColor(s);
        factorList.append(
          el('div', {},
            el('div', { style: { display: 'flex', justifyContent: 'space-between', fontSize: '12px', marginBottom: '3px' } },
              el('span', { style: { color: 'var(--text-secondary)' } }, f.name || '--'),
              el('span', { style: { fontWeight: '600', color: 'var(--text-primary)' } }, f.score == null ? '--' : String(s)),
            ),
            el('div', { className: 'progress' },
              el('div', {
                className: 'progress-bar' + (barCls ? ' ' + barCls : ''),
                style: { width: Math.min(100, Math.max(0, s)) + '%' },
              }),
            ),
          ),
        );
      });

      container.append(scoreEl, levelEl, ...adviceNodes, factorList);
    } catch (err) {
      console.error('[dashboard] sentiment error:', err);
      // 后端 503 时 body.error 告诉我们原因（"缓存不存在..." / "缓存已过期..."）
      var reason = '暂无情绪数据';
      if (err && err.body) {
        try {
          var j = JSON.parse(err.body);
          if (j.error) reason = j.error;
        } catch (_) { /* body 不是 JSON */ }
      }
      renderSentimentEmpty(container, reason);
    }
  }

  /* ---- 3. 红K线 TOP ---- */

  async function loadKlineTop() {
    const container = $('kline-top-content');
    if (!container) return;
    showLoading(container);
    try {
      const data = await api('kline/top?by=consecutive&limit=8');
      const items = data.items || data || [];
      renderTable(container, [
        { key: 'code', label: '代码', width: '70px' },
        { key: 'name', label: '名称', width: '80px' },
        { key: 'consecutive_red_days', label: '连续红K', align: 'right', width: '70px' },
        { key: 'red_days_in_period', label: '30日红K', align: 'right', width: '70px' },
        {
          key: 'period_change_pct', label: '涨幅', align: 'right', width: '80px',
          render: function (v) {
            // period_change_pct 已经是百分比（如 17.34 表示 17.34%），不要再乘 100
            var p = formatPctValue(v);
            return el('span', { className: p.className }, p.text);
          },
        },
      ], items, { emptyText: '暂无红K线数据' });
    } catch (err) {
      console.error('[dashboard] kline top error:', err);
      container.innerHTML = '';
      showEmpty(container, '暂无红K线数据');
    }
  }

  /* ---- 4. 最新快讯 ---- */

  function formatFlashTime(ts) {
    if (!ts) return '';
    var d = new Date(typeof ts === 'number' ? ts * 1000 : ts);
    if (isNaN(d)) return '';
    var h = String(d.getHours()).padStart(2, '0');
    var m = String(d.getMinutes()).padStart(2, '0');
    return h + ':' + m;
  }

  async function loadFlashNews() {
    const container = $('flash-latest-content');
    if (!container) return;
    showLoading(container);
    try {
      const data = await api('sources/ths_flash/latest?limit=5');
      const items = data.items || data || [];
      if (!items.length) {
        showEmpty(container, '暂无快讯');
        return;
      }
      container.innerHTML = '';
      const list = el('div', { className: 'flash-list', style: { display: 'flex', flexDirection: 'column', gap: '0' } });
      items.forEach(function (item) {
        const time = formatFlashTime(item.create_time);
        const summary = item.summary || '';
        const row = el('div', {
          style: {
            padding: '10px 0', borderBottom: '1px solid var(--border)', cursor: summary ? 'pointer' : 'default',
          },
        },
          el('div', { style: { display: 'flex', gap: '10px', alignItems: 'flex-start' } },
            el('span', { style: { fontSize: '12px', color: 'var(--text-muted)', whiteSpace: 'nowrap', lineHeight: '1.6' } }, time),
            el('span', { style: { fontSize: '13px', color: 'var(--text-primary)', lineHeight: '1.6' } }, item.title || '--'),
          ),
        );

        if (summary) {
          const detail = el('div', {
            style: {
              display: 'none', fontSize: '12px', color: 'var(--text-secondary)',
              padding: '6px 0 2px 44px', lineHeight: '1.5',
            },
          }, summary);
          row.append(detail);
          row.addEventListener('click', function () {
            detail.style.display = detail.style.display === 'none' ? 'block' : 'none';
          });
        }

        list.append(row);
      });
      container.append(list);
    } catch (err) {
      console.error('[dashboard] flash news error:', err);
      showError(container, '快讯加载失败');
    }
  }

  /* ---- 5. 沪深港通盘中资金 ---- */

  function bindHsgtRefresh() {
    const btn = $('hsgt-refresh-btn');
    if (!btn || btn.dataset.bound) return;
    btn.addEventListener('click', function () { loadHsgtIntraday(btn); });
    btn.dataset.bound = '1';
  }

  function hsgtMoneyNode(label, value) {
    var n = Number(value);
    var cls = Number.isFinite(n)
      ? (n > 0 ? 'rise' : n < 0 ? 'fall' : 'text-flat')
      : 'text-flat';
    return el('div', { className: 'hsgt-flow-cell' },
      el('div', { className: 'hsgt-flow-label' }, label),
      el('div', { className: 'hsgt-flow-value ' + cls },
        Number.isFinite(n) ? formatNumber(n, 2) + ' 亿' : '--'),
    );
  }

  async function loadHsgtIntraday(btn) {
    const container = $('hsgt-intraday-content');
    if (!container) return;
    var origText = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '刷新中…'; }
    showLoading(container);
    try {
      const data = await api('realtime/hsgt/intraday', { timeoutMs: 12000 });
      if (!data || data.success === false) {
        showEmpty(container, '盘中资金暂不可用');
        return;
      }
      container.innerHTML = '';
      var grid = el('div', {
        className: 'stat-grid',
        style: { gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', marginBottom: '10px' },
      });
      grid.append(
        hsgtMoneyNode('北向合计', data.north_money_yi),
        hsgtMoneyNode('南向合计', data.south_money_yi),
        hsgtMoneyNode('沪股通', data.hgt_yi),
        hsgtMoneyNode('深股通', data.sgt_yi),
        hsgtMoneyNode('港股通沪', data.ggt_sh_yi),
        hsgtMoneyNode('港股通深', data.ggt_sz_yi),
      );
      container.append(grid);

      var status = data._status || {};
      var note = [];
      if (data.trade_date) note.push('交易日 ' + data.trade_date);
      if (status.hk2sh_status != null || status.sh2hk_status != null) {
        note.push('status ' + [status.hk2sh_status, status.sh2hk_status].filter(function (v) { return v != null; }).join('/'));
      }
      if (data.timestamp) note.push(formatTime(data.timestamp));
      if (data.source) note.push(data.source);
      if (note.length) {
        container.append(el('div', { className: 'text-muted', style: { fontSize: '12px' } },
          note.join(' · ')));
      }
    } catch (err) {
      console.error('[dashboard] hsgt intraday error:', err);
      showError(container, '沪深港通盘中资金加载失败');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = origText || '刷新'; }
    }
  }

  /* ---- 6. 热门题材 ---- */

  function clearHotTopicsRetryTimer() {
    if (hotTopicsRetryTimer) {
      clearTimeout(hotTopicsRetryTimer);
      hotTopicsRetryTimer = null;
    }
  }

  function cleanupHotTopicsLoad() {
    hotTopicsRequestSeq += 1;
    clearHotTopicsRetryTimer();
    if (hotTopicsController) {
      hotTopicsController.abort();
      hotTopicsController = null;
    }
  }

  function openTopicModal(topicId, plateName) {
    // 模态框：标题 + 驱动逻辑 + 成分股表
    var backdrop = el('div', { className: 'modal-backdrop show' });
    var loading = el('div', { className: 'state-loading' },
      el('span', { className: 'spinner' }),
      el('span', {}, '加载题材详情…'));
    var body = el('div', { id: 'topic-modal-body', style: { minHeight: '160px' } }, loading);

    var closeBtn = el('button', { className: 'btn btn-secondary' }, '关闭');
    closeBtn.addEventListener('click', function () {
      if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
    });

    var modal = el('div', { className: 'modal', style: { maxWidth: '640px' } },
      el('div', { className: 'modal-header' },
        el('h3', { style: { fontFamily: 'var(--font-serif)', fontSize: '18px' } },
          '🎯 ' + (plateName || '题材详情')),
      ),
      body,
      el('div', { className: 'modal-footer' }, closeBtn),
    );
    backdrop.append(modal);
    backdrop.addEventListener('click', function (e) {
      if (e.target === backdrop) closeBtn.click();
    });
    window.FD.mountOverlay(backdrop);

    // 拉详情
    api('sources/yp_topic/item/' + encodeURIComponent(topicId))
      .then(function (data) {
        if (!body.isConnected) return;
        body.innerHTML = '';
        // 元信息行
        body.append(el('div', {
          style: {
            display: 'flex', gap: '8px', flexWrap: 'wrap',
            fontSize: '12px', color: 'var(--text-muted)', marginBottom: '10px',
          },
        },
          el('span', {}, '日期 ' + (data.date || '-')),
          el('span', {}, '· ' + (data.plate_code || '')),
          el('span', { className: 'badge badge-primary' },
            (data.cons_total != null ? data.cons_total + '只' : '')),
        ));
        // 驱动逻辑
        if (data.drive_logic) {
          body.append(el('div', {
            style: {
              background: 'var(--bg-subtle)',
              padding: '10px 12px',
              borderRadius: '6px',
              fontSize: '13px',
              color: 'var(--text-soft)',
              lineHeight: 1.6,
              marginBottom: '12px',
            },
          }, data.drive_logic));
        }
        // 成分股
        var stocks = data.stocks || [];
        body.append(el('div', {
          style: { fontSize: '13px', fontWeight: '600', marginBottom: '6px', color: 'var(--text)' },
        }, '成分股（' + stocks.length + '）'));

        if (!stocks.length) {
          body.append(el('div', { className: 'state-empty', style: { padding: '20px' } },
            '该题材暂无成分股'));
          return;
        }
        var tableWrap = el('div', {});
        body.append(tableWrap);
        renderTable(tableWrap, [
          { key: 'rank',   label: '#', width: '40px',  align: 'right' },
          { key: 'code',   label: '代码', width: '90px' },
          { key: 'name',   label: '名称', width: '110px' },
          { key: 'reason', label: '入选理由',
            render: function (v) { return v || '-'; } },
        ], stocks);
      })
      .catch(function (err) {
        if (!body.isConnected) return;
        body.innerHTML = '';
        body.append(el('div', { className: 'state-error', style: { padding: '20px' } },
          '加载失败：' + (err.message || '未知错误')));
      });
  }

  async function loadHotTopics(options) {
    options = options || {};
    const container = $('topics-latest-content');
    if (!container) return;
    clearHotTopicsRetryTimer();
    if (hotTopicsController) {
      hotTopicsController.abort();
    }
    const controller = new AbortController();
    hotTopicsController = controller;
    const seq = ++hotTopicsRequestSeq;

    if (options.showLoading !== false) {
      showLoading(container);
    }

    try {
      const data = await api('sources/yp_topic/latest?limit=5', {
        signal: controller.signal,
        timeoutMs: options.timeoutMs || 12000,
      });
      if (seq !== hotTopicsRequestSeq || !container.isConnected) return;
      const items = data.items || data || [];
      if (!items.length) {
        showEmpty(container, '暂无热门题材');
        return;
      }
      container.innerHTML = '';
      const list = el('div', { style: { display: 'flex', flexDirection: 'column', gap: '0' } });
      items.forEach(function (item) {
        var row = el('div', {
          style: {
            padding: '10px 0',
            borderBottom: '1px solid var(--border)',
            cursor: 'pointer',
            transition: 'background var(--t)',
          },
          title: '点击查看完整成分股',
        },
          el('div', { style: { display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '4px' } },
            el('span', { style: { fontSize: '14px', fontWeight: '600', color: 'var(--text-primary)' } }, item.plate_name || '--'),
            el('span', {
              className: 'badge badge-primary',
              style: { fontSize: '11px' },
            }, (item.cons_total != null ? item.cons_total + '只' : '')),
            el('span', {
              style: { marginLeft: 'auto', fontSize: '12px', color: 'var(--text-muted)' },
            }, '›'),
          ),
          item.drive_logic
            ? el('div', { style: { fontSize: '12px', color: 'var(--text-secondary)', lineHeight: '1.5' } },
                item.drive_logic.length > 80 ? item.drive_logic.slice(0, 80) + '…' : item.drive_logic)
            : null,
        );
        row.addEventListener('mouseenter', function () { row.style.background = 'var(--bg-subtle)'; });
        row.addEventListener('mouseleave', function () { row.style.background = ''; });
        row.addEventListener('click', function () { openTopicModal(item.id, item.plate_name); });
        list.append(row);
      });
      container.append(list);
    } catch (err) {
      if (seq !== hotTopicsRequestSeq || !container.isConnected) return;
      if (!options.didRetry && !(err && err.name === 'AbortError')) {
        hotTopicsRetryTimer = setTimeout(function () {
          hotTopicsRetryTimer = null;
          loadHotTopics({ showLoading: false, didRetry: true, timeoutMs: 12000 });
        }, 700);
        return;
      }
      console.error('[dashboard] hot topics error:', err);
      showError(container, '题材加载失败');
    } finally {
      if (seq === hotTopicsRequestSeq) {
        hotTopicsController = null;
      }
    }
  }

  /* ---- 7. 资金交易快照 ---- */

  function yyyymmdd(date) {
    var d = date || new Date();
    return String(d.getFullYear()) +
      String(d.getMonth() + 1).padStart(2, '0') +
      String(d.getDate()).padStart(2, '0');
  }

  function fmtYi(v, digits) {
    var n = Number(v);
    if (!Number.isFinite(n)) return '--';
    return formatNumber(n / 100000000, digits == null ? 2 : digits) + ' 亿';
  }

  function fmtSignedYi(v) {
    var n = Number(v);
    if (!Number.isFinite(n)) return el('span', { className: 'text-muted' }, '--');
    var cls = n > 0 ? 'rise' : n < 0 ? 'fall' : 'text-flat';
    var text = (n >= 0 ? '+' : '') + formatNumber(n / 100000000, 2) + ' 亿';
    return el('span', { className: cls }, text);
  }

  function fmtDashboardPct(v) {
    var p = formatPctValue(v);
    return el('span', { className: p.className }, p.text);
  }

  function dashStatCard(label, value) {
    return el('div', { className: 'stat-card' },
      el('div', { className: 'stat-card-label' }, label),
      el('div', { className: 'stat-card-value', style: { fontSize: '20px' } }, value),
    );
  }

  function clearMarketPulseTimer() {
    if (marketPulseTimer) {
      clearTimeout(marketPulseTimer);
      marketPulseTimer = null;
    }
  }

  function scheduleMarketPulseRefresh() {
    clearMarketPulseTimer();
    if (!marketPulseActive) return;
    marketPulseTimer = setTimeout(function () {
      marketPulseTimer = null;
      loadMarketPulse({ showLoading: false }).finally(scheduleMarketPulseRefresh);
    }, INDEX_REFRESH_MS);
  }

  function startMarketPulseAutoRefresh() {
    cleanupMarketPulseRefresh();
    marketPulseActive = true;
    loadMarketPulse({ showLoading: true }).finally(scheduleMarketPulseRefresh);
  }

  function cleanupMarketPulseRefresh() {
    marketPulseActive = false;
    clearMarketPulseTimer();
    marketPulseRequestSeq += 1;
    if (marketPulseController) {
      marketPulseController.abort();
      marketPulseController = null;
    }
  }

  async function loadMarketPulse(options) {
    options = options || {};
    if (marketPulseController) marketPulseController.abort();
    var controller = new AbortController();
    marketPulseController = controller;
    var seq = ++marketPulseRequestSeq;
    var tradeDate = yyyymmdd();

    await Promise.allSettled([
      loadMarginSummary(tradeDate, controller.signal, seq, options.showLoading),
      loadTopList(tradeDate, controller.signal, seq, options.showLoading),
      loadBlockTrade(tradeDate, controller.signal, seq, options.showLoading),
    ]);

    if (seq === marketPulseRequestSeq && marketPulseActive) {
      marketPulseController = null;
      updateTime();
    }
  }

  async function loadMarginSummary(tradeDate, signal, seq, showInitialLoading) {
    var container = $('margin-summary-content');
    if (!container) return;
    if (showInitialLoading) showLoading(container);
    try {
      var data = await api('tushare/flow/margin?trade_date=' + tradeDate + '&limit=10', {
        signal: signal,
        timeoutMs: 20000,
      });
      if (seq !== marketPulseRequestSeq || !container.isConnected) return;
      var rows = data.items || data || [];
      if (!rows.length) {
        showEmpty(container, '暂无当日两融汇总');
        return;
      }
      var total = rows.reduce(function (acc, row) {
        ['rzye', 'rqye', 'rzrqye', 'rzmre'].forEach(function (k) {
          acc[k] += Number(row[k]) || 0;
        });
        return acc;
      }, { rzye: 0, rqye: 0, rzrqye: 0, rzmre: 0 });
      container.innerHTML = '';
      var grid = el('div', {
        className: 'stat-grid',
        style: { gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))', marginBottom: '10px' },
      });
      grid.append(
        dashStatCard('融资余额', fmtYi(total.rzye)),
        dashStatCard('融券余额', fmtYi(total.rqye)),
        dashStatCard('两融余额', fmtYi(total.rzrqye)),
        dashStatCard('融资买入额', fmtYi(total.rzmre)),
      );
      container.append(grid);
      var tableWrap = el('div', {});
      container.append(tableWrap);
      renderTable(tableWrap, [
        { key: 'exchange_id', label: '交易所', width: '70px' },
        { key: 'rzye', label: '融资余额', align: 'right', render: fmtYi },
        { key: 'rqye', label: '融券余额', align: 'right', render: fmtYi },
        { key: 'rzrqye', label: '两融余额', align: 'right', render: fmtYi },
      ], rows.slice(0, 4), { emptyText: '暂无交易所明细' });
    } catch (err) {
      if (seq !== marketPulseRequestSeq || !container.isConnected) return;
      console.error('[dashboard] margin summary error:', err);
      showEmpty(container, '两融汇总暂不可用');
    }
  }

  async function loadTopList(tradeDate, signal, seq, showInitialLoading) {
    var container = $('top-list-content');
    if (!container) return;
    if (showInitialLoading) showLoading(container);
    try {
      var data = await api('tushare/flow/top-list?trade_date=' + tradeDate + '&limit=8', {
        signal: signal,
        timeoutMs: 20000,
      });
      if (seq !== marketPulseRequestSeq || !container.isConnected) return;
      var rows = data.items || data || [];
      renderTable(container, [
        { key: 'ts_code', label: '代码', width: '92px' },
        { key: 'name', label: '名称', width: '90px' },
        { key: 'pct_change', label: '涨跌', align: 'right', width: '70px', render: fmtDashboardPct },
        { key: 'l_buy', label: '买入', align: 'right', width: '82px', render: fmtYi },
        { key: 'l_sell', label: '卖出', align: 'right', width: '82px', render: fmtYi },
        { key: 'reason', label: '原因', render: function (v) { return String(v || '').slice(0, 36); } },
      ], rows.slice(0, 8), { emptyText: '今日暂无龙虎榜数据' });
    } catch (err) {
      if (seq !== marketPulseRequestSeq || !container.isConnected) return;
      console.error('[dashboard] top list error:', err);
      showEmpty(container, '龙虎榜暂不可用');
    }
  }

  async function loadBlockTrade(tradeDate, signal, seq, showInitialLoading) {
    var container = $('block-trade-content');
    if (!container) return;
    if (showInitialLoading) showLoading(container);
    try {
      var data = await api('tushare/flow/block-trade?trade_date=' + tradeDate + '&limit=8', {
        signal: signal,
        timeoutMs: 20000,
      });
      if (seq !== marketPulseRequestSeq || !container.isConnected) return;
      var rows = data.items || data || [];
      renderTable(container, [
        { key: 'ts_code', label: '代码', width: '92px' },
        { key: 'price', label: '价格', align: 'right', width: '70px',
          render: function (v) { return formatNumber(v, 2); } },
        { key: 'amount', label: '成交额', align: 'right', width: '90px', render: fmtYi },
        { key: 'buyer', label: '买方', render: function (v) { return String(v || '').slice(0, 28); } },
        { key: 'seller', label: '卖方', render: function (v) { return String(v || '').slice(0, 28); } },
      ], rows.slice(0, 8), { emptyText: '今日暂无大宗交易' });
    } catch (err) {
      if (seq !== marketPulseRequestSeq || !container.isConnected) return;
      console.error('[dashboard] block trade error:', err);
      showEmpty(container, '大宗交易暂不可用');
    }
  }

  /* ---- 8. 更新时间 ---- */

  function updateTime() {
    const el = $('dashboard-update-time');
    if (!el) return;
    var d = new Date();
    el.textContent = '更新于 ' + d.toLocaleString('zh-CN', {
      month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit',
      hour12: false,
    });
  }

  window.FD.registerPage('dashboard', initDashboard);
})();
