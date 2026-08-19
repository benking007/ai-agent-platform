/**
 * fin-data 通用 API 查询页（page_query）。
 *
 * 复用同一组件，为多个市场子页注册不同预置端点：
 *   - us-query  美股：composite/us-stock-dossier、tushare/us/quote/daily
 *   - hk-query  港股：composite/hk-stock-dossier、tushare/hk/quote/daily
 *   - bond-query 债券：tushare/cb/daily、tushare/bond/repo
 *   - macro-query 宏观：tushare/macro/gdp、tushare/rate/shibor
 *
 * 通过 dashboard 的 /api/findata/* 代理调用后端（FD.api 自动加前缀），
 * 必填参数输入框 + JSON 结果表格展示。
 */
(function () {
  var FD = window.FD;
  if (!FD) return;

  var $ = FD.$, el = FD.el, api = FD.api, renderTable = FD.renderTable;

  var PRESETS = {
    'us-query': {
      title: '美股数据查询',
      endpoints: [
        {
          label: '美股个股综述 (composite/us-stock-dossier)',
          path: '/api/v1/composite/us-stock-dossier',
          params: [
            { key: 'symbol', label: '代码(ticker)', required: true, placeholder: '如 AAPL', value: '' },
          ],
        },
        {
          label: '美股日线 (tushare/us/quote/daily)',
          path: '/api/v1/tushare/us/quote/daily',
          params: [
            { key: 'ts_code', label: '代码', required: true, placeholder: '如 AAPL', value: '' },
            { key: 'start_date', label: '开始日期', required: false, placeholder: 'YYYYMMDD', value: '' },
            { key: 'end_date', label: '结束日期', required: false, placeholder: 'YYYYMMDD', value: '' },
          ],
        },
      ],
    },
    'hk-query': {
      title: '港股数据查询',
      endpoints: [
        {
          label: '港股个股综述 (composite/hk-stock-dossier)',
          path: '/api/v1/composite/hk-stock-dossier',
          params: [
            { key: 'code', label: '代码', required: true, placeholder: '如 00700', value: '' },
          ],
        },
        {
          label: '港股日线 (tushare/hk/quote/daily)',
          path: '/api/v1/tushare/hk/quote/daily',
          params: [
            { key: 'ts_code', label: '代码', required: true, placeholder: '如 00700', value: '' },
            { key: 'start_date', label: '开始日期', required: false, placeholder: 'YYYYMMDD', value: '' },
            { key: 'end_date', label: '结束日期', required: false, placeholder: 'YYYYMMDD', value: '' },
          ],
        },
      ],
    },
    'bond-query': {
      title: '债券数据查询',
      endpoints: [
        {
          label: '可转债日线 (tushare/cb/daily)',
          path: '/api/v1/tushare/cb/daily',
          params: [
            { key: 'ts_code', label: '转债代码', required: false, placeholder: '如 113050.SH', value: '' },
            { key: 'trade_date', label: '交易日期', required: false, placeholder: 'YYYYMMDD', value: '' },
          ],
        },
        {
          label: '债券回购 (tushare/bond/repo)',
          path: '/api/v1/tushare/bond/repo',
          params: [
            { key: 'trade_date', label: '交易日期', required: false, placeholder: 'YYYYMMDD', value: '' },
          ],
        },
      ],
    },
    'macro-query': {
      title: '宏观数据查询',
      endpoints: [
        {
          label: 'GDP (tushare/macro/gdp)',
          path: '/api/v1/tushare/macro/gdp',
          params: [
            { key: 'year', label: '年份', required: false, placeholder: '如 2024', value: '' },
          ],
        },
        {
          label: 'Shibor 利率 (tushare/rate/shibor)',
          path: '/api/v1/tushare/rate/shibor',
          params: [
            { key: 'start_date', label: '开始日期', required: false, placeholder: 'YYYYMMDD', value: '' },
            { key: 'end_date', label: '结束日期', required: false, placeholder: 'YYYYMMDD', value: '' },
          ],
        },
      ],
    },
  };

  function renderPage(container, preset) {
    container.innerHTML = '';

    var select = el('select', { className: 'form-input' });
    preset.endpoints.forEach(function (ep, idx) {
      var opt = el('option', { value: String(idx) }, ep.label);
      select.append(opt);
    });

    var paramsWrap = el('div', { className: 'query-params' });
    var resultsWrap = el('div', { className: 'query-results' });
    var runBtn = el('button', { className: 'btn btn-primary', type: 'button' }, '查询');

    function currentEndpoint() {
      var idx = parseInt(select.value, 10);
      return preset.endpoints[isNaN(idx) ? 0 : idx];
    }

    function renderParams(ep) {
      paramsWrap.innerHTML = '';
      ep.params.forEach(function (p) {
        var input = el('input', {
          type: 'text',
          className: 'form-input',
          placeholder: p.placeholder || '',
        });
        input.value = p.value || '';
        p._input = input;
        paramsWrap.append(
          el('div', { className: 'form-group' },
            el('label', {}, p.label + (p.required ? ' *' : '')),
            input,
          ),
        );
      });
    }

    function buildQuery(ep) {
      var qs = [];
      ep.params.forEach(function (p) {
        var v = (p._input ? p._input.value : '').trim();
        if (v) qs.push(encodeURIComponent(p.key) + '=' + encodeURIComponent(v));
      });
      return qs.length ? '?' + qs.join('&') : '';
    }

    function renderResult(container, data) {
      container.innerHTML = '';
      if (Array.isArray(data)) {
        renderTable(container, inferColumns(data), data);
      } else if (data && typeof data === 'object') {
        renderTable(container, [
          { key: 'key', label: '字段' },
          { key: 'value', label: '值' },
        ], flattenObject(data));
      } else {
        container.append(el('div', { className: 'state-empty' }, '无数据'));
      }
    }

    async function run() {
      var ep = currentEndpoint();
      var missing = ep.params.filter(function (p) {
        return p.required && !(p._input ? p._input.value.trim() : '');
      });
      if (missing.length) {
        resultsWrap.innerHTML = '';
        resultsWrap.append(
          el('div', { className: 'state-error' },
            '请填写必填参数：' + missing.map(function (m) { return m.label; }).join('、')),
        );
        return;
      }
      var url = ep.path + buildQuery(ep);
      resultsWrap.innerHTML = '';
      resultsWrap.append(
        el('div', { className: 'state-loading' },
          el('span', { className: 'spinner' }),
          el('span', {}, '查询中：' + url),
        ),
      );
      try {
        var data = await api(url);
        renderResult(resultsWrap, data);
      } catch (err) {
        resultsWrap.innerHTML = '';
        resultsWrap.append(
          el('div', { className: 'state-error' }, (err && err.message) ? err.message : '查询失败'),
        );
      }
    }

    select.addEventListener('change', function () {
      renderParams(currentEndpoint());
      resultsWrap.innerHTML = '';
    });
    runBtn.addEventListener('click', run);

    container.append(
      el('div', { className: 'card' },
        el('div', { className: 'form-row' },
          el('div', { className: 'form-group', style: { flex: '1', minWidth: '280px' } },
            el('label', {}, '数据端点'),
            select,
          ),
        ),
        paramsWrap,
        el('div', { className: 'form-row', style: { marginTop: '12px' } },
          runBtn,
          el('span', { className: 'text-muted', style: { fontSize: '12px' } },
            '数据经 dashboard /api/findata/* 代理转发至 fin-data 后端'),
        ),
      ),
      resultsWrap,
    );

    renderParams(currentEndpoint());
  }

  function inferColumns(rows) {
    if (!rows.length) return [];
    var keys = [];
    rows.slice(0, 1).forEach(function (r) {
      if (r && typeof r === 'object' && !Array.isArray(r)) {
        Object.keys(r).forEach(function (k) {
          if (keys.indexOf(k) === -1) keys.push(k);
        });
      }
    });
    if (!keys.length) {
      return [{ key: 'value', label: '值' }];
    }
    return keys.slice(0, 8).map(function (k) {
      return {
        key: k,
        label: k,
        render: function (v) {
          if (v && typeof v === 'object') return JSON.stringify(v);
          return v == null ? '--' : v;
        },
      };
    });
  }

  function flattenObject(obj, prefix) {
    var out = [];
    Object.keys(obj || {}).forEach(function (k) {
      var v = obj[k];
      var key = prefix ? prefix + '.' + k : k;
      if (v && typeof v === 'object' && !Array.isArray(v)) {
        out = out.concat(flattenObject(v, key));
      } else {
        out.push({ key: key, value: formatValue(v) });
      }
    });
    return out;
  }

  function formatValue(v) {
    if (v == null) return '--';
    if (typeof v === 'object') return JSON.stringify(v);
    return String(v);
  }

  Object.keys(PRESETS).forEach(function (pageKey) {
    var preset = PRESETS[pageKey];
    if (!preset) return;
    window.FD.registerPage(pageKey, function () {
      var container = $(pageKey + '-root');
      if (!container) return null;
      renderPage(container, preset);
      return function cleanupQueryPage() {
        container.innerHTML = '';
      };
    });
  });
})();
