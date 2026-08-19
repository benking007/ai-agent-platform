/**
 * fin-data 数据检索页
 */
(function () {
  const { $, el, api, formatPercent, formatTime, showLoading, showEmpty, showError, renderTable, registerPage } = window.FD;

  function fixedPct(v) {
    const n = Number(v);
    return Number.isFinite(n) ? n.toFixed(2) + '%' : '-';
  }

  function fixedWan(v) {
    const n = Number(v);
    return Number.isFinite(n) ? (n / 10000).toFixed(0) : '-';
  }

  function truncateText(v, maxLen) {
    const s = v == null ? '' : String(v);
    if (!s) return '-';
    return s.length > maxLen ? s.slice(0, maxLen) + '...' : s;
  }

  const SOURCES = [
    {
      id: 'ths_flash', name: '同花快讯', icon: '📰',
      searchable: true, hasDateList: true, hasPremarket: true,
      columns: [
        { key: 'title', label: '标题' },
        { key: 'summary', label: '摘要', render: v => truncateText(v, 80) },
        { key: 'create_time', label: '时间', render: v => formatTime(v) },
      ],
    },
    {
      id: 'yp_topic', name: '优品题材', icon: '🎯',
      searchable: true, hasDateList: true,
      dateListKey: 'topic-date',
      columns: [
        { key: 'plate_name', label: '题材名' },
        { key: 'cons_total', label: '成分股数' },
        { key: 'drive_logic', label: '驱动逻辑', render: v => truncateText(v, 60) },
        { key: 'level', label: '热度' },
      ],
      expandable: true,
      expandRender: (item) => {
        return (item.stocks || []).map(s => `${s.code} ${s.name} ${s.reason || ''}`).join('\n');
      },
    },
    {
      id: 'xuangubao_pool', name: '涨停池', icon: '🔥',
      searchable: true, hasDateList: true,
      hasPoolFilter: true,
      poolOptions: ['limit_up', 'limit_up_broken', 'yesterday_limit_up', 'super_stock', 'limit_down'],
      columns: [
        { key: 'symbol', label: '代码' },
        { key: 'stock_chi_name', label: '名称' },
        { key: 'price', label: '价格' },
        { key: 'change_percent', label: '涨跌%', render: v => formatPercent(v).text, align: 'right' },
        { key: 'limit_up_days', label: '连板' },
        { key: 'surge_reason', label: '涨停原因', render: v => (v || '').substring(0, 40) },
      ],
      transformDateList: (data) => {
        if (data && data.pools) {
          let all = [];
          Object.entries(data.pools).forEach(([pn, items]) => {
            items.forEach(it => { it._pool_name = pn; all.push(it); });
          });
          return all;
        }
        return data;
      },
    },
    {
      id: 'eastmoney_org_trade', name: '机构买卖', icon: '🏛️',
      searchable: true, hasDateList: true,
      columns: [
        { key: 'security_code', label: '代码' },
        { key: 'security_name_abbr', label: '名称' },
        { key: 'close_price', label: '收盘价' },
        { key: 'change_rate', label: '涨跌%', render: v => fixedPct(v) },
        { key: 'net_buy_amt', label: '净买额(万)', render: v => fixedWan(v), align: 'right' },
        { key: 'buy_count', label: '买次' },
        { key: 'sell_count', label: '卖次' },
      ],
    },
    {
      id: 'emo_mover_interpret', name: '情绪异动', icon: '⚡',
      searchable: true, hasDateList: true,
      columns: [
        { key: 'symbol', label: '代码' },
        { key: 'name', label: '名称' },
        { key: 'mover_type', label: '类型' },
        { key: 'title', label: '标题' },
        { key: 'content', label: '内容', render: v => truncateText(v, 60) },
      ],
    },
    {
      id: 'sentiment_popular', name: '人气股', icon: '🌟',
      searchable: true, hasDateList: true,
      columns: [
        { key: 'rank', label: '排名' },
        { key: 'symbol_code', label: '代码' },
        { key: 'symbol_name', label: '名称' },
        { key: 'last_price', label: '最新价' },
        { key: 'last_pct', label: '涨跌%', render: v => fixedPct(v) },
        { key: 'rank_diff', label: '排名变化', render: v => v > 0 ? '\u2191' + v : v < 0 ? '\u2193' + Math.abs(v) : '-' },
      ],
    },
    {
      id: 'jin10', name: '金十数据', icon: '📊',
      searchable: true, hasDateList: true,
      // 金十「快讯」本身没有标题（只有 content），「资讯」才带 title。
      // 统一按 时间 | 内容 两列展示，资讯条目若有 title 则拼到内容前面。
      columns: [
        {
          key: 'time', label: '时间', width: '140px',
          render: v => {
            if (!v) return '-';
            try {
              const d = new Date(String(v).replace(' ', 'T'));
              if (isNaN(d)) return String(v);
              const pad = n => String(n).padStart(2, '0');
              return `${d.getMonth() + 1}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
            } catch (_) { return String(v); }
          },
        },
        {
          key: 'content', label: '内容',
          render: (v, row) => {
            const title = (row.title || '').trim();
            const content = (v || row.introduction || '').trim();
            return title ? `${title} · ${content}` : content;
          },
        },
      ],
    },
  ];

  const POOL_LABELS = {
    limit_up: '涨停',
    limit_up_broken: '炸板',
    yesterday_limit_up: '昨涨停',
    super_stock: '强势股',
    limit_down: '跌停',
  };

  let currentSource = SOURCES[0];
  let expandedRows = new Set();
  let requestSeq = 0;

  // todayStr lives in new_app.js (window.FD.todayStr) — pulled in from
  // there so the 4 pages don't drift on date formatting.
  const todayStr = FD.todayStr;

  /* ---- 数据源 Tabs ---- */

  function renderSourceTabs() {
    const container = $('search-source-tabs');
    if (!container) return;
    container.innerHTML = '';

    SOURCES.forEach((src, idx) => {
      const btn = el('button', {
        className: 'tab-item' + (idx === 0 ? ' active' : ''),
        dataset: { sourceId: src.id },
        type: 'button',
      },
        el('span', {}, src.icon + ' '),
        el('span', {}, src.name),
      );
      btn.addEventListener('click', () => switchSource(src, btn));
      container.append(btn);
    });
  }

  function switchSource(src, tabBtn) {
    currentSource = src;
    requestSeq += 1;
    expandedRows.clear();

    const container = $('search-source-tabs');
    if (container) {
      container.querySelectorAll('.tab-item').forEach(t => t.classList.remove('active'));
    }
    if (tabBtn) tabBtn.classList.add('active');

    const keyword = $('search-keyword');
    if (keyword) {
      keyword.placeholder = `在「${src.name}」中搜索...`;
      keyword.value = '';
    }

    renderFilters(src);

    const resultsCard = $('search-results-card');
    if (resultsCard) resultsCard.style.display = 'none';
    const results = $('search-results');
    if (results) results.innerHTML = '';
    const count = $('search-count');
    if (count) count.textContent = '';
  }

  /* ---- 过滤区域 ---- */

  function renderFilters(src) {
    const container = $('search-filters');
    if (!container) return;
    container.innerHTML = '';

    const row = el('div', { className: 'search-filters-row', style: { display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center', marginTop: '10px' } });

    if (src.hasDateList) {
      const dateInput = el('input', { type: 'date', id: 'search-date-input', className: 'form-input', value: todayStr() });
      row.append(dateInput);

      if (src.hasPoolFilter && src.poolOptions) {
        const sel = el('select', { id: 'search-pool-select', className: 'form-input' });
        src.poolOptions.forEach(opt => {
          sel.append(el('option', { value: opt }, POOL_LABELS[opt] || opt));
        });
        row.append(sel);
      }

      const dateBtn = el('button', { className: 'btn btn-secondary', type: 'button' }, '按日期查询');
      dateBtn.addEventListener('click', () => queryByDate());
      row.append(dateBtn);
    }

    if (src.hasPremarket) {
      const premarketBtn = el('button', { className: 'btn btn-secondary', type: 'button' }, '盘前快讯');
      premarketBtn.addEventListener('click', () => queryPremarket());
      row.append(premarketBtn);
    }

    if (row.childElementCount > 0) {
      container.append(row);
    }
  }

  /* ---- 搜索 ---- */

  async function doSearch() {
    const seq = ++requestSeq;
    const keyword = ($('search-keyword') || {}).value || '';
    if (!keyword.trim()) return;

    const resultsCard = $('search-results-card');
    const results = $('search-results');
    const countBadge = $('search-count');
    if (resultsCard) resultsCard.style.display = '';
    showLoading(results);

    try {
      const data = await api(`sources/${currentSource.id}/search?q=${encodeURIComponent(keyword.trim())}&limit=100`);
      if (seq !== requestSeq) return;
      const items = data.items || data || [];
      if (countBadge) countBadge.textContent = items.length + ' 条';
      displayResults(items);
    } catch (err) {
      if (seq !== requestSeq) return;
      showError(results, '搜索失败: ' + err.message);
      if (countBadge) countBadge.textContent = '';
    }
  }

  /* ---- 按日期查询 ---- */

  async function queryByDate() {
    const seq = ++requestSeq;
    const dateInput = $('search-date-input');
    if (!dateInput || !dateInput.value) return;

    const date = dateInput.value;
    const resultsCard = $('search-results-card');
    const results = $('search-results');
    const countBadge = $('search-count');
    if (resultsCard) resultsCard.style.display = '';
    showLoading(results);

    let url = `sources/${currentSource.id}/list?date=${encodeURIComponent(date)}`;

    if (currentSource.hasPoolFilter) {
      const poolSel = $('search-pool-select');
      if (poolSel && poolSel.value) {
        url += `&pool_name=${encodeURIComponent(poolSel.value)}`;
      }
    }

    try {
      const data = await api(url);
      if (seq !== requestSeq) return;
      let items = data.items || data || [];

      if (currentSource.transformDateList) {
        items = currentSource.transformDateList(Array.isArray(items) ? { items } : data);
        if (!Array.isArray(items)) {
          items = items.items || items || [];
        }
      }

      if (!Array.isArray(items)) items = [];

      if (countBadge) countBadge.textContent = items.length + ' 条';
      displayResults(items);
    } catch (err) {
      if (seq !== requestSeq) return;
      showError(results, '查询失败: ' + err.message);
      if (countBadge) countBadge.textContent = '';
    }
  }

  /* ---- 盘前快讯 ---- */

  async function queryPremarket() {
    const seq = ++requestSeq;
    const dateInput = $('search-date-input');
    const date = (dateInput && dateInput.value) ? dateInput.value : todayStr();

    const resultsCard = $('search-results-card');
    const results = $('search-results');
    const countBadge = $('search-count');
    if (resultsCard) resultsCard.style.display = '';
    showLoading(results);

    try {
      const data = await api(`sources/ths_flash/premarket?date=${encodeURIComponent(date)}`);
      if (seq !== requestSeq) return;
      const items = data.items || data || [];
      const total = data.premarket_count != null ? data.premarket_count : items.length;
      if (countBadge) countBadge.textContent = total + ' 条';
      displayResults(items, SOURCES[0]);
    } catch (err) {
      if (seq !== requestSeq) return;
      showError(results, '盘前快讯查询失败: ' + err.message);
      if (countBadge) countBadge.textContent = '';
    }
  }

  /* ---- 结果渲染 ---- */

  function displayResults(items, sourceOverride) {
    const results = $('search-results');
    if (!results) return;

    const src = sourceOverride || currentSource;
    expandedRows.clear();

    if (!items || items.length === 0) {
      showEmpty(results);
      return;
    }

    if (src.expandable) {
      renderExpandableTable(results, src, items);
    } else {
      renderTable(results, src.columns, items);
    }
  }

  function renderExpandableTable(container, src, items) {
    container.innerHTML = '';

    const table = el('table', { className: 'data-table' });
    const thead = el('thead', {},
      el('tr', {},
        el('th', { style: { width: '30px' } }, ''),
        ...src.columns.map(col =>
          el('th', { style: { textAlign: col.align || 'left' } }, col.label),
        ),
      ),
    );
    table.append(thead);

    const tbody = el('tbody', {});
    items.forEach((row, idx) => {
      const safeRow = row && typeof row === 'object' ? row : {};
      const tr = el('tr', { className: idx % 2 === 1 ? 'row-stripe' : '', style: { cursor: 'pointer' } },
        el('td', {}, '\u25B6'),
        ...src.columns.map(col => {
          const raw = safeRow[col.key];
          let content = raw ?? '';
          try {
            content = col.render ? col.render(raw, safeRow, idx) : content;
          } catch (err) {
            console.error('[search] expandable cell render error:', err);
            content = '--';
          }
          const td = el('td', { style: { textAlign: col.align || 'left' } });
          if (content instanceof Node) td.append(content);
          else td.textContent = content == null ? '' : String(content);
          return td;
        }),
      );

      const expandTr = el('tr', { className: 'expand-row', style: { display: 'none' } });
      const expandTd = el('td', { colSpan: String(src.columns.length + 1), style: { padding: '8px 16px', whiteSpace: 'pre-wrap', fontSize: '12px', color: 'var(--text-secondary)', background: 'var(--bg-secondary, #f9f9f9)' } });
      expandTd.textContent = src.expandRender ? src.expandRender(safeRow) : '';
      expandTr.append(expandTd);

      tr.addEventListener('click', () => {
        const visible = expandTr.style.display !== 'none';
        expandTr.style.display = visible ? 'none' : '';
        tr.firstChild.textContent = visible ? '\u25B6' : '\u25BC';
      });

      tbody.append(tr, expandTr);
    });

    table.append(tbody);
    container.append(table);
  }

  /* ---- 初始化 ---- */

  function initSearch() {
    renderSourceTabs();
    switchSource(SOURCES[0], $('search-source-tabs')?.querySelector('.tab-item'));

    const searchBtn = $('search-btn');
    if (searchBtn && !searchBtn.dataset.bound) {
      searchBtn.addEventListener('click', doSearch);
      searchBtn.dataset.bound = '1';
    }

    const keyword = $('search-keyword');
    if (keyword && !keyword.dataset.bound) {
      keyword.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); doSearch(); }
      });
      keyword.dataset.bound = '1';
    }
  }

  registerPage('search', initSearch);
})();
