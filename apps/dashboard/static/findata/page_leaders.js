/**
 * fin-data 行业龙头页
 */
(function () {
  var FD = window.FD;
  var $ = FD.$, el = FD.el, api = FD.api;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;
  var renderTable = FD.renderTable;

  var BASE = 'industry-leaders';
  var SLOW_QUERY_TIMEOUT_MS = 60000;
  var industryNameByCode = {};

  function init() {
    loadIndustryTree();

    var loadBtn = $('leaders-load-btn');
    if (loadBtn && !loadBtn.dataset.bound) {
      loadBtn.addEventListener('click', loadLeaders);
      loadBtn.dataset.bound = '1';
    }

    var bystockBtn = $('leaders-bystock-btn');
    if (bystockBtn && !bystockBtn.dataset.bound) {
      bystockBtn.addEventListener('click', lookupByStock);
      bystockBtn.dataset.bound = '1';
    }

    var diffBtn = $('leaders-diff-btn');
    if (diffBtn && !diffBtn.dataset.bound) {
      diffBtn.addEventListener('click', loadDiff);
      diffBtn.dataset.bound = '1';
    }
  }

  /* ---- 1. 行业树 ---- */

  async function loadIndustryTree() {
    var tree = $('leaders-tree');
    if (!tree) return;
    showLoading(tree);
    try {
      var data = await api(BASE + '/categories');
      var industries = data.industries || [];
      industryNameByCode = {};
      industries.forEach(function (item) {
        if (item && item.code) industryNameByCode[item.code] = item.name || '';
      });
      tree.innerHTML = '';
      renderTreeNodes(industries, tree);
    } catch (err) {
      console.error('[leaders] tree error:', err);
      showError(tree, '行业树加载失败');
    }
  }

  function renderTreeNodes(industries, container) {
    var byParent = {};
    industries.forEach(function (item) {
      var p = item.parent_code || '_root';
      (byParent[p] = byParent[p] || []).push(item);
    });

    function build(parent, target) {
      var arr = (byParent[parent] || []).slice().sort(function (a, b) {
        return (a.code || '').localeCompare(b.code || '');
      });
      if (!arr.length) return;
      var ul = el('ul', { className: 'leaders-tree-ul' });
      arr.forEach(function (item) {
        var li = el('li', { className: 'leaders-tree-li' });
        var node = el('span', { className: 'leaders-tree-node' }, item.code + ' · ' + item.name);
        node.title = '点击查看龙头';
        node.addEventListener('click', function () {
          var industryInput = $('leaders-industry');
          if (industryInput) industryInput.value = item.code;
          var recursiveCheck = $('leaders-recursive');
          if (recursiveCheck) recursiveCheck.checked = true;
          loadLeaders();
        });
        li.append(node);
        build(item.code, li);
        ul.append(li);
      });
      target.append(ul);
    }

    build('_root', container);
  }

  /* ---- 2. 龙头列表 ---- */

  async function loadLeaders() {
    var industryInput = $('leaders-industry');
    var listingSelect = $('leaders-listing');
    var tierSelect = $('leaders-tier');
    var recursiveCheck = $('leaders-recursive');
    var countEl = $('leaders-count');
    var tableEl = $('leaders-table');

    var industry = industryInput ? industryInput.value.trim() : '';
    var listing = listingSelect ? listingSelect.value : '';
    var tier = tierSelect ? tierSelect.value : '';
    var recursive = recursiveCheck ? recursiveCheck.checked : false;

    showLoading(tableEl);

    try {
      var url;
      if (recursive && industry) {
        var qs = new URLSearchParams({ recursive: 1 });
        if (listing) qs.set('listing', listing);
        url = BASE + '/categories/' + encodeURIComponent(industry) + '?' + qs.toString();
      } else {
        var qs2 = new URLSearchParams({ active: 1, limit: 500 });
        if (industry) qs2.set('industry', industry);
        if (listing) qs2.set('listing', listing);
        if (tier) qs2.set('tier', tier);
        url = BASE + '/leaders?' + qs2.toString();
      }

      var data = await api(url, { timeoutMs: (recursive && industry) ? SLOW_QUERY_TIMEOUT_MS : 30000 });
      var items = data.leaders || data.items || [];

      items = items.map(function (item) {
        if (!item || item.industry_name || !item.industry_code) return item;
        var name = industryNameByCode[item.industry_code];
        return name ? Object.assign({}, item, { industry_name: name }) : item;
      });

      if (tier && recursive) {
        items = items.filter(function (x) { return String(x.tier) === String(tier); });
      }

      if (countEl) countEl.textContent = items.length + ' 条';

      var columns = [
        { key: 'industry_code', label: '行业码', width: '80px' },
        { key: 'industry_name', label: '行业名', width: '100px' },
        { key: 'stock_code', label: '股票码', width: '80px' },
        { key: 'stock_name', label: '名称', width: '80px' },
        { key: 'listing', label: '市场', width: '50px', render: function (v) { return v || 'CN'; } },
        {
          key: 'tier', label: 'tier', width: '60px', align: 'center',
          render: function (v) {
            var tier = v == null ? '-' : String(v);
            var cls = /^[A-Za-z0-9_-]{1,16}$/.test(tier) ? 'tier-' + tier : '';
            var span = el('span', { className: cls }, tier);
            return span;
          },
        },
        { key: 'score', label: 'score', width: '60px', align: 'right', render: function (v) { return v != null ? v : '0'; } },
        { key: 'source', label: 'source', width: '80px' },
        {
          key: '_action', label: '', width: '60px',
          render: function (_, row) {
            var btn = el('button', { className: 'btn btn-link' }, '反查');
            btn.addEventListener('click', function (e) {
              e.stopPropagation();
              doLookup(row.stock_code, row.listing);
            });
            return btn;
          },
        },
      ];

      renderTable(tableEl, columns, items, { emptyText: '暂无在池龙头' });
    } catch (err) {
      console.error('[leaders] load error:', err);
      showError(tableEl, '龙头加载失败：' + err.message);
    }
  }

  /* ---- 3. 反查 ---- */

  function lookupByStock() {
    var input = $('leaders-bystock-input');
    var code = input ? input.value.trim() : '';
    if (!code) return;
    var listingSelect = $('leaders-listing');
    var listing = listingSelect ? listingSelect.value : '';
    doLookup(code, listing);
  }

  async function doLookup(code, listing) {
    var resultEl = $('leaders-bystock-result');
    if (!resultEl) return;
    showLoading(resultEl);
    try {
      var qs = new URLSearchParams();
      if (listing) qs.set('listing', listing);
      var url = BASE + '/by-stock/' + encodeURIComponent(code) + (qs.toString() ? '?' + qs.toString() : '');
      var data = await api(url);
      var items = data.items || [];

      resultEl.innerHTML = '';
      var header = el('div', { style: { marginBottom: '8px', fontWeight: '600' } },
        code + ' 跨行业身份（' + items.length + ' 条）：');
      resultEl.append(header);

      if (!items.length) {
        resultEl.append(el('div', { className: 'text-muted' }, '未找到该股票的龙头记录'));
        return;
      }

      items.forEach(function (x) {
        resultEl.append(
          el('div', { style: { padding: '4px 0', fontSize: '13px' } },
            '· ' + x.industry_code + ' ' + (x.industry_name || '') +
            ' — tier ' + x.tier + '  score ' + (x.score || 0)),
        );
      });
    } catch (err) {
      console.error('[leaders] lookup error:', err);
      showError(resultEl, '反查失败：' + err.message);
    }
  }

  /* ---- 4. Diff ---- */

  async function loadDiff() {
    var fromInput = $('leaders-diff-from');
    var toInput = $('leaders-diff-to');
    var resultEl = $('leaders-diff-result');
    var industryInput = $('leaders-industry');

    var from = fromInput ? fromInput.value : '';
    var to = toInput ? toInput.value : '';
    if (!from || !to) {
      alert('请填写对比日期');
      return;
    }

    showLoading(resultEl);

    try {
      var qs = new URLSearchParams({ from: from, to: to, include_silent: 0 });
      var industry = industryInput ? industryInput.value.trim() : '';
      if (industry) qs.set('industry', industry);

      var data = await api(BASE + '/leaders/diff?' + qs.toString(), { timeoutMs: SLOW_QUERY_TIMEOUT_MS });
      var summary = data.summary || {};
      resultEl.innerHTML = '';

      var badges = el('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap', marginBottom: '12px' } },
        el('span', { className: 'badge badge-success' }, '新增 ' + (summary.added || 0)),
        el('span', { className: 'badge badge-danger' }, '退池 ' + (summary.removed || 0)),
        el('span', { className: 'badge badge-primary' }, '升级 ' + (summary.promoted || 0)),
        el('span', { className: 'badge badge-warning' }, '降级 ' + (summary.demoted || 0)),
      );
      resultEl.append(badges);

      var groups = ['added', 'removed', 'promoted', 'demoted'];
      var groupLabels = { added: '新增', removed: '退池', promoted: '升级', demoted: '降级' };

      groups.forEach(function (key) {
        var arr = data[key] || [];
        if (!arr.length) return;
        resultEl.append(
          el('h4', { style: { margin: '12px 0 6px' } }, groupLabels[key] + '（' + arr.length + '）'),
        );
        var list = el('div', { style: { fontSize: '13px' } });
        arr.forEach(function (item) {
          list.append(
            el('div', { style: { padding: '3px 0' } },
              '· ' + (item.stock_code || '') + ' ' + (item.stock_name || '') +
              ' · ' + (item.industry_code || '')),
          );
        });
        resultEl.append(list);
      });
    } catch (err) {
      console.error('[leaders] diff error:', err);
      showError(resultEl, '对比失败：' + err.message);
    }
  }

  FD.registerPage('leaders', init);
})();
