/**
 * fin-data 个股 OnePage 报告页（iframe 嵌入 fin-data 独立页面）
 * 后端：GET /api/findata/onepage?code=600519（dashboard 反向代理 → :8000/onepage）
 * 特性：
 * - 输入 6 位 A 股代码，iframe 加载对应 OnePage
 * - iframe 走 dashboard 反代（/api/findata/*），带登录态；页面内 API 请求自动带前缀
 * - 下载单文件 HTML 按钮（同样走反代）
 */
(function () {
  var FD = window.FD;
  var el = FD.el;

  var PREFIX = '/api/findata'; // dashboard 反代前缀
  var IFRAME_SRC = PREFIX + '/onepage?code=600519';
  var DOWNLOAD_URL = PREFIX + '/onepage/download?code=';
  var _loadReportFn = null;

  function fireInput(node) {
    if (!node) return;
    try {
      var ev = document.createEvent('HTMLEvents');
      ev.initEvent('input', true, false);
      node.dispatchEvent(ev);
    } catch (e) { /* ignore */ }
  }

  function onepageReady() {
    return !!(document.getElementById('onepage-code') && typeof _loadReportFn === 'function');
  }

  function onepageLoad(code) {
    var c = String(code == null ? '' : code).replace(/^\s+|\s+$/g, '');
    if (!/^\d{6}$/.test(c)) return false;
    var input = document.getElementById('onepage-code');
    if (!input) return false;
    input.value = c;
    fireInput(input);
    if (typeof _loadReportFn === 'function') {
      _loadReportFn(c);
      return true;
    }
    return false;
  }

  window.FD.onepageLoad = onepageLoad;
  window.FD.onepageReady = onepageReady;

  function ensureRoot() {
    var root = document.getElementById('page-onepage');
    if (root) return root;

    // The production dashboard shell has the fin-data page container but
    // predates the OnePage section in new_index.html. Create only this small
    // section at runtime so /#onepage works in both shells.
    var scope = FD.root ? FD.root() : document;
    var container = scope.querySelector('.page-container');
    if (!container) return null;

    root = document.createElement('section');
    root.id = 'page-onepage';
    root.className = 'page';
    root.innerHTML = '<div class="page-header"><h3>个股 OnePage 报告</h3></div>' +
      '<div class="page-body" id="onepage-root"></div>';
    if (location.hash.replace(/^#/, '').split('?')[0] === 'onepage') {
      root.classList.add('page-active');
    }
    container.appendChild(root);
    return root;
  }

  function init() {
    var root = ensureRoot();
    if (!root) return null;

    var content = root.querySelector('#onepage-root') || root;
    content.innerHTML = '';

    // 工具栏：代码输入 + 加载 + 下载
    var toolbar = el('div', { className: 'onepage-toolbar' });
    var input = el('input', {
      type: 'text',
      id: 'onepage-code',
      placeholder: '输入 6 位 A 股代码，如 600519 / 000858',
      value: '600519',
      className: 'onepage-input',
    });
    var loadBtn = el('button', { className: 'btn btn-primary' }, '生成报告');
    var dlBtn = el('button', { className: 'btn btn-secondary' }, '下载单文件 HTML');

    toolbar.appendChild(input);
    toolbar.appendChild(loadBtn);
    toolbar.appendChild(dlBtn);

    var historyWrap = el('div', { className: 'onepage-history', id: 'onepage-history' });
    var historyLabel = el('div', { className: 'onepage-history-label' }, '报告查询历史');
    var historyList = el('div', { className: 'onepage-history-list', id: 'onepage-history-list' });
    historyWrap.appendChild(historyLabel);
    historyWrap.appendChild(historyList);
    historyWrap.hidden = false;

    // 说明行
    var tip = el('div', { className: 'onepage-tip' });
    tip.textContent = 'OnePage 个股投研报告：250 日 K 线 + MA5/10/20/60/120/250 + 五维评分 + AI 解读（直连 API，可在报告内「设置」配置）。支持缓存与「重新评估」。数据源不可用时页面会显示降级提示。';

    // iframe 容器
    var frameWrap = el('div', { className: 'onepage-frame-wrap' });
    var frame = el('iframe', {
      id: 'onepage-frame',
      className: 'onepage-frame',
      src: IFRAME_SRC,
      title: 'OnePage 个股报告',
      scrolling: 'no',
    });
    frame.setAttribute('scrolling', 'no');
    frame.style.overflow = 'hidden';

    content.appendChild(toolbar);
    content.appendChild(historyWrap);
    content.appendChild(tip);
    content.appendChild(frameWrap);
    frameWrap.appendChild(frame);

    function currentCode() {
      var v = (input.value || '').trim();
      return /^\d{6}$/.test(v) ? v : null;
    }

    function readFrameDocumentHeight() {
      try {
        var doc = frame.contentDocument;
        if (!doc) return 0;
        var shell = doc.querySelector('.page-shell');
        if (shell) {
          var rect = shell.getBoundingClientRect();
          return Math.ceil(rect.height + rect.top + (doc.defaultView && doc.defaultView.scrollY || 0) + 12);
        }
        var root = doc.documentElement;
        var body = doc.body;
        return Math.ceil(Math.max(
          root ? root.scrollHeight : 0,
          body ? body.scrollHeight : 0
        ));
      } catch (error) {
        return 0;
      }
    }

    function applyFrameHeight(px) {
      var next = Math.max(240, Math.ceil(Number(px) || 0));
      if (frame._opHeight === next) return;
      frame._opHeight = next;
      frame.style.height = next + 'px';
    }

    function syncFrameHeight() {
      var measured = readFrameDocumentHeight();
      if (measured > 0) applyFrameHeight(measured);
    }

    function historyDate(value) {
      return value ? String(value).slice(0, 10) : '—';
    }

    function renderQueryHistory(items, status) {
      var rows = Array.isArray(items) ? items : [];
      historyList.innerHTML = '';
      if (!rows.length) {
        historyList.appendChild(el(
          'span',
          { className: 'onepage-history-empty' },
          status === 'error' ? '查询历史加载失败' : '暂无查询历史'
        ));
        historyWrap.hidden = false;
        return;
      }
      rows.forEach(function (item) {
        var itemCode = String((item && item.code) || '');
        if (!/^\d{6}$/.test(itemCode)) return;
        var name = String((item && item.name) || '').trim();
        var chip = el('button', {
          type: 'button',
          className: 'onepage-history-item' + (itemCode === (input.value || '').trim() ? ' is-current' : ''),
        });
        chip.setAttribute('data-code', itemCode);
        chip.appendChild(el('span', {}, name ? (name + ' ' + itemCode) : itemCode));
        chip.appendChild(el('span', { className: 'onepage-history-date' }, historyDate(item && item.last_query_at)));
        historyList.appendChild(chip);
      });
      if (!historyList.childNodes.length) {
        historyList.appendChild(el('span', { className: 'onepage-history-empty' }, '暂无查询历史'));
      }
      historyWrap.hidden = false;
    }

    function loadQueryHistory() {
      return fetch(PREFIX + '/api/v1/composite/onepage/history')
        .then(function (response) {
          if (!response.ok) throw new Error('HTTP ' + response.status);
          return response.json();
        })
        .then(function (payload) {
          renderQueryHistory(payload && payload.items);
          return payload;
        })
        .catch(function () {
          renderQueryHistory([], 'error');
        });
    }

    function loadReport(nextCode) {
      var code = nextCode || currentCode();
      if (!code) {
        input.style.borderColor = '#d43c3c';
        return;
      }
      input.value = code;
      input.style.borderColor = '';
      frame._opHeight = 0;
      frame.style.height = '320px';
      frame.src = PREFIX + '/onepage?code=' + code;
    }

    function downloadReport() {
      var code = currentCode();
      if (!code) {
        input.style.borderColor = '#d43c3c';
        return;
      }
      window.open(DOWNLOAD_URL + code, '_blank');
    }

    _loadReportFn = loadReport;
    loadBtn.addEventListener('click', function () { loadReport(); });
    dlBtn.addEventListener('click', downloadReport);
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') loadReport();
    });
    historyList.addEventListener('click', function (e) {
      var button = e.target.closest ? e.target.closest('[data-code]') : null;
      if (!button) return;
      loadReport(button.getAttribute('data-code') || '');
    });
    frame.addEventListener('load', function () {
      syncFrameHeight();
      loadQueryHistory();
      window.setTimeout(syncFrameHeight, 300);
      window.setTimeout(syncFrameHeight, 1200);
    });
    loadQueryHistory();
    function onFrameMessage(event) {
      var data = event.data;
      if (!data || data.source !== 'onepage') return;
      if (data.type === 'queried') {
        loadQueryHistory();
        return;
      }
      if (data.type !== 'resize') return;
      applyFrameHeight(data.height);
    }
    window.addEventListener('message', onFrameMessage);

    return function cleanupOnepage() {
      window.removeEventListener('message', onFrameMessage);
      frame.src = 'about:blank';
      if (_loadReportFn === loadReport) _loadReportFn = null;
    };
  }

  window.__FD_ONEPAGE_REGISTERED = true;
  FD.registerPage('onepage', init);
})();
