/**
 * fin-data 数据全景页
 * 从 OpenAPI 动态发现端点，给小默认参数，并发读取真实数据摘要。
 */
(function () {
  var FD = window.FD;
  if (!FD) return;

  var $ = FD.$;
  var el = FD.el;
  var showEmpty = FD.showEmpty;
  var showError = FD.showError;

  var TRADE_DATE = '2026-07-25';
  var START_DATE = '2026-07-18';
  var TRADE_DATE_COMPACT = '20260725';
  var START_DATE_COMPACT = '20260718';
  var BATCH_SIZE = 10;
  var REQUEST_TIMEOUT_MS = 5000;
  var OPENAPI_URL = '/api/findata/openapi.json';
  var USAGE_URL = '/api/findata/api/v1/admin/stats/usage';

  var METHOD_PRIORITY = ['get', 'post', 'patch', 'delete'];
  var PATH_DEFAULTS = {
    source_id: 'ths_flash',
    item_id: '1',
    task_id: '1',
    log_id: '1',
    id: '1',
    run_id: '1',
    position_id: '1',
    code: '000001',
    stock_code: '000001',
    symbol: 'sh000001',
    ts_code: '000001.SZ',
  };

  var state = {
    endpoints: [],
    results: [],
    running: false,
    completed: 0,
    sortKey: 'path',
    sortDir: 'asc',
    search: '',
    controller: null,
    runId: 0,
    startedOnce: false,
    usageBefore: null,
    usageAfter: null,
  };

  function initPanorama() {
    bindControls();
    renderIdle();

    function maybeStart() {
      if (isPanoramaActive() && !state.startedOnce) {
        loadPanorama();
      }
    }

    window.addEventListener('hashchange', maybeStart);
    maybeStart();

    return function cleanupPanorama() {
      window.removeEventListener('hashchange', maybeStart);
      stopPanorama();
    };
  }

  function bindControls() {
    var search = $('panorama-search');
    if (search && !search.dataset.bound) {
      search.addEventListener('input', function () {
        state.search = search.value.trim().toLowerCase();
        renderPanorama();
      });
      search.dataset.bound = '1';
    }

    var refresh = $('panorama-refresh-btn');
    if (refresh && !refresh.dataset.bound) {
      refresh.addEventListener('click', function () { loadPanorama(true); });
      refresh.dataset.bound = '1';
    }

    var stop = $('panorama-stop-btn');
    if (stop && !stop.dataset.bound) {
      stop.addEventListener('click', stopPanorama);
      stop.dataset.bound = '1';
    }
  }

  function isPanoramaActive() {
    var sec = $('page-panorama');
    return !!(sec && sec.classList.contains('page-active'));
  }

  function renderIdle() {
    var count = $('panorama-count');
    if (count) count.textContent = '未加载';
    renderStats();
    var table = $('panorama-table');
    if (table) showEmpty(table, '打开本页或点击「开始扫描」后读取 OpenAPI 端点数据');
  }

  function stopPanorama() {
    if (state.controller) {
      state.controller.abort();
      state.controller = null;
    }
    state.running = false;
    updateButtons();
    renderStats();
  }

  async function loadPanorama(force) {
    if (state.running) return;
    if (state.startedOnce && !force && state.results.length) return;

    stopPanorama();
    state.running = true;
    state.startedOnce = true;
    state.completed = 0;
    state.endpoints = [];
    state.results = [];
    state.usageBefore = null;
    state.usageAfter = null;
    state.controller = new AbortController();
    var runId = ++state.runId;
    updateButtons();
    renderStats();

    var table = $('panorama-table');
    if (table) {
      table.innerHTML = '';
      table.append(el('div', { className: 'state-loading' },
        el('span', { className: 'spinner' }),
        el('span', {}, '读取 OpenAPI...')));
    }

    try {
      state.usageBefore = await fetchUsageStats(state.controller.signal);
      var spec = await fetchOpenApi(state.controller.signal);
      var endpoints = discoverEndpoints(spec);
      state.endpoints = endpoints;
      state.results = endpoints.map(function (endpoint) {
        return pendingRow(endpoint);
      });
      renderPanorama();

      for (var i = 0; i < endpoints.length; i += BATCH_SIZE) {
        if (runId !== state.runId || state.controller.signal.aborted) return;
        var batch = endpoints.slice(i, i + BATCH_SIZE);
        var rows = await Promise.all(batch.map(function (endpoint) {
          return probeEndpoint(endpoint, state.controller.signal).catch(function (err) {
            return errorRow(endpoint, err);
          });
        }));
        rows.forEach(function (row) {
          state.results[row.index] = row;
          state.completed += 1;
        });
        renderPanorama();
      }

      state.usageAfter = await fetchUsageStats(state.controller.signal);
    } catch (err) {
      if (!(err && err.name === 'AbortError')) {
        console.error('[panorama] load error:', err);
        if (table) showError(table, '数据全景加载失败：' + (err.message || err));
      }
    } finally {
      if (runId === state.runId) {
        state.running = false;
        state.controller = null;
        updateButtons();
        renderPanorama();
      }
    }
  }

  async function fetchOpenApi(signal) {
    var resp = await fetchWithTimeout(OPENAPI_URL, { method: 'GET' }, 12000, signal);
    if (!resp.response.ok) {
      throw new Error('OpenAPI ' + resp.response.status + ': ' + resp.text.slice(0, 160));
    }
    return JSON.parse(resp.text);
  }

  async function fetchUsageStats(signal) {
    try {
      var resp = await fetchWithTimeout(USAGE_URL, { method: 'GET' }, 12000, signal);
      if (!resp.response.ok) return null;
      return JSON.parse(resp.text);
    } catch (_) {
      return null;
    }
  }

  function discoverEndpoints(spec) {
    var paths = (spec && spec.paths) || {};
    return Object.keys(paths).sort().map(function (path, idx) {
      var item = paths[path] || {};
      var methodKey = chooseMethod(item);
      var operation = methodKey ? (item[methodKey] || {}) : {};
      var method = methodKey ? methodKey.toUpperCase() : 'GET';
      var parameters = []
        .concat(item.parameters || [])
        .concat(operation.parameters || []);
      var filledPath = fillPath(path, parameters);
      var query = buildQuery(path, parameters);
      return {
        index: idx,
        path: path,
        filledPath: filledPath,
        query: query,
        method: method,
        methodKey: methodKey || '',
        operationId: operation.operationId || '',
        summary: operation.summary || '',
        skipReason: skipReason(method, path),
      };
    });
  }

  function chooseMethod(item) {
    for (var i = 0; i < METHOD_PRIORITY.length; i += 1) {
      if (item && item[METHOD_PRIORITY[i]]) return METHOD_PRIORITY[i];
    }
    return null;
  }

  function fillPath(path, parameters) {
    return path.replace(/\{([^}]+)\}/g, function (_, rawName) {
      var name = rawName;
      var param = findParam(parameters, name, 'path') || { name: name, required: true, schema: {} };
      return encodeURIComponent(defaultForParam(path, param, true) || PATH_DEFAULTS[name] || '1');
    });
  }

  function buildQuery(path, parameters) {
    var query = {};
    parameters.forEach(function (param) {
      if (!param || param.in !== 'query' || !param.name) return;
      var value = defaultForParam(path, param, false);
      if (value == null || value === '') return;
      query[param.name] = value;
    });
    return query;
  }

  function findParam(parameters, name, location) {
    for (var i = 0; i < parameters.length; i += 1) {
      var p = parameters[i];
      if (p && p.name === name && p.in === location) return p;
    }
    return null;
  }

  function defaultForParam(path, param, isPathParam) {
    var name = param.name || '';
    var schema = param.schema || {};

    if (schema.default != null) return String(schema.default);
    if (Array.isArray(schema.enum) && schema.enum.length) return String(schema.enum[0]);

    if (isPathParam && PATH_DEFAULTS[name]) return PATH_DEFAULTS[name];
    if (name === 'trade_date') return wantsCompactDate(path) ? TRADE_DATE_COMPACT : TRADE_DATE;
    if (name === 'start_date') return wantsCompactDate(path) ? START_DATE_COMPACT : START_DATE;
    if (name === 'end_date') return wantsCompactDate(path) ? TRADE_DATE_COMPACT : TRADE_DATE;
    if (name === 'date') return TRADE_DATE;
    if (name === 'start') return START_DATE;
    if (name === 'end') return TRADE_DATE;
    if (name === 'ts_code') return defaultTsCode(path);
    if (name === 'code' || name === 'stock_code') return '000001';
    if (name === 'symbol') return path.indexOf('/web/quote') >= 0 ? 'AAPL' : 'sh000001';
    if (name === 'symbols') return 'sh000001,sz399001';
    if (name === 'codes') return '000001';
    if (name === 'source_id') return 'ths_flash';
    if (name === 'source') return 'google';
    if (name === 'market') return 'US';
    if (name === 'keyword' || name === 'q') return '人工智能';
    if (name === 'industry' || name === 'ind') return '银行';
    if (name === 'listing') return 'CN';
    if (name === 'strategy') return 'ai_agent';
    if (name === 'products') return path.indexOf('/realtime/sge') >= 0 ? 'AU9999' : 'XAU,XAG';
    if (name === 'type') return path.indexOf('/flow/hsgt/list') >= 0 ? 'SH' : 'gold';
    if (name === 'fund_code') return '001302';
    if (name === 'exchange' || name === 'exchange_id') return 'SSE';
    if (name === 'adj') return 'qfq';
    if (name === 'by') return 'consecutive';
    if (isLimitName(name)) return '3';
    if (schema.type === 'boolean') return 'false';
    if (schema.type === 'integer' || schema.type === 'number') {
      if (schema.minimum != null) return String(schema.minimum);
      return '1';
    }
    if (param.required) return '1';
    return null;
  }

  function wantsCompactDate(path) {
    return path.indexOf('/tushare/') >= 0
      || path.indexOf('/composite/gold-spread') >= 0
      || path.indexOf('/spot/gold/') >= 0;
  }

  function defaultTsCode(path) {
    if (path.indexOf('/fund/') >= 0 || path.indexOf('/fund-') >= 0) return '001302.OF';
    if (path.indexOf('/hk/') >= 0) return '00700.HK';
    if (path.indexOf('/us/') >= 0) return 'AAPL';
    return '000001.SZ';
  }

  function isLimitName(name) {
    return /^(limit|page|page_size|offset|top|top_n|top_kline|top_org|top_popular|max_pages|max_topics|max_flashes|max_stocks_per_topic|stocks_per_topic|window|window_years|days|min_consecutive|min_red_days|truncate)$/.test(name);
  }

  function skipReason(method, path) {
    if (method === 'GET') return '';
    return '自动全景只主动读取 GET；' + method + ' 可能修改数据，已跳过';
  }

  async function probeEndpoint(endpoint, signal) {
    if (endpoint.skipReason) return skippedRow(endpoint);

    var url = buildUrl(endpoint);
    var started = Date.now();
    var resp = await fetchWithTimeout(url, { method: endpoint.method }, REQUEST_TIMEOUT_MS, signal);
    var elapsedMs = Date.now() - started;
    var text = resp.text || '';
    var parsed = tryJson(text);
    return {
      index: endpoint.index,
      path: endpoint.path,
      filledPath: endpoint.filledPath,
      method: endpoint.method,
      query: endpoint.query,
      status: resp.response.status,
      size: byteLength(text),
      rows: parsed.ok ? countRows(parsed.value) : 0,
      latestDate: parsed.ok ? extractLatestDate(parsed.value) : '',
      elapsedMs: elapsedMs,
      error: resp.response.ok ? '' : text.slice(0, 180),
      operationId: endpoint.operationId,
      summary: endpoint.summary,
    };
  }

  function pendingRow(endpoint) {
    return {
      index: endpoint.index,
      path: endpoint.path,
      filledPath: endpoint.filledPath,
      method: endpoint.method,
      query: endpoint.query,
      status: 'pending',
      size: null,
      rows: null,
      latestDate: '',
      elapsedMs: null,
      error: '',
      operationId: endpoint.operationId,
      summary: endpoint.summary,
    };
  }

  function skippedRow(endpoint) {
    return {
      index: endpoint.index,
      path: endpoint.path,
      filledPath: endpoint.filledPath,
      method: endpoint.method,
      query: endpoint.query,
      status: 'skipped',
      size: 0,
      rows: 0,
      latestDate: '',
      elapsedMs: 0,
      error: endpoint.skipReason,
      operationId: endpoint.operationId,
      summary: endpoint.summary,
    };
  }

  function errorRow(endpoint, err) {
    return {
      index: endpoint.index,
      path: endpoint.path,
      filledPath: endpoint.filledPath,
      method: endpoint.method,
      query: endpoint.query,
      status: 'error',
      size: 0,
      rows: 0,
      latestDate: '',
      elapsedMs: null,
      error: err && err.name === 'AbortError' ? '请求已停止' : (err && err.message ? err.message : String(err)),
      operationId: endpoint.operationId,
      summary: endpoint.summary,
    };
  }

  function buildUrl(endpoint) {
    var url = new URL('/api/findata' + endpoint.filledPath, window.location.origin);
    Object.keys(endpoint.query || {}).forEach(function (key) {
      url.searchParams.set(key, endpoint.query[key]);
    });
    return url.pathname + url.search;
  }

  async function fetchWithTimeout(url, options, timeoutMs, outerSignal) {
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, timeoutMs);
    var abortFromOuter = function () { controller.abort(); };
    if (outerSignal) {
      if (outerSignal.aborted) controller.abort();
      else outerSignal.addEventListener('abort', abortFromOuter, { once: true });
    }
    try {
      var resp = await fetch(url, Object.assign({
        credentials: 'include',
        signal: controller.signal,
      }, options || {}));
      var text = await resp.text();
      return { response: resp, text: text };
    } finally {
      clearTimeout(timer);
      if (outerSignal) outerSignal.removeEventListener('abort', abortFromOuter);
    }
  }

  function tryJson(text) {
    try {
      return { ok: true, value: JSON.parse(text) };
    } catch (_) {
      return { ok: false, value: null };
    }
  }

  function byteLength(text) {
    if (window.TextEncoder) return new TextEncoder().encode(text || '').length;
    return (text || '').length;
  }

  function countRows(value) {
    if (Array.isArray(value)) return value.length;
    if (!value || typeof value !== 'object') return 0;
    var directKeys = ['items', 'data', 'rows', 'results', 'records', 'list', 'values', 'endpoints', 'sources', 'tasks', 'positions', 'trades'];
    for (var i = 0; i < directKeys.length; i += 1) {
      var v = value[directKeys[i]];
      if (Array.isArray(v)) return v.length;
      if (v && typeof v === 'object' && directKeys[i] === 'sources') return Object.keys(v).length;
    }
    var largest = 0;
    walkLimited(value, function (node) {
      if (Array.isArray(node)) largest = Math.max(largest, node.length);
    });
    return largest;
  }

  function extractLatestDate(value) {
    var latest = '';
    walkLimited(value, function (node, key) {
      var normalized = normalizeDateValue(node, key);
      if (normalized && normalized > latest) latest = normalized;
    });
    return latest;
  }

  function walkLimited(root, visitor) {
    var seen = 0;
    var stack = [{ value: root, key: '' }];
    while (stack.length && seen < 2500) {
      var item = stack.pop();
      var value = item.value;
      seen += 1;
      visitor(value, item.key);
      if (!value || typeof value !== 'object') continue;
      if (Array.isArray(value)) {
        for (var i = Math.min(value.length, 60) - 1; i >= 0; i -= 1) {
          stack.push({ value: value[i], key: item.key });
        }
      } else {
        var keys = Object.keys(value);
        for (var j = Math.min(keys.length, 80) - 1; j >= 0; j -= 1) {
          stack.push({ value: value[keys[j]], key: keys[j] });
        }
      }
    }
  }

  function normalizeDateValue(value, key) {
    if (value == null) return '';
    var lowerKey = String(key || '').toLowerCase();
    var keyLooksDate = /(date|time|day|at)$/.test(lowerKey) || lowerKey.indexOf('date') >= 0;
    if (typeof value === 'number') {
      if (!keyLooksDate) return '';
      var ms = value > 1000000000000 ? value : value * 1000;
      var d = new Date(ms);
      if (isNaN(d) || d.getFullYear() < 2000 || d.getFullYear() > 2035) return '';
      return d.toISOString().slice(0, 10);
    }
    if (typeof value !== 'string') return '';
    var s = value.trim();
    var dashed = s.match(/(20\d{2}|19\d{2})[-/](\d{1,2})[-/](\d{1,2})/);
    if (dashed) {
      return dashed[1] + '-' + pad2(dashed[2]) + '-' + pad2(dashed[3]);
    }
    var compact = s.match(/\b(20\d{2}|19\d{2})(\d{2})(\d{2})\b/);
    if (compact) {
      return compact[1] + '-' + compact[2] + '-' + compact[3];
    }
    return '';
  }

  function pad2(v) {
    return String(v).padStart(2, '0');
  }

  function renderPanorama() {
    renderStats();
    renderTable();
  }

  function renderStats() {
    var count = $('panorama-count');
    var total = state.results.length || state.endpoints.length || 0;
    if (count) {
      count.textContent = total
        ? state.completed + '/' + total
        : (state.running ? '加载中...' : '未加载');
    }

    var stats = summarizeResults();
    var usage = $('panorama-usage');
    if (usage) {
      var before = state.usageBefore && Number(state.usageBefore.unique_paths);
      var after = state.usageAfter && Number(state.usageAfter.unique_paths);
      usage.textContent = before && after
        ? 'Unique Paths ' + before + ' → ' + after
        : (before ? 'Unique Paths ' + before + ' → ...' : '');
    }

    var container = $('panorama-stats');
    if (!container) return;
    container.innerHTML = '';
    container.append(
      statCard('端点', total ? String(total) : '--'),
      statCard('已完成', String(state.completed)),
      statCard('2xx', String(stats.ok), { color: 'var(--success)' }),
      statCard('4xx/5xx/Error', String(stats.fail), { color: stats.fail ? 'var(--danger)' : 'var(--text)' }),
      statCard('数据行数', stats.rows.toLocaleString()),
      statCard('最新日期', stats.latestDate || '--', { fontSize: '18px' }),
    );
  }

  function summarizeResults() {
    var out = { ok: 0, fail: 0, skipped: 0, rows: 0, latestDate: '' };
    state.results.forEach(function (row) {
      var status = row && row.status;
      if (typeof status === 'number' && status >= 200 && status < 300) out.ok += 1;
      else if (status === 'skipped') out.skipped += 1;
      else if (status !== 'pending') out.fail += 1;
      if (Number(row.rows) > 0) out.rows += Number(row.rows);
      if (row.latestDate && row.latestDate > out.latestDate) out.latestDate = row.latestDate;
    });
    return out;
  }

  function statCard(label, value, styleValue) {
    return el('div', { className: 'stat-card' },
      el('div', { className: 'stat-card-label' }, label),
      el('div', { className: 'stat-card-value', style: styleValue || {} }, value));
  }

  function renderTable() {
    var container = $('panorama-table');
    if (!container) return;
    if (!state.results.length) {
      showEmpty(container, '暂无端点数据');
      return;
    }

    var rows = filteredRows();
    container.innerHTML = '';
    if (!rows.length) {
      showEmpty(container, '没有匹配的端点');
      return;
    }

    var wrap = el('div', { style: { overflowX: 'auto' } });
    var table = el('table', { className: 'data-table' });
    var columns = [
      { key: 'path', label: '端点路径' },
      { key: 'method', label: '方法', width: '76px' },
      { key: 'status', label: '状态', width: '92px' },
      { key: 'size', label: '响应大小', width: '110px', align: 'right' },
      { key: 'rows', label: '数据行数', width: '100px', align: 'right' },
      { key: 'latestDate', label: '最新日期', width: '110px' },
    ];

    var headerCells = columns.map(function (col) {
      return el('th', { style: { width: col.width || 'auto', textAlign: col.align || 'left' } },
        el('button', {
          type: 'button',
          style: {
            display: 'inline-flex',
            alignItems: 'center',
            gap: '4px',
            color: 'inherit',
            font: 'inherit',
            fontWeight: 'inherit',
            textTransform: 'inherit',
            letterSpacing: 'inherit',
          },
          onClick: function () { toggleSort(col.key); },
        }, col.label + sortMark(col.key)));
    });
    table.append(el('thead', {}, el('tr', {}, ...headerCells)));

    var tbody = el('tbody', {});
    rows.forEach(function (row, idx) {
      tbody.append(el('tr', { className: idx % 2 ? 'row-stripe' : '' },
        el('td', {}, renderPathCell(row)),
        el('td', {}, row.method || '--'),
        el('td', {}, renderStatus(row)),
        el('td', { style: { textAlign: 'right' } }, row.size == null ? '--' : formatBytes(row.size)),
        el('td', { style: { textAlign: 'right' } }, row.rows == null ? '--' : Number(row.rows).toLocaleString()),
        el('td', {}, row.latestDate || '--')));
    });
    table.append(tbody);
    wrap.append(table);
    container.append(wrap);
  }

  function renderPathCell(row) {
    var query = queryString(row.query);
    var detail = [];
    if (query) detail.push('?' + query);
    if (row.summary) detail.push(row.summary);
    if (row.error) detail.push(String(row.error).slice(0, 140));
    return el('div', {},
      el('div', {
        style: {
          fontFamily: 'var(--font-mono)',
          fontSize: '12px',
          whiteSpace: 'nowrap',
        },
      }, row.path || '--'),
      detail.length ? el('div', {
        className: 'text-muted',
        style: { fontSize: '12px', marginTop: '2px', maxWidth: '760px', whiteSpace: 'normal' },
      }, detail.join(' · ')) : null);
  }

  function renderStatus(row) {
    var color = 'var(--text-muted)';
    var text = String(row.status == null ? '--' : row.status);
    if (row.status === 'pending') text = 'pending';
    else if (row.status === 'skipped') color = 'var(--warning)';
    else if (row.status === 'error') color = 'var(--danger)';
    else if (typeof row.status === 'number' && row.status >= 200 && row.status < 300) color = 'var(--success)';
    else if (typeof row.status === 'number' && row.status >= 500) color = 'var(--danger)';
    else if (typeof row.status === 'number' && row.status >= 400) color = 'var(--warning)';

    return el('span', {
      style: {
        display: 'inline-flex',
        alignItems: 'center',
        minWidth: '64px',
        justifyContent: 'center',
        padding: '2px 8px',
        borderRadius: '999px',
        color: color,
        border: '1px solid var(--border)',
        background: 'var(--bg-subtle)',
        fontSize: '12px',
        fontWeight: '600',
      },
    }, text);
  }

  function filteredRows() {
    var q = state.search;
    var rows = state.results.filter(function (row) {
      if (!q) return true;
      return [
        row.path,
        row.method,
        row.status,
        row.latestDate,
        row.error,
        queryString(row.query),
      ].join(' ').toLowerCase().indexOf(q) >= 0;
    });

    rows.sort(function (a, b) {
      var av = sortValue(a, state.sortKey);
      var bv = sortValue(b, state.sortKey);
      if (av < bv) return state.sortDir === 'asc' ? -1 : 1;
      if (av > bv) return state.sortDir === 'asc' ? 1 : -1;
      return a.index - b.index;
    });
    return rows;
  }

  function sortValue(row, key) {
    if (key === 'status') {
      if (typeof row.status === 'number') return row.status;
      if (row.status === 'pending') return 9998;
      if (row.status === 'skipped') return 9997;
      return 9999;
    }
    if (key === 'size' || key === 'rows') return Number(row[key]) || 0;
    return String(row[key] || '');
  }

  function toggleSort(key) {
    if (state.sortKey === key) {
      state.sortDir = state.sortDir === 'asc' ? 'desc' : 'asc';
    } else {
      state.sortKey = key;
      state.sortDir = key === 'path' ? 'asc' : 'desc';
    }
    renderTable();
  }

  function sortMark(key) {
    if (state.sortKey !== key) return '';
    return state.sortDir === 'asc' ? ' ↑' : ' ↓';
  }

  function queryString(query) {
    var keys = Object.keys(query || {});
    if (!keys.length) return '';
    return keys.map(function (key) {
      return encodeURIComponent(key) + '=' + encodeURIComponent(query[key]);
    }).join('&');
  }

  function formatBytes(bytes) {
    var n = Number(bytes) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1024 / 1024).toFixed(1) + ' MB';
  }

  function updateButtons() {
    var refresh = $('panorama-refresh-btn');
    if (refresh) {
      refresh.disabled = state.running;
      refresh.textContent = state.running ? '扫描中...' : (state.results.length ? '重新扫描' : '开始扫描');
    }
    var stop = $('panorama-stop-btn');
    if (stop) {
      stop.style.display = state.running ? '' : 'none';
    }
  }

  window.FD.registerPage('panorama', initPanorama);
})();
