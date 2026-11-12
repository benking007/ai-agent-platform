/**
 * 开放平台 API 可用性。只读。
 * 提交后由 dashboard 代请求网关目录里的数据接口（与 OpenAPI 映射同一套，不含健康检查）。
 * API Key 仅在服务端没有密钥时出现，不写入本地存储。
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var $ = FD.$, el = FD.el;

  var FILTERS = [
    { key: 'all', label: '全部' },
    { key: '可用', label: '可用', tone: 'ok' },
    { key: '空数据', label: '空数据', tone: 'warn' },
    { key: '无数据', label: '无数据', tone: 'warn' },
    { key: '超时', label: '超时', tone: 'bad' },
    { key: '其他', label: '其他', tone: 'bad' },
  ];
  var TONE = {
    '可用': 'ok',
    '空数据': 'warn',
    '无数据': 'warn',
    '超时': 'bad',
    '其他': 'bad',
    '探测中': 'muted',
  };
  var KNOWN_ERRORS = {
    '请求过大': 1,
    '请求格式无效': 1,
    '请填写有效的证券代码和交易日': 1,
    '需要 API Key': 1,
    '网关地址未允许': 1,
    '开放平台目录暂时不可用': 1,
    '探测失败': 1,
    '未跟随重定向': 1,
  };

  var _rows = [];
  var _filter = 'all';
  var _running = false;
  var _keyConfigured = false;
  var _dateTouched = false;
  var _abort = null;
  var _done = 0;
  var _total = 0;

  function latestWeekdayShanghai() {
    var fmt = new Intl.DateTimeFormat('en-US', {
      timeZone: 'Asia/Shanghai',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    });
    var map = {};
    fmt.formatToParts(new Date()).forEach(function (part) {
      map[part.type] = part.value;
    });
    var utc = new Date(Date.UTC(+map.year, +map.month - 1, +map.day));
    var day = utc.getUTCDay();
    if (day === 0) utc.setUTCDate(utc.getUTCDate() - 2);
    else if (day === 6) utc.setUTCDate(utc.getUTCDate() - 1);
    var month = String(utc.getUTCMonth() + 1);
    var date = String(utc.getUTCDate());
    if (month.length < 2) month = '0' + month;
    if (date.length < 2) date = '0' + date;
    return utc.getUTCFullYear() + '-' + month + '-' + date;
  }

  function ensureStyles() {
    if (document.getElementById('ap-style')) return;
    var css = [
      '.ap-note{color:var(--text-muted);font-size:12px;line-height:1.5;margin:-4px 0 12px}',
      '.ap-form{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-end;margin-bottom:8px}',
      '.ap-field{display:flex;flex-direction:column;gap:4px}',
      '.ap-field label{font-size:12px;color:var(--text-muted)}',
      '.fd-scope .ap-field .form-input{width:180px}',
      '.fd-scope .ap-field.ap-key .form-input{width:220px}',
      '.ap-summary{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}',
      '.ap-kpi{background:var(--bg-card);border:1px solid var(--border-soft);border-radius:8px;padding:8px 14px;min-width:96px;cursor:pointer;text-align:left;font:inherit;color:inherit}',
      '.ap-kpi:hover{background:var(--bg-hover)}',
      '.ap-kpi.active{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent) inset}',
      '.ap-kpi .k{color:var(--text-muted);font-size:11px;margin-bottom:3px}',
      '.ap-kpi .v{font-size:17px;font-weight:700;color:var(--text);font-family:var(--font-mono,Menlo,Consolas,monospace)}',
      '.ap-kpi .v.bad{color:var(--danger)}.ap-kpi .v.ok{color:var(--success)}.ap-kpi .v.warn{color:var(--warning)}.ap-kpi .v.muted{color:var(--text-muted)}',
      '.ap-progress{margin:8px 0 4px}',
      '.ap-bar{height:6px;border-radius:99px;background:var(--bg-subtle);overflow:hidden;border:1px solid var(--border-soft)}',
      '.ap-bar-fill{height:100%;width:0;background:var(--accent)}',
      '.ap-progress-text{display:block;margin-top:6px;color:var(--text-muted);font-size:12px}',
      '.ap-name{font-weight:600;color:var(--text)}',
      '.ap-sub{color:var(--text-muted);font-size:11px;font-family:var(--font-mono,Menlo,Consolas,monospace)}',
      '.ap-mono{font-family:var(--font-mono,Menlo,Consolas,monospace);font-size:12px}',
      '.ap-nowrap{white-space:nowrap}',
      '.ap-path{font-family:var(--font-mono,Menlo,Consolas,monospace);font-size:12px;white-space:nowrap}',
      '.ap-tag{display:inline-block;font-size:11px;line-height:18px;padding:0 6px;border-radius:4px;white-space:nowrap;border:1px solid transparent}',
      '.ap-ok{color:var(--success);border-color:color-mix(in srgb,var(--success) 40%,transparent)}',
      '.ap-warn{color:var(--warning);border-color:color-mix(in srgb,var(--warning) 40%,transparent)}',
      '.ap-bad{color:var(--danger);border-color:color-mix(in srgb,var(--danger) 40%,transparent)}',
      '.ap-muted{color:var(--text-muted);border-color:var(--border-soft)}',
      '.ap-err{color:var(--text-soft);font-size:12px;white-space:nowrap}',
      '.ap-table-wrap{overflow-x:auto}',
      '.ap-hint{color:var(--danger);font-size:12px;min-height:1.2em;margin:4px 0 0}',
    ].join('\n');
    var style = document.createElement('style');
    style.id = 'ap-style';
    style.textContent = css;
    document.head.appendChild(style);
  }

  function ensurePage() {
    var root = document.querySelector('.fd-scope') || document;
    var existing = root.querySelector('#page-api-probe');
    if (existing) return existing;
    var container = root.querySelector('.page-container');
    if (!container) return null;
    var section = el('section', { id: 'page-api-probe', className: 'page' });
    section.append(
      el('div', { className: 'page-header' },
        el('h3', {}, 'API 可用性'),
        el('span', { id: 'ap-host', style: 'color:var(--text-muted);font-size:12px;margin-left:auto' }, '读取配置…'),
      ),
      el('p', { className: 'ap-note' },
        '提交后逐个请求开放平台数据接口，每个接口一次。只读，不采集、不改任务。可用 = HTTP 200 且不是空列表；空数据 = HTTP 200 且列表为空；无数据 = 50301；超时 = 50302 或单次请求超时；其他 = 其余结果。',
      ),
      el('form', { id: 'ap-form', className: 'ap-form', autocomplete: 'off' },
        el('div', { className: 'ap-field' },
          el('label', { for: 'ap-code' }, '证券代码'),
          el('input', { id: 'ap-code', className: 'form-input', value: '000001.SZ', maxlength: '32', autocomplete: 'off', spellcheck: 'false' }),
        ),
        el('div', { className: 'ap-field' },
          el('label', { for: 'ap-date' }, '交易日'),
          el('input', { id: 'ap-date', className: 'form-input', type: 'date', value: latestWeekdayShanghai() }),
        ),
        el('div', { id: 'ap-key-wrap', className: 'ap-field ap-key' },
          el('label', { for: 'ap-key' }, 'API Key'),
          el('input', { id: 'ap-key', className: 'form-input', type: 'password', autocomplete: 'off', spellcheck: 'false' }),
        ),
        el('button', { id: 'ap-submit', className: 'btn btn-primary', type: 'submit' }, '开始探测'),
      ),
      el('p', { id: 'ap-key-note', className: 'ap-note', hidden: 'hidden' }, 'API Key 由服务端持有，不会下发到浏览器。'),
      el('p', { id: 'ap-hint', className: 'ap-hint' }, ''),
      el('div', { id: 'ap-progress', className: 'ap-progress', hidden: 'hidden' },
        el('div', { className: 'ap-bar' }, el('div', { id: 'ap-bar-fill', className: 'ap-bar-fill' })),
        el('span', { id: 'ap-progress-text', className: 'ap-progress-text' }, ''),
      ),
      el('div', { id: 'ap-summary', className: 'ap-summary' }),
      el('div', { className: 'card' },
        el('div', { className: 'ap-table-wrap' },
          el('table', { className: 'data-table' },
            el('thead', {}, el('tr', {},
              el('th', {}, '名称'),
              el('th', {}, '方法'),
              el('th', {}, '路径'),
              el('th', {}, 'HTTP'),
              el('th', {}, '网关码'),
              el('th', {}, '状态'),
              el('th', {}, '错误'),
            )),
            el('tbody', { id: 'ap-tbody' }),
          ),
        ),
      ),
    );
    container.appendChild(section);
    if (location.hash.replace(/^#/, '').split('?')[0] === 'api-probe') {
      section.classList.add('page-active');
    }
    return section;
  }

  function bindOnce() {
    var form = $('ap-form');
    if (form && !form.dataset.bound) {
      form.dataset.bound = '1';
      form.addEventListener('submit', function (event) {
        event.preventDefault();
        run();
      });
    }
    var dateInput = $('ap-date');
    if (dateInput && !dateInput.dataset.bound) {
      dateInput.dataset.bound = '1';
      dateInput.addEventListener('input', function () { _dateTouched = true; });
    }
  }

  function setHint(text) {
    var hint = $('ap-hint');
    if (hint) hint.textContent = text || '';
  }

  function countOf(key) {
    if (key === 'all') return _rows.length;
    var n = 0;
    _rows.forEach(function (row) {
      if (row.status === key) n += 1;
    });
    return n;
  }

  function renderSummary() {
    var box = $('ap-summary');
    if (!box) return;
    box.innerHTML = '';
    FILTERS.forEach(function (item) {
      var n = countOf(item.key);
      var btn = el('button', {
        type: 'button',
        className: 'ap-kpi' + (_filter === item.key ? ' active' : ''),
      },
        el('div', { className: 'k' }, item.label),
        el('div', { className: 'v' + (n && item.tone ? ' ' + item.tone : '') }, String(n)),
      );
      btn.addEventListener('click', function () {
        _filter = _filter === item.key ? 'all' : item.key;
        renderSummary();
        renderRows();
      });
      box.appendChild(btn);
    });
  }

  function tag(text) {
    return el('span', { className: 'ap-tag ap-' + (TONE[text] || 'muted') }, text || '—');
  }

  function dash(value) {
    return value == null || value === '' ? '—' : String(value);
  }

  function renderRows() {
    var body = $('ap-tbody');
    if (!body) return;
    body.innerHTML = '';
    var shown = 0;
    _rows.forEach(function (row) {
      if (_filter !== 'all' && row.status !== _filter) return;
      shown += 1;
      body.appendChild(el('tr', {},
        el('td', {},
          el('div', { className: 'ap-name' }, row.name || '—'),
          el('div', { className: 'ap-sub' }, row.catalogId || row.operationId || ''),
        ),
        el('td', { className: 'ap-mono ap-nowrap' }, row.method || '—'),
        el('td', { className: 'ap-path' }, row.path || '—'),
        el('td', { className: 'ap-mono ap-nowrap' }, dash(row.httpStatus)),
        el('td', { className: 'ap-mono ap-nowrap' }, dash(row.gatewayCode)),
        el('td', {}, tag(row.status)),
        el('td', {}, el('div', { className: 'ap-err', title: row.error || '' }, row.error || '—')),
      ));
    });
    if (!shown) {
      body.appendChild(el('tr', {}, el('td', { colspan: '7' }, _rows.length ? '没有符合的接口' : '提交后在这里显示每个接口的结果')));
    }
  }

  function setProgress(text, ratio) {
    var box = $('ap-progress');
    var label = $('ap-progress-text');
    var fill = $('ap-bar-fill');
    if (box) box.hidden = false;
    if (label) label.textContent = text || '';
    if (fill) fill.style.width = Math.max(0, Math.min(100, Math.round((ratio || 0) * 100))) + '%';
  }

  function setRunning(running) {
    _running = running;
    var button = $('ap-submit');
    if (button) {
      button.disabled = running;
      button.textContent = running ? '探测中…' : (_rows.length ? '重新探测' : '开始探测');
    }
  }

  function applyRow(row) {
    var found = false;
    _rows = _rows.map(function (item) {
      if (item.id === row.id) {
        found = true;
        return row;
      }
      return item;
    });
    if (!found) _rows.push(row);
  }

  function safeError(message, secret) {
    var text = message ? String(message) : '请求失败';
    if (secret && text.indexOf(secret) !== -1) return '请求失败';
    if (text.length > 80 && !KNOWN_ERRORS[text]) return '请求失败';
    return text;
  }

  function handleEvent(event) {
    if (!event || typeof event !== 'object') return;
    if (event.type === 'phase') {
      setProgress(event.message || '正在读取接口目录…', 0);
      return;
    }
    if (event.type === 'start') {
      _rows = (event.operations || []).map(function (row) {
        row.status = row.status || '探测中';
        return row;
      });
      _total = event.total || _rows.length;
      _done = 0;
      _filter = 'all';
      setProgress('已完成 0 / ' + _total, 0);
      renderSummary();
      renderRows();
      return;
    }
    if (event.type === 'row' && event.row) {
      applyRow(event.row);
      _done = event.done || _done;
      _total = event.total || _total;
      setProgress('已完成 ' + _done + ' / ' + _total, _total ? _done / _total : 0);
      renderSummary();
      renderRows();
      return;
    }
    if (event.type === 'done') {
      _done = event.total || _done;
      _total = event.total || _total;
      setProgress('已完成 ' + _done + ' / ' + _total, 1);
      renderSummary();
      renderRows();
      return;
    }
    if (event.type === 'error') {
      setHint(safeError(event.message, ''));
    }
  }

  async function run() {
    if (_running) return;
    var codeInput = $('ap-code');
    var dateInput = $('ap-date');
    var keyInput = $('ap-key');
    var code = codeInput ? codeInput.value.trim() : '';
    var tradeDate = dateInput ? dateInput.value : '';
    var secret = '';
    if (!_keyConfigured && keyInput) {
      secret = keyInput.value;
      keyInput.value = '';
    }
    if (!code || !tradeDate) {
      setHint('请填写证券代码和交易日');
      return;
    }
    if (!_keyConfigured && !secret.trim()) {
      setHint('需要 API Key');
      return;
    }
    setHint('');
    _rows = [];
    _done = 0;
    _total = 0;
    _filter = 'all';
    renderSummary();
    renderRows();
    setRunning(true);
    setProgress('正在读取接口目录…', 0);
    var payload = { code: code, date: tradeDate };
    if (!_keyConfigured) payload.apiKey = secret;
    secret = '';
    if (_abort) _abort.abort();
    _abort = new AbortController();
    try {
      var resp = await fetch('/api/open-platform/probe', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal: _abort.signal,
      });
      payload = null;
      if (!resp.ok) {
        var parsed = {};
        try { parsed = await resp.json(); } catch (err) { parsed = {}; }
        setHint(safeError(parsed && parsed.error, ''));
        return;
      }
      if (!resp.body || !resp.body.getReader) {
        setHint('浏览器无法读取探测进度');
        return;
      }
      var reader = resp.body.getReader();
      var decoder = new TextDecoder('utf-8');
      var buf = '';
      while (true) {
        var part = await reader.read();
        if (part.done) break;
        buf += decoder.decode(part.value, { stream: true });
        var lines = buf.split('\n');
        buf = lines.pop();
        lines.forEach(function (line) {
          if (!line.trim()) return;
          try { handleEvent(JSON.parse(line)); } catch (err) { /* 跳过半行 */ }
        });
      }
      if (buf.trim()) {
        try { handleEvent(JSON.parse(buf)); } catch (err) { /* 忽略残行 */ }
      }
    } catch (err) {
      if (!(err && err.name === 'AbortError')) setHint('探测请求失败');
    } finally {
      payload = null;
      setRunning(false);
    }
  }

  async function loadMeta() {
    try {
      var resp = await fetch('/api/open-platform/probe/meta', { credentials: 'include' });
      if (!resp.ok) {
        setHint(resp.status === 401 ? '请先登录后再探测' : '配置读取失败');
        return;
      }
      var data = await resp.json();
      _keyConfigured = !!data.keyConfigured;
      var keyWrap = $('ap-key-wrap');
      var keyNote = $('ap-key-note');
      if (keyWrap) keyWrap.hidden = _keyConfigured;
      if (keyNote) keyNote.hidden = !_keyConfigured;
      var codeInput = $('ap-code');
      if (codeInput && !codeInput.value && data.defaultCode) codeInput.value = data.defaultCode;
      var dateInput = $('ap-date');
      if (dateInput && !_dateTouched && data.defaultDate) dateInput.value = data.defaultDate;
      var host = $('ap-host');
      if (host) {
        host.textContent = data.gatewayError
          ? data.gatewayError
          : ('网关 ' + (data.gatewayHost || '—') + ' · 默认交易日为上海时区不晚于今天的最近工作日');
      }
    } catch (err) {
      setHint('配置读取失败');
    }
  }

  function cleanup() {
    if (_abort) {
      _abort.abort();
      _abort = null;
    }
  }

  function init() {
    ensureStyles();
    ensurePage();
    bindOnce();
    renderSummary();
    renderRows();
    loadMeta();
    return cleanup;
  }

  FD.registerPage('api-probe', init);
})();
